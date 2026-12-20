"""Transform evidence into intervals. The text tracks never supply a visual action."""
from storage import *
import numpy as np, io, base64, collections, functools, scene_fields
from PIL import Image, ImageOps
Image.MAX_IMAGE_PIXELS=55000000

ROLE_ORDER=['钩子/Hook','卖点','场景展示','包装展示','安装展示','对比测评','细节特写','使用演示']
ROLE_RULES=[
    ('钩子/Hook',re.compile(r'跌落|摔落|掉落|坠落|摔手机|防摔|扔下|抛落|刮擦|防刮|抗刮|划痕|钥匙|刀具|刀片|利器|尖锐|硬币|电钻|锤|砸|碎裂|碎屏|破裂|裂纹|水下|潜水|浸水|强光反光|反光对比|劣质膜|普通.{0,4}膜|揭.{0,4}膜|撕.{0,4}膜|滴水|水珠',re.I)),
    ('卖点',re.compile(r'反光|抗反光|(?<![a-z])ar(?![a-z])|眩光|倒影|防刮|抗刮|刮擦|防指纹|疏油|滴水|水珠|液滴|顺滑|丝滑|高清|透光|无黑边|无尘|排气|气泡|磁吸|支架|展开|支起|防摔|抗冲击|耐摔|钢化',re.I)),
    ('包装展示',re.compile(r'包装|外盒|纸盒|彩盒|白盒|黑盒|盒子|开箱|拆封|拆包|开盒|全家福|两件装|套装|配件|logo展示|品牌logo|二维码|安装卡|说明书|清洁包',re.I)),
    ('安装展示',re.compile(r'贴膜|安装|装上|装入|套上|套壳|装壳|贴合|粘贴|对准|对齐|取框|拆框|移开.{0,4}框|取下.{0,4}框|导向框|定位框|安装框|安装器|贴膜器|无尘仓|抽拉|拉条|拉片|抽出|撕.{0,4}膜|揭.{0,4}膜|剥离|排气|刮卡|刮片|刮板|挤出气泡|擦拭|除尘|清洁',re.I)),
    ('对比测评',re.compile(r'双机|双屏|两[个部台只款张].{0,4}(?:手机|屏幕|设备)|并排|对照|对比|左右两|一左一右|普通.{0,4}膜|劣质.{0,4}膜|区别|差别',re.I)),
    ('细节特写',re.compile(r'特写|微距|镜头环|三孔|三环|摄像头|镜头模组|边缘|弧边|曲面|转轴|指环|印字|logo|背面|后盖|细节|质感|厚度|开孔',re.I)),
    ('使用演示',re.compile(r'亮屏|解锁|滑动|滑屏|划动|点击|触摸|触控|缩放|双指|翻转|转动|倾斜|导航|地图|拍照|充电|支撑|立起|折叠|收回|合上',re.I)),
]
SCENE_ROLE_RE=re.compile(r'户外|室外|公园|树林|路边|街道|广场|绿地|草地|骑行|自行车|单车|车内|车里|汽车|驾驶室|方向盘|副驾|桌搭|商场|门店|海边|沙滩|河边|窗边',re.I)
def infer_roles(x):
    tags=[str(t) for t in (x.get('tags') or [])]
    text=' '.join([str(x.get('folder','')),str(x.get('action','')),str(x.get('description','')),str(x.get('place','')),str(x.get('shot','')),' '.join(tags)])
    found=set()
    for name,pat in ROLE_RULES:
        if name in tags or pat.search(text):found.add(name)
    place=str(x.get('place',''))
    if '场景展示' in tags or ((SCENE_ROLE_RE.search(text) or place in ('户外','车内','商场','海边')) and not ({'包装展示','安装展示'}&found and place not in ('户外','车内','海边'))):
        found.add('场景展示')
    if not found and (x.get('action') or '').strip()=='手持手机':found.add('使用演示')
    return [r for r in ROLE_ORDER if r in found]
def decode_image(data):
    if not isinstance(data,str) or len(data)>25*1024*1024 or not re.match(r'^data:image/(?:png|jpe?g|webp|avif);base64,',data,re.I):raise ValueError('需要 JPG、PNG 或 WebP 参考图')
    img=Image.open(io.BytesIO(base64.b64decode(data.split(',',1)[1],validate=True)))
    if img.width*img.height>48000000:raise ValueError('参考图过大，请先裁剪')
    img=ImageOps.exif_transpose(img).convert('RGB');img.thumbnail((1400,1400));return img
def unit(x):return x/np.maximum(1e-8,np.linalg.norm(x,axis=-1,keepdims=True))
def signature(img):
    pix=np.asarray(img.convert('RGB').resize((8,12)),dtype='float32')/255.
    light=pix.mean(axis=2).flatten();clr=pix.reshape(-1,3)
    hist=np.histogramdd(clr,bins=4,range=((0,1),)*3)[0].ravel()
    return np.concatenate([unit(np.sqrt(hist)),unit(light-light.mean()),light,clr.flatten()]).astype(np.float32)
def encode_image(img):
    with tempfile.TemporaryDirectory(dir=DATA/'jobs') as d:
        f=Path(d)/'query.jpg';img.save(f,quality=93)
        return np.array(engine.embed(f),dtype=np.float32),signature(img)
def product_refs():
    return [dict(id=r['id'],name=r['name'],notes=r['notes'],refs=[{k:v for k,v in x.items() if k!='vec'} for x in json.loads(r['refs'])]) for r in rows('select * from products order by rowid')]
def product(id=None,name='',notes='',image=None,kind='正例',removeRef=None,**kw):
    name=name.strip()
    if not name or len(name)>60:raise ValueError('需要长度为 1 到 60 的名称')
    rec=one('select * from products where id=?',(id,))
    refs=[x for x in json.loads(rec.get('refs','[]')) if x['url']!=removeRef]
    if image:
        img=decode_image(image);v,_=encode_image(img);f=uid()+'.jpg';img.save(REF/f,quality=95)
        refs.append(dict(kind=str(kind)[:48],url='/references/'+f,vec=v.tolist()))
    if rec and rec['name']!=name:
        if any(json.loads(row['patch']).get('sku')==rec['name'] for row in rows('select patch from edits where undone=0')):raise ValueError('已有确认记录，请先撤回相关标注再改名')
        if id in ['1','2','3','4']:raise ValueError('内置型号的名称固定，可新增另一款产品')
    put('insert into products values(?,?,?,?) on conflict(id) do update set name=excluded.name,notes=excluded.notes,refs=excluded.refs',(id or uid(),name,str(notes)[:3000],dump(refs)))
    return {'ok':True}
def sku_ocr(items):
    # Demand product-specific wording. Generic HD, AR, reflection and packaging colours never qualify.
    counts=collections.defaultdict(set)
    for o in items:
        s=re.sub(r'[\s_-]','',str(o.get('text','')).lower())
        if float(o.get('confidence',1))<.65:continue
        for p,k in zip([r'无界ar|torras(?:无界)?ar(?:screenprotector|膜)',r'无界hd|torras(?:无界)?hd(?:screenprotector|膜)',r'鹰眼镜头膜|torraseagleeye',r'ostand(?:\b|360|air|spin|pro|q3)'],DEFAULT):
            if re.search(p,s):counts[k].add(o.get('t'))
    return next(iter(counts)) if len(counts)==1 and len(next(iter(counts.values())))>=2 else ''
def visual_ranges(base,deep):
    shots=base['shots'];duration=base['duration']
    is_photo=base['kind']=='image'
    for block in deep.get('chunks',[]) or [dict(lo=0,hi=duration)]:
        if block.get('motion'):block=scene_fields.normalize(block)
        hints=block.get('header',[])
        if not isinstance(hints,list):hints=[]
        events=block.get('events',[])
        if events and block.get('motion') and not is_photo:
            from timeline import refine,uncovered
            events=refine(block)
            for a,b in uncovered(dict(block,events=events),.72):
                events.append(dict(start=a,end=b,action='待确认',description='动作未能核实，可逐帧查看'))
            events.sort(key=lambda e:e['start'])
        if is_photo:events=[dict(start=0,end=duration,action='静态图片',description=' · '.join(hints))]
        if not events:
            events=[dict(start=max(x['start'],block['lo']),end=min(x['end'],block['hi']),action='待确认',description='') for x in shots if min(x['end'],block['hi'])-max(x['start'],block['lo'])>.1]
        # Fit predicted boundaries to nearby local extrema / cut points when available.
        borders=sorted({s['start'] for s in shots}|{s['end'] for s in shots})
        def snap(t):
            closest=min(borders,key=lambda b:abs(t-b))
            if abs(t-closest)<(.095 if block.get('motion') else .29):return closest
            return max(0,min(duration,t))
        clean=[]
        for ev in events:
            a,b=snap(ev['start']),snap(ev['end'])
            if b-a<.13:continue
            if clean and clean[-1][2]==ev['action'] and abs(clean[-1][1]-a)<.36 and (not block.get('motion') or b-clean[-1][0]<2.5 or clean[-1][3]==ev['description']):
                clean[-1][1]=max(b,clean[-1][1])
                if ev['description'] not in clean[-1][3]:clean[-1][3]+='，'+ev['description']
            else:clean.append([a,b,ev['action'],ev['description']])
        for a,b,act,desc in clean:
            s=max(shots,key=lambda x:min(x['end'],b)-max(x['start'],a))
            yield a,b,s,hints,act,desc
def classify_place(label,fallback):
    for pattern,scene in [('车内|汽车内部|驾驶室|车厢|车座|仪表盘|车中','车内'),('户外|室外|公园|树林|路边|广场|绿地|草地|街道|人行道|停车场|河边|河畔|草坪|园区|绿树','户外'),('桌|办公|工作台','桌面'),('商场|商店|门店|商铺','商场'),('棚拍|纯色','棚拍'),('室内','室内')]:
        if re.search(pattern,label):return scene
    return fallback
def build(s,base,deep):
    d=local(s);frames=base['frames']
    if not frames or not base['shots']:raise ValueError('未得到可用画面')
    vec=unit(np.array([x['vector'] if len(x.get('vector',[]))==512 else [0]*512 for x in frames],dtype=np.float32))
    cache=d/'features.npz'
    views=np.array([signature(Image.open(d/x['file'])) for x in frames])
    np.savez(d/'features.tmp.npz',vec=vec.astype('float16'),views=views.astype('float16'))
    (d/'features.tmp.npz').replace(cache)
    get_features.cache_clear()
    prefix='/media/'+s+'/'
    result={}
    for a,b,shot,hints,action,desc in visual_ranges(base,deep):
        ids=[i for i,f in enumerate(frames) if a<=f['t']<b]
        if not ids:ids=[min(range(len(frames)),key=lambda i:abs(frames[i]['t']-(a+b)/2))]
        main=max(ids,key=lambda i:frames[i]['quality']-25*abs(frames[i]['t']-(a+b)/2)/max(.1,b-a))
        chosen=[ids[0],main,ids[-1]]
        if len(ids)>2 and len(set(chosen))<3:chosen[1]=ids[len(ids)//2]
        if any(z.get('motion') for z in deep.get('chunks',[])):
            # Keep the full sequence of in-range supports available to the
            # multimodal matcher. UI thumbnails still use the central frame.
            chosen=sorted(set(chosen+[ids[int(j)] for j in np.linspace(0,len(ids)-1,min(7,len(ids)))]))
        samples=[{'t':frames[i]['t'],'url':prefix+frames[i]['file']} for i in dict.fromkeys(chosen)]
        clue=list(hints[:5])+['']*5
        visual=' · '.join(x for x in (clue[0],clue[4],desc) if x)
        loc=classify_place(clue[0]+' '+clue[1],shot.get('place',''))
        labels=[x for x in (clue[0],clue[4],action,*(shot.get('tags',[]) if not hints else [])) if x]
        if '户外' in loc and re.search('自行车|骑行|单车|车把',visual):labels.append('骑行')
        texts=[r for r in base['ocr'] if a<=r['t']<b]
        utterance=' '.join(seg['text'] for seg in base['transcript'] if seg['start']<b and seg['end']>a)
        sku=sku_ocr(texts)
        fields={k:shot.get(k,'') for k in ('movement','color','blank','safeCrop','issues')}
        fields.update(shot=clue[2] or shot['shot'],angle=clue[1] or shot['angle'],lighting=clue[3] or shot['lighting'])
        quality=round(np.mean([frames[i]['quality'] for i in ids]))
        key=s+'-'+str(round(a*1000))+'-'+str(round(b*1000))
        if not sku and action=='待确认':quality=min(quality,65)
        text=' ｜ '.join(dict.fromkeys(o['text'] for o in texts))
        result[key]=dict(id=key,sha=s,start=round(a,3),end=round(b,3),action=action,description=visual,sku=sku,source='型号文字跨帧一致' if sku else '型号待确认',reason=('多帧识别 · '+action if hints else '运动分段 · 动作待核对'),tags=list(dict.fromkeys(labels)),place=loc,quality=quality,frames=samples,thumb=prefix+frames[main]['file'],preview=prefix+'proxy.mp4',ocr=text[:1600],transcript=utterance[:2000],corrected=False,favorite=False,exclude=False,_hash=[frames[i]['hash'] for i in (ids[0],main,ids[-1])],_idx=ids,**fields)
    if not result:raise ValueError('模型没有返回有效时间范围')
    meta={k:base[k] for k in ('width','height','kind','duration','hasAudio','fps','ocr','status','reason','warnings','subtitleTrack','cuts','transcript','scanFrames','ocrFrames','voiceReason','voiceStatus','fast','timings') if k in base}
    meta.update(thumb=prefix+frames[len(frames)//2]['file'],preview=prefix+'proxy.mp4',kind='图片' if base['kind']=='image' else '视频')
    return meta,list(result.values())
def publish(s,base,deep,elapsed=0,*,queue_vectors=False):
    meta,clips=build(s,base,deep)
    with db() as c:
        old=c.execute('select review,reason from originals where sha=?',(s,)).fetchone()
        if not old:raise ValueError('未知原片')
        status=old['review'] or base['status']
        reason=old['reason'] if old['review'] else base['reason']
        if meta.get('subtitleTrack') or c.execute('select 1 from renders where sha=?',(s,)).fetchone():status,reason=('subtitle','内嵌字幕轨') if meta.get('subtitleTrack') else ('finished','已导出成片')
        # Do not discard hand edits on a re-index. A matching action with one
        # strongly overlapping span is safe to re-attach. Ambiguity goes to review.
        oldclips={r['id']:json.loads(r['body']) for r in c.execute('select id,body from clips where sha=?',(s,))}
        newkeys={x['id'] for x in clips}
        lost=set(oldclips)-newkeys
        if lost:
            for r in c.execute('select id,targets,patch from edits where undone=0').fetchall():
                targets=json.loads(r['targets']);changed=False
                for i,tid in enumerate(targets):
                    if tid not in lost:continue
                    prior=oldclips[tid]
                    def overlap(x):
                        return (min(x['end'],prior['end'])-max(x['start'],prior['start']))/max(.001,max(x['end'],prior['end'])-min(x['start'],prior['start']))
                    valid=[x for x in clips if overlap(x)>.70 and x['action']==prior['action']]
                    if len(valid)==1:
                        targets[i]=valid[0]['id'];changed=True
                    else:
                        # Persist the original, explicitly annotated interval with fresh
                        # features. An exclusion also blocks overlapping auto candidates.
                        nearest=max(clips,key=overlap)
                        prior.update(_idx=nearest['_idx'],_hash=nearest['_hash'],frames=nearest['frames'],thumb=nearest['thumb'])
                        clips.append(prior);newkeys.add(tid);lost.discard(tid)
                        if json.loads(r['patch']).get('exclude'):
                            status,reason='uncertain','重分析产生与已排除区间重叠的镜头，请复核'
                if changed:c.execute('update edits set targets=? where id=?',(dump(targets),r['id']))
        c.execute('delete from words where id in (select id from clips where sha=?)',(s,))
        c.execute('delete from clips where sha=?',(s,))
        c.executemany('insert into clips values(?,?,?)',[(r['id'],s,dump(r)) for r in clips])
        c.executemany('insert into words(id,terms) values(?,?)',[(r['id'],' '.join([r['action'],r['description'],r['place'],*r['tags'],r['transcript'],r['ocr']])) for r in clips])
        c.execute('update originals set status=?,reason=?,meta=?,model=?,elapsed=?,priority=0 where sha=?',(status,reason,dump(meta),deep.get('version','CLIP · 待深度分析'),elapsed,s))
        if queue_vectors:
            c.execute('create table if not exists ingest_vectors(sha text primary key)')
            c.execute('insert or ignore into ingest_vectors values(?)',(s,))
    return len(clips)
@functools.lru_cache(maxsize=128)
def get_features(sha):
    with np.load(local(sha)/'features.npz',allow_pickle=False) as f:return f['vec'].astype('float32'),f['views'].astype('float32')
def origins():
    ls=live()
    mapping={}
    for r in rows('select * from originals order by date desc,created desc'):
        s=r['sha'];paths=ls.get(s,[])
        allpaths=paths or [t['path'] for t in rows('select path from locations where sha=?',(s,))]
        m=json.loads(r.pop('meta'))
        r.update({k:v for k,v in m.items() if k not in ('status','reason')})
        if not paths:r['status']='missing'
        r['path']=allpaths[0] if allpaths else ''
        r['copies']=allpaths;r['file']=Path(r['path']).name;r['folder']=Path(r['path']).parent.name
        r['importDate']=str(r.get('created') or '')[:10]
        if not (local(s)/'proxy.mp4').is_file():r['preview']=''
        mapping[s]=r
    return mapping
def attach_groups(cs):
    buckets=collections.defaultdict(list)
    for x in cs:
        # Cluster only if three visual fingerprints agree and action also agrees.
        group=x['id'];seq=[int(h,16) for h in x['_hash']]
        for other,prev in buckets[x['action']]:
            if max((a^b).bit_count() for a,b in zip(seq,prev))<=9:
                group=other['near'];break
        x['near']=group
        buckets[x['action']].append((x,seq))
        text=x['action']+' '+x['description']
        length=x['end']-x['start']
        static=bool(re.search('无动作|静止|静态|无变化|没有明显|保持不动|待确认|无操作|无明显|无显著|对焦调整|未见动作|无内容',x['action']))
        obscured=bool(re.search('遮挡|遮住|看不清|模糊不清|严重过曝|出画|挡住|画面晃动|无法辨认',text))
        product=bool(re.search('手机|屏幕|保护膜|包装|机身|手机壳|双机|保护壳',text))
        complete=bool(re.search('移开|完成|露出|取下|揭开|装好|脱离|取出|切换|展开|划过|翻转|对比|撕下|提起|对照',text))
        x['recommendation']=' · '.join(k for k,good in [('有人工精选',x['favorite']),('产品清楚',product and not obscured),('动作有结果',complete),('可能遮挡',obscured),('偏静态',static),('过短',length<.5)] if good)
        x['_score']=(45*bool(x.get('_manual'))+x['quality']-len(x['issues'])*6+min(4,length)*1.5+x['favorite']*55+bool(x['sku'])*3
                     +product*6+complete*4-static*23-obscured*12-(length<.5)*25-x['exclude']*200)
    best={};counts=collections.Counter(c['near'] for c in cs)
    for c in cs:
        if c['near'] not in best or best[c['near']]['_score']<c['_score']:best[c['near']]=c
    for c in cs:
        c['best']=best[c['near']] is c
        if counts[c['near']]==1:c['near']=''
def active(scope=None,with_excluded=False):
    orig=origins();edits=collections.defaultdict(dict)
    for r in rows('select * from edits where undone=0 order by rowid'):
        for k in json.loads(r['targets']):edits[k].update(json.loads(r['patch']))
    uses=collections.defaultdict(list)
    for u in rows('select * from usage order by created desc'):uses[u['sha']].append(u)
    out=[];badges={};folder_meta={}
    import library_rules
    f_rules=library_rules.load_folder_rules()
    allrows=rows("select * from clips")
    for tid,edit in edits.items():
        info=edit.pop('_custom',None)
        if info and orig.get(info['sha'],{}).get('status')=='clean' and (local(info['sha'])/'base.json').exists():
            allrows.append(dict(sha=info['sha'],body=dump(observed(info))))
    for r in allrows:
        s=r['sha'];origrec=orig.get(s,{})
        if origrec.get('status')!='clean' or not origrec.get('preview') or scope is not None and s not in scope:continue
        x=json.loads(r['body'])
        x.update({k:origrec[k] for k in ('path','date','importDate','created','folder','file','width','height','kind','duration','model')})
        scene_fields.repair(x,local(s)/'visual.json',classify_place)
        attach_badge(x,badges)
        if edits.get(x['id']):
            changes=edits[x['id']]
            if 'sku' in changes:x['source']='人工确认' if changes['sku'] else '型号待确认'
            if 'action' in changes:
                x['description']='人工标注 · '+changes['action']
                x['tags']=[v for v in x['tags'] if v!=x['action']]
            x.update(changes,corrected=True,reason='人工更正优先')
        x['shot']=library_rules.normalize_shot(x.get('shot'))
        if s not in folder_meta:folder_meta[s]=library_rules.parse_path_meta(x.get('path',''),f_rules)
        x['folderMeta']=folder_meta[s]
        x['roles']=infer_roles(x)
        if x['exclude'] and not with_excluded:continue
        records=[u for u in uses[s] if x['start']<u['end'] and u['start']<x['end']]
        x['lastUsed']=records[0]['created'] if records else ''
        x['useCount']=len(set(u['record'] for u in records))
        out.append(x)
    by_source=collections.defaultdict(set)
    for x in out:
        if x['sku']:by_source[x['sha']].add(x['sku'])
    for x in out:
        flags=[]
        if not x['sku']:flags.append('型号待确认')
        if x['corrected']:flags.append('已人工更正')
        weak=x['quality']<55 or x['end']-x['start']<.5 or x['action'] in ('待确认','无动作','未知') or bool(re.search('看不清|模糊不清|无法辨认|严重过曝|遮挡',x['description']))
        if weak:flags.append('需核对动作或画质')
        conflict=x.get('_conflict',False) or len(by_source[x['sha']])>1 or bool(x['sku'] and re.search('无界(?:HD|AR)|鹰眼镜头膜|Ostand',x['ocr'],re.I) and x['sku'].lower().replace(' ','').split('支点')[0] not in x['ocr'].lower().replace(' ',''))
        if conflict:flags.append('型号证据存在冲突')
        x['flags']=flags
        x['_queues']={k for k,yes in [('weak',weak),('sku',not x['sku']),('conflict',conflict),('edited',x['corrected'])] if yes}
    blocked=collections.defaultdict(list)
    for k,patch in edits.items():
        if not patch.get('exclude'):continue
        parts=k.split('-')
        if len(parts)>=3:blocked[parts[0]].append((int(parts[1])/1000,int(parts[2])/1000))
    out=[x for x in out if (x['exclude'] and with_excluded) or not any(min(x['end'],b)-max(x['start'],a)>.002 for a,b in blocked[x['sha']])]
    attach_groups(out)
    return out
def public(x):return {k:v for k,v in x.items() if not k.startswith('_')} if x else None
def correct(ids,patch,scope='clip',preview=True,reason='',**kw):
    items=active(with_excluded=True);selected=[x for x in items if x['id'] in ids]
    if not selected or len(selected)!=len(set(ids)):raise ValueError('选中的区间已变更，请刷新')
    if scope in ('asset','date','folder'):
        key={'asset':'sha','date':'date','folder':'folder'}[scope];values={r[key] for r in selected};selected=[x for x in items if x[key] in values]
    if not patch or set(patch)-set('sku action tags place shot movement exclude favorite'.split()):raise ValueError('更正字段无效')
    for k,v in patch.items():
        if k in ('exclude','favorite'):
            if not isinstance(v,bool):raise ValueError('状态字段需要布尔值')
        elif k=='tags':
            if not isinstance(v,list) or not all(isinstance(i,str) for i in v):raise ValueError('标签必须为文本列表')
        elif not isinstance(v,str) or len(v)>180:raise ValueError('标注内容无效')
    if patch.get('sku') and patch['sku'] not in [x['name'] for x in product_refs()]:raise ValueError('请先添加对应的产品档案')
    batch=uid()
    if not preview:put('insert into edits values(?,?,?,?,?,0)',(batch,now(),str(reason or '更正 '+','.join(patch)),dump([x['id'] for x in selected]),dump(patch)))
    return {'count':len(selected),'batch':batch}

def annotate(sha,start,end,action,description='',place='',tags=None,origin='手动标注',**kw):
    # An observation is an undoable edit. Never replace raw model predictions.
    source=origins().get(sha)
    if not source or source.get('kind')!='视频' or source['status']!='clean' or not source.get('preview'):raise ValueError('只能标注已通过的原片')
    good(sha)
    a,b=round(float(start),3),round(float(end),3)
    if not 0<=a<b<=source['duration']+.0005 or b-a<.049999:raise ValueError('区间须在原片内且至少 0.05 秒')
    if not isinstance(action,str) or not action.strip() or len(action)>100:raise ValueError('请填写动作，最多 100 字')
    if tags and (not isinstance(tags,list) or any(not isinstance(v,str) or len(v)>70 for v in tags) or len(tags)>35):raise ValueError('标签过多或格式错误')
    if not (local(sha)/'base.json').is_file():raise ValueError('请先重建证据帧')
    if any(x['sha']==sha and x['exclude'] and min(x['end'],b)-max(x['start'],a)>.002 for x in active(with_excluded=True)):raise ValueError('新标注与已排除区间相交')
    key=sha+'-'+str(round(a*1000))+'-'+str(round(b*1000))+'-note'
    info=dict(sha=sha,id=key,start=a,end=b,action=action.strip(),description=str(description or '')[:450],place=str(place or '')[:50],tags=tags or [],origin=str(origin)[:40])
    batch=uid()
    put('insert into edits values(?,?,?,?,?,0)',(batch,now(),info['origin']+' · '+info['action'],dump([key]),dump({'_custom':info})))
    return dict(ok=True,id=key,batch=batch)

def observed(info):
    s=info['sha'];d=local(s)
    base=json.loads((d/'base.json').read_text())
    a,b=info['start'],info['end'];prefix='/media/'+s+'/'
    fs=base['frames'];ids=[i for i,f in enumerate(fs) if a<=f['t']<b]
    if not ids:ids=[min(range(len(fs)),key=lambda i:abs(fs[i]['t']-(a+b)/2))]
    middle=min(ids,key=lambda i:abs(fs[i]['t']-(a+b)/2))
    samples=[ids[0],middle,ids[-1]]
    shot=max(base['shots'],key=lambda x:min(b,x['end'])-max(a,x['start']))
    text=[o for o in base['ocr'] if a<=o['t']<b]
    sku=sku_ocr(text)
    return dict(**{k:shot.get(k,'') for k in ('shot','angle','movement','color','blank','safeCrop','issues','lighting')},
        **{k:info[k] for k in ('id','sha','start','end','action','tags','description')},
        place=classify_place(info['place'],info['place'] or shot['place']),quality=fs[middle]['quality'],
        frames=[dict(t=fs[i]['t'],url=prefix+fs[i]['file']) for i in dict.fromkeys(samples)],
        thumb=prefix+fs[middle]['file'],preview=prefix+'proxy.mp4',sku=sku,source='型号文字跨帧一致' if sku else '型号待确认',
        ocr=' ｜ '.join(dict.fromkeys(o['text'] for o in text))[:1600],
        transcript=' '.join(r['text'] for r in base['transcript'] if a<r['end'] and r['start']<b)[:2000],
        corrected=True,favorite=False,exclude=False,reason=info['origin'],_manual=True,
        _hash=[fs[i]['hash'] for i in samples],_idx=ids)

def attach_badge(x,cache):
    s=x['sha']
    if s not in cache:
        badge=local(s)/'identity.json'
        cache[s]=json.loads(badge.read_text()) if badge.is_file() else {}
    info=cache[s]
    if not info:return
    if info.get('version')==2:
        # The legacy text-only heuristic cannot outrank a check that also
        # considers surrounding product category and brand geometry.
        x['sku']='';x['source']='型号待确认'
    evidence=[r for r in info.get('evidence',[]) if x['start']<=r['t']<x['end']]
    if not evidence:return
    x['badgeEvidence']=evidence
    if info['status']=='conflict':
        x['sku']='';x['source']='型号印字冲突';x['_conflict']=True;return
    if info['status']!='corroborated':return
    label=info['label']
    obj={'package':'包装','lens-card':'镜头膜安装卡'}.get(info.get('scope'),'安装器')
    if info.get('version')==2:
        actual=list(dict.fromkeys(s for r in evidence for k in ('brandText','text','supportText') if (s:=str(r.get(k,'')).strip())))
        # Keep the visual evidence and any inferred catalogue name separate.
        if actual:x['ocr']+=' ｜ '+' ｜ '.join(actual)
        if info.get('scope')=='lens-card':
            x['source']='TORRAS 印字与橙色三环缺角卡结构一致 · 按产品档案推定系列，未读到系列名'
            x['reviewNeeded']=True
        else:x['source']=obj+'印字 · '+(' '.join(actual) or label)+' · 跨帧核对'
    else:
        x['source']=obj+'印字 · TORRAS '+label+' · 跨帧核对'
        x['ocr']+=' ｜ TORRAS '+label
    sku=info.get('sku',DEFAULT[1] if label=='HD' else '')
    if not sku or sku not in DEFAULT:
        x['source']+=' · 与档案对应关系待确认'
        return
    if x['sku'] and x['sku']!=sku:
        x['sku']='';x['_conflict']=True;x['source']='型号证据不一致';return
    x['sku']=sku
    x['source']+=' · 仅代表'+obj+'系列，未确定机型'
