"""Visual hints for search, never SKU, safety or automatic approval evidence."""
from pathlib import Path
import numpy as np
import re
MODEL=Path(__file__).resolve().parent/'runtime/models/action-probes.npz'
RULES={
 '黑屏擦拭':r'擦.{0,10}(?:黑屏|息屏|熄屏|没亮)|(?:黑屏|息屏|熄屏|没亮).{0,10}(?:手指|擦|划|滑)|指纹|指印',
 '包装盒':r'包装盒|纸盒|外盒|包装|盒面|盒子|盒身|产品全家福|整套|全套',
 '安装器':r'安装器|对位框|定位框|套框|安装框|贴膜框|贴膜器|取框|拆框|二维码|抽拉|拉条|拉片|两件装',
 '两件装':r'两[张片件份套盒].{0,9}(?:膜|配件|包装|透明|贴片|框)|(?:膜|透明片|安装器).{0,6}两[张片件份套盒]|两件装|双膜',
 '双机':r'双机|两[台部只个].{0,6}(?:手机|屏幕|机器)|两块屏|左右两屏|两机|手机.{0,5}并排|各.{0,4}一台',
 '图标界面':r'应用页|主屏幕|手机桌面|应用图标|桌面图标|图标页|主界面|切换应用',
}
def load(vectors,rows,mask):
    if not MODEL.exists():return {}
    with np.load(MODEL,allow_pickle=False) as data:
        X=(vectors@data['weights']+data['bias'])[rows]
        mid=np.sum(X*mask[:,:,None],axis=1)/np.maximum(1,mask.sum(axis=1,keepdims=True))
        out=np.clip(.52*X.max(axis=1)+.48*mid,0.,1.)
        return {str(k):out[:,j] for j,k in enumerate(data['labels'])}
def hints(q,table):
    return {k:v for k,v in table.items() if re.search(RULES[k],q)}
