"""Parse the local vision model's scene summary without indexing its column titles."""
import re,functools,json
TITLE=re.compile('有辨识度的背景物|主体数量、颜色、材质和可见文字[|$]|^拍摄机位$|^景别$|^照明$|^场景$')
KEY=re.compile(r'(?:^|[|；;\n])\s*(环境和有辨识度的背景物|真实拍摄环境|场景|环境|背景物?|拍摄机位|机位|拍摄角度|角度|景别|照明|光线|主体[^|；;：:\n]{0,18}|颜色|材质|可见文字|道具)\s*[：:]')
TIMESTAMP=re.compile(r'^(?:\d+[.、] *)?[第帧 ]*\d+\s*(?:帧)?\s*[-~—–至到]+\s*[第帧 ]*\d+')
def placeholder(x):return bool(TITLE.search(x)) or x=='主体数量、颜色、材质和可见文字'
def parse_header(raw,fallback):
    fields=['']*5
    block=[]
    for text in raw.replace('｜','|').splitlines():
        line=text.strip(' \t|*#-')
        if not line or TIMESTAMP.match(line):continue
        if '有辨识度的背景物' in line and '|' in line and not re.search('：|:',line):continue
        vals=line.split('|',4)
        if len(vals)==5 and all(x.strip() for x in vals[:4]) and not any(placeholder(k.strip()) for k in vals[:4]):
            return [re.sub(r'^[^:：]{1,18}[：:]','',k.strip())[:175] for k in vals]
        block.append(line)
    text='\n'.join(block)
    keys=list(KEY.finditer(text))
    for j,m in enumerate(keys):
        tag=m[1]
        val=text[m.end():keys[j+1].start() if j+1<len(keys) else None].strip(' ，；;|\n')
        n=0 if re.search('场景|背景|环境',tag) else 1 if re.search('机位|角度',tag) else 2 if tag=='景别' else 3 if tag in ('光线','照明') else 4
        if val and val!='无' and not placeholder(val):fields[n]=(fields[n]+'，'+val).strip('，')[:175]
    if fields[0] or fields[4]:return fields
    if isinstance(fallback,list) and not any(placeholder(x) for x in fallback):return fallback[:5]
    return []
def normalize(block):
    header=parse_header(block.get('raw',''),block.get('header',[]))
    events=[e for e in block.get('events',[]) if not placeholder(e['action']) and not e['action'].startswith(('无动作发生|','动作名称','动作内容','动作描述'))]
    return dict(block,header=header,events=events)
@functools.lru_cache(maxsize=256)
def stored(path,stamp):
    return [(c['lo'],c['hi'],parse_header(c.get('raw',''),[])) for c in json.loads(path.read_text()).get('chunks',[])]
def repair(x,path,place):
    if x.get('_manual') or not (placeholder(x['shot']) or placeholder(x['action'])):return
    if not path.is_file():return
    t=(x['start']+x['end'])/2
    hdr=next((h for a,b,h in stored(path,path.stat().st_mtime_ns) if a<=t<b),[])
    env,angle,shot,lighting,objects=(hdr+['']*5)[:5]
    x['_old_caption']=' '.join([x['place'],x['shot'],x['action'],x['description'],*x['tags']])[:270]
    if placeholder(x['action']):x.update(action='待确认',description='')
    tail=[part for part in x['description'].split(' · ') if not placeholder(part) and '拍摄机位|景别' not in part]
    x.update(tags=list(dict.fromkeys(s for s in [env,objects,x['action']] if s)),description=' · '.join(dict.fromkeys(s for s in [env,objects,*tail] if s)),place=place(env+' '+angle,x['place']),shot=shot or '景别待定',angle=angle or '机位待定',lighting=lighting or '照明待定')
