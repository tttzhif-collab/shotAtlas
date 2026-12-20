"""Operations that require the local UI. No arbitrary destination filenames."""
from pathlib import Path
import re, os, json, shutil, tempfile, threading, subprocess, math
import engine, storage as db

SOUNDS={'click1':'清脆点按','click3':'轻触','click5':'短促点击','mouseclick1':'按下','mouserelease1':'松开',
        'rollover1':'提示一','rollover4':'提示二','rollover6':'提示三',
        'switch1':'开关一','switch8':'开关二','switch20':'开关三','switch37':'开关四',
        'air':'掠过','snap':'吸附','rise':'渐强','glass':'玻璃轻响','drop':'水滴','hit':'低频重击'}
BANK=Path(__file__).resolve().parent/'soundbank'
RECENT={}
EXPORT_LOCK=threading.Lock()
EXPORT_JOBS={}
EXPORT_JOBS_LOCK=threading.Lock()
_VT_DISABLED=False

def breath(asset):
    import studio, studio_render as render, numpy as np
    src=studio.Gate().source(asset,True)
    if not src.get('hasAudio'):raise ValueError('请选择有声音的片段')
    path=render._file(src['path'])
    _,rms,_=render._envelope(path,render._stamp(path))
    if not len(rms):return dict(pauses=[])
    # 20 ms frames. Protect short unvoiced syllables and keep phrase boundaries.
    floor,level=np.percentile(rms,[12,92])
    threshold=min(.016,max(.00015,min(level*.13,max(level*.045,floor*1.65))))
    if level<=threshold*2:return dict(pauses=[])
    quiet=rms<threshold
    edges=np.flatnonzero(np.diff(np.r_[False,quiet,False]))
    pauses=[]
    for a,b in edges.reshape(-1,2):
        if b-a<10:continue
        if np.max(rms[max(0,a-75):a],initial=0)<threshold*2 or np.max(rms[b:b+75],initial=0)<threshold*2:continue
        pauses.append([float(a)/50,float(b)/50])
    return dict(pauses=pauses,thresholdDB=round(20*math.log10(threshold),1))

def _verify(items,whole):
    import studio
    gate=studio.Gate()
    result=gate.index.validate(items,rehash=False)
    for row,x in zip(result,items):
        src=gate.source(x['id'],True)
        if row['sha']!=src['sha'] or row['path']!=src['path']:raise ValueError('素材已变更')
        if whole and gate.bans[row['sha']]:raise ValueError('原片含已排除区间，请改为导出所选区间')
    return result

def _cut(row,target):
    import exporter
    global _VT_DISABLED
    meta=engine.probe(row['path'])
    if meta['kind']=='image':
        shutil.copyfile(row['path'],target)
        return
    duration=row['end']-row['start']
    base=[*engine._GUARD,'-threads','3','-ss',str(row['start']),'-t',str(duration),'-i',row['path'],
          '-map','0:'+str(meta['index']),'-map','0:a:0?','-map_metadata','-1','-map_chapters','-1',
          '-vf','pad=ceil(iw/2)*2:ceil(ih/2)*2,format=yuv420p']
    tail=['-c:a','aac','-b:a','192k','-t',str(duration),
          '-metadata','comment=ShotAtlas finished export','-movflags','+faststart',str(target)]
    # Prefer Apple Silicon VideoToolbox hardware H.264 for 5-10x faster 4K cuts,
    # falling back cleanly to libx264 if unavailable or if an encode fails.
    attempts=[]
    if not _VT_DISABLED:
        attempts.append(('vt',[*base,'-c:v','h264_videotoolbox','-q:v','68','-allow_sw','1',*tail]))
    attempts.append(('x264',[*base,'-c:v','libx264','-threads','3','-crf','16','-preset','veryfast',*tail]))
    last_err=None
    for kind,args in attempts:
        try:
            with exporter.MOVIE_LOCK:exporter._ffmpeg(args,duration)
            info=engine.probe(str(target))
            if info['kind']=='image' or abs(info['duration']-duration)>.12:
                raise ValueError('实际导出时长异常')
            last_err=None
            break
        except Exception as exc:
            last_err=exc
            if target.exists():
                try:target.unlink()
                except OSError:pass
            if kind=='vt':_VT_DISABLED=True
    if last_err is not None:raise ValueError(str(last_err) or '视频裁切失败，已停止')

def _resolve_dest(raw, use_default=False):
    if use_default or (raw=='__default__'):
        db.OUT.mkdir(mode=0o700,exist_ok=True,parents=True)
        return db.OUT.resolve(strict=True)
    if not isinstance(raw,str) or not Path(raw).is_absolute():raise ValueError('请在访达中选择文件夹')
    dest=Path(raw).resolve(strict=True)
    internal=(dest.is_relative_to(db.ROOT) or dest.is_relative_to(db.DATA)) and not dest.is_relative_to(db.OUT)
    if not dest.is_dir() or internal or any(x.suffix.lower() in {'.app','.photoslibrary'} for x in (dest,*dest.parents)):
        raise ValueError('请选择独立的导出文件夹，或使用默认导出目录 data/exports')
    return dest

def _run_folder(data, progress=None):
    dest=_resolve_dest(data.get('destination',''),bool(data.get('useDefault')))
    rows=data['items']
    if not isinstance(rows,list) or not 1<=len(rows)<=500:raise ValueError('请一次选择 1 至 500 段')
    mode=data.get('mode','ranges')
    if mode not in ('ranges','originals'):raise ValueError('导出模式无效')
    whole=mode=='originals'
    if not EXPORT_LOCK.acquire(False):raise ValueError('请等待上一次文件夹导出完成')
    try:
        if progress:progress(status='running',phase='校验原片与入出点',done=0,total=len(rows),current='')
        records=_verify(rows,whole)
        with tempfile.TemporaryDirectory(prefix='.shotatlas-',dir=dest) as temp:
            stage=Path(temp)/'media';stage.mkdir(mode=0o700)
            manifest=[];copied={}
            for i,row in enumerate(records,1):
                if progress and progress(check_cancel=True):raise InterruptedError('已取消导出')
                src=Path(row['path'])
                if progress:progress(status='running',phase='复制原片' if whole else '裁切导出视频',done=i-1,total=len(records),current=src.name)
                suffix=src.suffix.lower() if whole or src.suffix.lower() in engine.IMAGES else '.mp4'
                name=f'{i:03d} - {db.safe(src.stem)}{suffix}'
                target=stage/name
                if whole:
                    if row['sha'] not in copied:
                        shutil.copyfile(src,target)
                        if db.sha256(target)!=row['sha']:raise ValueError('复制后校验不符')
                        copied[row['sha']]=name
                    name=copied[row['sha']]
                else:_cut(row,target)
                manifest.append(dict(order=i,file=name,source=src.name,sha256=row['sha'],start=row['start'],end=row['end']))
                if progress:progress(done=i)
            (stage/'选片.json').write_text(json.dumps(dict(mode=mode,items=manifest),ensure_ascii=False,indent=2))
            if progress:progress(phase='复核导出完整性')
            if _verify(rows,whole)!=records:raise ValueError('导出期间素材或标注发生变化，请重试')
            final=dest/(db.safe(data.get('name'))+'-'+db.uid()[:10])
            if final.exists():raise ValueError('重名，请重试')
            stage.rename(final)
            RECENT[str(final)]=final.stat().st_ino
            if len(RECENT)>30:RECENT.pop(next(iter(RECENT)))
            return dict(path=str(final),count=len(copied) if whole else len(records))
    finally:EXPORT_LOCK.release()

def folder(data):
    return _run_folder(data)

def start_folder_job(data):
    import time
    rows=data.get('items')
    if not isinstance(rows,list) or not 1<=len(rows)<=500:raise ValueError('请一次选择 1 至 500 段')
    _resolve_dest(data.get('destination',''),bool(data.get('useDefault')))
    jid=db.uid()[:12]
    job=dict(id=jid,status='running',phase='准备导出…',done=0,total=len(rows),current='',startedAt=time.time(),path='',count=0,error='',cancel=False)
    with EXPORT_JOBS_LOCK:
        # Keep only recent 15 completed jobs
        if len(EXPORT_JOBS)>20:
            done_ids=[k for k,v in EXPORT_JOBS.items() if v['status']!='running']
            for k in done_ids[:len(EXPORT_JOBS)-15]:EXPORT_JOBS.pop(k,None)
        if any(v['status']=='running' for v in EXPORT_JOBS.values()):
            raise ValueError('已有文件夹导出任务正在进行，请稍候或先取消')
        EXPORT_JOBS[jid]=job
    def progress(check_cancel=False,**kw):
        with EXPORT_JOBS_LOCK:
            if check_cancel:return bool(job.get('cancel'))
            job.update(kw)
    def worker():
        try:
            res=_run_folder(data,progress)
            with EXPORT_JOBS_LOCK:job.update(status='done',phase='导出完成',done=job['total'],current='',path=res['path'],count=res['count'])
        except InterruptedError as exc:
            with EXPORT_JOBS_LOCK:job.update(status='cancelled',phase='已取消',error=str(exc))
        except Exception as exc:
            with EXPORT_JOBS_LOCK:job.update(status='failed',phase='导出失败',error=str(exc)[:400])
    threading.Thread(target=worker,daemon=True,name='folder-export').start()
    return dict(job=jid)

def folder_job_status(jid):
    with EXPORT_JOBS_LOCK:
        job=EXPORT_JOBS.get(str(jid))
        if not job:raise ValueError('导出任务已过期')
        import time
        return {**{k:v for k,v in job.items() if k!='cancel'},'elapsed':round(time.time()-job['startedAt'],1)}

def cancel_folder_job(jid):
    with EXPORT_JOBS_LOCK:
        job=EXPORT_JOBS.get(str(jid))
        if job and job['status']=='running':job['cancel']=True
        return dict(ok=True)

def call(m,p):
    import studio
    if m=='soundbank':return dict(items=[dict(id=k,name=v,source='Kenney · CC0' if i<12 else 'shotAtlas · 原创') for i,(k,v) in enumerate(SOUNDS.items())])
    if m=='effect':
        key=p['sound']
        if key not in SOUNDS:raise ValueError('未知音效')
        return studio.sound(BANK/(key+'.wav'))
    if m=='breaths':
        with studio.RESOURCE_LOCK:return breath(p['asset'])
    if m=='deliverFolder':return folder(p)
    if m=='deliverFolderStart':return start_folder_job(p)
    if m=='deliverFolderStatus':return folder_job_status(p.get('job'))
    if m=='deliverFolderCancel':return cancel_folder_job(p.get('job'))
    if m=='showFolder':
        path=p['path']
        if path not in RECENT or Path(path).is_symlink() or Path(path).stat().st_ino!=RECENT[path]:raise ValueError('导出目录已失效')
        subprocess.Popen(['/usr/bin/open',path])
        return dict(ok=True)
    raise ValueError('未知操作')

