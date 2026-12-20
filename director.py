"""Ground a spoken instruction in visible actions before choosing a shot.

No model or file access here. The search engine does candidate generation and
safety checks, and supplies the per-query rank, frame peak and visual score.
Context helps resolve ellipses, but cannot supply evidence for a new action.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
import math
import re


@dataclass(frozen=True)
class Event:
    intent: str
    evidence: str
    probes: tuple[str, ...]
    strict: bool = False


# Request language and descriptive caption language need not use the same verb.
# Probes are ordinary user-searchable terms. They only widen recall. In particular
# an object noun used as a probe never proves that the operation took place.
EVENTS = {
    '开盒': Event(r'开箱|开盒|拆封(?!条)|拆包|(?:打开|掀开|拆开).{0,7}[盒箱包]|[盒箱].{0,4}(?:开|掀)', r'开盒|开箱|揭盖|掀.{0,4}盖|打?开.{0,4}(?:盒|包装)|移开.{0,4}盖|拆封', ('开盒','包装'), True),
    '装壳': Event(r'(?:套|装|扣|安|放进).{0,7}(?:壳|手机套)|壳.{0,5}(?:装上|套上|扣上)|装壳', r'装壳|套壳|(?:扣|套|装|安|放入|压入|嵌入).{0,6}(?:壳|手机套)|壳.{0,4}(?:扣合|装入|套上)', ('手机壳','安装'), True),
    '取壳': Event(r'(?:取下|脱下|去掉|拆|卸|移除).{0,5}壳', r'(?:取下|卸|移除|拆|分离).{0,6}壳|脱离.{0,4}壳', ('手机壳',), True),
    '支架展开': Event(r'(?:开|撑|展|支起).{0,5}(?:支架|指环)|(?:支架|指环).{0,6}(?:开|展|支起)',r'(?:开|撑|展|支起|拉出|掀起).{0,5}(?:支架|指环)|(?:支架|指环).{0,6}(?:开|展|支起|立起)', ('支架','展开'), True),
    '支架合拢': Event(r'(?:合|收|折回).{0,4}(?:支架|指环)|(?:支架|指环).{0,6}(?:合|收|折回)',r'折回|收拢|合上|合拢|收回|折叠|收起', ('支架','关闭'), True),
    '磁吸': Event(r'磁吸|吸到|吸附|吸上|吸住|吸在一起',r'吸附|磁吸|吸上|吸住|吸在一起|吸合',('磁吸',),True),
    '充电': Event(r'充电(?!口|接口|孔)|补电|插入.{0,3}电源',r'充电(?!口|接口|孔|宝|线|器|底座|头|插座|端口)|补电|电量.{0,3}(?:上升|增加)|插入.{0,4}电源',('充电',),True),
    '拆封条': Event(r'(?:撕|拉|揭|剥|扯|拆).{0,9}(?:胶带|封条|封口贴|封签|易撕条)',r'(?:拉|撕|剥|扯|揭|拆).{0,8}(?:封条|条带|封口|贴纸|胶带|封签|纸条)|(?:胶带|封条|纸条).{0,5}(?:拉|撕|揭|脱离)',('胶带','封口','包装'),True),
    '取框': Event(r'拆框|取框|(?:拆|取|拔|卸|拿开|移).{0,5}(?:安装器|定位器|贴膜器)|[拆取拔卸移].{0,6}框|框.{0,6}(?:拆|取|移|拔|卸|脱)',r'(?:拆|卸|取|移除|拔|移开|脱离|拿开).{0,6}(?:框|安装器|定位器)|框.{0,5}(?:脱离|取下|移开)', ('取框','移除包装')),
    '套框': Event(r'框.{0,5}(?:套|放|扣|盖|装|压|对准)|(?:套|扣|盖|装上|放上).{0,6}框', r'(?:套|压|盖|放|扣|装|对齐|固定|贴).{0,6}(?:框|安装器|贴膜器|定位器)|框.{0,6}(?:套|压|放|扣|装|对齐)', ('导向框','贴膜')),
    '镜头对位': Event(r'(?:镜头|相机|后摄|摄像头).{0,8}(?:贴准|对准|瞄准|对齐|对位)|(?:对准|对齐|对位).{0,8}(?:后摄|摄像|镜头)',r'(?:镜头|摄像|相机|后摄).{0,12}(?:对准|对齐|对位|贴合|盖住)|(?:对准|对齐|对位|贴合|盖住).{0,8}(?:相机|后摄|摄像|镜头)',('对准','镜头','摄像头'), True),
    '折弯': Event(r'弯折|折弯|折叠|对折|拱形|弧形|拗弯|[掰捏压夹]弯|弯[曲成起]|回弹',r'折弯|弯[曲折起成]|弧形|拱形|对折|回弹|恢复平整|[压掰捏]弯|拉伸',('弯折','弯曲','拉伸'), True),
    '抽拉': Event(r'拉片|拉条|抽出|抽拉|抽走|抽掉|拉出.{0,5}(?:片|膜)',r'抽拉|拉出|抽出|拉条|抽掉|抽走|拉片',('抽拉',),True),
    '排气': Event(r'排气|排出|挤出|赶走|赶气泡|推走|刮出',r'排气|气泡.{0,6}(?:移动|减少|消失)|挤出|赶走|刮出|排出',('气泡','排气'),True),
    '揭膜': Event(r'(?:撕|揭|掀|剥|取下|移除).{0,9}(?:膜|片|表层)|(?:膜|片|表层).{0,8}(?:撕|揭|掀|剥)|撕掉|揭掉|揭下',r'(?:撕|揭|掀|剥|移除|取下|拉扯|移开|掀起).{0,7}(?:膜|片|表层)|(?:膜|片).{0,7}(?:撕|揭|掀|剥|脱离|取下)', ('撕膜','薄片')),
    '贴膜': Event(r'贴好|贴上|贴合|贴膜(?!框|器|盒|套装)|(?:盖|覆).{0,4}屏幕',r'贴膜|贴合|贴上|覆盖屏幕|对齐.{0,4}膜|覆盖.{0,4}手机', ('贴膜','薄片')),
    '清理': Event(r'揉|扔掉|丢掉|捏成|团起|扔到一边',r'揉|搓|丢弃|抛|整理|握紧|团起|挤压|扔',('整理包装','丢弃包装')),
    '捡起': Event(r'捡|拾起|拾取|从地.{0,3}拿',r'拾取|捡起|拾起|地.{0,6}拿起|弯腰.{0,5}(?:拿|取|拾)', ('捡起','拾取'),True),
    '跌落': Event(r'跌|摔|坠|掉[下在到落]|滑落|落地|扔下|抛下',r'掉落|摔|坠|跌|滑落|落于|落到|落地|掉在|掉下|落阶|抛出', ('跌落','落于')),
    '滴液': Event(r'滴管|滴[上入水液]|点.{0,4}滴|滴.{0,4}(?:到|在)|往.{0,8}滴',r'滴落|滴液|滴水|液滴接触|落下|滴在|水滴落|滴入|滴到|喷洒',('滴水','液滴')),
    '液体移动': Event(r'(?:水|液).{0,7}(?:滑落|流|滚|滑走|消失|不见)|(?:转|倾|翻).{0,6}(?:水|液)',r'滑落|聚散|流走|滑走|滚落|倾斜|旋转|翻转|转动|侧转|滑动',('滴水','转动')),
    '液体静止': Event(r'水滴|水珠|液滴|液珠|水渍|水痕',r'水滴|水珠|液滴|液珠|水痕|水渍|圆环|圆点|液体|水印',('滴水','圆环')),
    '工具接触': Event(r'(?:工具|电钻|钻头|刀片).{0,6}(?:抵|靠近|接触|触碰|紧贴|按住|伸到|顶住)', r'(?:工具|电钻|钻头|刀片).{0,8}(?:伸入|触碰|抵|靠近|接触|紧贴|贴在|点按|移动|伸到|顶住|贴近)',('工具','接触屏幕'),True),
    '刮板推膜': Event(r'(?:卡片|刮卡|刮板|刮片|刮条).{0,15}(?:刮|推|抹|压平)|(?:刮|推|抹).{0,7}(?:刮卡|卡片|刮条|刮板|刮片)',r'(?:卡片|刮条|刮卡|卡纸|刮片|塑料片|刮板|刮刀).{0,12}(?:推|压平|刮|移动|滑|划|抹)|(?:推|刮|滑|抹).{0,7}(?:刮条|卡纸|卡片|刮卡|刮片|刮板)',('刮条','刮板','推压'),True),
    '遮光': Event(r'遮阳|挡光|遮光|遮.{0,4}光|挡.{0,9}(?:手|屏|光)|手.{0,7}(?:遮住|移回|移开).{0,4}(?:上方|遮光|屏)',r'手.{0,9}(?:遮|挡|移开|移回|移至|挪开|移到|离开|拿开|覆盖|收回)|遮挡|挡光|遮阳|遮光',('移开','手掌','导航'),True),
    '刮擦': Event(r'刮|耐划|划痕|剐|(?:刀|匙|工具|硬币|金属).{0,14}划|摩擦|磨损',r'刮|划擦|轻划|划过|划痕|划动|滑过|刮蹭|摩擦|磨损|剐', ('刮擦','工具')),
    '擦拭': Event(r'擦|抹去|抹掉|抹干|清洁',r'擦|抹|清洁|清除',('擦拭',)),
    '绘制': Event(r'画布|勾勒|绘画|画.{0,7}(?:线|圈|图)|涂鸦|划.{0,4}道',r'画线|划线|线条|勾勒|描绘|绘制|涂鸦|画圈|画图', ('勾勒','划线')),
    '解锁': Event(r'解锁|划开|进入.{0,3}(?:主屏|桌面)',r'解锁|进入主|切换.{0,6}(?:应用|主界面|桌面)|图标.{0,5}(?:出现|变)|露出.{0,5}画面', ('解锁','点击图标')),
    '滑屏': Event(r'上划|下划|左划|右划|翻页|切换.{0,5}(?:界面|页面|应用)|滑动|划动|划过|划屏|滑屏|上滑|下滑|切到|横滑',r'滑动|划动|滑屏|划屏|轻划|切换.{0,6}(?:界面|页面|屏幕|应用|图标|画面)|[上下左右][滑划]|滑过|滑向|切至|(?:手指|指尖|拇指|页面|图标|画面).{0,5}向[上下左右]移动', ('划动页面','滑动')),
    '拍摄': Event(r'拍摄|拍照|取景|随手拍|相机界面',r'取景|相机|镜头对准|拍摄|拍照',('取景','拍摄')),
    '转动': Event(r'转一转|转个面|转一下|歪过来|斜过来|转动|旋转|晃|翻转|侧转|翻到|倾斜|转到|调整角度',r'转|翻|晃|反光移动|倒影移动|倾斜|调整角度|反射变化', ('转动',)),
    '反光展示': Event(r'光带|灯光扫|高光扫|亮斑移动|反光变|反射变化|光斑移动', r'(?:反光|反射|光带|光晕|高光|光斑|灯光|条纹|光线)[^，。· 无未不没]{0,7}(?:移|变|转|扩散|扫|滑|闪烁|掠过|消失|出现)', ('光晕','反射','光斑','反光')),
    '按压': Event(r'按压|挤压|按一按|捏一捏|压一压|手捏|捏住|按住|用力按|轻压|拇指按',r'按压|推压|按下|挤压|指压|轻压|手捏|捏[住紧合]|夹持|按住|揉捏|用力按|轻按|手按|指按|手压|压在|压向',('按压','轻按','捏住'),True),
    '对比': Event(r'对比|对照|一台.{0,7}一台|并排|双机|一边.{0,8}一边',r'双机|对比|比较|交换|并排|对照|两[部台只]|左右屏|一左一右|各持一',('双机','对比')),
    '指印': Event(r'指纹(?!锁|解锁|认证)|污渍|指印|指痕|油印',r'指印|指纹|指痕|污渍|油印|手印|印痕|油渍|痕迹|印记', ('印痕','擦拭')),
    '斑点': Event(r'斑点|圆斑|泡点|气泡|圆点|水泡',r'水滴|气泡|水珠|水泡|圆斑|圆点|斑点|水渍|泡点|反光区域', ('气泡','反光')),
    '展示薄片': Event(r'透明片|透明板|玻璃[片板]|两[片张件块].{0,5}(?:玻璃|透明|软膜|贴膜)|[片张块]玻璃',r'透明[软薄]?膜|[保贴]护?膜|[软薄]膜|反光片|玻璃[片板]|[张块片]玻璃|透明[薄硬]?[片板]|[张片块]膜',('透明片','薄片','玻璃')),
    '展示卡片': Event(r'(?:[三四二234]孔|镜头膜|装饰|安装|橙色|蓝色).{0,6}(?:卡片|卡纸|膜卡)|[拿举取持].{0,7}(?:卡纸|卡片)', r'(?:卡片|卡纸|卡板|塑料卡|膜卡|卡托|[三3]个?圆孔)',('卡片','捏住','镜头膜卡'), True),
    '包装展示': Event(r'盒|包装|套装|外箱|装盒|纸箱|卡纸|装袋|二维码|件装',r'盒|包装|外箱|卡纸|纸袋|套装|贴膜套件|二维码', ('包装',)),
}

# Additional spoken directives do not change the text-search event selector.
SPOKEN={
    '指示': Event(r'指给|手指给|比划|比画|指着|指一指|用手指.{0,9}(?:指向|给|划过)',r'指向|指着|手指|食指|拇指|指尖|轻触|点按|比[划画]',('手指','轻触','滑动'),True),
    '触摸': Event(r'摸摸|摸一摸|摸一下|触摸|摸到|抚摸',r'轻按|触摸|轻触|按压|抚摸|摩挲|碰触|触碰|手指摸',('触碰','按压','轻触'),True),
    '叠放': Event(r'叠[起好到放在]|堆叠|摞[在起好]|叠到',r'叠放|堆叠|重叠|叠在|摞|一上一下|叠起',('叠放','堆叠','两部手机'),True),
    '取出': Event(r'从.{0,5}(?:盒|箱|内托).{0,6}(?:拿|取|抽)|(?:取|拿)出.{0,4}(?:盒|包装|手机)',r'取出|拿出|抽出|脱离.{0,4}(?:盒|箱)|从.{0,5}盒.{0,4}(?:拿|取|抽|提)',('取出','拿出','包装'),True),
    '缩放': Event(r'缩放|放大|缩小|双指.{0,5}(?:捏|张开)',r'缩放|放大|缩小|捏合|双指开合',('缩放','双指'),True),
}


def _clean(text):
    text=re.sub(r'^.*?(?:画面|配镜|镜头要求|分镜)[：:]','',str(text).strip())
    return text[:400].strip(' ，。；！!')


def _positive(text):
    return re.sub(r'(?:不要|别用|别带|去掉|排除|不含|不出现|不需要|不带|没有|不拆|不取)[^，,；;。]*','',text)


def _event(text):
    return next((name for name,e in EVENTS.items() if re.search(e.intent,text)),'')


SCENES={'车内','户外','骑行','桌面','海边','黑底','白底','水下'}
HARD=SCENES|{'竖屏','横屏','上方留白','下方留白','支架','手机壳','单机','双机','俯拍'}
STRICT=r'严格|全程|务必|必须|只能|仅限|一定要|只要|不可缺少'
SCRATCH_TOOLS=r'钥匙|金属物|硬币|刀|工具|铁钉|铁片|钢丝|剪刀|螺丝'
SCREENS=r'手机桌面|主屏幕|系统桌面|应用图标|桌面图标'
ALIAS={'薄片':'透明保护膜','导向框':'安装框','划动页面':'滑动屏幕','亮屏解锁':'解锁','印痕':'指印','捡起':'拾取'}
@dataclass(frozen=True)
class Intent:
    text: str
    positive: str
    event: str
    pos: frozenset
    neg: frozenset
    sku: frozenset
    deny: frozenset
    scenes: tuple
    strict: bool
    sequence: bool


@lru_cache(maxsize=128)
def _intent(line,context):
    from retrieval import parse, features
    text=_clean(line)
    positive=_positive(text)
    pos,neg,sku,deny=parse(text,[])
    if re.search(SCREENS,positive):pos.discard('桌面')
    if re.search('锁屏|壁纸|屏保|照片',positive):pos.discard('海边')
    if '骑行' in pos:pos.discard('户外')
    context_text='，'.join(_positive(_clean(c)) for c in context)
    scenes=[]
    for c in reversed(context):
        block=_positive(_clean(c))
        tags=features(block)&SCENES
        if re.search(SCREENS,block):tags.discard('桌面')
        if re.search('壁纸|锁屏|照片',block):tags.discard('海边')
        if '骑行' in tags:tags.discard('户外')
        if tags:
            scenes=sorted(tags)
            break
    if pos&SCENES:scenes=sorted(pos&SCENES)
    if re.search('换场景|另一个地方|新场景',positive):scenes=sorted(pos&SCENES)
    event=_event(positive)
    if not event:event=next((name for name,e in SPOKEN.items() if re.search(e.intent,positive)),'')
    if not event and re.search(r'翻过来|翻过[去面]|翻个面|翻回来|转过来|转过[去面]|转过.{0,3}边',positive):
        event='转动'
    if not event and re.search(r'(?:手机|机身|机器).{0,12}滑(?:下|到|向).{0,10}(?:地|台阶|阶梯|砖|下去)',positive):
        event='跌落'
    if re.search('挡把|档把|换挡杆|挡杆|档杆|中控台',positive):
        pos.add('车内')
    if event=='包装展示' and re.search(SPOKEN['取出'].intent,positive):
        event='取出'
    if event in ('指示','') and re.search(r'英文|中文|型号|印字|字母|商标|标识|标志',positive) and re.search(r'包装|纸盒|盒子|盒盖|盒面|外盒|外箱|盒顶|盒底',context_text):
        event='包装展示'
    if event=='叠放' and not re.search(r'台|部|机身|手机|设备',positive):
        event=''
    if re.search('解锁|进入主屏|[划滑]开.{0,4}锁屏',positive):event='解锁'
    # Spoken instructions often name the accessory only once and refer to it
    # in subsequent lines by the operation alone.
    if re.search(r'刮|推开|推平|赶气|排气',positive) and re.search(r'刮条|刮板|刮卡|卡片.{0,12}刮',context_text):
        if not re.search(SCRATCH_TOOLS,positive):event='刮板推膜'
    if not event and re.search(r'(?:把|将).{0,8}膜.{0,4}(?:盖|压|覆|对齐|贴)',positive):event='贴膜'
    if not event and re.search(r'(?:两台|两部|并排|各[举持拿握]).{0,8}(?:手机|屏幕|设备)',positive):event='对比'
    if '双机' not in pos and re.search(r'[两二双].{0,3}(?:张|片|块).{0,5}(?:玻璃|透明片|膜片)',positive) and event in ('对比','转动',''):
        event='展示薄片'
    if re.search(r'贴纸|标贴|标签|贴画',positive) and event=='贴膜':event=''
    if re.search('各[举持拿握].{0,5}(?:一部|一台|手机)',positive):pos.add('双机')
    if re.search('(?:撕|揭|拆|剥|取下).{0,10}(?:之后|以后|后|完)[，, ]?.{0,12}(?:丢弃|收好|揉|扔|整理)',positive):event='清理'
    if re.search('水珠|液滴|水滴',positive) and not re.search('滴管|滴到|滴在|滴入|滴落|滴上|滴下|点.{0,4}滴',positive):
        event='液体移动' if re.search(EVENTS['液体移动'].intent,positive) else '液体静止'
    if '工具' in pos and re.search(r'抵|靠近|接触|触碰|紧贴|按住|伸到|顶住',positive):event='工具接触'
    if not event and re.search(SCRATCH_TOOLS,positive) and re.search(EVENTS['刮擦'].intent,context_text):event='刮擦'
    if event=='转动' and re.search('滴水|液滴|水珠',context_text) and re.search('这时|接着|再|然后',positive):event='液体移动'
    if event=='包装展示' and re.search('(?:给|看|展示|拍).{0,5}[片张层].{0,3}膜',positive):pos.add('薄片')
    if '钥匙' in pos:pos.discard('工具')
    if re.search(r'两(?:台|部|只).{0,3}手机|双机|两机',positive):pos.add('双机')
    if '双机' in pos:pos.discard('单机')
    if event=='叠放' and re.search('移走|取走|分开|拿走',positive) and '双机' in pos and not re.search(STRICT,text):
        event='对比'
    if re.search('同款|同一|刚才|之前那|保持',positive) and not sku:
        sku=parse(context_text,[])[2]
    # Resolve a pronoun against the immediately preceding object. Do not
    # transfer that constraint across subject changes.
    if event=='折弯' and context and re.search('它|这张|这片|继续',positive):
        if re.search('膜|薄片|透明片',_positive(_clean(context[-1]))):pos.add('薄片')
    if re.search('还是|同一场景|保持背景|同一地方',positive):pos.update(scenes)
    sequence=bool(re.search(r'先.{1,25}(?:再|然后|接着)|随后|再接着|然后|之后再',positive))
    return Intent(text,positive,event,frozenset(pos),frozenset(neg),frozenset(sku),frozenset(deny),
                  tuple(scenes),bool(re.search(STRICT,text)),sequence)


def queries(line: str,context: list[str]) -> list[str]:
    """Full request first, then bounded action/scene probes for sparse captions."""
    r=_intent(line,tuple(context or ())[-2:])
    if not r.text:return []
    out=[r.text]
    # Every probe keeps an explicit model filter. Do not infer a model from appearance.
    if r.sku or r.deny or r.strict or re.search(r'[a-zA-Z][a-zA-Z0-9+-]{1,}',r.text):return out
    if r.event:
        e=SPOKEN.get(r.event) or EVENTS[r.event]
        if r.scenes and not r.pos&SCENES:
            out.append(' '.join([*r.scenes,r.positive]))
        if r.event=='滑屏' and re.search(SCREENS,r.positive):out.append('切换页面')
        if r.event=='指印':out.append('水渍')
        if r.event=='滑屏' and re.search('划|滑|手势',r.positive):out.append('轻触')
        if r.event=='转动' and '盒' in r.positive:out.append('包装盒')
        if r.event=='转动' and re.search(EVENTS['展示薄片'].intent,r.positive):out.extend(['透明片','薄片'])
        if r.event in ('按压','揭膜','镜头对位') and re.search(r'卡片|镜头膜|膜卡',r.positive+' '.join(context or ())):out.extend(['卡片','道具'])
        if r.event=='展示薄片' and re.search('反光|反射',r.positive):out.append('反光')
        if r.event=='包装展示' and re.search('字|标志|商标|标签|印刷',r.positive):out.append('盒面')
        if re.search('同款|同一|相同',r.positive):
            wallpaper=next((m[0] for text in reversed(context or []) if (m:=re.search(r'[\u4e00-\u9fff]{2,5}(?:壁纸|锁屏|屏保)',text))),None)
            if wallpaper:out.append(re.sub(r'(同款|同一|相同的?)(壁纸|锁屏|屏保)',wallpaper,r.positive))

        if r.event=='包装展示' and re.search('英文|中文|商标|标识',r.positive):out.extend(['盒面','包装盒'])
        if r.event=='转动' and re.search(r'翻|转过',r.positive):out.extend(['翻转','屏幕朝向'])
        if r.event=='捡起':out.extend(['拿起手机','抓取'])
        if r.event=='跌落' and re.search('桌|茶几',r.positive):out.append('桌面')
        if r.event=='触摸' and re.search('镜头|后摄|摄像',r.positive):out.extend(['摄像头','模组'])
        out.extend(e.probes)
        if r.event=='包装展示' and ('薄片' in r.pos or '二维码' in r.pos):out.append('二维码')
        if r.event=='对比' and '反光' in r.pos:out.append('反光')
    elif r.pos:
        out.extend(ALIAS.get(k,k) for k in sorted(r.pos-{'手持','屏幕','左右','上下','对比'}))
    return list(dict.fromkeys(q for q in out if q))[:4]

# These objects or state changes are easy to hallucinate from a more generic
# product shot. Require affirmative evidence, not just a similar background.
PROTECTED=(
    r'手电(?:筒)?(?!话)|电筒|探照灯',r'红外热像|热成像|热像仪|红外线测温',
    r'称重|称量|秤|称一下|称一称|称出|天平',r'砝码',
    r'隧道|隧洞|涵洞',r'桥洞|桥底|桥下',r'地下车库|地下停车场|地库',r'高速公路|高速路|高架桥',
    r'砂纸|沙纸|磨砂纸',r'卷尺|直尺|钢尺|量尺|刻度尺',r'吸盘|真空吸头',
    r'塑封|密封膜|包装薄膜|封装膜',r'开箱刀|裁纸刀|刀片|美工刀|刀具|刀尖|刀刃|小刀',
    r'支架|托架|三脚架|指环扣|支撑环', r'水下|水底|游泳池|水中|浸水|潜水',
    r'破裂|裂纹|碎裂|碎屏|玻璃破碎|碎玻璃',r'断裂|折断|掰断|断开',
    r'锤子|铁锤|榔头|锤击|锤头',r'头盔|安全帽',r'电脑|笔记本|笔电',
    r'充电宝|移动电源|磁吸电池',r'充电线|电源线|数据线',r'密码|密钥',
    r'门锁|指纹锁|智能锁|房门|门把手',r'封条|贴封签|封签|封口贴|易撕条|胶带|胶纸|封口条',r'快递袋|快递盒|快递箱',
    r'条形码|条码|一维码',r'显微镜|放大镜',r'毛巾|布巾|手帕',r'玻璃杯|酒杯|水杯',
    r'记号笔|马克笔|彩笔',r'固定夹|固定器|卡扣|卡夹|夹具',r'雨水|下雨|雨滴|淋雨',
    r'耳机|耳麦|耳塞',r'手表|腕表|手环',r'背包|书包|挎包',r'明火|打火机|火焰|燃烧',
    r'硬币|钱币|钢镚',r'保险杠|车轮|轮胎',r'螺丝刀|起子|改锥',r'剪刀|剪子',
    r'包装贴纸|贴画|贴纸|不干胶',r'墨镜|眼镜|太阳镜|护目镜',r'慢放|慢镜|慢速|放慢|减速播放|回放|倒放|倍速',
    r'测量|量角|测光|照度|卡尺|万用表|测温|测厚|读取数值|读数|量一量|量一下',
    r'仪器|量角器|照度计|分贝计|测量仪|测光仪|测厚仪|温度计',
    r'火花|烟花|焰火|烟火|礼炮|鞭炮',r'风筒|吹风机|鼓风机|吹风筒',r'紫外光|紫外线|紫外灯',
    r'冲击钻|电钻|打孔机|钻头',r'压力机|液压机|压机|千斤顶',r'铅笔|钢笔|圆珠笔',r'镊子|镊尖|镊头',
    r'砖头|砖块|板砖|红砖',r'图钉|钉子|尖钉|铁钉|大头钉',r'足球|篮球|网球|保龄球|棒球|乒乓球',
    r'数字[一二三四五六七八九十零0-9]|写字|书写|手写',r'切割|割开|剖开|切开',
)
COLOR={'绿色','白色','红色','粉色','橙色','黑色','蓝色'}
WEAK={'屏幕','手持','对比','上下','左右','绿色','白色','红色','粉色','橙色','黑色','蓝色','竖屏','横屏','亮屏','黑屏','单机','双机','近景','特写','俯拍','点击','安装'}
STOP={'手机','屏幕','手持','产品','展示','特写','镜头','拿起','一个','一下','看看','这个','两台','一台','手里','正面','清楚','画面','开始','一起','上面','下面','这块','我们'}
MOTION=r'转|滑|移动|划|切换|落下|打开|撕|揭|轻按|点按|接触|变|出现|消失|按压'
TWO_SHEETS=re.compile(r'[2两二][张片块个层][^，、。 ]{0,5}(?:玻璃|膜|透明片)|薄片.{0,4}[2两]张')
ONE_SHEET=re.compile(r'[1一][张片块个][^，、。 ]{0,8}(?:玻璃|膜|透明片)')


def _body(c):
    return ' '.join(str(s) for s in (c.get('action',''),c.get('description',''),*(c.get('tags') or []),c.get('place',''),c.get('shot',''),c.get('angle',''),c.get('movement',''),c.get('lighting',''),c.get('blank',''),c.get('color',''))).lower()


def _tags(c):
    if '_tags' in c:return set(c['_tags'])
    from retrieval import features
    tags=features(_body(c))
    if c.get('width') and c.get('height'):tags.add('竖屏' if c['height']>c['width'] else '横屏')
    return tags


OPERATIONS={
    '支架展开':r'展开|打开|支起|拉开|掀起|撑开',
    '支架合拢':r'合上|闭合|收起|合拢|收拢|折回|收回',
    '取框':r'(?:脱|取|拆|卸|拿|拔|移).{0,6}(?:框|安装器|定位器|贴膜器)',
    '揭膜':r'撕|揭|剥|掀|取下.{0,4}(?:片|膜)',
    '套框':r'套|装上|扣|盖上|放上|对齐|压上',
    '跌落':r'掉落|摔下|跌落|落地|滑落|脱手|坠落',
    '捡起':r'捡|拾|拿起',
    '解锁':r'解锁|进入.{0,3}(?:主屏|桌面)',
    '滴液':r'滴水|滴入|滴到|滴下|滴在|滴落|喷洒',
    '刮擦':r'摩擦|划|刮|剐|磨',
    '滑屏':r'滑|划|切换|翻页',
}
def operation(name):
    return OPERATIONS.get(name,(SPOKEN.get(name) or EVENTS[name]).evidence)


def _swipe_direction(text):
    # 在屏幕上划动 denotes location and doesn't specify swipe direction.
    text=re.sub(r'在.{0,6}屏幕上(?=[划滑]动)','',text)
    return {a or b for a,b in re.findall(r'([上下左右])(?:划|滑)|(?:划|滑)向([上下左右])',text)}


def contradicts(r,body):
    if not r.event:return False
    if re.search(r'(?:还没|没有|并未|尚未|未曾|未能|无法|未|不曾|并不|没能|未见)(?:真正|完成|实际|明显)?(?:'+operation(r.event)+')',body):
        return True
    for group in (r'钥匙|锁匙',r'刀片|美工刀|小刀|裁纸刀|刀具|刀尖|刀刃',r'电钻|钻头|电动工具|电批',r'滴管|吸管|胶头滴管'):
        if re.search(group,r.positive) and not re.search(group,body):return True
    if r.sequence:
        parts=re.split(r'再接着|随后|之后再|然后|再',r.positive)
        phases=[_event(p) for p in parts]
        if phases[0]=='支架展开' and re.search('收|合|闭',parts[-1]):phases[-1]='支架合拢'
        if phases[0]=='支架合拢' and re.search('展开|打开|撑开',parts[-1]):phases[-1]='支架展开'
        operations=[operation(n) for n in phases if n]
        if len(operations)>1:
            # Do not manufacture order by joining duplicated scene tags.
            if not any(re.search(r'.*?'.join('(?:'+op+')' for op in operations),part)
                       for part in body.split(' · ')):return True
    return False
def _hard(r,c,tags,body):
    local=' '.join([c.get('action',''),c.get('description','')])
    if contradicts(r,local):return False
    if c.get('exclude') or c.get('status','clean')!='clean' or 'conflict' in c.get('_queues',()):return False
    action=c.get('action','').strip()
    if c.get('quality',100)<45 or re.search('待确认|待复核|尚未确认|动作未知|^未知',action):return False
    if r.event and r.event not in ('液体静止','包装展示','展示薄片','展示卡片','对比','反光展示','充电'):
        if re.match('无(?:明显|任何)?(?:动作|操作|变化)|没有(?:明显)?(?:动作|操作|变化)|静止|静置|保持不动',action):
            return False
    if 'start' in c and 'end' in c and c['end']-c['start']<.45:return False
    if r.neg&tags or c.get('sku') in r.deny or r.sku and c.get('sku') not in r.sku:return False
    if (r.pos&HARD)-tags:return False
    if r.strict and not r.pos<=tags:return False
    if r.pos&{'黑屏','亮屏'} and '滴水' in r.pos:
        if (r.pos&{'黑屏','亮屏'})-tags:return False
        if '黑屏' in r.pos and '亮屏' not in r.pos and '亮屏' in tags:return False
    if '黑屏' in r.pos and '亮屏' in tags and '亮屏' not in r.pos:return False
    if '亮屏' in r.pos and '黑屏' in tags and '黑屏' not in r.pos and '亮屏' not in tags:return False
    if re.search(r'勿动|别动|固定不动|保持不动|禁止移动|不要动|不要移动',r.text):
        if re.search(r'(?:翻转|旋转|转动|拿起|放下|抬起|调整|移|倾斜|晃动|移动|挪动).{0,3}(?:手机|机身)|(?:手机|机身)(?:缓慢|轻微|轻轻)?(?:移动|旋转|晃动|翻转|转动|倾斜)',local):return False
    if re.search(r'(?:不用|不要|没有|无|不露|不出现)手(?!机|表|柄)|手不入镜',r.text):
        visible=re.sub(r'(?:无|没有|未见)(?:人|双)?手(?!机)|手未入镜','',local)
        if re.search(r'手(?!机|表|册|柄|工|术)|指尖|食指|拇指',visible):return False
    if '不露脸' in r.text and re.search('人脸|面部|脸部|露脸|正脸',local):return False
    if r.event=='擦拭' and (r.pos&COLOR)-tags:return False
    if r.sequence:
        if not re.search(r'先|后|再|从|切换|随后|变|转|至|移开|露出|靠近|到',body):return False
        phases=[_event(part) for part in re.split(r'再接着|随后|之后再|然后|再',r.positive)]
        if any(e and not re.search(EVENTS[e].evidence,body) for e in phases):return False
    if r.event=='触摸' and re.search('未接触|未触碰|无接触',local):return False
    if r.event=='跌落' and '手机' in r.positive and not re.search('手机|机身|机落|机掉|机跌|落机',body):return False
    if r.event=='液体静止' and re.search('滑落|擦拭|流走|滚落|翻转|消失',body):return False
    if re.search('换[一成把]|还是|继续|同样',r.positive) and r.scenes and not tags&set(r.scenes):return False
    if any(re.search(pattern,r.positive) and not re.search(pattern,body) for pattern in PROTECTED):return False
    # Spatially or causally distinct objects must not be inferred from audio/OCR.
    if re.search(r'写出|写下|写个|画个字',r.positive) and not re.search(r'写|字迹|笔画',body):return False
    if re.search(r'无字幕|不带字幕|没有字幕',r.text) and c.get('subtitle'):return False
    if r.event=='转动' and re.search('盒|外包',r.positive) and not re.search('盒|包装',body):return False
    if r.event=='对比' and not ('双机' in tags or re.search(EVENTS['对比'].evidence,body)):return False
    if re.search('三脚架',r.positive) and '三脚架' not in body:return False
    if re.search(r'架到|装到|夹在|固定[在到]|放到.{0,4}架',r.positive) and not re.search('架到|装到|放在|夹在|固定|卡住|扣上|放上',body):return False
    if r.event=='转动' and re.search('接口|扬声器|开孔|充电口|麦克风',r.positive):
        if not re.search('接口|扬声器|开孔|充电口|麦克风|喇叭|底部',local):return False
    if r.event=='装壳':
        if '透明' in r.positive and not re.search('透明.{0,4}壳|壳.{0,4}透明',body):return False
        if not re.search('装入.{0,5}壳|套上.{0,5}壳|装上.{0,5}壳|扣上.{0,5}壳|装进.{0,5}壳|安装手机壳|套壳|装壳|壳.{0,2}扣合',body):return False
    if r.event=='滑屏':
        requested=_swipe_direction(r.positive)
        depicted=_swipe_direction(local)
        if requested and depicted and not requested&depicted:return False
        if not re.search(SCRATCH_TOOLS+'|笔|镊',r.positive) and re.search(SCRATCH_TOOLS+'|持笔|用笔|笔尖|镊子',c.get('action','')):return False
        if re.search('屏幕|锁屏|界面|横屏|竖屏',r.positive) and re.search('手机背面|背壳|机背',c.get('action','')):return False
        if re.search('移除|撕掉|揭开|划痕|画线|波浪线|勾勒',c.get('action','')+' '+c.get('description','')) and not re.search('移除|撕掉|揭开|划痕|画线|波浪线|勾勒',r.positive):return False
    if '正面' in r.positive and re.search('背面朝上|露出.{0,4}背面',body) and not '正面' in body:return False
    if '背面' in r.positive and re.search('正面朝上|露出.{0,4}正面',body) and not '背面' in body:return False
    if r.event=='滴液' and '滴水' not in tags:return False
    if re.search(r'取框|拆框',r.positive) and not re.search(EVENTS['取框'].evidence,body):return False
    return True


def _ground(r,c,tags,body,sim,allowed,common,nearby):
    """Return action strength or abstain. A frame-only hit cannot invent a verb."""
    if not _hard(r,c,tags,body):return None
    event=r.event
    if not event:
        if not allowed and (not r.pos or not r.pos<=tags):return None
        specific=r.pos-WEAK
        warranted=(specific and specific<=tags) or (r.sku and c.get('sku') in r.sku)
        if not warranted and not (allowed and sim>=.55 and common) and not (common>=2 and allowed):
            if sim>=.49 and common>=1 and (r.pos&tags or common>=2):return 1
            return None
        return 1 if warranted else 0
    e=SPOKEN.get(event) or EVENTS[event]
    direct=bool(re.search(e.evidence,body))
    primary=bool(re.search(e.evidence,c.get('action','')))
    if event=='捡起':
        if re.search('旁边.{0,5}(?:东西|小件|物件|小物|配件)',r.positive) and not re.search('物件|小物|配件|东西|小件|碎片|零件|部件',body):
            return None
        picked=bool(re.search('拿起|抓取|拾取|取起|提起|握起|抬起',c.get('action','')))
        if picked and re.search('地面|地上|地板|地砖|石板|路面|地坪',body):direct=primary=True
    if event in ('缩放','指示') and re.search('海[景浪水面滩边岛]|大海|沙滩',r.positive):
        if not re.search('海[景浪水面滩边岛]|大海|沙滩|波浪|海洋|水面|水底',body):return None
    if event=='转动' and not direct and nearby and re.search('翻过|转过',r.positive):
        if re.search('抬起|举起|提起|拿起',c.get('action','')) and re.search('屏幕朝向|正面朝上|正面对准',body):return 1
    if event=='叠放' and not re.search(e.evidence,c.get('action','')+' '+c.get('description','').split(' · ')[-1]):
        return None
    if event=='触摸' and re.search('镜头|镜片|后摄|相机|摄像',r.positive) and not re.search('摄像头|镜头模组|相机模组|后摄|镜片|镜头环',body):return None
    if event=='指示' and re.search('推入支架|插入支架|安装支架|调整支架|拿起支架',c.get('action','')):return None
    if event=='包装展示' and re.search('英文|字母',r.positive):
        if not re.search('[A-Za-z]{3,}',body+' '+c.get('ocr','')):return None
    if e.strict and not direct:return None
    if event=='反光展示' and not direct:return None
    if event=='折弯':
        if '薄片' in r.pos or re.search('膜|薄片',r.positive):
            if not re.search('膜|薄片|透明片',body):return None
        # The finger bending while swiping is not product deformation.
        if re.search('(?:手指|食指|拇指|手腕).{0,4}弯曲',c.get('action','')) and not re.search('弯折|折弯|变形',c.get('action','')):return None
    if event=='展示薄片' and not direct:return None
    if event=='按压' and re.search('侧边|壳边|边缘|边框',r.positive) and not re.search('侧边|侧面|边缘|框|贴边|外壳|手机壳|机身',body):return None
    if event=='按压' and re.search('卡片|卡纸|卡托',r.positive) and not re.search('卡片|卡纸|卡托|道具',body):return None
    if event=='揭膜' and re.search('露出.{0,6}(?:镜头|相机|摄像)',r.positive):
        # A camera in the background is not a lens revealed by peeling a card.
        local=c.get('action','')+' '+c.get('description','')
        lens=r'(?:摄像头|镜头|相机|后摄)(?!前|后|外|内|中|方向|视野)'
        if not re.search(r'(?:显露|露出|出现|显现).{0,8}'+lens+'|'+lens+r'.{0,5}(?:显露|露出|显现|出现|露出来)',local):return None
    if event=='贴膜' and re.search(r'移开|撕下|移除|取下|拿离|掀开|拉起|揭下',c.get('action','')) and not re.search('对准|盖上|放下|贴上|贴合|覆盖',c.get('action','')):return None
    if event=='滑屏' and not direct:
        if re.search('无反应|未变化|无动作|静止',body):return None
        if sim>.46 and re.search('触|按|指尖|滑|划',c.get('action','')):return 1
        if sim>.4 and re.search('触|指',c.get('action','')) and re.search('图案|画面|图标|页面',body) and re.search('偏移|滚动|切换',body):return 2
        return None
    if event=='对比' and '双机' in tags:return 3 if re.search(r'对比|并排|交换|比较',c.get('action','')) else 2
    if event=='跌落' and not direct and re.search('钥匙|硬币|金属|铁钉',r.positive) and re.search('接触|触碰|压向|砸|撞击|碰到',c.get('action','')) and sim>.51:return 1
    if event in ('滴液','液体静止','液体移动'):
        if '滴水' not in tags and not (nearby and re.search(r'圆环|圆点|翻转|旋转|倾斜|印记',body)):return None
    if event=='包装展示':
        if not direct:return None
        if re.search(r'字|印刷|标识|商标|标志|logo',r.positive,re.I):
            if not re.search('字|标识|标签|商标|印刷|标志',body) and len(re.findall(r'[A-Za-z\u4e00-\u9fff]',c.get('ocr','')))<5:return None
            if re.search('移除|丢弃|取走|撕除|撕开|脱离',body):return None
        if re.search(r'丢弃|扔掉|抛开|撕毁',body) and not re.search('丢弃|扔掉|抛开|撕毁',r.positive):return None
        if '二维码' in r.pos and '二维码' not in tags and sim<.61:return None
        if '薄片' in r.pos and not re.search('薄片|透明片|膜|透明盒|两件|两盒|二维码',body):return None
    if event in ('套框','取框') and not direct:
        # A generic shot of a phone, package or code is never enough.
        return None
    if event=='刮擦':
        tool=bool(re.search(SCRATCH_TOOLS,r.positive))
        support=bool(re.search(SCRATCH_TOOLS,body))
        if '钥匙' in r.pos and '钥匙' not in tags and (sim<.51 or not direct):return None
        if tool and not support and not (sim>=.51 and direct):return None
        if not direct and not (support and sim>.5 and re.search('按压|轻触|靠近|移动|转|接触',body)):return None
        if '工具' in r.positive and not support:return None
        # A visibly matching tool can support a contact suggestion only.
        # It is always flagged for review when a stroke is not fully documented.
        if not direct and support and c.get('_movingTool') and sim>.51 and common>=2 and re.search('按压|轻触|接触',c.get('action','')):
            return 1
        if not direct:return None
    if event=='滑屏' and re.search('无变化|无反应|未变化|无动作|静止',body) and not re.search('无变化|无反应',r.positive):return None
    if event=='揭膜' and re.search('贴合|贴上|覆盖手机背面|安装配件',body) and not direct:return None
    if event=='捡起' and re.search('拾起|捡起|弯腰|拾取',body):primary=True
    if event=='跌落' and not direct:
        # A device pushed, lifted or placed on a table isn't falling.
        return None
    if event=='跌落' and re.search('静置|无动作|拾起|捡起|拾取|拿起',body):return None
    if event=='绘制' and not direct:return None
    if event=='清理' and not direct:return None
    if event=='解锁' and not direct and not (nearby and re.search('图标|亮屏|切换|露出',body)):return None
    if event=='斑点' and not direct and not (sim>.56 and allowed):return None
    if event=='指印':
        if not direct and not (sim>.55 and allowed or '手指' in body and re.search('残留|印记|水渍',body)):return None
        if re.search('消失|清除|擦掉|擦去',body) and not re.search('消失|清除|擦掉|擦去',r.positive):return None
        if not direct:return 1
    if event=='揭膜' and not direct:return None
    if direct:return 3 if primary else 2
    if allowed and sim>=.58 and common and re.search(MOTION,body):return 1
    return None



def _operation_window(c,event):
    # Limit trimming to a single operation with an actual high-motion peak.
    # Keep the whole candidate for explicit sequences, user edits and badges.
    if c.get('corrected') or c.get('sku') or not c.get('frames') or not c.get('sha'):return
    if c.get('badgeEvidence') or c.get('_manual'):return
    a,b=c['start'],c['end']
    if b-a<1.35:return
    import numpy as np
    from storage import local
    from timeline import _movement
    try:
        p=local(c['sha'])/'visual.json'
        tr=_movement(p,p.stat().st_mtime_ns)
        if len(tr)<4:return
        tr=tr[(tr[:,0]>=a)&(tr[:,0]<b)]
    except (KeyError,ValueError,OSError,IndexError):
        return
    if len(tr)<5:return
    t,v=tr.T
    step=float(np.median(np.diff(t)))
    if not 0<step<.2:return
    values=np.convolve(v,[.2,.6,.2],'same')
    base=np.percentile(values,20)
    k=int(np.argmax(values))
    if values[k]<max(9,1.65*base):return
    floor=base+.43*(values[k]-base)
    l=h=k
    while l>0 and values[l-1]>floor:l-=1
    while h<len(t)-1 and values[h+1]>floor:h+=1
    first=t[l]-step/2
    last=t[h]+step/2
    size=max(.85 if event=='跌落' else 1.1,last-first+.34)
    if size>=b-a-.12:return
    center=(first+last)/2
    begin=round(float(max(a,min(center-size/2,b-size))),3)
    end=round(float(min(b,begin+size)),3)
    anchors=[f['t'] for f in c['frames'] if a<=f['t']<b]
    if not anchors:return
    if not any(begin<=t<end for t in anchors):
        # Keep an observed support frame. Don't invent evidence by drifting
        # into a different burst if the action happened between sparse samples.
        nearest=min(anchors,key=lambda t:abs(t-center))
        if nearest<begin-.25 or nearest>end+.25:return
        begin=max(a,min(begin,round(nearest-.002,3)))
        end=min(b,max(end,round(nearest+.002,3)))
    c.update(start=begin,end=end,reviewNeeded=True)
    c['reason']=c.get('reason','')+' · 按动作峰值裁切，需核对细节'

def rank(line: str,candidates: list[dict],previous: dict | None,context: list[str]) -> list[dict]:
    """Return verified unique intervals in descending score; [] means no evidence."""
    from retrieval import grams
    r=_intent(line,tuple(context or ())[-2:])
    if not r.positive.strip() or not candidates:return []
    groups={}
    for c in candidates:
        if c.get('id') is None or previous and c['id']==previous.get('id'):continue
        groups.setdefault(c['id'],[]).append(c)
    words=grams(r.positive)-STOP
    prev=previous or {}
    prevbody=_body(prev)
    # Counts can be omitted when adjacent captions focus on a gesture.
    # Use them only to break ties after the current interval passed _ground.
    paired=r.event=='展示薄片' and re.search(r'两[片块张]|一对|并排|对比',r.positive)
    pair_times=defaultdict(list)
    if paired:
        for group in groups.values():
            scene=group[0]
            if scene.get('sha') and TWO_SHEETS.search(scene.get('description','')):
                pair_times[scene['sha']].append((scene.get('start',0),scene.get('end',0)))
    # For an operation on a screen, distinction between a stationary
    # tool in the scene and a tool moving over the screen is important.
    tool_positions=defaultdict(list)
    if r.event=='刮擦' and '钥匙' in r.pos:
        for observations in groups.values():
            cue=observations[0]
            if not cue.get('sha') or cue.get('exclude') or cue.get('status','clean')!='clean':continue
            if 'conflict' in cue.get('_queues',()) or re.search(r'待确认|未知|待复核|无动作',cue.get('action','')):continue
            if cue.get('quality',100)<45 or cue.get('end',1)-cue.get('start',0)<.49:continue
            position=re.search('钥匙(?:移至|在|移动到|位于|移到)(左上|左下|右上|右下)',cue.get('description',''))
            if position:tool_positions[cue['sha']].append((cue['id'],cue.get('start',0),position[1]))
    ranked=[]
    for rows in groups.values():
        primary=next((x for x in rows if x.get('_query',r.text)==r.text),None)
        best=max(rows,key=lambda x:float(x.get('_similarity',0)))
        x=primary or best
        positions=tool_positions.get(x.get('sha'),())
        for cid,t,position in positions:
            if cid==x['id'] and any(.35<=abs(t-u)<=3. and position!=other for _,u,other in positions):
                x=dict(x,_movingTool=True)
                break
        tags=_tags(x)
        body=_body(x)
        specific=(r.pos-WEAK)&tags
        common=len(words&grams(body))
        sim=float(x.get('_similarity',0))
        allowed=primary is not None and primary.get('_auto',True)
        same=bool(prev.get('sha') and prev.get('sha')==x.get('sha'))
        gap=x.get('start',0)-prev.get('end',0)
        nearby=same and -.05<=gap<=8
        strength=_ground(r,x,tags,body,sim,allowed,common,nearby)
        if strength is None:continue
        # Additional probes give an independent vote only for visible evidence,
        # never simply for occupying the first place in a short result set.
        score=4.0*strength+min(4,common)*1.35+min(4,len(specific))*1.5
        score+=3.5*len(set(r.scenes)&tags)+1.1*len((r.pos&COLOR)&tags)
        score+=2.5*bool(allowed)+2.0*bool(primary)+max(-1,min(7,(sim-.40)*25)) if sim else 1.5*bool(primary)
        score+=sum(1.6/(1+float(row.get('_order',0))*.25) for row in rows)
        score+=min(2,math.log1p(max(0,float(x.get('_rank',0))))*.4)
        score+=1.8*bool(x.get('best'))+3.0*bool(x.get('favorite'))+3*bool(x.get('corrected'))
        score+=.02*float(x.get('quality',0))
        score+=min(7.,sum(6*v for v in x.get('_traits',{}).values()))
        if re.search('无动作|静止|无明显|没有变化|静置|无操作|无反应',body):score-=5
        if re.search('遮挡|无法辨认|看不清|出画|移出|模糊不清',body):score-=4
        if same:
            score+=6 if nearby else 1 if gap>=0 else -4
            if nearby and gap<=.25:score+=2
        elif prev:
            score+=sum(.5 for k in ('place','lighting','color','sku') if x.get(k) and prev.get(k)==x[k])
            if prev.get('near') and prev.get('near')==x.get('near'):score-=3
        # The full line contains the intended subject and qualifiers.
        # A probe for a single word should not outvote its stronger image
        # match with the original line merely because the probe was frequent.
        if primary is not None and sim:
            score+=max(-4,min(10,(sim-.50)*(16 if strength>=2 else 46)))
        if re.search(r'另一个|换个(?!角度|方向|视角)|另一种|换到|换成|另外|回到|转场|切到',r.positive) and same:score-=7
        if r.event=='解锁' and nearby and re.search('应用|桌面|图标',body):score+=6
        if re.search('植|花盆|多肉|盆栽',r.positive) and re.search('绿植|植物|花盆|盆栽',body):score+=5
        if re.search('盆栽|多肉|花盆|盆景',r.positive) and re.search('盆栽|多肉|花盆|盆景|盆绿植',body):score+=4
        if re.search('地砖|石砖|砖地|砖面',r.positive) and re.search('地砖|石砖|瓷砖|砖地|砖面',body):score+=3
        if r.event=='包装展示':
            if re.search(r'字|印刷|标识|商标|标志|logo',r.positive,re.I):
                score+=min(len(re.findall(r'[A-Za-z\u4e00-\u9fff]',x.get('ocr',''))),16)*.5
                if re.search('指|点|靠近|对准',body):score+=3
            if '薄片' in r.pos or re.search(r'两[张个片件]|双份|两份',r.positive):
                score+=6*bool(re.search(r'两[件个盒张份片]|两套|双份|一对|两个',body))
                score+=2*bool(re.search('二维码|透明片',body))
            if re.search('整套|全套|整体|全貌|完整',r.positive):
                score+=4*bool(re.search('正面|纸盒|包装袋|白色包装|整套|外包装',body))
        if r.event=='滑屏' and re.search(SCREENS,r.positive):
            score+=10*bool(re.search(r'首页|图标|应用|主屏|页面',body))
            score+=5*bool(re.search(r'首页|图标|主屏|桌面',body))
            score+=3*bool(re.search('切换|切至|翻页|下一页',body))
            score-=4*bool(re.search(r'画线|红线|划线|线条|勾勒',body))
        if r.event=='滑屏':
            if _swipe_direction(r.positive)&_swipe_direction(x.get('action','')):score+=6
            if re.search('手机|横屏|竖屏|画面|屏幕',r.positive) and re.search('支架|夹具|底座',prevbody):
                score+=6*bool(re.search('支架|夹具|底座',body))
            if re.search('壁纸|桌面|界面|图标|锁屏|海报|屏',r.positive):
                score-=6*bool(re.search('无变化|不变|静止|未变化|未改变',body))
        if r.event=='对比':
            score+=2*bool(re.search('画面|对比|切换|清晰|反光|倒影',body))
            if re.search('换个角度|换个方向|换个视角|继续',r.positive):
                score+=sum(2 for k in ('place','lighting','color') if x.get(k) and x[k]==prev.get(k))
        if r.event=='液体移动' and nearby and re.search('滴|液|水|印记|圆环',prevbody):score+=3
        if r.event=='刮擦':
            score+=4*bool(re.search(SCRATCH_TOOLS,body))
            if re.search('壁纸|锁屏|屏保',r.positive) and re.search(r'\d[:：]\d{2}',x.get('ocr','')):score+=5
            if re.search('左滑|下滑|触屏|手指轻触',body) and not re.search(SCRATCH_TOOLS,body):score-=4
        if r.event=='开盒':
            score+=3*bool(re.search('露出|开盖|掀盖|内衬',body))
            score+=4*bool(re.search('内衬|内托|盖子|露出手机',body))
        if r.event=='揭膜' and re.search('露出|脱离|移开|剥离|取下',body):score+=2
        if r.event in ('解锁','滑屏') and re.search('图标|界面|主页',body):score+=1
        if r.event=='跌落' and re.search('地面|瓷砖|石板|地砖|地上',body):score+=3
        action=x.get('action','')

        if r.event=='转动' and re.search('翻过|转过|翻面',r.positive):
            score+=8*bool(re.search(r'翻转|翻面|翻过',action))
            score+=6*bool(re.search(r'正面|屏幕朝向|屏幕朝上',action))
            if nearby and '它' in r.positive and not re.search('另一个|另一台|换个',r.positive):score+=22
            if re.search('黑屏|息屏|熄屏',r.positive):score+=8*bool(re.search('黑屏|深色屏幕|息屏|熄屏',body))
        if r.event in ('跌落','捡起','叠放','转动'):
            # Use the phone's own colour rather than clothing or wallpaper.
            target=re.search(r'(酒红|粉|紫|红|绿|蓝|白|黑|银)(?:色)?(?:的|那台|这台|一台)?(?:手机|机身|机子|那台|这台)',r.positive)
            if not target and re.search('同色|同款|同一|一样的',r.positive):
                target=next((m for phrase in reversed(context or ()) if (m:=re.search(r'(酒红|粉|紫|红|绿|蓝|白|黑|银)(?:色)?(?:手机|机身|机子)',phrase))),None)
            if target:
                visible=re.findall(r'(酒红|粉|紫|红|绿|蓝|白|黑|银)(?:色)?(?:的|金属)?(?:手机|机身|机子|背壳|背面|机背)',body)
                if target[1] in visible:score+=9
                elif visible:
                    if r.event in ('跌落','叠放') and target[1] in '蓝白黑绿粉红' and not any(c in ('银','紫','酒红') for c in visible):continue
                    score-=6
        if r.event=='捡起':
            score+=4*bool(re.search(r'地面|地上|地板|地砖|石板|路面',body))
            if re.search(r'翻|转|正面|背面',r.positive):
                score+=4*bool(re.search('翻|转|正面|朝上',action))
                score+=7*bool(re.search('拿起|拾起|抓取',action) and re.search('翻|转',action))
                score+=10*bool(re.search(r'袖|长衣',r.positive) and re.search(r'袖|长衣',body))
                if re.search('酒红|深紫|深红|黑色',r.positive) and re.search('深色手机|酒红手机|紫色手机|黑色手机',body):score+=7
                score-=7*bool(re.search('放置|放下|移至地面',action))
        if r.event=='触摸':
            score+=5*bool(re.search('按压|轻按|触摸',action))
            score-=5*bool(re.search('移开|离开|停止',action))
            if re.search(r'边|角',r.positive):score+=4*bool(re.search('边缘|边框|棱角|边角',action))
        if r.event=='指示':
            score+=4*bool(re.search(r'手指|食指|指尖|拇指',action))
            score+=6*bool(re.search(r'比[划画]|指向|滑动|划动|滑过|划过',action))
        if r.event=='开盒' and re.search('盒盖|掀|开盖',r.positive):
            score+=5*bool(re.search(r'开|揭|掀',action) and re.search(r'取出|掀开|取下|抽出|露出',body))
        if r.event=='包装展示' and re.search('英文|中文|字母|印字|标识|商标',r.positive):
            for direction in ('左下','右下','左上','右上'):
                if direction in r.positive and direction in action:score+=9
            if '手指' in r.positive:
                if re.search('持续|保持|停留|指向',action):score+=4
                score+=7*bool(re.search('拇指|食指|指向|手指|指尖',action))
        if r.event=='叠放':
            # A scene header shared across several intervals cannot certify a stack.
            if re.search('分离|拿开|分开|移开|移走|取走|并排',action):continue
            if re.search('叠放|堆叠|摞|重叠',action):score+=7
        if r.event in ('滑屏','缩放','指示','解锁','刮擦'):
            # Distinctive nouns on the displayed photo carry more than the generic gesture.
            if re.search('海[景浪水面滩边岛]|大海|沙滩',r.positive):
                score+=9*bool(re.search('海[景浪水面滩边岛]|大海|沙滩',body))
            if re.search('锁屏|壁纸|屏保|照片',r.positive):
                distinctive=words-{'锁屏','壁纸','屏保','这张','画面','桌面','屏上','上划','图标','照片','手指','滑动','滑过','钥匙','放大','缩放','缩小'}
                score+=min(10,4*len(distinctive&grams(x.get('description',''))))
        if r.event=='跌落':
            if re.search('桌|茶几',r.positive):
                score+=8*bool(re.search('桌|茶几',body))
            if re.search('裤|口袋|裤兜|手里|手中',r.positive):
                score-=9*bool(re.search('桌|茶几',body))
            if re.search('静止|保持|不动|位置不变',action) and not re.search('落地|掉下|滑落|坠落',action):continue
        if r.event=='转动' and '盒' in r.positive and '盒' in action:score+=8
        if r.event=='折弯':
            score+=7*bool(re.search('弯|对折|弧形',action))
            if '薄片' in r.pos or '膜' in r.positive:
                score+=5*bool(re.search(r'(?:弯折|折弯|拉伸|压弯).{0,4}膜|膜.{0,6}(?:弯|变形|回弹)',action))
                score-=4*bool(re.search('对准手机|贴合屏幕|手机屏幕弯折',action))
            score+=4*bool(re.search('掌心|拱形|弧形|保持',r.positive) and re.search('持续|保持|变形|弧形',action))
            if re.search('捏|松开|回弹|重复|夹',r.positive):score+=4*bool(re.search('拉伸|手指|拇指|两指|松开|拉紧|捏|压',action))
        if r.event=='刮板推膜':
            score+=5*bool(re.search('刮板|刮条|卡片|刮片',action))
            if re.search('上面|上边|上半|顶部',r.positive):score+=3*bool(re.search('自上|从上|上边|上部|上方|顶部',action))
            if re.search('下面|下边|下半|底部',r.positive):score+=3*bool(re.search('自下|从下|下边|下方|底部',action))
        if r.event=='遮光':
            if re.search('挪开|移开|放下|移走|拿开',r.positive):
                score+=7*bool(re.search('移开|离开|拿开|移走|移出|收回',action))
            elif re.search('遮|挡|上方|移回',r.positive):
                score+=7*bool(re.search('回|上方|遮挡|遮住|挡住|遮阳',action))
                score-=6*bool(re.search('移开|移出|离开|拿开',action))
        if r.event=='展示薄片':
            if paired:
                if TWO_SHEETS.search(body):score+=8
                elif ONE_SHEET.search(body):score-=8
                elif any(a<=x.get('end',0)+3 and x.get('start',0)<=b+3 for a,b in pair_times.get(x.get('sha'),())):
                    score+=3
                score+=4*bool(re.search(r'双手持.{0,5}膜|双手.{0,8}(?:片|膜)',action))
            if re.search('举|拿起|抬起|手持',r.positive):
                score+=4*bool(re.search('举|拿起|抬|手持|握',action))
                score-=4*bool(re.search('按压|放下|压住',action))
            if not re.search('移开|拿开|揭|移除|撕',r.positive):score-=7*bool(re.search('移开|拿离|撕开|揭开|取下|移除',action))
            if re.search('灯箱|灯牌|灯光|光源',r.positive):score+=4*bool(re.search('背光|灯光|灯箱|灯条|发光|灯亮',body))
            if '并排' in r.positive:score+=6*bool(re.search('并排|左右|左侧.{0,12}右侧|一排|并列|并拢',body))
            score+=2*bool(re.search('屏幕|手机',action))
            score+=3*bool(re.search('转一转|倾斜|旋转|转动|翻',r.positive) and re.search('转|调整|斜|翻',action))
        if r.event=='展示卡片':
            score+=6*bool(re.search('孔|开口|圆洞|孔位|环形',body))
            score+=4*bool(re.search('举|捏|拿|手持|握',action))
            if not re.search('贴|对准|安装|盖上',r.positive):score-=5*bool(re.search('对准|贴合|按压|盖住|粘上|扣住',action))
        if r.event=='按压':score+=3*bool(re.search('弯|变形|凹|按压|压住',action))
        if r.event=='反光展示':score+=4*bool(re.search('光晕|光带|光条|光斑|反射光',body))
        if re.search('拍|取景',r.positive):
            if re.search('起|升|飞[翔起出]|跳|跃',r.positive):score+=9*bool(re.search('腾空|跃起|升起|飞起|跳起|升空|抛起',action))
            if re.search('回来|跑来|迎面|向镜头|正面',r.positive):score+=6*bool(re.search('靠近|迎面|冲向|正面|向镜头',action))
        if r.event=='转动' and re.search(EVENTS['展示薄片'].intent,r.positive):
            score+=4*bool(re.search('膜|薄片|玻璃|透明片',body))
            if re.search('转|晃',r.positive):score+=2*bool(re.search('转|晃',action))
            score-=6*bool(re.search('无道具|无膜|仅手机',body))
        if r.event=='贴膜' and re.search('立起|立着|支起|站立|竖直',r.positive):
            score+=6*bool(re.search('支架|底座|立式|竖立|直立',body))
            if not re.search('手持|举|拿着',r.positive):score-=3*bool(re.search('手持手机|拿起手机|握着手机',action))
        if r.event=='转动' and re.search('壁纸|屏保|锁屏',r.positive):
            score+=5*bool(re.search('壁纸|屏保|锁屏|屏幕显示|(?<!无)屏幕图案',body))
            score-=5*bool(re.search('屏幕朝下|翻至背面|黑屏|息屏',body))
        if re.search('车|赛车|跑车',r.positive) and re.search('汽车|赛车|车辆|跑车|轿车',body):score+=5
        if re.search('玻璃|透明片',r.positive) and re.search('玻璃|透明片|软膜|贴膜|薄膜',action):score+=3
        if '支架' in r.pos and re.search('支架',body) and not r.event:score+=3*bool(re.search('屏幕|屏显|屏保',action))
        if '双机' in r.pos and re.search('并排|拍到|一排',r.positive):score+=4*bool(re.search('镜头移动|视角|并排|推近|拉远',body))
        if r.event=='跌落' and re.search('移开|移至|捡起|移走|挪开|拿起|静置',action):score-=12
        if '骑行' in r.pos or re.search('骑车|骑行',r.positive):score+=6*bool(re.search('骑行|自行车|单车|脚踏车|车把|骑车',body))
        if r.event=='拆封条':score+=3*bool(re.search('拉|撕|揭',action))
        if r.event=='对比' and re.search('拍到|侧面|底部',r.positive):score+=3*bool(re.search('镜头|角度|移动',action))
        # A probe hit cannot establish modifiers absent from the original tags.
        uncertain=bool(x.get('reviewNeeded') or not allowed or not r.pos<=tags or strength<2
                       or paired and not TWO_SHEETS.search(body)
                       or r.event=='对比' and re.search('堆叠|叠起|叠放',r.positive)
                       or r.event=='跌落' and re.search('静止|不动',action)
                       or r.event=='滑屏' and _swipe_direction(r.positive)-_swipe_direction(action))
        result=dict(x,_rank=round(score,4),_auto=True,reviewNeeded=uncertain)
        if uncertain:
            evidence='、'.join(sorted(specific)) or x.get('action') or '画面相近'
            result['reason']=evidence+' · 需核对细节'
        ranked.append(result)
    ranked.sort(key=lambda c:c['_rank'],reverse=True)
    if ranked and not r.sequence and not r.strict and not re.search('全程|完整|反复|一直|持续|来回|连续|不剪',r.positive):
        if r.event in ('取出','叠放','触摸','跌落') or (r.event=='转动' and re.search('翻过来|翻个面|翻过[去面]',r.positive)):
            _operation_window(ranked[0],r.event)
    return ranked
