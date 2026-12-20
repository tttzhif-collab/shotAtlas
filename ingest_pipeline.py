"""Bounded local ingestion: one decoder/inspection lane, one exclusive MLX lane.

No early clips are published. In-flight work stays 'processing' (and therefore
ineligible) until the same complete admission and publish step as before.
"""
import collections
import contextlib
import json
import logging
from pathlib import Path
import queue
import re
import shutil
import sys
import threading
import time

import action_worker
import engine
import ingest_preview as cards
import model_lifecycle
import storage as db

PROFILE='full-review-v4'
_preparing={}
_working={}
_recent=collections.deque(maxlen=20)
_last_done=0
_vector_retry={}

def hardware_allowed(mode):
    # Keep the proven software encoder when the machine is already saturated.
    return mode=='speed' and not cards.playing() and not cards.under_load()

def cadence():
    recent=list(_recent.copy())
    return round(sum(recent)/len(recent),1) if len(recent)>=2 else 0

def info():
    return dict(importMode=cards.mode(),coverRevision=cards.revision(),playbackPriority=cards.playing(),
                preparing=_preparing,analyzing=_working)

def _set(job,stage,front=False):
    global _working,_preparing
    row=dict(file=Path(job['path']).name,stage=stage)
    if front:_working=row
    else:_preparing=row
    if front or not _working:
        db.progress_update(currentSha=job['sha'],currentFile=row['file'],currentPath=job['path'],
                           currentStage=stage,currentStartedAt=job['started'])

def _idle(front):
    global _working,_preparing
    if front:_working={}
    else:_preparing={}
    other=_working if not front else _preparing
    if other:db.progress_update(currentFile=other['file'],currentStage=other['stage'],currentStartedAt=time.time())
    else:db.progress_update(currentFile='',currentPath='',currentSha='',currentStage='',currentStartedAt=0.)

def _atomic(p,data):
    tmp=p.with_name(db.uid()+'.pending')
    try:
        with tmp.open('x') as f:
            f.write(db.dump(data))
        tmp.replace(p)
    finally:tmp.unlink(missing_ok=True)

def _source(job):
    if db.good(job['sha'])!=job['path'] or db.ident(job['path'])!=job['stamp']:
        raise ValueError('原片在处理过程中发生变化，请重新导入')

def _proof(folder,name):
    if not re.fullmatch(r'proxy\.mp4|base\.json|visual\.json|identity\.json|f\d+\.jpg',name):
        raise ValueError('阶段文件名异常')
    p=folder/name
    if not p.is_file() or p.is_symlink():raise ValueError('阶段文件不可用')
    return db.ident(p)

def _checkpoint(job,stage):
    folder=db.local(job['sha'])
    _source(job)
    files=['proxy.mp4']
    if stage!='proxy':
        files+=['base.json']+[f['file'] for f in job['base']['frames']]
    if stage in ('actions','complete') and job['deep']:files.append('visual.json')
    if stage!='proxy' and job['base']['status']=='clean':files.append('identity.json')
    record=dict(profile=PROFILE,sha=job['sha'],stamp=job['stamp'],mode=job['mode'],
                review=job['review'],request=job.get('priority',0),stage=stage,files={name:_proof(folder,name) for name in files})
    _verify_files(job)
    _atomic(folder/'ingest-stage.json',record)
    job['proofs']=record['files']

def _verify_files(job):
    for name,stamp in job.get('proofs',{}).items():
        if _proof(db.local(job['sha']),name)!=stamp:
            raise ValueError('检测期间代理或证据文件发生变化，已停止入库')

def _resume(job):
    folder=db.local(job['sha'])
    checkpoint=folder/'ingest-stage.json'
    try:
        if checkpoint.is_symlink() or not checkpoint.is_file():return False
        saved=json.loads(checkpoint.read_bytes())
        if (saved['profile']!=PROFILE or saved['sha']!=job['sha'] or saved['stamp']!=job['stamp']
                or saved.get('request')!=job.get('priority',0) or saved['review']!=job['review']
                or saved['mode'] not in cards.MODES or (job.get('priority') and saved['mode']!='precise')
                or saved['stage'] not in ('proxy','review','actions','complete')):return False
        proofs=saved['files']
        if not isinstance(proofs,dict) or _proof(folder,'proxy.mp4')!=proofs.get('proxy.mp4'):return False
        job.update(mode=saved['mode'],proofs={'proxy.mp4':proofs['proxy.mp4']})
        if saved['stage']=='proxy' or 'base.json' not in proofs:return False
        if any(_proof(folder,k)!=v for k,v in proofs.items()):return False
        base=json.loads((folder/'base.json').read_bytes())
        if not base['frames'] or any(f['file'] not in proofs for f in base['frames']):return False
        deep={}
        if saved['stage']!='review' and _needs_actions(base,job['review']):
            if 'visual.json' not in proofs:return False
            deep=json.loads((folder/'visual.json').read_bytes())
        if base['status']=='clean' and 'identity.json' not in proofs:return False
        job.update(base=base,deep=deep,stage=saved['stage'],proofs=proofs)
        return True
    except (OSError,KeyError,TypeError,ValueError):return False

def _needs_actions(base,review):
    return base['status'] not in ('finished','subtitle') or review=='clean'

def _prepare(job,verified):
    s=job['sha']
    p=db.good(s)
    d=db.local(s)
    if d.resolve()!=d:raise ValueError('不安全的原片缓存目录')
    d.mkdir(exist_ok=True)
    job.update(path=p,stamp=db.ident(p),started=time.time(),deep={},stage='')
    _set(job,'校验文件指纹')
    # A digest from the same in-memory registration can be reused only while
    # the path, device, inode, size, mtime and ctime are all unchanged.
    if verified.pop(s,None)!=(p,job['stamp']) and db.sha256(p)!=s:
        raise ValueError('文件指纹已变化')
    _source(job)
    if db.marked(p) or db.one('select 1 from renders where sha=?',(s,)):
        db.put("update originals set status='finished',review='finished',reason='成片来源，已隔离' where sha=?",(s,))
        db.progress_add('batchDone',1)
        return False
    if _resume(job):
        _set(job,'已恢复上次检测进度')
        return True
    if shutil.disk_usage(db.DATA).free<1.5e9:raise RuntimeError('本机空间不足 1.5 GB，已停止生成代理')
    cards.wait_idle()
    proxy=d/'proxy.mp4'
    if proxy.is_symlink():raise ValueError('不安全的代理位置')
    if Path(p).suffix.lower() not in engine.IMAGES:
        if not job.get('proofs'):
            _set(job,'生成预览代理')
            engine.proxy(p,proxy,hardware=hardware_allowed(job['mode']))
            _checkpoint(job,'proxy')
    else:job.pop('proofs',None)
    cards.wait_idle()
    _source(job)
    _verify_files(job)
    _set(job,'画面与字幕检测')
    base=engine.analyze(p,d,fast=False,defer_voice=job['mode']=='speed',adaptive=job['mode']!='precise')
    base['adaptiveActions']=job['mode']!='precise'
    if base['status']=='clean':
        _set(job,'型号印字核查')
        import identity_v2 as sku
        try:badge=sku.inspect(p,d,base)
        except Exception:
            logging.exception('原帧型号核查暂不可用')
            badge=dict(status='unknown',version=2,evidence=[],reason='读取原帧印字失败，需复核')
        _atomic(d/'identity.json',badge)
    job['base']=base
    _source(job)
    _atomic(d/'base.json',base)
    _checkpoint(job,'review')
    # Keep this evidence available for browsing, not the selectable catalogue.
    thumb=base['frames'][len(base['frames'])//2]['file']
    meta={k:base[k] for k in ('width','height','duration','kind','fps','codec','hasAudio')}
    meta.update(thumb=f'/media/{s}/'+thumb,preview=f'/media/{s}/proxy.mp4')
    db.put("""update originals set meta=case when meta='{}' then ? else meta end,
           reason='基础检测完成，等待精细识别' where sha=? and status='processing'""",(db.dump(meta),s))
    return True

def _finish(job):
    import ops
    s=job['sha']
    d=db.local(s)
    base=job['base']
    _source(job)
    cards.wait_idle()
    _verify_files(job)
    if job['stage'] not in ('actions','complete') and _needs_actions(base,job['review']):
        _set(job,'AI 动作识别',True)
        action_worker.run(s)
        if job['mode']=='precise':action_worker.close()
        job['deep']=json.loads((d/'visual.json').read_bytes())
        _checkpoint(job,'actions')
    if job['stage']!='complete':_checkpoint(job,'complete')
    _set(job,'写入索引与镜头',True)
    _source(job)
    with db.LOCK:
        _source(job)
        _verify_files(job)
        if db.one('select status from originals where sha=?',(s,)).get('status')!='processing':
            raise ValueError('队列状态有变化，已跳过写入')
        if db.marked(job['path']) or db.one('select 1 from renders where sha=?',(s,)):
            raise ValueError('检测到成片来源，已停止写入')
        added=ops.publish(s,base,job['deep'],time.time()-job['started'],queue_vectors=db.settings('vectors')=='1')
    # Receipt discarded only after publication. Explicit reanalysis always runs again.
    with contextlib.suppress(OSError):(d/'ingest-stage.json').unlink(missing_ok=True)
    db.progress_add('batchDone',1)
    if added:db.progress_add('batchClipsAdded',added)

def _vectors():
    import ops, vectors
    from picture_index import build_pictures
    if db.settings('vectors')!='1':return
    if not db.one("select 1 from sqlite_master where type='table' and name='ingest_vectors'"):return
    now=time.monotonic()
    pending=[r for r in db.rows('select sha from ingest_vectors order by rowid')
             if _vector_retry.get(r['sha'],0)<=now][:3]
    if not pending:return
    cards.wait_idle()
    with model_lifecycle.RESOURCE_LOCK:
        action_worker.close()
        try:
            for row in pending:
                if cards.playing() or db.STOP.is_set():break
                s=row['sha']
                if db.one("select 1 from originals where sha=? and status='processing'",(s,)):continue
                try:
                    clips=ops.active({s})
                    if clips:
                        build_pictures(clips,True)
                        vectors.encode([vectors.caption(x) for x in clips])
                    db.put('delete from ingest_vectors where sha=?',(s,))
                    _vector_retry.pop(s,None)
                except Exception:
                    logging.exception('该条图文索引将单独重试')
                    _vector_retry[s]=time.monotonic()+60
                    db.put('insert or replace into ingest_vectors values(?)',(s,))
        finally:vectors.close()

def _error(s):
    exc=sys.exc_info()[1]
    if not db.STOP.is_set():
        logging.exception('导入阶段未完成')
        db.progress_add('batchFailed',1)
    db.put("update originals set status=?,reason=? where sha=? and status='processing'",
           ('pending' if db.STOP.is_set() else 'failed',str(exc)[:540],s))

def _consumer(ready,slots):
    global _last_done
    n=0
    next_retry=0.
    next_check=0.
    def flush():
        nonlocal n,next_retry
        n=0
        if time.monotonic()<next_retry:return
        try:_vectors()
        except InterruptedError:pass
        except Exception:
            next_retry=time.monotonic()+60
            logging.exception('图文向量将在稍后重试，镜头已保留')
    while not db.STOP.is_set():
        try:job=ready.get(timeout=.6)
        except queue.Empty:
            if (n or time.monotonic()>next_check) and db.settings('paused')!='1' and not cards.playing() and time.monotonic()>next_retry:
                try:
                    if n and (_preparing or db.one('select 1 from tasks')):continue
                    if n or db.one("select 1 from sqlite_master where type='table' and name='ingest_vectors'"):
                        if n or db.one('select 1 from ingest_vectors'):flush()
                except Exception:logging.exception('检查图文索引时出错')
                next_check=time.monotonic()+10
            continue
        s=job['sha']
        try:
            if db.settings('paused')=='1':
                db.put("update originals set status='pending',reason='保留进度，等待继续' where sha=? and status='processing'",(s,))
                continue
            if db.STOP.is_set():return
            _finish(job)
            end=time.monotonic()
            if _last_done and end-_last_done<600:_recent.append(end-_last_done)
            _last_done=end
            n+=1
            if n>=3 or job['mode']=='precise' or (ready.empty() and not _preparing and not db.one('select 1 from tasks') and not db.one("select 1 from originals where status='pending'")):
                if db.settings('vectors')=='1':_set(job,'图文向量索引',True)
                flush()
        except Exception:_error(s)
        finally:
            slots.release()
            ready.task_done()
            _idle(True)
    action_worker.stop()

def _claim(verified):
    with db.LOCK:
        if db.settings('paused')=='1' or db.STOP.is_set():return None
        prefer=cards.preferred()
        if prefer and db.one('select 1 from tasks where path=?',(prefer,)):
            db.next_task(False,prefer,verified)
        row=db.one("select sha,priority,review from originals where status='pending' order by priority desc,rowid limit 1")
        if not row and db.next_task(False,'',verified):
            row=db.one("select sha,priority,review from originals where status='pending' order by priority desc,rowid limit 1")
        if not row:return None
        row['mode']='precise' if row['priority'] else cards.mode()
        # Keep the manual priority until publish so a restart cannot silently
        # downgrade a precise rerun to the queue's default profile.
        if db.put("update originals set status='processing',reason='正在核验和识别' where sha=? and status='pending'",(row['sha'],)):
            return row

def run():
    ready=queue.Queue()
    slots=threading.BoundedSemaphore(3)
    verified={}
    until=0
    threading.Thread(target=cards.background,daemon=True,name='import-posters').start()
    threading.Thread(target=_consumer,args=(ready,slots),daemon=True,name='import-recognition').start()
    while not db.STOP.is_set():
        if not slots.acquire(timeout=.3):continue
        handed=False
        try:
            if db.settings('paused')=='1' or cards.playing():
                db.STOP.wait(.25)
                continue
            if time.monotonic()>until:
                until=time.monotonic()+40
                for record in db.rows('select path from folders where watch=1'):
                    if Path(record['path']).is_dir():
                        try:db.queue([record['path']])
                        except Exception:logging.exception('监控目录检查失败')
            if ready.unfinished_tasks and (cards.mode()=='precise' or cards.under_load()):
                db.STOP.wait(.25)
                continue
            job=_claim(verified)
            if job:
                try:
                    if _prepare(job,verified):
                        ready.put(job)
                        handed=True
                except Exception:_error(job['sha'])
                finally:_idle(False)
            else:
                if not ready.unfinished_tasks:
                    snap=db.progress_snapshot()
                    if snap['batchTotal']>0 and not snap['batchFinishedAt'] and not db.one('select 1 from tasks') and not db.one("select 1 from originals where status in ('pending','processing')"):
                        db.progress_update(batchFinishedAt=time.time())
                db.STOP.wait(.55)
        except Exception:
            logging.exception('等待下轮入库')
            db.STOP.wait(.6)
        finally:
            if not handed:slots.release()
