"""Team-configurable ShotAtlas library rules:
- Shot-size normalization (cleans v1.0 dirty headers like '景别' and verbose phrases)
- Folder-path auto-tagging rules (extracts shop/channel, shooter, bg, purpose, SKU, tags)
- Editable synonym dictionary for internal short-video slang
- Product × content-role coverage gap analysis
"""
import json, re, collections
from pathlib import Path
from storage import settings, pref, dump

SHOT_ENUMS = ('特写', '近景', '中景', '全景', '远景')

def normalize_shot(value):
    s = str(value or '').strip()
    if not s or s in ('景别', '未知', '无', '-', '—'):
        return ''
    if re.search(r'大特写|特写|微距', s):
        return '特写'
    if re.search(r'中近景|近景', s):
        return '近景'
    if re.search(r'中景|中远景', s):
        return '中景'
    if re.search(r'全景', s):
        return '全景'
    if re.search(r'远景|大远景', s):
        return '远景'
    return ''

DEFAULT_FOLDER_RULES = [
    {'match': r'(?<![a-z])ar(?![a-z])|抗反光|ar膜', 'sku': '无界 AR', 'tags': ['卖点'], 'note': 'AR 系列'},
    {'match': r'(?<![a-z])hd(?![a-z])|hd膜|无界hd', 'sku': '无界 HD', 'tags': ['卖点'], 'note': 'HD 系列'},
    {'match': r'鹰眼|镜头膜', 'sku': '鹰眼镜头膜', 'tags': ['细节特写'], 'note': '镜头膜系列'},
    {'match': r'ostand|支点壳|支架壳', 'sku': 'Ostand 支点壳', 'tags': ['卖点'], 'note': '支点壳系列'},
    {'match': r'二店|一店|三店|旗舰店|tiktok|抖音|小红书|视频号|亚马逊', 'tags': [], 'field': 'channel', 'note': '店铺/渠道'},
    {'match': r'养号|投流|种草|测评|混剪', 'tags': [], 'field': 'purpose', 'note': '用途'},
    {'match': r'hook|开箱流程|痛点|摔手机|劣质膜|破碎|气泡严重|模糊不清', 'tags': ['钩子/Hook'], 'note': '开场钩子'},
    {'match': r'对比|对照|普通手机膜|水凝膜|陶瓷薄膜|钢化玻璃膜', 'tags': ['对比测评'], 'note': '对比测评'},
    {'match': r'全家福|两件装|双膜展示|开箱|logo展示|包装', 'tags': ['包装展示'], 'note': '包装/套装'},
    {'match': r'贴膜|安装', 'tags': ['安装展示'], 'note': '安装流程'},
    {'match': r'防刮|抗刮|顺滑|防指纹|防水|坚固|高清|抗反光|卖点', 'tags': ['卖点'], 'note': '核心卖点'},
    {'match': r'桌搭|户外|车内|骑行', 'tags': ['场景展示'], 'note': '使用场景'},
    {'match': r'(?:^|[\s）)])黑(?:$|[/_\s])', 'tags': ['黑底'], 'note': '黑色背景'},
    {'match': r'(?:^|[\s）)])白(?:$|[/_\s])', 'tags': ['白底'], 'note': '白色背景'},
]

DEFAULT_SYNONYMS = {
    '秒贴': ['贴膜', '贴合', '安装', '无尘仓'],
    '膜仓': ['无尘仓', '安装框', '安装器', '贴膜器'],
    '神器': ['安装器', '贴膜器', '定位框'],
    '裸机感': ['无黑边', '超薄', '高清', '贴合'],
    '摔不碎': ['防摔', '跌落', '摔落', '抗冲击'],
    '防刮花': ['防刮', '抗刮', '刮擦', '钥匙'],
    '丝滑': ['顺滑', '滑动', '滑屏'],
    '不进灰': ['无尘仓', '除尘', '贴膜'],
    '刺眼': ['强光', '反光', '眩光'],
    '支点': ['支架', 'Ostand', '展开'],
    '磁吸环': ['磁吸', '支架', '展开'],
    '劣质膜': ['普通手机膜', '反光对比', '对比', '水凝膜'],
    '痛点': ['反光', '破碎', '气泡', '模糊', '劣质膜'],
    '开头': ['钩子', '跌落', '刮擦', '撕膜', '反光对比'],
    '透亮': ['高清', '抗反光', '无黑边'],
    '防水测试': ['滴水', '水珠', '防水'],
}

def _safe_load_pref(key, default):
    raw = settings(key, '')
    if not raw:
        return default
    try:
        val = json.loads(raw)
        return val if type(val) is type(default) else default
    except (ValueError, TypeError):
        return default

def load_folder_rules():
    return _safe_load_pref('folder_rules', DEFAULT_FOLDER_RULES)

def save_folder_rules(rules):
    if not isinstance(rules, list) or len(rules) > 80:
        raise ValueError('规则列表格式无效或超过 80 条')
    clean = []
    for r in rules:
        if not isinstance(r, dict):
            continue
        pat = str(r.get('match') or '').strip()[:160]
        if not pat:
            continue
        try:
            re.compile(pat, re.I)
        except re.error as e:
            raise ValueError(f'正则表达式无效：{pat} ({e})')
        tags = [str(t).strip()[:30] for t in (r.get('tags') or []) if str(t).strip()][:12]
        item = {'match': pat, 'tags': list(dict.fromkeys(tags)), 'note': str(r.get('note') or '').strip()[:40]}
        if r.get('sku'):
            item['sku'] = str(r['sku']).strip()[:60]
        if r.get('field') in ('channel', 'purpose'):
            item['field'] = r['field']
        clean.append(item)
    pref('folder_rules', dump(clean))
    return clean

def load_synonyms():
    return _safe_load_pref('synonyms', DEFAULT_SYNONYMS)

def save_synonyms(mapping):
    if not isinstance(mapping, dict) or len(mapping) > 120:
        raise ValueError('同义词表格式无效或超过 120 组')
    clean = {}
    for k, v in mapping.items():
        key = str(k).strip()[:30]
        if not key:
            continue
        if isinstance(v, str):
            vals = [x.strip() for x in re.split(r'[，,、;\s]+', v) if x.strip()]
        elif isinstance(v, list):
            vals = [str(x).strip()[:30] for x in v if str(x).strip()]
        else:
            continue
        if vals:
            clean[key] = list(dict.fromkeys(vals))[:12]
    pref('synonyms', dump(clean))
    return clean

def parse_path_meta(path, rules=None):
    """Extract structured business tags/hints from the last 2 folder segments + filename."""
    p = Path(str(path or ''))
    # Focus on parent folder, grandparent folder, and stem so generic /Users/name paths never trigger false matches.
    parts = [p.parent.parent.name, p.parent.name, p.stem]
    scope = ' / '.join(x for x in parts if x and x not in ('/', 'Desktop', 'Downloads', 'Documents', '拍摄素材'))
    if not scope:
        return {'tags': [], 'sku': '', 'channel': '', 'shooter': '', 'purpose': ''}
    active_rules = rules if rules is not None else load_folder_rules()
    tags = []
    sku = ''
    channel = ''
    purpose = ''
    shooter = ''
    # Extract shooter identifiers in Chinese or ASCII parentheses.
    m_paren = re.search(r'[（(]([a-zA-Z0-9_-]{2,20})[）)]', scope)
    if m_paren:
        cand = m_paren.group(1)
        if not re.search(r'^\d+$', cand):
            shooter = cand
            tags.append('拍摄:' + cand)
    for rule in active_rules:
        pat = rule.get('match', '')
        if not pat:
            continue
        try:
            m = re.search(pat, scope, re.I)
        except re.error:
            continue
        if not m:
            continue
        if rule.get('sku') and not sku:
            sku = rule['sku']
        if rule.get('field') == 'channel' and not channel:
            channel = m.group(0).strip()
            tags.append(channel)
        elif rule.get('field') == 'purpose' and not purpose:
            purpose = m.group(0).strip()
            tags.append(purpose)
        for t in rule.get('tags') or []:
            tags.append(t)
    return {
        'tags': list(dict.fromkeys(tags)),
        'sku': sku,
        'channel': channel,
        'shooter': shooter,
        'purpose': purpose,
    }

def expand_query(q, synonyms=None):
    """Return (expanded_terms, hit_aliases) without mutating literal OCR/voice queries."""
    text = str(q or '').strip()
    if not text or re.match(r'^(口播|转写|文字|ocr)\s*[:：]', text, re.I):
        return [], {}
    mapping = synonyms if synonyms is not None else load_synonyms()
    low = re.split(r'(?:不要|不需要|去掉|排除|别用|别带|不包括|不含|没有|不出现|不带)', text.lower(), maxsplit=1)[0]
    hits = {}
    expanded = []
    for alias, targets in mapping.items():
        if alias.lower() in low:
            hits[alias] = targets
            expanded.extend(targets)
    return list(dict.fromkeys(expanded)), hits

def gap_report(clips, products, roles, threshold=3):
    """Build Product × Role coverage matrix and list thin/missing shooting needs."""
    matrix = {}
    samples = collections.defaultdict(list)
    for p in products:
        matrix[p] = {r: 0 for r in roles}
    unassigned = {r: 0 for r in roles}
    for c in clips:
        sku = c.get('sku') or ''
        c_roles = c.get('roles') or []
        for r in c_roles:
            if sku in matrix:
                matrix[sku][r] += 1
                if len(samples[(sku, r)]) < 2 and c.get('file'):
                    samples[(sku, r)].append(c['file'])
            else:
                unassigned[r] += 1
    gaps = []
    for p in products:
        for r in roles:
            n = matrix[p][r]
            if n < threshold:
                gaps.append({
                    'sku': p,
                    'role': r,
                    'count': n,
                    'shortBy': threshold - n,
                    'refs': samples[(p, r)],
                })
    gaps.sort(key=lambda g: (g['count'], g['sku']))
    return {
        'products': list(products),
        'roles': list(roles),
        'threshold': threshold,
        'matrix': matrix,
        'unassigned': unassigned,
        'gaps': gaps,
    }
