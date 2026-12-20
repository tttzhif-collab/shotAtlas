from retrieval import *
import logging, traceback, signal
import model_lifecycle as _models
VERSION='1.4.2'
RESOURCE_LOCK=_models.RESOURCE_LOCK
CURRENT=None
def call_model(s):
    """Release MLX memory between independent indexing jobs and never start a network client."""
    global CURRENT
    with RESOURCE_LOCK:
        if STOP.is_set():raise InterruptedError()
        import vectors
        pref('deep',1)
        try:
            vectors.close()
            cmd=[sys.executable,str(ROOT/'events.py'),str(local(s))]
            with (DATA/'model.log').open('a') as lg, _models.activity(_models.ACTION):
                CURRENT=subprocess.Popen(cmd,cwd=ROOT,stdout=subprocess.DEVNULL,stderr=lg,stdin=subprocess.DEVNULL)
                code=CURRENT.wait(timeout=2700)
                if code or not (local(s)/'visual.json').is_file():raise RuntimeError('本地模型执行失败，请检查 data/model.log 后重试')
        finally:
            worker,CURRENT=CURRENT,None
            try:
                if worker and worker.poll() is None:_models.stop_worker(worker)
            finally:pref('deep',0)
def process(s):
    t=time.monotonic();p=good(s);d=local(s);d.mkdir(exist_ok=True)
    progress_update(currentSha=s,currentFile=Path(p).name,currentPath=p,currentStage='校验文件指纹',currentStartedAt=time.time())
    try:
        if sha256(p)!=s:raise ValueError('文件指纹已变化')
        if shutil.disk_usage(DATA).free<1.5e9:raise RuntimeError('存储空间不足 1.5 GB，已停止生成代理')
        if marked(p) or one('select * from renders where sha=?',(s,)):
            put("update originals set status='finished',reason='成片来源，已隔离' where sha=?",(s,))
            progress_add('batchDone',1);return
        if not (d/'proxy.mp4').exists() and Path(p).suffix.lower() not in engine.IMAGES:
            progress_update(currentStage='生成预览代理')
            engine.proxy(p,d/'proxy.mp4')
        if STOP.is_set():raise InterruptedError()
        progress_update(currentStage='画面与字幕检测')
        base=engine.analyze(p,d,fast=False)
        temp=d/'base.pending';temp.write_text(dump(base));temp.replace(d/'base.json')
        if base['status'] in ('finished','subtitle') and one('select review from originals where sha=?',(s,))['review']!='clean':
            deep={}
        else:
            progress_update(currentStage='AI 动作识别')
            call_model(s)
            deep=json.loads((d/'visual.json').read_text())
        if base['status']=='clean':
            progress_update(currentStage='型号印字核查')
            import identity_v2 as sku
            try:
                badge=sku.inspect(p,d,base)
                temp=d/'identity.tmp';temp.write_text(dump(badge));temp.replace(d/'identity.json')
            except Exception:
                logging.exception('原帧型号核查暂不可用')
                (d/'identity.json').write_text(dump(dict(status='unknown',version=2,evidence=[],reason='读取原帧印字失败，需复核')))
        if p!=good(s):raise ValueError('原片在处理过程中已更改')
        progress_update(currentStage='写入索引与镜头')
        added=publish(s,base,deep,time.monotonic()-t)
        progress_add('batchDone',1)
        if added:progress_add('batchClipsAdded',added)
        if settings('vectors')=='1' and not STOP.is_set():
            progress_update(currentStage='图文向量索引')
            try:
                from picture_index import build_pictures
                import vectors
                fresh=active({s})
                if fresh:
                    with RESOURCE_LOCK:
                        try:
                            build_pictures(fresh,True)
                            vectors.encode([vectors.caption(x) for x in fresh])
                        finally:vectors.close()
            except Exception:logging.exception('图文索引暂不可用，保留画面和标签供复核')
    finally:
        progress_update(currentSha='',currentFile='',currentPath='',currentStage='',currentStartedAt=0.0)
def task_loop():
    import ingest_pipeline
    ingest_pipeline.run()
def pick(kind):
    prompts={
        'folder':'set fs to {choose folder with prompt "选择原片目录"}',
        'outFolder':'set fs to {choose folder with prompt "选择导出位置，shotAtlas 会新建文件夹并保留原件"}',
        'audio':'set fs to {choose file with prompt "选择本机配音"}',
        'files':'set fs to choose file with prompt "选择原片" with multiple selections allowed',
    }
    if kind not in prompts:raise ValueError('不支持的文件选择类型：'+str(kind))
    statement=prompts[kind]
    script='try\n'+statement+'\nset resultText to ""\nrepeat with f in fs\nset resultText to resultText & POSIX path of f & linefeed\nend repeat\nreturn resultText\non error number -128\nreturn ""\nend try'
    result=subprocess.run(['/usr/bin/osascript','-e',script],capture_output=True,text=True,timeout=300)
    if result.returncode:raise ValueError('无法打开选择器，请粘贴文件路径')
    return dict(paths=[f for f in result.stdout.splitlines() if f])
def cache_bytes():
    total=0
    for p in MEDIA.glob('*/*'):
        with contextlib.suppress(OSError):total+=p.stat().st_size
    return total
def load_group_names():
    raw=settings('group_names','{}')
    try:
        obj=json.loads(raw) if raw else {}
        return obj if isinstance(obj,dict) else {}
    except ValueError:return {}
def set_group_name(group,key,name=''):
    if group not in ('date','importDate','folder','near'):raise ValueError('不支持的分组类型')
    k=str(key or '')[:300]
    n=str(name or '').strip()[:60]
    data=load_group_names()
    bucket=data.get(group) if isinstance(data.get(group),dict) else {}
    if n:bucket[k]=n
    else:bucket.pop(k,None)
    if bucket:data[group]=bucket
    else:data.pop(group,None)
    pref('group_names',dump(data))
    return dict(ok=True,groupNames=data)
def _remove_origin(sha):
    if not re.fullmatch('[a-f0-9]{64}',str(sha or '')):return False
    paths=[r['path'] for r in rows('select path from locations where sha=?',(sha,))]
    with db() as c:
        c.execute('delete from words where id in (select id from clips where sha=?)',(sha,))
        c.execute('delete from clips where sha=?',(sha,))
        for r in c.execute('select id,targets,patch from edits where undone=0').fetchall():
            if '"_custom"' in r['patch'] and json.loads(r['patch']).get('_custom',{}).get('sha')==sha:
                c.execute('update edits set undone=1 where id=?',(r['id'],))
        c.execute('delete from locations where sha=?',(sha,))
        c.execute('delete from originals where sha=?',(sha,))
        if c.execute("select 1 from sqlite_master where type='table' and name='pictures'").fetchone():
            c.execute('delete from pictures where url like ?',('/media/'+sha+'/%',))
        for p in paths:
            c.execute('delete from tasks where path=?',(p,))
            c.execute('delete from failures where path=?',(p,))
    target=local(sha)
    if target.is_dir() and not target.is_symlink() and target.resolve().is_relative_to(MEDIA):
        shutil.rmtree(target,ignore_errors=True)
    return True
def _watched_warning(paths):
    watched=[r['path'] for r in rows('select path from folders where watch=1')]
    hits=set()
    for p in paths:
        for w in watched:
            with contextlib.suppress(ValueError):
                if Path(p).is_relative_to(Path(w)):hits.add(w)
    return sorted(hits)
def delete_clips(ids,removeEmptyOrigins=False):
    if not isinstance(ids,list) or not ids:raise ValueError('请选择要删除的镜头区间')
    targets=list(dict.fromkeys(str(i) for i in ids if i))
    if not targets:raise ValueError('请选择要删除的镜头区间')
    with LOCK:
        affected_shas=set()
        normal_ids=[]
        custom_edit_ids=[]
        for tid in targets:
            row=one('select sha from clips where id=?',(tid,))
            if row:
                normal_ids.append(tid);affected_shas.add(row['sha'])
        for r in rows('select id,targets,patch from edits where undone=0'):
            if '"_custom"' not in r['patch']:continue
            ts=json.loads(r['targets'])
            if any(t in targets for t in ts):
                custom_edit_ids.append(r['id'])
                info=json.loads(r['patch']).get('_custom',{})
                if info.get('sha'):affected_shas.add(info['sha'])
        if not normal_ids and not custom_edit_ids:raise ValueError('所选区间不存在或已被删除')
        for s in affected_shas:
            st=one('select status from originals where sha=?',(s,))
            if st.get('status')=='processing':raise ValueError('所选区间所属原片正在分析中，请暂停或等待完成后再删除')
        with db() as c:
            for tid in normal_ids:
                c.execute('delete from words where id=?',(tid,))
                c.execute('delete from clips where id=?',(tid,))
            for eid in custom_edit_ids:
                c.execute('update edits set undone=1 where id=?',(eid,))
        empty_shas=[]
        remaining_custom=set()
        for r in rows('select patch from edits where undone=0'):
            if '"_custom"' in r['patch']:
                info=json.loads(r['patch']).get('_custom',{})
                if info.get('sha'):remaining_custom.add(info['sha'])
        for s in affected_shas:
            if not one('select 1 from clips where sha=?',(s,)) and s not in remaining_custom:
                empty_shas.append(s)
        removed_origins=0;watched=[]
        if removeEmptyOrigins and empty_shas:
            all_paths=[]
            for s in empty_shas:
                all_paths.extend(r['path'] for r in rows('select path from locations where sha=?',(s,)))
                if _remove_origin(s):removed_origins+=1
            watched=_watched_warning(all_paths)
        get_features.cache_clear()
        return dict(ok=True,deleted=len(normal_ids)+len(custom_edit_ids),removedOrigins=removed_origins,emptyOrigins=len(empty_shas),watchedWarnings=watched)
def delete_assets(shas=None,paths=None):
    shas=list(dict.fromkeys(str(s) for s in (shas or []) if s))
    paths=list(dict.fromkeys(str(p) for p in (paths or []) if p))
    if not shas and not paths:raise ValueError('请选择要删除的原片')
    with LOCK:
        for s in shas:
            if not re.fullmatch('[a-f0-9]{64}',s):raise ValueError('无效原片标识')
            if one('select status from originals where sha=?',(s,)).get('status')=='processing':
                raise ValueError('有选中原片正在分析中，请暂停或等待完成后再删除')
        all_paths=list(paths)
        removed=0
        for s in shas:
            all_paths.extend(r['path'] for r in rows('select path from locations where sha=?',(s,)))
            if _remove_origin(s):removed+=1
        with db() as c:
            for p in paths:
                removed+=c.execute('delete from tasks where path=?',(p,)).rowcount
                removed+=c.execute('delete from failures where path=?',(p,)).rowcount
        get_features.cache_clear()
        return dict(ok=True,deleted=removed,watchedWarnings=_watched_warning(all_paths))
def _progress_info(pending,processing):
    snap=progress_snapshot()
    samples=[r['elapsed'] for r in rows("select elapsed from originals where elapsed>1 and status in ('clean','uncertain') order by created desc limit 20")]
    import ingest_pipeline
    avg=ingest_pipeline.cadence() or (round(sum(samples)/len(samples),1) if samples else 28.0)
    remaining=pending+processing
    cur_elapsed=round(max(0.0,time.time()-snap['currentStartedAt']),1) if snap['currentStartedAt'] else 0.0
    eta=max(0,round(max(0.0,avg-cur_elapsed)+max(0,remaining-1)*avg)) if remaining>0 else 0
    total=snap['batchTotal']
    if remaining>0 and total<remaining+snap['batchDone']+snap['batchFailed']:
        total=remaining+snap['batchDone']+snap['batchFailed']
    done=snap['batchDone']+snap['batchFailed']
    pct=round(min(100.0,max(0.0,(done/total)*100)),1) if total>0 else (100.0 if remaining==0 and snap['batchFinishedAt'] else 0.0)
    if remaining==0 and not snap['batchFinishedAt'] and total>0:
        snap['batchFinishedAt']=time.time()
    active=remaining>0 or bool(snap['currentFile'])
    finished=(not active) and total>0 and (not snap['dismissed'])
    return dict(
        active=active,
        finished=finished,
        batchName=snap['batchName'],
        total=total,
        done=snap['batchDone'],
        failed=snap['batchFailed'],
        skipped=snap['batchSkipped'],
        clipsAdded=snap['batchClipsAdded'],
        remaining=remaining,
        percent=pct,
        currentFile=snap['currentFile'],
        currentStage=snap['currentStage'],
        currentElapsed=cur_elapsed,
        avgSeconds=avg,
        etaSeconds=eta,
    )
def recalibrate_dates(preview=True):
    items=origins()
    changes=[]
    for s,orig in items.items():
        if orig.get('status')=='missing' or orig.get('kind')=='图片':continue
        p=orig.get('path','')
        if not p or not os.path.isfile(p):continue
        meta_date=engine.media_creation_date(p)
        if not meta_date or meta_date==orig.get('date'):continue
        changes.append(dict(sha=s,file=orig.get('file',''),folder=orig.get('folder',''),oldDate=orig.get('date',''),newDate=meta_date))
    if not preview and changes:
        with db() as c:
            c.executemany('update originals set date=? where sha=?',[(x['newDate'],x['sha']) for x in changes])
    return dict(ok=True,total=len(changes),updated=0 if preview else len(changes),items=changes[:200])
def retry_batch(shas=None,mode=''):
    with LOCK:
        if mode=='fast':
            targets=[s for s,x in origins().items() if x.get('status')=='clean' and x.get('fast')]
            prio=0;label='升级抽检为完整分析'
        else:
            targets=list(dict.fromkeys(str(s) for s in (shas or []) if re.fullmatch('[a-f0-9]{64}',str(s))))
            prio=int(time.time());label='重新分析'
        if not targets:raise ValueError('没有符合条件的原片')
        n=0
        with db() as c:
            for s in targets:
                n+=c.execute("update originals set priority=?,status='pending',reason='已提交完整分析' where sha=? and status in ('failed','pending','clean','missing')",(prio,s)).rowcount
        if n:
            snap=progress_snapshot()
            idle_now=one('select count(*) n from tasks')['n']+one("select count(*) n from originals where status in ('pending','processing')")['n']
            if not snap['currentFile'] and idle_now<=n:
                progress_update(batchName=label,batchTotal=n,batchDone=0,batchFailed=0,batchSkipped=0,batchClipsAdded=0,batchStartedAt=time.time(),batchFinishedAt=0.0,dismissed=False)
            else:
                progress_update(batchTotal=max(snap['batchTotal']+n,idle_now+snap['batchDone']+snap['batchFailed']),batchFinishedAt=0.0,dismissed=False)
        return dict(ok=True,queued=n)
def state():
    items=origins();counter=collections.Counter(x['status'] for x in items.values())
    todo=one('select count(*) n from tasks')['n']
    count=one('select count(*) n from clips')['n']
    pending=todo+counter['pending'];processing=counter['processing']
    fast_count=sum(1 for x in items.values() if x.get('status')=='clean' and x.get('fast'))
    prog=_progress_info(pending,processing)
    import ingest_pipeline
    ingest_status=ingest_pipeline.info()
    stats=dict(originals=len(items),shots=count,usable=len(active()),review=counter['uncertain'],used=one('select count(distinct id) n from usage')['n'],pending=pending,processing=processing,paused=settings('paused')=='1',model=MODEL+' + CLIP + Vision + Whisper',cacheMB=round(cache_bytes()/1048576,1),freeGB=round(shutil.disk_usage(DATA).free/1e9,2),errors=counter['failed']+one('select count(*) n from failures')['n'],missing=counter['missing'],deferred=sum(x.get('voiceStatus')=='deferred' for x in items.values()),fastCount=fast_count,avgSeconds=prog['avgSeconds'])
    stats.update(ingest_status)
    if settings('vectors')=='1':stats['model']+=' + Qwen3-VL Embedding 2B'
    stats['shots']+=sum(1 for r in rows('select distinct targets from edits where undone=0 and patch like ? ',('%"_custom"%',)))
    return dict(stats=stats,progress=prog,groupNames=load_group_names(),sources=rows('select * from folders'),projects=rows('select id,name,updated from projects order by updated desc'),products=product_refs(),backups=sorted([p.name for p in BACK.glob('*.sqlite3')],reverse=True),root=str(DATA),appRoot=str(ROOT),version=VERSION)
def assets(q='',status='',date='',importDate='',fast='',offset=0,limit=60,**kw):
    counts={r['sha']:r['n'] for r in rows('select sha,count(*) n from clips group by sha')}
    items=list(origins().values())
    for tbl,tag in [('failures','failed'),('tasks','pending')]:
        for f in rows('select * from '+tbl):
            imp=str(f.get('created') or f.get('added') or '')[:10]
            items.append({**f,'file':Path(f['path']).name,'sha':'','status':tag,'count':0,'copies':[f['path']],'importDate':imp,'reason':f.get('reason','文件指纹待核验')})
    only_fast=str(fast) in ('1','true','True')
    selected=[dict(x,count=counts.get(x['sha'],0)) for x in items
              if (not q or q.lower() in (x['path']+' '+str(x.get('reason',''))).lower())
              and (not status or x['status']==status)
              and (not only_fast or (x.get('status')=='clean' and x.get('fast')))
              and (not date or str(x.get('date') or '').startswith(str(date)))
              and (not importDate or str(x.get('importDate') or '').startswith(str(importDate)))]
    import ingest_preview
    chunk=selected[int(offset):int(offset)+min(600,int(limit))]
    ingest_preview.decorate(chunk)
    return dict(total=len(selected),items=chunk)
def review(sha,status,reason='',**kw):
    if status not in ['clean','uncertain','subtitle','finished'] or not reason.strip():raise ValueError('请填写复核依据')
    with LOCK:
        src=one('select * from originals where sha=?',(sha,))
        if src.get('status') not in ('clean','uncertain','finished','subtitle'):raise ValueError('请等待完成分析后复核')
        state=status
        if state=='clean':
            p=good(sha)
            if sha256(p)!=sha or json.loads(src['meta']).get('subtitleTrack') or one('select sha from renders where sha=?',(sha,)):raise ValueError('原片变化、带字幕轨或本机导出的成片不能解除隔离')
            if marked(p):raise ValueError('系统已将该来源标为成片，不能直接放行')
            if not (local(sha)/'visual.json').is_file():state='pending'
        put('update originals set review=?,status=?,reason=? where sha=?',(status,state,'人工复核 · '+reason[:700],sha))
        return dict(ok=True)
def deliver(args,manual=False):
    import exporter
    with LOCK:
        requested=args.pop('items')
        if not requested and (manual or args.get('format')=='mp4' or not args.get('unmatched')):raise ValueError('未选择可用区间')
        check=lambda items:Search().validate(items)
        verified=check(requested)
        if manual:
            log_use(verified,args.get('project'),args.get('name'))
            return {'ok':True}
        result=exporter.export(verified,validate=check,**args)
        if args.get('format')=='mp4':
            s=sha256(result['path'])
            put('insert or ignore into renders values(?)',(s,))
            put("update originals set status='finished',review='finished',reason='当前库导出文件' where sha=?",(s,))
            log_use(verified,args.get('project'),result['path'])
        return result
def dispatch(method,p):
    if method=='desktopReady':
        logging.info('WebKit ready · %d cards · video metadata %s',int(p['count']),bool(p.get('video')))
        return dict(ok=True)
    if method=='state':return state()
    if method=='assets':return assets(**p)
    if method=='search':
        result=Search(excluded=bool(p.get('exclude'))).search(**p)
        for c in result['clips']:
            proxy=DATA/'studio/cache'/(c['sha']+'-1080.mp4')
            if not c.get('exclude') and proxy.is_file() and not proxy.is_symlink():c['preview']='/studio/cache/'+proxy.name
        return result
    if method=='voiceScript':
        with RESOURCE_LOCK:return dict(segments=voice_transcript(p['audio'],p.get('language','auto')))
    if method=='match':
        if p.get('audio'):
            with RESOURCE_LOCK:return Search().match(**p)
        return Search().match(**p)
    if method=='resolve':
        idx=Search().by
        return dict(clips=[public(idx[i]) for i in p['ids'] if i in idx])
    if method=='pick':return pick(p['kind'])
    if method=='import':
        if p.get('mode') is not None:
            import ingest_preview
            ingest_preview.configure(p['mode'])
        return queue(p['paths'],bool(p.get('watch')))
    if method=='usage':
        row=one('select body from clips where id=?',(p['id'],))
        if not row:return {'items':[]}
        x=json.loads(row['body'])
        return dict(items=rows('select * from usage where sha=? and start<? and end>? order by created desc',(x['sha'],x['end'],x['start'])))
    if method=='project':
        doc=one('select * from projects where id=?',(str(p['id']),))
        if not doc:raise ValueError('项目不存在')
        doc['data']=json.loads(doc['data']);return doc
    if method=='export' or method=='used':return deliver(p,method=='used')
    if method=='history':return dict(items=history())
    if method=='models':
        import model_hub
        return model_hub.catalog()
    if method=='modelSelect':
        import model_hub
        return model_hub.select_model(p.get('id'),p.get('enableVectors'))
    if method=='modelMirror':
        import model_hub
        return model_hub.set_mirror(p.get('mirror','official'))
    if method=='modelDownload':
        import model_hub
        return model_hub.start_download(p.get('id'),p.get('mirror'))
    if method=='modelCancel':
        import model_hub
        return model_hub.cancel_download(p.get('id'))
    if method=='modelLoad':
        import model_hub
        return model_hub.load_model(p.get('id'))
    if method=='modelUnload':
        import model_lifecycle
        return model_lifecycle.release()
    if method=='feedbackMeta':
        import platform, model_hub
        s=state().get('stats',{})
        cat=model_hub.catalog()
        return dict(
            author='TzhiF',
            version=VERSION,
            feishuUrl='https://www.feishu.cn/invitation/page/add_contact/?token=0eau6ad1-7890-46d1-aaa4-bde712c1ff84',
            email='tangzhifeng@lanhe-tech.com',
            locked=True,
            diagnostics=dict(
                version=VERSION,
                os=platform.system()+' '+platform.release(),
                arch=platform.machine(),
                python=platform.python_version(),
                usable=int(s.get('usable') or 0),
                pending=int(s.get('pending') or 0),
                failed=int(s.get('failed') or 0),
                modelsInstalled=[m['id'] for m in cat['models'] if m['installed']],
                modelsLoaded=cat['live'].get('loaded',[]),
                vectorsEnabled=bool(cat['vectorsEnabled']),
            ),
        )
    if method=='saveFeedbackConfig':
        raise ValueError('作者联系方式已固定，不可修改')
    if method=='openExternal':
        url=str(p.get('url') or '').strip()
        feishu='https://www.feishu.cn/invitation/page/add_contact/?token=0eau6ad1-7890-46d1-aaa4-bde712c1ff84'
        ok=(
            url==feishu
            or url.startswith('mailto:tangzhifeng@lanhe-tech.com')
            or bool(re.match(r'^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(/issues/new(\?.*)?)?$',url))
        )
        if not ok:
            raise ValueError('仅支持安全打开已授权的飞书、邮箱或 GitHub 链接')
        subprocess.Popen(['/usr/bin/open',url])
        return dict(ok=True)
    if method=='reveal':
        f=Path(p['path']).expanduser().resolve(strict=True)
        if f!=DATA and not f.is_relative_to(DATA) and not one('select path from locations where path=?',(str(f),)):raise ValueError('只允许定位已入库文件')
        subprocess.Popen(['/usr/bin/open','-R',str(f)]);return {'ok':True}
    with LOCK:
        if method=='review':return review(**p)
        if method=='pause':pref('paused',int(bool(p['paused'])))
        elif method=='watch':
            if not put('update folders set watch=? where path=?',(int(bool(p['watch'])),p['path'])):raise ValueError('监控路径未登记')
        elif method=='relocate':
            if ingest(p['path'],expected=p['sha'])!=p['sha']:raise ValueError('文件不匹配')
        elif method=='retry':
            if p.get('mode')=='fast' or p.get('shas'):return retry_batch(p.get('shas'),p.get('mode',''))
            col='sha' if p.get('sha') else 'date'
            if not p.get(col):raise ValueError('请选择已登记的文件')
            put("update originals set priority=?,status='pending',reason='已提交完整分析' where "+col+"=? and status in ('failed','pending','clean','missing')",(int(time.time()),p[col]))
        elif method=='recalibrateDates':return recalibrate_dates(bool(p.get('preview',True)))
        elif method=='annotate':return annotate(**{k:v for k,v in p.items() if k!='origin'})
        elif method=='correct':return correct(**p)
        elif method=='setGroupName':return set_group_name(p.get('group',''),p.get('key',''),p.get('name',''))
        elif method=='deleteClips':return delete_clips(p.get('ids',[]),bool(p.get('removeEmptyOrigins')))
        elif method=='deleteAssets':return delete_assets(p.get('shas'),p.get('paths'))
        elif method=='dismissProgress':
            progress_update(dismissed=True,batchTotal=0,batchDone=0,batchFailed=0,batchSkipped=0,batchClipsAdded=0,batchFinishedAt=0.0,batchName='')
        elif method=='libraryRules':
            import library_rules
            return dict(folderRules=library_rules.load_folder_rules(),synonyms=library_rules.load_synonyms(),defaultFolderRules=library_rules.DEFAULT_FOLDER_RULES,defaultSynonyms=library_rules.DEFAULT_SYNONYMS)
        elif method=='saveLibraryRules':
            import library_rules
            out={}
            if 'folderRules' in p:out['folderRules']=library_rules.save_folder_rules(p['folderRules'])
            if 'synonyms' in p:out['synonyms']=library_rules.save_synonyms(p['synonyms'])
            return dict(ok=True,**out)
        elif method=='gapReport':
            import library_rules
            idx=Search()
            return library_rules.gap_report(idx.cs,idx.products,ROLE_ORDER,max(1,int(p.get('threshold') or 3)))
        elif method=='undo':
            if not put('update edits set undone=1 where id=? and undone=0',(p['id'],)):raise ValueError('此更正已撤回')
        elif method=='product':return product(**p)
        elif method=='saveProject':
            i=str(p.get('id') or uid());name=str(p.get('name') or '未命名项目').strip()[:100]
            put('insert or replace into projects values(?,?,?,?)',(i,name,dump(p.get('data') or {}),now()));return dict(id=i)
        elif method=='backup':return dict(path=backup())
        elif method=='restore':return restore(p['name'])
        elif method=='clearCache':
            raise ValueError('请在「库维护 → 储存与性能管理」核对可清理的预览。识别结果已受保护。')
        else:raise ValueError('未知操作')
        return dict(ok=True)
