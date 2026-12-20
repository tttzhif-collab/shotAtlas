"""Evidence-aware text and image retrieval, selection, and speech matching."""
from catalog import *
import difflib, fusion, director
CONCEPTS={
'车内':'车内|车里|汽车内部|汽车中|驾驶室|副驾|方向盘|车厢内|仪表盘|中控台','户外':'街道|室外|户外|路边|公园|绿地|草地|广场|绿树|道路|树林|街头|绿化|街边|树木|人行道|骑行|路面|草坪',
'骑行':'自行车|脚踏车|单车|骑行|车把|车架|山地车','绿色':'绿色|绿植|绿树|绿叶|绿草|绿化|草地|树木','桌面':'桌面|桌搭|桌子|桌上|工作台|办公桌','白底':'白底|白色背景|白色桌','黑底':'黑色桌|黑桌|黑底|黑色背景|暗色桌',
'撕膜':'撕.{0,5}膜|揭.{0,5}膜|剥离|掀开.{0,5}薄片|撕下.{0,4}薄片','贴膜':'贴膜|贴上|贴合|粘贴|对准.{0,4}膜|贴附','取框':'取框|拆框|取下.{0,5}框|移开.{0,5}框|移除.{0,5}框|连框|卸下.{0,3}框',
'抽拉':'拉条|拉片|抽拉|抽出|底片','排气':'排气|排出气泡|推开气泡|刮出气泡|挤出气泡',
'双机':'双机|双屏|两[个部台只款张].{0,4}(?:手机|屏幕|设备)|(?:手机|屏幕).{0,3}(?:并排|对照)|左右两屏|一左一右|两机',
'单机':'单机|单个手机|一台手机|一部手机|一只手机|单部手机',
'反光':'反光|反射|眩光|强光|反射光|映出|映照|泛白|倒影|光斑|反射光线|镜面|映入|反射出|反着光|倒映|倒影',
'亮屏':'亮屏|点亮|亮起|亮着|显示.{0,6}(?:时间|画面|图标|壁纸|照片)|锁屏|主屏|主界面|屏幕亮|屏幕显示|屏保','黑屏':'黑屏|熄屏|息屏|屏幕变黑|屏幕熄灭|黑色屏幕|未点亮|关屏|未亮|屏幕关闭|无显示',
'滑动':'滑动|划动|滑屏|划屏|划过|滑过|滑向|滑到|滑至|划向|滑行|滑开|上滑|右滑|下滑|左滑|横滑|滑手机|滑指',
'手持':'手持|拿着|手握|手托|手拿|握住|握持|捧着|托住|握紧|举起|拿起|拿手机|持手机|双手持|手中|握手机|举着|手举',
'手机壳':'手机壳|保护壳|机壳|外壳|背壳|透明壳|壳体|壳子|手机套','支架':'支架|支撑环|指环扣|支撑架|立架','展开':'展开|撑开|拉开支架|打开支架|打开.{0,3}环|支起|掀起支架','关闭':'合上|合拢|收回|收起|折叠回|收拢',
'包装':'包装|盒子|外盒|纸盒|盒装|产品盒|白盒|黑盒|彩盒|长方形盒','开箱':'开箱|打开.{0,4}盒|开盒|拆封|拆包|打开包装|掀开.{0,4}盖',
'滴水':'滴水|水滴|滴管|水珠|液滴|液珠|滴.{0,4}液|落水|喷水','刮擦':'刮擦|防刮|抗刮|刮屏|划屏|刮动|摩擦|刮划|划动屏幕表面|划痕测试|刮过|划擦|划过屏幕表面|刮手机|刮玻璃|剐蹭',
'钥匙':'钥匙|锁匙','工具':'工具|刀具|刀片|镊子|利器|剪刀|螺丝刀|金属棒|锥子|尖锐|硬币|金属物|扳手|美工刀|铁钉','跌落':'跌落|摔落|掉落|坠落|落地|摔手机|防摔|下落|掉在|落在地|掉到|摔到|抛落|摔在|抛出|扔下',
'按压':'按压|按下|压住|按住|按动|推压|压在','点击':'点击|按键|触碰|点按|轻点|点触|轻触|触摸|轻敲|点屏','擦拭':'擦拭|擦屏|擦洗|擦掉|擦除|擦干|擦去|擦净|抹布|清洁布',
'转动':'转动|转向|旋转|翻转|翻动|倾斜|转到|摇晃|转过|调整角度|转圈|翻面|偏转|侧转|翻过|侧倾|变换角度',
'对比':'对比|对照|比较|并排|左右|上下方|两台|两部|双机','左右':'左右|左侧|右侧|并排|左边|右边|左屏|右屏','上下':'上下|上屏|下屏|上机|下机',
'背面':'背面|后盖|背部|背板|机背|背壳|手机背|背后|背朝|后壳','屏幕':'屏幕|手机屏|屏上|黑屏|亮屏|锁屏|主屏|息屏|熄屏|显示屏|屏保','特写':'特写|微距','近景':'近景|近距离|近拍','俯拍':'俯视|俯拍|向下拍',
'安装':'安装|装上|套上|装入|套入|装进|贴膜','镜头特写':'摄像头|相机镜头|后摄|镜头模组|镜头环','亮屏解锁':'解锁|进入主界面|进入桌面|进入主屏',
'海边':'海边|海滩|海岸|沙滩','海浪':'海浪|大海|海水|海面|海景|波涛|浪花|海洋','上方留白':'上方.{0,2}留白','下方留白':'下方.{0,2}留白',
'竖屏':'竖屏|竖版|竖幅','横屏':'横屏|横版|横幅','粉色':'粉色|粉红','蓝色':'蓝色|蓝紫|蓝白|深蓝|浅蓝','橙色':'橙色|橙白|橙红|橘色|橘黄','红色':'红色|红白|鲜红','白色':'白色|雪白','黑色':'黑色|纯黑|黑底',
}
CONCEPTS.update({
'支架':'支架|三脚架|支撑环|指环扣|支撑架|立架',
'导向框':'安装框|贴膜框|对位框|套框|安装器|贴膜器|定位框',
'薄片':'薄片|透明片|贴膜|表层膜|保护膜|膜片|贴片|透明膜|软膜|覆片|反光片',
'捡起':'拾起|拾取|捡起|捡回|弯腰捡|从地上拿',
'滴水':'滴水|水滴|滴管|水珠|液滴|滴液|液珠|滴.{0,4}液|落水|喷水|液体滴|水渍',
'划动页面':'滑动屏幕|滑动界面|主屏幕切换|切换页面|翻页|滑屏|滑动应用|操作屏幕',
'地图':'地图|导航|路线图','印痕':'指印|指纹印|油污|印迹|污渍|指痕',
'气泡':'气泡|圆斑|泡点|水泡|起泡','二维码':'二维码|二维码图案|扫码|qr码|qr code',
'磁吸':'吸住|吸附|磁吸|吸在一起|吸到|吸上|贴在一起','充电':'充电|电源线|电量|移动电源',
'破裂':'破碎|碎裂|裂纹|裂痕|碎屏|破裂|破损',
'水下':'水底|水下|潜水|水中|游泳池|沉入|浸水','缩放':'放大|缩小|缩放|双指开合',
'撕膜':'撕.{0,6}膜|揭.{0,5}膜|膜.{0,5}(?:撕|揭|剥)|剥离|掀开.{0,5}薄片|撕下.{0,4}薄片|撕开透明片',
'取框':'取框|拆框|取下.{0,5}框|移开.{0,5}框|移除.{0,5}框|连框|卸下.{0,3}框|拆下.{0,4}框|框.{0,5}取下',
})
CONCEPTS.update({
'镜头膜卡':r'镜头[保护]*膜|[三3]孔|[三3]环|镜头贴|三[个枚]圆形开孔|(?:橙色|安装)卡片.{0,8}(?:镜头|摄像头)|(?:镜头|摄像头).{0,8}(?:橙色|安装)卡片',
'对准':r'对准|精准对位|贴近.{0,4}(?:镜头|手机)|对齐|对正',
'半透片':r'透明薄?片|透明板|透明玻璃|反光片|透光片|透明膜|玻璃片|两片玻璃|透明材质',
'镜头特写':r'摄像头|相机镜头|后摄|镜头模组|镜头环|三枚镜头',
'遮光':r'遮阳|遮住.{0,4}光|遮光|挡光|挡住.{0,4}光|遮挡阳光',
'工具卡':r'刮卡|卡片刮|白卡片|小卡片|白色卡片|刮条|塑料卡|刮片|刮板',
'光带':r'光带|光条|长条灯|条形灯|光束|光斑|光线扫|灯光扫|灯管|反光条|条状反光',
'贴膜器':r'安装框|安装器|定位框|定位器|贴膜框|贴膜器|对位框|硬框|透明框|塑料框|硬质框',
'上滑解锁':r'上滑.{0,4}解锁|上滑.{0,6}主屏|上滑.{0,6}图标|划开.{0,4}锁屏|从锁屏.{0,8}(?:主屏|图标)|滑动解锁',
'弯折':r'弯曲|折叠|弯折|弯成|折弯|拱形|弯起|对折'
})
REGEX={k:re.compile(v,re.I) for k,v in CONCEPTS.items()}
@functools.lru_cache(maxsize=12000)
def _cached_features(text):return {k for k,r in REGEX.items() if r.search(text)}
def features(text):return _cached_features(text).copy()
def terms(x):
    if '_tags' in x:return x['_tags']
    body=' '.join([x['action'],x['description'],*x['tags'],x['place'],x['shot'],x['angle'],x['lighting'],x['movement'],x['color'],x['blank']])
    tags=features(body)
    if x['height']>x['width']:tags.discard('横屏');tags.add('竖屏')
    else:tags.discard('竖屏');tags.add('横屏')
    if '双机' in tags:tags.discard('单机')
    if '双机' not in tags and '手机' in body:tags.add('单机')
    if '车内' in tags and x['place']=='车内':tags.discard('户外')
    if '海边' in tags and not re.search('海边|海岸|海滩|沙滩',x['place']+' '+(x['tags'][0] if x['tags'] else '')):tags.remove('海边')
    if '刮擦' in tags and re.search('指尖|手指|拇指',body) and not {'工具','钥匙'}&tags and not re.search('刮|划痕',body):tags.discard('刮擦')
    x['_tags']=tags;x['_visual']=body.lower()
    return tags
def parse(q,products):
    q=q.strip().lower().replace('单独撕膜','撕膜，不要取框').replace('不亮屏','黑屏，不要亮屏，').replace('全程黑屏','黑屏，不要亮屏，').replace('不带框','，不要取框，').replace('不拆框','，不要取框，').replace('不取框','，不要取框，')
    q=re.sub(r'不需要|不要|去掉|排除|别用|别带|不包括|不含|没有|不出现|不带|不想要|(?:^|\s)-','，!',q)
    pos=set();neg=set();models=[];denied=[];name=''
    for p in re.split('[，,。;；、\n]',q):
        exclude=p.strip().startswith('!')
        (neg if exclude else pos).update(features(p))
        product_words=re.sub(r'sun\s*view[\s_-]*ar','',p,flags=re.I)
        for i,regex in enumerate([r'无界\s*ar|(?<![a-z0-9])ar(?![a-z0-9])',r'无界\s*hd|(?<![a-z0-9])hd(?![a-z0-9])','鹰眼|eagle[ -]?eye','ostand|支点壳']):
            if re.search(regex,product_words):(denied if exclude else models).append(DEFAULT[i])
        for k in products:
            if k.lower() in p:(denied if exclude else models).append(k)
    for group in (pos,neg):
        for axis in ('横','竖'):
            # The phone's orientation inside the frame need not match the file.
            screen=axis+'屏'
            if screen in group and re.search(r'(?:手机|屏幕|机身).{0,5}'+screen+'|'+screen+r'(?:手机|上|里|画面中|显示|双人|前|有|放|支架|竖|摆|中|的手机)',q) and not re.search(axis+r'版|'+screen+r'(?:素材|拍摄|视频|原片|画幅|文件)',q):
                group.discard(screen)
    if re.search('双手各|左右手各|各.{0,4}一[台部]|一手一[台部]|左右各有',q):
        pos.discard('单机');pos.add('双机')
    if '黑底' in pos:pos.discard('黑色')
    if '海边' in pos and re.search('壁纸|墙纸|锁屏|屏保|屏幕上',q):pos.discard('海边')
    if '撕膜' in pos:pos.discard('薄片')
    if '取框' in pos:pos.discard('导向框')
    if {'亮屏','黑屏'}&neg:neg.discard('屏幕')
    if '撕膜' in neg:neg.discard('薄片')
    if '双机' in neg:neg.discard('对比')
    if '黑底' in neg:neg.discard('黑色')
    if '白底' in neg:neg.discard('白色')
    if '取框' in neg:neg.discard('导向框')
    if '白底' in pos:pos.discard('白色')
    if '亮屏解锁' in pos:pos.discard('亮屏')
    if '刮擦' in pos and '工具' in pos and not re.search('工具|刀|尖|硬币',q):pos.discard('工具')
    return pos,neg,set(models),set(denied)
@functools.lru_cache(maxsize=12000)
def grams(t):
    return set(re.findall('[a-z0-9]{2,}',t.lower()))|{t[i:i+2] for i in range(len(t)-1) if all('\u4e00'<=j<='\u9fff' for j in t[i:i+2])}
def image_scores(cards,img,mode):
    query,style=encode_image(img)
    query=unit(query)
    scores={}
    for s,cs in split_assets(cards).items():
        try:v,f=get_features(s)
        except (ValueError,OSError):continue
        sim=np.sum(v*query,axis=1)
        tone=f[:,:64]@style[:64]
        area=f[:,64:160]@style[64:160]
        light=1-np.abs(f[:,160:256]-style[160:256]).mean(1)*2
        spatial=1-np.abs(f[:,256:]-style[256:]).mean(1)*2
        nr=np.where(np.linalg.norm(v,axis=1)>0)[0]
        if len(nr):
            idx=nr[abs(nr[None,:]-np.arange(len(v))[:,None]).argmin(axis=1)]
            sim=sim[idx]
        by={'mix':.55*sim+.15*tone+.15*area+.15*spatial,'scene':.66*sim+.24*tone+.1*spatial,'object':.94*sim+.06*tone,'layout':.7*area+.3*spatial,'color':.8*tone+.2*spatial,'light':.8*light+.2*area}
        ranks=by.get(mode,by['mix'])
        for x in cs:
            group=[i for i in x['_idx'] if i<len(ranks)]
            if group:scores[x['id']]=float(max(ranks[group])*.85+np.mean(ranks[group])*.15)
    return scores
def spoken_text(line):
    """A trailing visual direction need not be read by the presenter."""
    parts=re.split(r'(?:画面|配镜)\s*[：:]',line,maxsplit=1)
    voice=parts[0].strip(' ，,、。')
    return voice if voice else line

def full_action(query):
    return bool(re.search(r'先.{1,25}(?:再|然后|接着)|.+(?:随后|再接着|然后|之后再).+|全程|完整(?:动作|过程|演示|展示|地)|从头到尾|不要剪断|不剪',query))

def selection(x,r,a,b):
    """Recheck timestamped evidence after any manual or automatic trim."""
    item=dict(public(x),start=a,end=b,line=str(r.get('line',''))[:1000])
    review=bool(r.get('reviewNeeded') or x.get('reviewNeeded') or x.get('_queues',set())&{'conflict','weak'})
    if x.get('badgeEvidence'):
        item['badgeEvidence']=[e for e in x['badgeEvidence'] if a<=e['t']<b]
        if x.get('sku') and not item['badgeEvidence'] and x.get('source')!='人工确认':
            item.update(sku='',source='所选区间不含型号证据，需复核')
            review=True
    if x.get('frames') and not any(a<=f['t']<b for f in x['frames']):review=True
    item['reviewNeeded']=review
    return item

def split_assets(cards):
    gs=collections.defaultdict(list)
    for c in cards:gs[c['sha']].append(c)
    return gs
def suggest(cards):
    prods=[(r['name'],json.loads(r['refs'])) for r in rows('select * from products where refs!="[]"')]
    if not prods:return
    for x in cards:
        if x['sku']:continue
        v,_=get_features(x['sha'])
        best=.78
        for name,refs in prods:
            positive=[r['vec'] for r in refs if '反例' not in r['kind']]
            negative=[r['vec'] for r in refs if '反例' in r['kind']]
            if not positive:continue
            q=v[x['_idx']]
            sim=float((q@unit(np.array(positive)).T).max())
            if sim>best and (not negative or sim>float((q@unit(np.array(negative)).T).max())+.04):
                x['source']='待确认 · 外观近似 '+name;x['reason']+=' · 参考图近似 '+name;best=sim
class Search:
    def __init__(self,scope=None,excluded=False):
        self.cs=active(scope,excluded);self.products=[p['name'] for p in product_refs()]
        self.by={x['id']:x for x in self.cs}
        self.facets={k:sorted({x[k] for x in self.cs if x.get(k)},reverse=k in ('date','importDate')) for k in ('place','shot','angle','color','lighting','movement','folder','date','importDate','sku','blank')}
        self.facets['role']=[r for r in ROLE_ORDER if any(r in (x.get('roles') or ()) for x in self.cs)]
    def find(self,q='',ref='',mode='mix',sort='best',**params):
        import library_rules
        q=(q or '').strip()[:400].lower()
        syn_terms,syn_hits=library_rules.expand_query(q)
        self.last_expanded=syn_hits
        q_eff=('，'.join(syn_terms)+'，'+q) if syn_terms else q
        pos,neg,need,ban=parse(q_eff,self.products)
        labels=sorted(pos|need)+['排除'+c for c in sorted(neg|ban)]
        raw_label=re.compile(r'sun\s*view[\s_-]*ar',re.I)
        literal=bool(raw_label.search(q)) and not need
        exclude_literal=bool(re.search(r'(?:不要|别用|去掉|排除|不带|不含)[^,，。；]*sun\s*view[\s_-]*ar',q))
        words=grams(q_eff)
        minsec=float(params.get('minSeconds') or 0);avoid=int(params.get('avoidDays') or 0)
        cutoff=(dt.datetime.now()-dt.timedelta(days=max(0,avoid))).isoformat()
        hit=[];text_tracks=q.startswith(('口播:','口播：','转写:','转写：','文字:','文字：','ocr:'))
        keyword=re.split('[:：]',q,maxsplit=1)[-1].strip() if text_tracks else ''
        exact_name=bool(q and re.search(r'(?:\d{4,}|\.(?:mp4|mov|jpg))',q) and not labels)
        semantic=bool(q and not ref and not text_tracks and not exact_name and not need and not literal and len(q)>=5)
        # Direct image comparison is especially useful with descriptions longer
        # than the small controlled vocabulary. Metadata filters are never relaxed.
        vector_q=re.split('排除|不要|去掉|别带|不包括|不含|不出现|别用|不带|不需要',q)[0].strip('， ,')
        cross=fusion.lookup(self,text=vector_q) if semantic and vector_q else {}
        event=director._event(vector_q) if cross else ''
        required=pos&{'竖屏','横屏','车内','户外','骑行','黑底','白底','桌面','俯拍','特写','近景','海边','支架','手机壳'}
        if cross and not re.search('全程|必须|严格|只要|务必|不能|仅限',q):
            # Generic scene terms can be invitations to retrieve a nearby look.
            # Explicit filters and product exclusions always apply.
            required-= {'俯拍','近景','特写','桌面','黑底','白底'}
        if '骑行' in required:required.discard('户外')
        if re.search('手机桌面|系统桌面|主桌面|桌面图标|桌面壁纸',q):required.discard('桌面')
        if '车内' in required:required.discard('户外')
        if '黑底' in required or '白底' in required:required.discard('桌面')
        if '骑行' in required and not re.search('自行车|骑行|单车|脚踏车|山地车',q):required.discard('骑行')
        if re.search('全程|必须|严格|只要|务必',q):required|=pos-{'手持','点击','屏幕','亮屏解锁','左右','转动'}
        if '滴水' in pos and ('黑屏' in pos or '亮屏' in pos):
            required|=pos&{'滴水','黑屏','亮屏'}
        if len(pos)==1 or re.search('不取框|不要取框|不拆框|单独撕膜',q):required|=pos&{'取框','撕膜','双机','单机','滴水','黑屏'}
        if re.search('展开|打开|撑开',q) and '支架' in pos:required.add('展开')
        for x in self.cs:
            if x['exclude']!=bool(params.get('exclude')):continue
            if params.get('reviewQueue') and params['reviewQueue'] not in x['_queues']:continue
            if x['duration']<float(params.get('minDuration') or 0) or x['duration']>float(params.get('maxDuration') or 'inf'):continue
            if params.get('asset') and x['sha']!=params['asset']:continue
            if params.get('favorite') and not x['favorite']:continue
            if any(params.get(k) and params[k]!=x[k] for k in self.facets if k not in ('date','importDate','role')):continue
            if params.get('role') and params['role'] not in (x.get('roles') or ()):continue
            if params.get('date') and not str(x.get('date') or '').startswith(str(params['date'])):continue
            if params.get('dateFrom') and str(x.get('date') or '')<str(params['dateFrom']):continue
            if params.get('dateTo') and str(x.get('date') or '')>str(params['dateTo']):continue
            if params.get('importDate') and not str(x.get('importDate') or '').startswith(str(params['importDate'])):continue
            if params.get('importDateFrom') and str(x.get('importDate') or '')<str(params['importDateFrom']):continue
            if params.get('importDateTo') and str(x.get('importDate') or '')>str(params['importDateTo']):continue
            if x['end']-x['start']<minsec:continue
            if x['useCount'] and (params.get('unused') or (avoid and x['lastUsed']>=cutoff)):continue
            aspect=params.get('aspect','')
            if aspect=='9:16' and abs(x['width']/x['height']-9/16)>.002:continue
            if aspect=='竖屏' and x['width']>=x['height'] or aspect=='横屏' and x['width']<=x['height'] or aspect=='安全裁切' and not x['safeCrop']:continue
            if text_tracks:
                text=x['transcript'] if q.startswith(('口播','转写')) else x['ocr']
                if not keyword or keyword not in text.lower():continue
                why='转写命中' if q.startswith(('口播','转写')) else '画面文字命中'
                relevance=1
            elif exact_name:
                if q not in x['file'].lower() and not x['date'].startswith(q):continue
                why='原片名称或日期';relevance=1
            else:
                if literal and bool(raw_label.search(x['ocr']))==exclude_literal:continue
                cats=terms(x)
                if need and x['sku'] not in need or x['sku'] in ban or neg&cats:continue
                cross_score=cross.get(x['id'])
                if not required<=cats:continue
                if '滴水' in pos and '黑屏' in pos and not '亮屏' in pos and '亮屏' in cats:continue
                if not pos<=cats and not cross_score and not (syn_terms and bool(pos&cats)):continue
                body=x['_visual']
                relevance=len(words & grams(body))/max(1,len(words))
                if not literal and not labels and q and q not in body and relevance<(.2 if syn_terms else .4) and not cross_score:continue
                why='、'.join(labels) or x['reason']
                if q:relevance+=.5*len(pos&features(x['action']))+.3*(q in body)
                if '后' in q and pos and not cross_score and not x.get('_manual'):
                    a,_,b=q.partition('后')
                    if features(a)-features(b) and features(b)-features(a) and not re.search('后|随后|再|先|变|从|至|到',x['action']+x['description']):continue
            row=dict(x);row['_rank']=x['_score']*.04+relevance*4+(0 if x['best'] else -3)+(.5 if x['corrected'] else 0)
            row['reason']=why+(' · '+x['recommendation'] if x.get('recommendation') else '')
            if not text_tracks and not exact_name and x.get('_manual') and pos and pos<=cats and not cross:row['_rank']+=6
            if cross and x['id'] in cross:
                score,vision,textscore=cross[x['id']]
                explicit=bool(pos) and pos<=cats
                # The score combines cosine similarities. It is not a probability.
                evidence=len(pos&cats)/max(1,len(pos))
                if score<.385 and not explicit:continue
                if score<.37 and not (x['corrected'] or q in body or explicit):continue
                unique_words=len(words&grams(body))/max(1,len(words))
                row['_rank']=100*score+2.4*evidence+2.6*unique_words+.025*x['_score']+22*int(x['corrected'] and explicit)+2.5*len(pos&features(x['action']))
                # Ground the verb locally, rather than letting the scene
                # caption repeated on every interval provide the verb.
                if event:
                    rule=director.EVENTS[event].evidence
                    direct=bool(re.search(rule,x['action']))
                    visible=bool(re.search(rule,x['description'].split(' · ')[-1]))
                    row['_rank']+=2.6*direct+1.4*visible
                    if not (direct or visible) and re.search(r'无动作|静止|待确认|无变化|无操作',x['action']):row['_rank']-=3.5
                cues=self.frameindex.cues.get(x['id'],{})
                if cues:
                    row['_traits']=cues
                    row['_rank']+=min(12.,sum(10*val for val in cues.values()))
                if x['end']-x['start']<.49:row['_rank']-=8
                row['_timeScore']=self.frameindex.boost.get(x['id'],0.)
                row['_rank']+=80*row['_timeScore']
                row['_similarity']=score
                # A query can find visual suggestions without authorising an
                # automatic selection. Demand action-specific or strong visual evidence.
                specific=pos-{'手持','屏幕','单机','双机','对比','左右','上下','亮屏','黑屏','特写','近景','俯拍','竖屏','横屏','车内','户外','绿色','蓝色','白色','黑色','粉色','橙色','红色','桌面','骑行'}
                important=pos&{'磁吸','充电','水下','支架','展开','关闭','手机壳'}
                row['_auto']=(not (important-cats)) and (
                    (explicit and x['corrected']) or
                    (score>=.475 and bool(specific & cats) and (textscore>.38 or unique_words>=.14)) or
                    (score>=.56 and textscore>.38 and (bool(words&grams(body)) or score>.63)) or
                    (not specific and score>.49 and unique_words>=.16))
                # A case visible beside a phone is not an installation. For
                # requested product operations, insist on observable change.
                if '手机壳' in pos and '安装' in pos and not re.search('装入.{0,3}壳|套上.{0,4}壳|装上.{0,4}壳|扣上.{0,4}壳|安装手机壳|装壳|套壳|装进.{0,4}壳',body):
                    row['_auto']=False
                if '擦拭' in pos and pos&{'红色','白色','蓝色','黑色','粉色','绿色'} and not (pos&{'红色','白色','蓝色','黑色','粉色','绿色'})<=cats:
                    row['_auto']=False
                if '滴水' in pos and '滴水' not in cats:row['_auto']=False
                if re.search('先.+再|随后|之后|然后',q) and not re.search('先|再|后|转|从|到|变|至',x['action']+x['description']):row['_auto']=False
                row['reviewNeeded']=bool(x.get('reviewNeeded')) or not explicit or (score<.5 and not x.get('_manual'))
                row['_peak']=self.frameindex.peaks.get(x['id'],'')
                row['reason']=('图文相似，需核对细节' if row['reviewNeeded'] else '画面与标签命中')+(' · '+'、'.join(sorted(pos&cats)) if pos&cats else '')+(' · '+x['recommendation'] if x.get('recommendation') else '')
            hit.append(row)
        if ref and hit:
            img=decode_image(ref);scores=image_scores(hit,img,mode)
            cross_img=fusion.lookup(self,image=img)
            from reference_rank import integrate
            scores=integrate(hit,img,mode,scores,cross_img)
            hit=[x for x in hit if x['id'] in scores]
            for r in hit:
                r['_rank']=scores[r['id']];r['reason']=dict(mix='综合画面',scene='场景特征',object='主体外观',light='光线分布',layout='画面构图',color='色彩分布').get(mode,'画面')+'相似 · 不确认型号'
        if cross and hit:
            cutoff=max(x['_rank'] for x in hit)-(20 if params.get('_speech') else 15)
            hit=[x for x in hit if x['_rank']>=cutoff or x.get('corrected') and not x.get('reviewNeeded')]
        if q and hit and not ref and not text_tracks and not exact_name and not cross:
            try:
                from vectors import rerank
                rerank(q,hit)
            except (ImportError,RuntimeError,ValueError,OSError):pass
        key=(lambda x:x['_rank']) if ref else {'duration':lambda x:x['end']-x['start'],'date':lambda x:x['date'],'importDate':lambda x:x.get('created') or x.get('importDate',''),'quality':lambda x:x['quality']}.get(sort,lambda x:x['_rank'])
        hit.sort(key=key,reverse=True)
        if sort=='best' and not params.get('asset') and q and cross and not ref:
            # A clip with several different actions may supply a second hit,
            # but repeated views of the same moment never crowd out alternatives.
            count=collections.Counter()
            for x in hit:
                x['_rank']-=2*count[x['sha']]
                count[x['sha']]+=1
            hit.sort(key=key,reverse=True)
            if not params.get('_speech') and not params.get('reviewQueue') and not full_action(q):
                from timeline import visual_window
                for x in hit:
                    if not x.get('_peak'):continue
                    lo,hi=visual_window(x,q,self.frameindex.profile)
                    if hi-lo<minsec or (lo,hi)==(x['start'],x['end']):continue
                    frames=[f for f in x['frames'] if lo<=f['t']<hi]
                    if not any(f['url']==x['_peak'] for f in frames):continue
                    x.update(indexStart=x['start'],indexEnd=x['end'],start=lo,end=hi,
                             thumb=x['_peak'],frames=frames,reviewNeeded=True)
                    x['reason']+=' · 已定位到相邻匹配帧，请核对动作边界'
        elif sort=='best' and not params.get('asset'):
            unique=[];more=[];seen=set()
            for x in hit:
                k=x['sha']
                (more if k in seen else unique).append(x);seen.add(k)
            if not q and not ref:
                groups=collections.defaultdict(list)
                for x in unique:
                    groups[x['place']].append(x)
                unique=[x for i in range(len(unique)) for g in groups.values() for x in g[i:i+1]]
            hit=unique+more
        return hit,labels
    def search(self,limit=60,offset=0,**kw):
        matches,labels=self.find(**kw)
        offset=max(0,int(offset));portion=matches[offset:offset+min(600,max(1,int(limit)))]
        suggest(portion)
        return dict(total=len(matches),clips=list(map(public,portion)),facets=self.facets,conditions=labels,expanded=getattr(self,'last_expanded',{}))
    def validate(self,items,rehash=True):
        seen=set();ret=[]
        for r in items:
            x=self.by.get(r['id'])
            if not x or x['exclude']:raise ValueError('所选镜头已被排除、待复核、失联或重新分段，请重新选择')
            a,b=float(r.get('start',x['start'])),float(r.get('end',x['end']))
            if not x['start']-.001<=a<b<=x['end']+.001 or b-a<.049999:raise ValueError('区间必须在可用镜头范围内')
            if rehash and x['sha'] not in seen:
                p=good(x['sha'])
                if p!=x['path'] or sha256(p)!=x['sha']:raise ValueError('文件指纹变化，已停止导出')
                seen.add(x['sha'])
            ret.append(selection(x,r,max(a,x['start']),min(b,x['end'])))
        return ret
    def match(self,script,avoidDays=0,locked=None,audio='',language='auto',**opts):
        lines=[p.strip() for p in re.split(r'[。！？!?；;\r\n]+|(?<!\d)\.(?:\s+|$)',script) if p.strip()]
        if len(lines)>350:raise ValueError('一次最多匹配 350 句')
        voices=list(map(spoken_text,lines))
        measured=align(voices,audio,language,opts.get('voiceTiming')) if audio else {}
        filters={k:v for k,v in opts.items() if k in ('date','sku','unused','aspect','place')}
        @functools.lru_cache(48)
        def probe(text):
            hits,labels=self.find(text,avoidDays=avoidDays,_speech=True,**filters)
            return hits[:120],labels
        fixed=collections.defaultdict(list)
        for r in locked or []:
            if r.get('id') in self.by:
                at=r.get('index')
                if at is not None and (type(at)!=int or not 0<=at<len(lines) or lines[at]!=r.get('line')):continue
                try:
                    saved=self.validate([r],False)[0]
                    fixed[at if at is not None else r['line']].append(saved)
                except (KeyError,ValueError):continue
        used={x['id'] for pool in fixed.values() for x in pool}|set(opts.get('excludeIds') or []);seen=set();out=[];missing=[];cursor=0
        for i,line in enumerate(lines):
            voice=voices[i]
            start,end=measured.get(i,(cursor,cursor+max(.8,(len(re.findall('[\u4e00-\u9fff]',voice))/4.6+len(re.findall('[a-zA-Z0-9]+',voice))/2.7))))
            if i in measured:
                if i==0:start=0
                if i+1 in measured and measured[i+1][0]>start:end=measured[i+1][0]
            length=round(end-start,3);cursor=end
            query=re.sub(r'^.*?(?:画面|配镜)\s*[：:]','',line).strip()
            if re.search('[a-zA-Z]',query):
                from studio_smart import _query
                query=_query(query)
            fixed_clip=fixed[i].pop(0) if fixed[i] else fixed[line].pop(0) if fixed[line] else None
            prev=out[-1]['clip'] if out else None
            context=lines[max(i-2,0):i]
            positive,neg,need,ban=parse(query,self.products)
            candidates=[];required=[]
            unassigned=bool(re.search(r'sun\s*view[\s_-]*ar',query,re.I)) and not any('sunview' in k.lower().replace(' ','') for k in need)
            for j,phrase in enumerate([] if unassigned else director.queries(query,context)):
                if j and (need or ban or neg or re.search('务必|必须|全程|严格|只要',query)):break
                found,labels=probe(phrase)
                if not j:required=labels
                for c in found:
                    if c['id'] in used or c['action'] in ('','未知','待确认','无动作') or 'conflict' in c['_queues']:continue
                    if not any(c['start']<=f['t']<c['end'] for f in c['frames']):continue
                    if c['quality']<45 or c['end']-c['start']<.49:continue
                    if c['sku'] in ban or need and c['sku'] not in need or neg&terms(c):continue
                    candidates.append(dict(c,_query=phrase,_order=j))
            pool=director.rank(query,candidates,prev,context)
            pick=fixed_clip or (pool[0] if pool else None)
            if pick:
                full=dict(self.by[pick['id']],reviewNeeded=bool(pick.get('reviewNeeded')));used.add(full['id']);seen.add(full['sha'])
                a=pick['start'];b=pick['end'];why='保留锁定区间' if fixed_clip else pick['reason']
                if fixed_clip and (full['reviewNeeded'] or need and full['sku'] not in need or full['sku'] in ban or unassigned or neg&terms(full)):
                    full['reviewNeeded']=True
                    why+=' · 请复核当前条件及画面证据'
                preserve=full_action(query)
                if not fixed_clip and not preserve:
                    from timeline import focus
                    a,b=focus(pick,query)
                    if (a,b)!=(pick['start'],pick['end']):why+=' · 已按动作变化裁切'
                if not fixed_clip and preserve and b-a>length+.05:
                    why+=' · 保留连续动作，请复核配音时长'
                    full['reviewNeeded']=True
                if not fixed_clip and not preserve and b-a>length+.05:
                    peak=next((f['t'] for f in pick['frames'] if f['url']==pick.get('_peak')),None)
                    center=peak if peak is not None and not pick.get('_manual') else (a+b)/2
                    a,b=crop_with_evidence(pick,a,b,length,center)
                    if pick.get('sku') and pick.get('badgeEvidence') and not any(a<=e['t']<b for e in pick['badgeEvidence']):
                        full['reviewNeeded']=True;why+=' · 所选区间缺少印字证据'
                if not any(a<=f['t']<b for f in full['frames']):
                    full['reviewNeeded']=True;why+=' · 裁后无采样帧，需核对画面'
                if b-a<length-.05:why+=f' · 还缺 {length-b+a:.1f} 秒'
            else:
                full=None;a=b=0;why='补拍「'+('、'.join(required) or line)+'」，建议至少 '+str(round(length,1))+' 秒';missing.append(line)
            out.append(dict(line=line,clip=public(full),start=a,end=b,seconds=length,alternatives=[public(c) for c in pool if c['id'] not in used][:3],locked=bool(fixed_clip),reason=why,missing='' if pick else why,audioStart=round(start,3),audioEnd=round(end,3),measured=i in measured))
        return dict(rows=out,unmatched=missing)
def crop_with_evidence(pick,a,b,length,center):
    length=min(b-a,max(.05,length))
    lo,hi=a,b-length
    proof=[f['t'] for f in pick.get('badgeEvidence',[]) if a<=f['t']<b] if pick.get('sku') and pick.get('source')!='人工确认' else []
    if not proof:
        points=[f['t'] for f in pick.get('frames',[]) if a<=f['t']<b]
        target=max(lo,min(hi,center-length/2))
        if not any(target<=t<target+length for t in points):proof=points
    if proof:
        t=min(proof,key=lambda s:abs(s-center))
        lo=max(lo,min(hi,t-length+.002))
        hi=max(lo,min(hi,t))
    a=round(max(lo,min(hi,center-length/2)),3)
    return a,min(b,round(a+length,3))
def voice_transcript(audio,language='auto'):
    language=engine.asr_language(language)
    f=Path(audio).expanduser().resolve(strict=True)
    if f.suffix.lower() not in engine.AUDIO:raise ValueError('请选择本机配音文件')
    stamp=ident(f)
    import studio_words
    key=sha256(f);cache=DATA/'jobs'/(key+'-'+studio_words.version()+'-'+language+'.transcript')
    if cache.is_file() and not cache.is_symlink():return json.loads(cache.read_text())
    spans=engine.transcribe(f,language=language)
    if stamp!=ident(f):raise ValueError('配音已变化，请重新选择')
    tmp=cache.with_name(uid()+'.tmp')
    try:
        tmp.write_text(dump(spans));tmp.replace(cache)
    finally:tmp.unlink(missing_ok=True)
    return spans
def _synthesis_spans(audio,timing):
    # This optional project hint must belong to the same registered audio.
    # It never replaces the independent voice-transcription cache.
    if not isinstance(timing,dict):return []
    sha=timing.get('sha')
    spans=timing.get('segments')
    if not isinstance(sha,str) or not re.fullmatch('[0-9a-f]{64}',sha):return []
    if not isinstance(spans,list) or not 1<=len(spans)<=10:return []
    doc=DATA/'studio'/'sounds'/(sha+'.json')
    if not doc.is_file() or doc.is_symlink():return []
    try:
        sound=json.loads(doc.read_text())
        if sound.get('path')!=audio or sound.get('sha')!=sha:return []
        end=0.
        for row in spans:
            if not isinstance(row,dict) or not isinstance(row.get('text'),str) or not 0<len(row['text'])<=1200:return []
            a,b=row.get('start'),row.get('end')
            if type(a) not in (int,float) or type(b) not in (int,float):return []
            if not end<=a<b<=900 or abs(a-end-(.12 if end else 0))>.001:return []
            end=b
        if abs(end-sound['duration'])>.002:return []
    except (OSError,ValueError,KeyError,TypeError,AttributeError):
        return []
    if not Path(audio).is_file() or sha256(audio)!=sha:raise ValueError('合成配音已变化或失联，请更换配音或重新生成')
    return spans

def align(lines,audio,language='auto',timing=None):
    norm=lambda x:re.sub('[^a-z0-9\u4e00-\u9fff]','',x.lower())
    # Exact paragraph boundaries apply only while the spoken script agrees.
    # A changed script or multi-sentence take uses the normal audio aligner.
    spans=_synthesis_spans(audio,timing)
    if spans and len(lines)==len(spans) and all(norm(l) and norm(l)==norm(s['text']) for l,s in zip(lines,spans)):
        return {i:(v['start'],v['end']) for i,v in enumerate(spans)}
    spans=voice_transcript(audio,language)
    letters=[];times=[]
    for v in spans:
        txt=norm(v['text'])
        for i,ch in enumerate(txt):
            letters.append(ch);times.append((v['start']+(v['end']-v['start'])*i/len(txt),v['start']+(v['end']-v['start'])*(i+1)/len(txt)))
    if not letters:raise ValueError('没有识别到配音，请检查音频或改用估时')
    normed=list(map(norm,lines));mapping={}
    matcher=difflib.SequenceMatcher(None,''.join(normed),''.join(letters),autojunk=False)
    for a,b,n in matcher.get_matching_blocks():
        for i in range(n):mapping[a+i]=times[b+i]
    out={};a=0
    for i,l in enumerate(normed):
        pts=[mapping[j] for j in range(a,a+len(l)) if j in mapping];a+=len(l)
        if pts and len(pts)>=len(l)*.5:out[i]=(pts[0][0],pts[-1][1])
    return out
