"""Offline term hints and conservative, time-preserving script alignment."""
from pathlib import Path
from functools import lru_cache
import hashlib, json, re, unicodedata, difflib, os, threading, uuid

FILE = Path(os.getenv("SHOTATLAS_DATA",Path(__file__).resolve().parent/"data"))/"studio"/"vocabulary.json"
LOCK = threading.RLock()
DEFAULT = """TORRAS = Toras | Torras | 图拉斯 | 圖拉斯
Ostand = O Stand | O-Stand
MagSafe = Mag Safe | Mag-Safe
iPhone = i Phone
Pro Max = ProMax
无界 AR = 無界AR | 无界AR
无界 HD = 無界HD | 无界HD
鹰眼镜头膜 = 鷹眼鏡頭膜
支点壳 = 支點殼
钢化膜 = 鋼化膜
手机壳 = 手機殼
镜头膜 = 鏡頭膜
支架
横屏 = 橫屏"""
WORD = re.compile(r"[\w .+#()&'’/-]{1,48}")
def parse(raw):
    if not isinstance(raw,str) or len(raw)>12000:raise ValueError('词库最多 12000 字符')
    aliases,words={},[]
    for i,line in enumerate(raw.splitlines(),1):
        if not line.strip():continue
        value,sep,other=line.partition('=')
        word=value.strip()
        parts=[word]+([v.strip() for v in other.split('|')] if sep else [])
        for part in parts:
            if not WORD.fullmatch(part) or not any(c.isalnum() for c in part):
                raise ValueError(f'第 {i} 行格式错误，每个词限 48 字，用 = 和 | 分隔')
            norm=' '.join(part.lower().split())
            if norm in aliases and aliases[norm]!=word:raise ValueError(f'第 {i} 行的读法已对应另一个词')
            aliases[norm]=word
        words.append(word)
    if len(words)>200 or len(aliases)>600:raise ValueError('最多 200 个词、600 种写法')
    return words,aliases

def config():
    with LOCK:
        if FILE.is_symlink():raise ValueError('词库路径无效')
        return json.loads(FILE.read_text()) if FILE.is_file() else {'text':DEFAULT,'enabled':True}

def edit(p):
    with LOCK:
        if 'text' in p:
            parse(p['text'])
            tmp=FILE.with_name(uuid.uuid4().hex+'.tmp')
            FILE.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
            with tmp.open('x') as f:json.dump(dict(text=p['text'],enabled=p.get('enabled',True) is True),f,ensure_ascii=False)
            tmp.replace(FILE)
        cfg=config()
        return dict(cfg,default=DEFAULT,count=len(parse(cfg['text'])[0]))

def version():
    cfg=config()
    return 'v8-'+hashlib.sha256((cfg['text'] if cfg['enabled'] else '').encode()).hexdigest()[:16]

def _pattern(phrase):
    # Guard alphanumeric words without making adjacent Han characters into word boundaries.
    return (r'(?<![A-Za-z0-9])' if phrase[0].isascii() else '')+r'\s+'.join(map(re.escape,phrase.split()))+(r'(?![A-Za-z0-9])' if phrase[-1].isascii() else '')

@lru_cache(maxsize=6)
def _compile(raw):
    words,mapping=parse(raw)
    if not words:return '',lambda t,nearby='':t
    pattern=re.compile('|'.join(map(_pattern,sorted(mapping,key=len,reverse=True))),re.I)
    def fix(t, nearby=''):
        # Ambiguous names are normalized only in a product context.
        if 'TORRAS' in words and re.search(r'手机|手機|[膜壳殼]|iPhone|Ostand|MagSafe|(?:phone|screen|lens|stand|case|protector|charger)\b',t+' '+nearby,re.I):
            t=re.sub(r'(?<![a-z])(?:taurus|torress?|torris|toris|sorras|torus|[做洲圖图托]\s*r(?:uss?|as))(?![a-z])','TORRAS',t,flags=re.I)
            t=re.sub(r'图拉丝|圖拉絲|图拉思|圖拉思','TORRAS',t)
        if 'Ostand' in words and re.search(r'\bTORRAS\b|支架[殼壳]|手机[殼壳]|手機[殼壳]',t+' '+nearby,re.I):
            t=re.sub(r'(?<![a-z])(?:austin|o[ -]?stan[dt]?)\s*(?=[QRS]\s*[- ]?\d\b)','Ostand ',t,flags=re.I)
        if '支架' in words:
            t=t.replace('支架殼','支架壳')
        if 'iPhone' in words:
            t=re.sub(r'([膜壳殼套架][,，、\s]*)是配(?=\s*i\s*phone\s*1\d\b)',r'\1适配',t,flags=re.I)
            t=re.sub(r'(?i)(?<![a-z])i\s*phone\s*(1[0-9])\s*(pro\s*max|pro|plus|air|mini)?(?![a-z0-9])',
                     lambda m:'iPhone '+m[1]+({'pro':' Pro','promax':' Pro Max','air':' Air','plus':' Plus','mini':' mini'}.get((m[2] or '').lower().replace(' ',''),''))+(' ' if m[0].endswith(' ') else ''),t)
        return pattern.sub(lambda m:mapping.get(' '.join(m[0].lower().split()),m[0]),t)
    # No aliases or captions in the decoder prompt. No speculative model numbers.
    hint=', '.join(words[:24])[:128]+'.'
    return hint,fix

def vocabulary():
    cfg=config()
    return _compile(cfg['text'] if cfg['enabled'] else '')

def normalize(s):
    return ''.join(c for c in unicodedata.normalize('NFKC',s).lower() if c.isalnum())

def align(original,script):
    """Anchor characters across line boundaries. Keep timings and unrelated phrases intact."""
    if not isinstance(script,str) or not isinstance(original,list) or not 0<len(original)<=700 or any(type(s)!=str for s in original):
        raise ValueError('请选择待校对字幕和对应的定稿')
    if max(len(script),sum(map(len,original)))>14000:raise ValueError('每次校对请控制在 14000 字符内')
    src=list(map(normalize,original))
    ref=script.strip()
    chars=[(i,c) for i,x in enumerate(ref) for c in normalize(x)]
    a=''.join(src);b=''.join(c for _,c in chars)
    if not a or not b:raise ValueError('请填写有效的口播定稿')
    sm=difflib.SequenceMatcher(None,a,b,autojunk=False)
    if sm.quick_ratio()<.35 or sm.ratio()<.48:raise ValueError('定稿与字幕差异太大，请截取对应段落再试')
    # Map every caption boundary, assigning all punctuation once.
    m=[0]*(len(a)+1)
    for op,i,j,k,h in sm.get_opcodes():
        if j>i:
            for t in range(i,j+1):m[t]=round(k+(h-k)*(t-i)/(j-i))
    out=[];pos=0
    for i,s in enumerate(src):
        lo,hi=m[pos],m[pos+len(s)];pos+=len(s)
        st=chars[lo][0] if lo<len(b) else len(ref)
        en=chars[hi][0] if hi<len(b) else len(ref)
        if not lo:st=0
        value=' '.join(ref[st:en].split())
        ratio=difflib.SequenceMatcher(None,s,b[lo:hi],autojunk=False).ratio()
        usable=bool(value and ratio>=.5 and len(s)*1.65+2>=hi-lo and s and len(value)<=5000)
        number_change=re.findall(r'\d+',s)!=re.findall(r'\d+',b[lo:hi])
        out.append(dict(text=value if usable else original[i],check=not usable or number_change or ratio<.78,score=round(ratio,3)))
    return dict(rows=out,match=round(sm.ratio(),3))

