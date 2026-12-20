"""ShotAtlas Studio v1. Project revisions are independent of the catalogue.
Only resolve a source through the live catalogue or the restricted sound registry.
All time coordinates are seconds, in points inclusive, out points exclusive.
"""
import copy, csv, collections, logging, secrets
from storage import *
from retrieval import Search, public
from ops import RESOURCE_LOCK
HOME=DATA/'studio'
STORE=HOME/'projects'
SOUNDS=HOME/'sounds'
CACHE=HOME/'cache'
EXPORT=OUT/'Studio'
MUTEX=threading.RLock()
JOBS={}
PLANS={}
INBOX=collections.deque(maxlen=10)
PROXY_LEASES={}
def keep_proxy(sha):
    with MUTEX:PROXY_LEASES[sha]=time.monotonic()+180
TRACKS=[('v1','video','主视频'),('v2','overlay','画中画'),('fx','effect','特效'),('sub','text','字幕'),('voice','voice','配音'),('bgm','music','背景音乐'),('sfx','sound','音效')]
RATES=(24,25,30,50,60)
def setup():
    for d in (STORE,SOUNDS,CACHE,EXPORT):
        if d.is_symlink() or not d.resolve().is_relative_to(DATA):raise ValueError('工作目录异常')
        d.mkdir(mode=0o700,exist_ok=True,parents=True)
def num(v,lo=0,hi=86400):
    n=float(v)
    if not lo<=n<=hi:raise ValueError('数字越界或无效')
    return n
def token(s):
    if not isinstance(s,str) or not re.fullmatch('[a-f0-9]{32}',s):raise ValueError('工程标识错误')
    return s
def atomic(f,obj):
    tmp=f.with_name(uid()+'.tmp')
    with tmp.open('x') as w:
        w.write(dump(obj));w.flush();os.fsync(w.fileno())
    tmp.replace(f)
def read(f):return json.loads(f.read_text())
def fresh(name='未命名剪辑',aspect='9:16',fps=30):
    w,h={'9:16':(1080,1920),'16:9':(1920,1080),'1:1':(1080,1080),'4:5':(1080,1350)}[aspect]
    return dict(id=uid(),name=str(name or '未命名剪辑')[:90],schema=1,rev=0,width=w,height=h,fps=int(fps),
        tracks=[dict(id=i,kind=k,name=n,locked=False,hidden=False,muted=False) for i,k,n in TRACKS],
        clips=[],markers=[],gaps=[],layout={})
def project_file(id):return STORE/(token(id)+'.json')
def get(id):
    f=project_file(id)
    try:return read(f)
    except (OSError,ValueError):
        if not f.with_suffix('.previous').exists():raise ValueError('找不到这个剪辑工程')
        return dict(read(f.with_suffix('.previous')),recovered=True)
def store(p,create=False):
    with MUTEX:
        p=copy.deepcopy(p)
        f=project_file(p['id'])
        if f.exists() or not create:
            old=get(p['id'])
            if create or old['rev']!=p['rev']:raise ValueError('工程已在其他窗口或 Agent 中更新。请先另存副本，再重新打开。')
            if not old.get('recovered'):atomic(f.with_suffix('.previous'),old)
        if len(dump(p).encode())>24*1024**2:raise ValueError('工程超出 24 MB，请拆成独立工程')
        p['rev']+=1;p['updated']=now();p.pop('recovered',None)
        atomic(f,p)
        return p
def duration(p):return max((c['start']+c['duration'] for c in p['clips']+p.get('gaps',[])),default=0.)
def projects():
    out=[]
    for f in sorted(STORE.glob('*.json'),key=lambda f:-f.stat().st_mtime_ns):
        try:
            p=get(f.stem)
            out.append(dict(id=p['id'],name=p['name'],rev=p['rev'],updated=p['updated'],count=len(p['clips']),duration=duration(p),archived=p.get('archived',False)))
        except Exception:logging.exception('工程读取失败')
    return out
def sound(path):
    src=Path(path).expanduser().resolve(strict=True)
    if not src.is_file() or src.suffix.lower() not in (VIDEO|engine.AUDIO):raise ValueError('请选择本地音频或带声音的口播视频')
    stamp=ident(src);s=sha256(src)
    # A second path with identical sound must not silently relink existing projects.
    registered=SOUNDS/(s+'.json')
    if registered.is_file() and not registered.is_symlink() and (CACHE/(s+'.m4a')).is_file():
        with contextlib.suppress(OSError,ValueError,KeyError):
            previous=read(registered)
            if (previous['id']=='audio-'+s and previous['sha']==s and
                    ident(previous['path'])==previous['stamp'] and ident(src)==stamp):
                return previous
    info=json.loads(engine._run([engine.FFPROBE,*engine._GUARD,'-show_entries','stream=codec_type:format=duration','-of','json','-i',str(src)],30))
    if not any(a['codec_type']=='audio' for a in info['streams']):raise ValueError('没有可用音轨')
    length=num(info['format'].get('duration'),.01,21600)
    proxy=CACHE/(s+'.m4a')
    if not proxy.exists():
        tmp=CACHE/(uid()+'.m4a')
        try:
            engine._run([engine.FFMPEG,'-nostdin',*engine._GUARD,'-i',str(src),'-map','0:a:0','-vn','-map_metadata','-1','-ac','2','-ar','48000','-c:a','aac','-b:a','192k',str(tmp)],600)
            if stamp!=ident(src):raise ValueError('音频发生变化')
            tmp.replace(proxy)
        finally:tmp.unlink(missing_ok=True)
    if stamp!=ident(src):raise ValueError('音频发生变化')
    x=dict(id='audio-'+s,sha=s,name=src.name,path=str(src),stamp=stamp,duration=length,preview='/studio/cache/'+proxy.name,hasAudio=True)
    atomic(SOUNDS/(s+'.json'),x)
    return x
def media_file(name):
    import storage_manager
    storage_manager.visit(name)
    if re.fullmatch(r'[0-9a-f]{64}[.]m4a|[0-9a-f]{32}[.](jpg|mp4)',name):return CACHE/name
    if re.fullmatch(r'[0-9a-f]{64}-1080[.]mp4',name):
        sha=name[:64]
        good(sha)
        if one("select status from originals where sha=?",(sha,)).get('status')=='clean':return CACHE/name
    raise ValueError('不存在的媒体')
class Gate:
    def __init__(self,scope=None):
        self.index=Search(scope=scope)
        self.meta={r['sha']:json.loads(r['meta']) for r in rows("select sha,meta from originals where status='clean' and coalesce(review,'') in ('','clean') and sha not in(select sha from renders)")}
        self.bans=collections.defaultdict(list);edits={}
        for r in rows('select targets,patch from edits where undone=0 order by rowid'):
            for k in json.loads(r['targets']):edits.setdefault(k,{}).update(json.loads(r['patch']))
        for k,d in edits.items():
            if d.get('exclude'):
                m=re.match('^([a-f0-9]{64})-([0-9]+)-([0-9]+)',k)
                if m:self.bans[m[1]].append((int(m[2])/1000,int(m[3])/1000))
                elif '_custom' in d:
                    info=d['_custom'];self.bans[info['sha']].append((info['start'],info['end']))
        self.hashed=set()
    def source(self,asset,full=False):
        if re.fullmatch('audio-[0-9a-f]{64}',str(asset)):
            f=SOUNDS/(asset[6:]+'.json')
            if not f.exists():raise ValueError('音频未登记')
            r=read(f)
            if ident(r['path'])!=r['stamp']:raise ValueError('配音或音乐失联、已变化')
            out=dict(kind='audio',name=r['name'],minIn=0,maxOut=r['duration'],preview=r['preview'],thumb='',hasAudio=True)
        else:
            r=self.index.by.get(asset)
            if not r or r['exclude']:raise ValueError('原片失联、被排除、待审核或镜头已失效')
            s=r['sha'];m=self.meta.get(s)
            if not m or m.get('subtitleTrack') or marked(r['path']) or good(s)!=r['path']:raise ValueError('原片准入检查未通过')
            lo,hi=0,r['duration']
            for a,b in self.bans[s]:
                if b<=r['start']+.001:lo=max(lo,b)
                elif a>=r['end']-.001:hi=min(hi,a)
                else:raise ValueError('动作区间与已排除镜头相交')
            out=dict(kind='image' if r['kind']=='图片' else 'video',name=r.get('action') or r['file'],minIn=lo,maxOut=hi,
                hasAudio=bool(m.get('hasAudio')),thumb=r['thumb'],preview=r['preview'],frames=r.get('frames',[])[:12],
                info={k:r.get(k) for k in 'file sku source action place shot angle date folder quality description flags useCount start end'.split()})
        if full and r['sha'] not in self.hashed:
            if sha256(r['path'])!=r['sha']:raise ValueError('原件指纹不符')
            self.hashed.add(r['sha'])
        hd=CACHE/(r['sha']+'-1080.mp4')
        if out['kind']=='video' and hd.is_file() and not hd.is_symlink():
            keep_proxy(r['sha'])
            out['preview']='/studio/cache/'+hd.name
        return dict(out,sourceDuration=r['duration'],asset=asset,sha=r['sha'],path=r['path'])
    def clip(self,asset,track='v1',start=0,a=None,b=None,full=False):
        r=self.source(asset,full)
        info=r.get('info',{})
        a=num(info.get('start',0) if a is None else a)
        b=num(info.get('end',r['maxOut']) if b is None else b)
        if not r['minIn']-.001<=a<b<=r['maxOut']+.001:raise ValueError('无效的原片区间')
        if track in ('voice','bgm','sfx'):
            if not r['hasAudio']:raise ValueError('没有可用的声音')
            r.update(kind='audio')
        return dict(r,id=uid(),track=track,start=num(start),duration=b-a,out=b,props={},keys=[],**{'in':a})
    def validate(self,p,full=False,render=False):
        if p.get('schema')!=1 or p['fps'] not in RATES or (p['width'],p['height']) not in ((1080,1920),(1920,1080),(1080,1080),(1080,1350)):raise ValueError('工程画幅或帧率错误')
        p['name']=str(p['name']).strip()[:90] or '未命名剪辑'
        tracks={t['id']:t for t in p['tracks']}
        if len(tracks)!=len(p['tracks']) or len(tracks)>80 or 'v1' not in tracks or len(p['clips'])>5000:raise ValueError('轨道或片段数量错误')
        for t in tracks.values():
            if t['kind'] not in {k for _,k,_ in TRACKS} or not re.fullmatch(r'[a-zA-Z0-9_-]{1,90}',t['id']):raise ValueError('无效轨道')
        seen=set()
        for c in p['clips']:
            if not re.fullmatch(r'[a-zA-Z0-9_-]{1,90}',c['id']) or c['id'] in seen or c['track'] not in tracks:raise ValueError('片段重复或没有所属轨道')
            seen.add(c['id'])
            c['start']=num(c['start']);c['duration']=num(c['duration'],.001)
            q=c.setdefault('props',{});c.setdefault('keys',[])
            num(q.get('entrySeconds',.25),.01,5);num(q.get('entryOffset',0));num(q.get('lookMix',1),0,1)
            if q.get('lookRGB'):
                size=q.get('lookSize');rgb=q['lookRGB']
                if (type(size)!=int or not 2<=size<=33 or not isinstance(rgb,str) or
                        len(rgb)!=4*size**3 or not re.fullmatch(r'[a-zA-Z0-9+/]+',rgb)):
                    raise ValueError('色表数据无效，请重新导入 .cube 文件')
            for k in ['path','proxyPath','thumb','preview','frames','hasAudio','info']:c.pop(k,None)
            if c['kind'] in ('video','image','audio'):
                r=self.source(c['asset'],full)
                if c.get('sha')!=r['sha']:raise ValueError('工程指纹与登记原件不符')
                if c['kind']=='audio' and r['hasAudio']:r['kind']='audio'
                if r['kind']!=c['kind']:raise ValueError('片段类型与原片不符')
                r.pop('name',None);c.update(r)
                if render and not c['asset'].startswith('audio-'):c['proxyPath']=str(local(c['sha'])/'proxy.mp4')
                a=num(c['in']);b=num(c['out']);speed=num(q.get('speed',1),.01,100)
                if not c['minIn']-.001<=a<=b<=c['maxOut']+.001:raise ValueError('「'+c['name']+'」超出可用原片范围')
                if c['kind']!='image' and not q.get('freeze') and abs((b-a)/speed-c['duration'])>.002:raise ValueError('「'+c['name']+'」时长不足或音画时间不一致')
                if q.get('freeze') and a>=c['maxOut']:raise ValueError('定格画面越界')
            elif c['kind'] not in ('effect','sticker','text'):raise ValueError('未知素材类型')
            elif c.get('asset'):raise ValueError('文本或特效不能引用外部素材')
            if len(str(c.get('text','')))>5000:raise ValueError('单条字幕过长')
            for v in [q,*c['keys']]:
                for k in ['x','y','scale','rotation','opacity','volume','t','brightness','contrast','saturation','size','strokeWidth','fadeIn','fadeOut']:
                    if k in v:num(v[k],-10000,86400)
            for h,j in [('cropL','cropR'),('cropT','cropB')]:
                if num(q.get(h,0),0,1)+num(q.get(j,0),0,1)>=1:raise ValueError('裁剪后必须保留可见区域')
        for g in p.get('gaps',[]):num(g['start']);num(g['duration'])
        seqs=p.get('sequences',[])
        if len(seqs)>63:raise ValueError('每个工程最多保存 64 条时间线')
        ids={p.get('sequenceId','main')}
        for seq in seqs:
            k=seq.get('sequenceId','')
            if not re.fullmatch('[a-zA-Z0-9_-]{1,64}',k) or k in ids or 'sequences' in seq:raise ValueError('时间线标识无效')
            ids.add(k)
            if not render:
                seq['name']=str(seq.get('sequenceName') or '时间线')[:80]
                self.validate(seq,full,False)
        
        return p

def preflight(p,fps=None):
    fps=fps or p['fps']
    frame=lambda sec:math.floor(sec*fps+.5)
    issues=[];missing=[];length=duration(p);layers={t['id']:t for t in p['tracks']}
    if length<=0:issues.append('时间线为空')
    visible=[c for c in p['clips'] if not layers[c['track']].get('hidden') and c['kind'] in ('video','image')]
    cursor=0.;epsilon=.51/p['fps']
    for c in sorted(visible,key=lambda c:c['start']):
        if frame(c['start'])>frame(cursor):missing.append([cursor,c['start']])
        cursor=max(cursor,c['start']+c['duration'])
        if c.get('reviewNeeded'):issues.append('%.2fs 镜头需要人工确认'%c['start'])
    if frame(length)>frame(cursor):missing.append([cursor,length])
    if missing:issues.append('画面空缺 '+'、'.join('%.2f–%.2fs'%tuple(x) for x in missing[:15]))
    for t in layers:
        limit=0
        for c in sorted((c for c in p['clips'] if c['track']==t),key=lambda c:c['start']):
            if frame(c['start']+c['duration'])<=frame(c['start']):issues.append('片段不足一帧，请提高输出帧率或调整出点')
            if frame(c['start'])<frame(limit):issues.append('轨道「%s」%.2fs 片段重叠'%(layers[t]['name'],c['start']))
            limit=c['start']+c['duration']
    for c in p['clips']:
        if c.get('syncTo'):
            orig=next((x for x in p['clips'] if x['id']==c['syncTo']),None)
            if orig and abs((c['start']-c['in'])-(orig['start']-orig['in']))>1/fps:issues.append('%.2fs 分离音轨与原视频相差超过 1 帧'%c['start'])
    return dict(duration=length,issues=list(dict.fromkeys(issues)),missing=missing)
def srt_time(t):
    ms=round(t*1000);return '%02d:%02d:%02d,%03d'%(ms//3600000,ms//60000%60,ms//1000%60,ms%1000)
def otio(p):
    fps=p['fps']
    def rt(t):return {'OTIO_SCHEMA':'RationalTime.1','value':round(t*fps,7),'rate':fps}
    def span(t,d):return {'OTIO_SCHEMA':'TimeRange.1','start_time':rt(t),'duration':rt(d)}
    tracks=[]
    for t in p['tracks']:
        children=[];cursor=0.
        for c in sorted((c for c in p['clips'] if c['track']==t['id']),key=lambda c:c['start']):
            if c['start']>cursor+.0001:children.append(dict(OTIO_SCHEMA='Gap.1',source_range=span(0,c['start']-cursor)))
            source=c.get('path')
            ref=dict(OTIO_SCHEMA='ExternalReference.1',target_url=Path(source).as_uri(),available_range=span(0,c['maxOut'])) if source else dict(OTIO_SCHEMA='MissingReference.1')
            children.append(dict(OTIO_SCHEMA='Clip.1',name=c.get('text') or c.get('name',''),media_reference=ref,source_range=span(c.get('in',0),c['duration']),metadata={'ShotAtlas':c}))
            cursor=c['start']+c['duration']
        tracks.append(dict(OTIO_SCHEMA='Track.1',kind='Audio' if t['kind'] in ('sound','music','voice') else 'Video',children=children,name=t['name'],metadata={'ShotAtlas':t}))
    return dict(OTIO_SCHEMA='Timeline.1',name=p['name'],global_start_time=rt(0),tracks=dict(OTIO_SCHEMA='Stack.1',children=tracks))
def exchange(p,fmt):
    name=safe(p['name'])+'-'+uid()[:8]+'.'+fmt
    target=EXPORT/name
    clips=sorted(p['clips'],key=lambda c:c['start'])
    if fmt=='srt':
        subtitles=[x for x in clips if x['kind']=='text']
        if not subtitles:raise ValueError('请先添加字幕')
        with target.open('x') as out:
            for i,c in enumerate(subtitles):
                out.write(f"{i+1}\n{srt_time(c['start'])} --> {srt_time(c['start']+c['duration'])}\n{c['text']}\n\n")
    elif fmt=='csv':
        with target.open('x',encoding='utf-8-sig',newline='') as out:
            keys='track kind start duration name path sha in out text'.split()
            w=csv.writer(out);w.writerow(keys)
            for c in clips+[dict(g,kind='缺镜',text=g.get('line')) for g in p.get('gaps',[])]:
                w.writerow([("'"+v if re.match(r'^\s*[=+@-]',v) else v) if isinstance(v,str) else v for v in [c.get(k,'') for k in keys]])
    elif fmt in ('json','otio'):
        with target.open('x') as out:out.write(dump(otio(p) if fmt=='otio' else p))
    else:raise ValueError('不支持的格式')
    return dict(path=str(target))
def preview_key(p):
    # Include every render-affecting property. Exclude labels and transient editor state.
    content={k:p.get(k) for k in ('width','height','fps','gaps')}
    content['renderer']='1.2.0-sdr-2'
    content['tracks']=[{k:t.get(k) for k in ('id','kind','hidden','muted')} for t in p['tracks']]
    content['clips']=[{k:c.get(k) for k in ('id','kind','track','asset','sha','in','out','start','duration','props','keys','text')} for c in p['clips']]
    # WebKit serializes 1.0 as 1. The renderer treats both identically.
    def normalize(v):
        if isinstance(v,float) and v.is_integer():return int(v)
        if isinstance(v,dict):return {k:normalize(x) for k,x in v.items()}
        if isinstance(v,list):return [normalize(x) for x in v]
        return v
    return hashlib.sha256(json.dumps(normalize(content),sort_keys=True,ensure_ascii=False).encode()).hexdigest()
def cached_preview(p):
    f=CACHE/(preview_key(p)+'.manifest')
    try:
        m=read(f);movie=CACHE/(token(m['id'])+'.mp4')
        if not movie.is_symlink() and ident(movie)==m['stamp']:
            import storage_manager
            storage_manager.visit(movie.name)
            return '/studio/cache/'+movie.name
    except (OSError,ValueError,KeyError):pass
    return ''
def link_preview(p,file):
    atomic(CACHE/(preview_key(p)+'.manifest'),dict(id=token(file.stem),stamp=ident(file)))
def tidy_cache():
    import storage_manager
    return storage_manager.automatic()
def start_job(p,op,opts):
    import studio_render
    preview=op=='preview';frame=op=='frame';codec=opts.get('codec','h264') if not preview else 'h264'
    if codec not in ['h264','hevc','prores']:raise ValueError('编码器不支持')
    short=int(opts.get('height',1080));fps=int(opts.get('fps',p['fps']))
    if short not in (720,1080,2160) or fps not in RATES:raise ValueError('不支持的尺寸或帧率')
    options=dict(codec=codec,height=short,fps=fps,bitrate=num(opts.get('bitrate') or (50 if short==2160 else 14),.2,500),proxy=preview and bool(opts.get('proxy',False)))
    if not p['clips']:raise ValueError('时间线为空')
    id=uid();file=CACHE/(id+'.jpg' if frame else id+'.mp4') if frame or preview else EXPORT/(safe(p['name'])+'-'+id+('.mov' if codec=='prores' else '.mp4'))
    job=dict(id=id,progress=0,status='queued',project=p['id'],rev=p['rev'],op=op)
    with MUTEX:
        if sum(x['status'] in ('queued','running') for x in JOBS.values())>=4:raise ValueError('后台队列已满')
        JOBS[id]=job
    def run():
        try:
            with RESOURCE_LOCK:
                import vectors, action_worker
                action_worker.close()
                vectors.close()
                import storage_manager
                if job.get('cancel'):raise InterruptedError()
                job['status']='running'
                checked=Gate().validate(copy.deepcopy(p),True,True)
                problems=preflight(checked,fps)
                if op=='export' and problems['issues']:raise ValueError(' · '.join(problems['issues'][:4]))
                if op=='proxy':
                    from studio_proxy import build
                    items={c['sha']:c for c in checked['clips'] if c['kind']=='video'}
                    if not items:raise ValueError('请先选择可用视频')
                    paths={}
                    for idx,c in enumerate(items.values()):
                        if shutil.disk_usage(CACHE).free<2e9:raise ValueError('剩余空间低于 2 GB，停止生成代理')
                        proxy=build(c,CACHE,lambda:STOP.is_set() or bool(job.get('cancel')))
                        keep_proxy(c['sha'])
                        paths[c['sha']]='/studio/cache/'+proxy.name
                        job.update(progress=(idx+1)/len(items))
                    Gate().validate(copy.deepcopy(p),True)
                    job.update(result=paths,progress=1,status='done')
                    return
                if frame:
                    result=studio_render.frame(checked,num(opts.get('time',0)),file,options)
                else:
                    result=studio_render.render(checked,file,options,lambda f:job.update(progress=round(float(f),4)),lambda:STOP.is_set() or bool(job.get('cancel')))
                with LOCK:
                    Gate().validate(copy.deepcopy(p),True)
                    if preview and not options['proxy'] and short==1080 and fps==p['fps']:link_preview(checked,file)
                    if op=='export':
                        stamp=sha256(file)
                        used=[dict(id=c['asset'],sha=c['sha'],start=c['in'],end=c['out']) for c in p['clips'] if c['kind'] in ('video','image') and not next(t for t in p['tracks'] if t['id']==c['track']).get('hidden')]
                        put('insert or ignore into renders values(?)',(stamp,))
                        log_use(used,p['id'],file.name)
                if frame or preview:storage_manager.register(file)
                job.update(result=result,path=str(file),url='/studio/cache/'+file.name if preview or frame else '',progress=1,status='done')
        except Exception as exc:
            logging.exception('剪辑渲染中止')
            if 'result' in locals() and file.is_file():file.unlink()
            job.update(status='cancelled' if job.get('cancel') else 'failed',message=str(exc)[:600] or '渲染中断')
        finally:
            if op in ('frame','proxy','preview'):
                import storage_manager
                storage_manager.schedule()
    threading.Thread(target=run,daemon=True,name='studio-export').start()
    return dict(job=id)
def find_clip(p,i):
    for c in p['clips']:
        if c['id']==i:return c
    raise ValueError('找不到指定片段')
def locked(p,c):
    return c.get('locked') or any(t.get('locked') and t['id']==c['track'] for t in p['tracks'])
def replace_clip(g,c,x):
    src=g.source(x['id'],True)
    if src['kind']!=c['kind']:raise ValueError('替换素材类型不匹配')
    a=num(x.get('start',src['info']['start']));b=a+c['duration']*c.get('props',{}).get('speed',1)
    if c.get('props',{}).get('freeze'):b=a+.001
    if b>src['info']['end']+.001 or a<src['info']['start']-.001:raise ValueError('候选动作时长不足，已保留原镜头')
    c.update(src,out=b,**{'in':a});c['manual']=True;c['reviewNeeded']=False
def label_clip(text,start,d,**values):
    return dict(id=uid(),name=str(text)[:40],kind='text',track='sub',text=str(text),start=start,duration=d,keys=[],props={},**values)
def preview_commands(p,cmds):
    g=Gate();messages=[];kept=[];settings=[]
    def guard(c):
        if locked(p,c) or c['id'] in kept:raise ValueError('请先解除锁定')
    def cut(a,b,remove=True):
        for c in list(p['clips']):
            if c['track']!='v1':continue
            left=c['start'];right=left+c['duration']
            if right<=a+.00001 or left>=b-.00001:continue
            guard(c)
            if c.get('manual'):raise ValueError('涉及已手调区间，请在时间线上手动替换')
            if c.get('props',{}).get('curve') in ['easeIn','easeOut'] or c.get('props',{}).get('reverse') or c.get('keys'):raise ValueError('跨越曲线或动画，请在时间线上分割后操作')
            p['clips'].remove(c)
            for t,e in [(left,a),(b,right)]:
                if e-t<.0001:continue
                part=copy.deepcopy(c);part.update(id=uid(),start=t,duration=e-t)
                if not c.get('props',{}).get('freeze'):
                    part['in']=c['in']+(t-left)*c['props'].get('speed',1)
                    part['out']=c['in']+(e-left)*c['props'].get('speed',1)
                p['clips'].append(part)
    for m in cmds:
        op=m['op'];track=m.get('track','v1')
        if op in ('add','music','subtitle'):
            a=num(m.get('start',duration(p)))
            if op=='subtitle':c=label_clip(m['text'],a,num(m['duration'],.01))
            else:c=g.clip(m['asset'],'bgm' if op=='music' else track,a,m.get('in'),m.get('out'),True)
            c['props']=m.get('props',{});guard(c);p['clips'].append(c)
        elif op in ('delete','trim','move','set','replace','key') and m.get('id'):
            c=find_clip(p,m['id']);guard(c)
            if op=='delete':p['clips'].remove(c)
            if op=='move':c.update(start=num(m['start']),track=m.get('track',c['track']));guard(c)
            if op=='set':c['props'].update(m['props'])
            if op=='key':c['keys'].append(dict(m['key'],t=num(m['key']['t'],0,c['duration'])));c['keys'].sort(key=lambda k:k['t'])
            if op=='replace':replace_clip(g,c,dict(id=m['asset'],**({'start':m['in']} if 'in' in m else {})))
            if op=='trim':c.update({k:num(m[k]) for k in ('in','out') if k in m})
            if op in ('trim','set') and 'out' in c and not c['props'].get('freeze'):c['duration']=(c['out']-c['in'])/num(c['props'].get('speed',1),.01,100)
        elif op in ('keep','limit','insert','replace','delete'):
            import studio_smart
            a=num(m['start']);d=num(m['duration']);b=a+d
            if op=='keep':
                kept.extend(c['id'] for c in p['clips'] if c['track']=='v1' and c['start']<b and c['start']+c['duration']>a)
            elif op=='limit':
                cap=d or a
                if duration(p)>cap:
                    cut(cap,duration(p))
                    if duration(p)>cap+.001:raise ValueError('其他轨道超出目标时长，请先检查配音和字幕')
            elif op=='delete':cut(a,b)
            else:
                count=max(1,int(m.get('count',1)));query=m['query']
                req=[dict(start=a+i*d/count,duration=d/count,line=query,query=query,text='') for i in range(count)]
                result=studio_smart.rough({'rows':req,'force':True},p)
                for row in result['rows']:
                    x=next((x for x in row['candidates'] if x['id']==row['selected']),None)
                    if not x:
                        messages.append('未找到可靠候选，保留原区间 · '+query);continue
                    t=row['start'];length=row['duration']
                    if op=='replace':cut(t,t+length)
                    c=g.clip(x['id'],'v1' if op=='replace' else 'v2',t,x['start'],x['start']+length,True)
                    guard(c);c['reviewNeeded']=True;p['clips'].append(c)
        else:raise ValueError('不支持的结构化操作')
        settings.append(op)
    g.validate(p,True)
    problems=preflight(p)
    if any('重叠' in issue for issue in problems['issues']):raise ValueError('同轨重叠，已保留原工程')
    return messages+settings

def handle(data,browser=False):
    setup()
    import studio_words
    m=data['op'];p=data.get('project',{});pid=data.get('id') or p.get('id');args=data.get('params',{})
    if m in ('soundbank','effect','breaths','showFolder','deliverFolder','deliverFolderStart','deliverFolderStatus','deliverFolderCancel','vocabulary','proofread') or m.startswith('voice.'):
        if not browser:raise ValueError('仅限本机 shotAtlas 窗口')
        if m.startswith('voice.'):
            import studio_voice
            return studio_voice.call(m,data)
        if m=='vocabulary':
            with RESOURCE_LOCK:return studio_words.edit(data)
        if m=='proofread':return studio_words.align(data.get('lines'),data.get('script'))
        import studio_tools
        return studio_tools.call(m,data)
    if m=='agent.incoming':
        prompt=data.get('prompt')
        if not isinstance(prompt,str) or not 0<len(prompt.strip())<=1500:raise ValueError('请输入明确的剪辑指令')
        with MUTEX:INBOX.appendleft((time.time(),prompt))
        return dict(status='已放入 shotAtlas 待审区，尚未执行')
    if m=='agent.templates':
        if not browser:raise ValueError('仅限 shotAtlas 窗口')
        import studio_optional
        with MUTEX:messages=[s for ts,s in INBOX if time.time()-ts<=900]
        return dict(system=studio_optional._SYSTEM,messages=messages,
            config=dict(mcpServers=dict(ShotAtlas=dict(command=str(ROOT/'runtime/py/bin/python3'),args=['-B',str(ROOT/'studio_mcp.py')]))))
    if m=='assist':
        if not browser or data.get('authorizeOnce') is not True:
            raise ValueError('只能在本机窗口按次授权云端整理')
        from studio_optional import interpret
        return dict(suggestion=interpret(data.get('prompt'),data.get('key'),data.get('model'),data.get('provider','openai')))
    if m=='preferences':
        f=HOME/'preferences.json'
        with MUTEX:
            prefs=read(f) if f.exists() else dict(skim=True,keys='atlas')
            if args and browser:
                if args.get('keys') in ('atlas','pr','resolve','fcp'):prefs['keys']=args['keys']
                if 'skim' in args:prefs['skim']=bool(args['skim'])
                if 'recent' in args and project_file(args['recent']).is_file():prefs['recent']=args['recent']
                atomic(f,prefs)
            return prefs
    if m=='list':
        return dict(projects=projects(),sounds=[read(f) for f in sorted(SOUNDS.glob('*.json'),key=lambda f:-f.stat().st_mtime_ns)],jobs=list(JOBS.values())[-15:])
    if m in ('folder','localBin'):
        import studio_folder
        if not browser:raise ValueError('请从 shotAtlas 本地窗口选择文件')
        get(pid)
        if m=='folder':return studio_folder.start(pid,data.get('paths',[]))
        return studio_folder.listing(pid)
    if m=='create':
        return store(fresh(data.get('name'),data.get('aspect','9:16'),data.get('fps',30)),True)
    if m in ('open','state'):
        doc=get(pid)
        if m=='open':
            g=Gate()
            for seq in [doc,*doc.get('sequences',[])]:
                seq['offline']=[]
                for c in seq['clips']:
                    if c.get('asset'):
                        try:
                            r=g.source(c['asset'])
                            if r['sha']!=c.get('sha') or not r['minIn']-.001<=c['in']<=c['out']<=r['maxOut']+.001:raise ValueError('素材或准入范围已变化')
                            for k in ['minIn','maxOut','thumb','preview','info','frames','path']:
                                if k in r:c[k]=r[k]
                                else:c.pop(k,None)
                        except (ValueError,OSError):
                            seq['offline'].append(c['id']);c.update(thumb='',preview='',frames=[])
        return doc
    if m in ('save','copy','restore'):
        if not browser:raise ValueError('Agent 写入请使用 plan 和 confirm')
        p=copy.deepcopy(p)
        if m=='restore':
            prev=project_file(pid).with_suffix('.previous')
            if not prev.is_file():raise ValueError('暂无可恢复的上一修订')
            doc=read(prev);doc.update(rev=get(pid)['rev']);p=doc
        if m=='copy':p.update(id=uid(),rev=0,name=data.get('name') or p['name']+' 副本')
        result=store(Gate().validate(p),m=='copy')
        if m=='copy' and isinstance(pid,str) and re.fullmatch('[a-f0-9]{32}',pid) and project_file(pid).is_file() and pid!=result['id'] and not data.get('external'):
            import studio_folder
            studio_folder.copy_bin(pid,result['id'])
        return result
    if m=='search':
        g=Gate();q=dict(args);q.pop('exclude',None)
        action=q.pop('action','');g.index.cs=[r for r in g.index.cs if g.meta.get(r['sha']) and not g.meta[r['sha']].get('subtitleTrack') and not marked(r['path'])]
        actions=sorted({r['action'] for r in g.index.cs})
        if action:g.index.cs=[r for r in g.index.cs if action in r['action']]
        if q.get('ref') or len(str(q.get('q','')))>4:
            with RESOURCE_LOCK:result=g.index.search(**q)
        else:result=g.index.search(**q)
        for x in result['clips']:
            proxy=CACHE/(x['sha']+'-1080.mp4')
            if proxy.is_file() and not proxy.is_symlink():x['preview']='/studio/cache/'+proxy.name
        result['facets']['action']=actions
        return result
    if m=='resolve':
        g=Gate();clips=[]
        for x in data['items']:
            c=g.clip(x['id'],x.get('track','v1'),0,x.get('start'),x.get('end'),True);clips.append(c)
        return dict(clips=clips)
    if m=='playbackSources':
        if not browser:raise ValueError('仅限本机剪辑窗口')
        ids=data.get('assets')
        if not isinstance(ids,list) or len(ids)>5000:raise ValueError('片段数量异常')
        g=Gate()
        result={}
        for asset in dict.fromkeys(ids):
            try:
                r=g.source(asset)
                result[asset]={k:r[k] for k in ('sha','preview','minIn','maxOut')}
            except (OSError,ValueError):pass
        return dict(sources=result)
    if m=='sound':return sound(data['path'])
    if m in ('wave','analyze','transcribe'):
        import studio_render
        r=Gate().source(data['asset'])
        if not r.get('hasAudio'):return dict(peaks=[],beats=[],silence=[],segments=[])
        lang=engine.asr_language(data.get('language',args.get('language','auto'))) if m=='transcribe' else None
        suffix='-'+studio_words.version()+'-'+lang if lang else ''
        f=CACHE/(r['sha']+'-'+m+suffix+'.json')
        if f.exists():return read(f)
        with RESOURCE_LOCK:
            if f.exists():return read(f)
            if m=='transcribe':
                stamp=ident(r['path'])
                result=dict(segments=engine.transcribe(r['path'],language=lang),language=lang)
                if ident(r['path'])!=stamp:raise ValueError('声音来源已变化，请重新选择')
            elif m=='wave':result=dict(peaks=studio_render.waveform(r['path']))
            else:result=studio_render.analyze_audio(r['path'])
            atomic(f,result);return result
    if m in ('job','cancel'):
        j=JOBS.get(data.get('job'))
        if not j:raise ValueError('后台任务已过期')
        if m=='cancel':j.update(cancel=True)
        return dict(j)
    if m in ('templates','rough','replace','srt'):
        import studio_smart
        if m=='templates':return dict(items=studio_smart.templates())
        if m=='srt':return dict(rows=studio_smart.parse_srt(data['srt']))
        if not browser:p=get(pid)
        with RESOURCE_LOCK:
            if m=='rough':
                q=dict(args);q.pop('path',None);q['language']=engine.asr_language(q.get('language','auto'))
                if q.get('asset'):q['path']=Gate().source(q['asset'],True)['path']
                result=studio_smart.rough(q,p)
                if q.get('template')=='纯音乐快剪型':result['duration']=max((r['start']+r['duration'] for r in result['rows']),default=0)
                return result
            c=find_clip(p,data['clip'])
            return dict(items=studio_smart.replace(args,c,p))
    if m=='proxy':
        g=Gate()
        ids=data.get('assets') or ([data['asset']] if data.get('asset') else [])
        if not ids or len(ids)>500:raise ValueError('请选择 1 到 500 条视频')
        doc=fresh('编辑代理')
        doc['clips']=[g.clip(i) for i in dict.fromkeys(ids)]
        return start_job(doc,'proxy',{})
    if m in ('check','export','preview','frame','cached'):
        if not p or not browser:p=get(pid)
        if m not in ('export',) or args.get('format')!='json':p={k:v for k,v in p.items() if k!='sequences'}
        p=Gate().validate(copy.deepcopy(p),m=='check' or m=='export' and args.get('format','video') not in ('mp4','video'))
        if m=='cached':return dict(url=cached_preview(p))
        if m=='check':return preflight(p,int(args.get('fps') or p['fps']))
        fmt=args.get('format','video')
        if m=='export' and fmt not in ('video','mp4'):return exchange(p,fmt)
        if m=='export' and not data.get('confirm'):return dict(needsConfirmation=True,**preflight(p,int(args.get('fps') or p['fps'])))
        return start_job(p,m,args)
    if m in ('plan','undo'):
        p=get(pid)
        if m=='undo':
            if int(data.get('rev',-1))!=p['rev']:raise ValueError('请核对要撤销的当前修订号 rev')
            prev=project_file(pid).with_suffix('.previous')
            if not prev.is_file():raise ValueError('暂无可撤销的上一修订')
            old=read(prev);old['rev']=p['rev']
            return store(Gate().validate(old,True))
        import studio_smart
        cmds=studio_smart.intent(data['prompt'],p) if data.get('prompt') else data.get('commands')
        if not isinstance(cmds,list) or not 1<=len(cmds)<=250:raise ValueError('请提供 1 至 250 项明确操作')
        with RESOURCE_LOCK:summary=preview_commands(p,cmds)
        key=secrets.token_hex(16)
        with MUTEX:
            for k,(ts,_) in list(PLANS.items()):
                if time.time()-ts>900 or len(PLANS)>=36:del PLANS[k]
            PLANS[key]=(time.time(),p)
        return dict(token=key,summary=summary,project=p,check=preflight(p))
    if m=='confirm':
        with MUTEX:ts,p=PLANS.pop(data['token'],(0,None))
        if time.time()-ts>900:raise ValueError('预览已过期，请重新生成')
        return store(Gate().validate(p,True))
    raise ValueError('未知剪辑操作')
