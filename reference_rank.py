"""Rank only the supplied clips using frame content; never infer SKU or availability.

A frame embedding compares the subject across backgrounds. Global brightness and
colour have quite different score ranges. For a bounded shortlist we compare
object colours, or local gradients for layout, before selecting a time range.
"""
from functools import lru_cache
import math
import re

from storage import local
import cv2 as cv
import numpy as np


# Qwen image similarity, current mode similarity, local descriptor weight.
# The last term is reserved for evidence inside the indexed interval.
_WEIGHTS = {
    'layout': (.50, .05, .45),
    'object': (.75, .10, .15),
    'mix': (.40, .15, .45),
    'color': (.60, .40, .00),
}
_DETAIL = {'layout':0, 'object':1, 'mix':2}
_FILE = re.compile(r'f[0-9]+\.jpg')
_Y, _X = np.ogrid[-1.:1.:16j, -1.:1.:12j]
_CENTER = np.exp(-1.8*_X**2-5*_Y**2).astype(np.float32)


def _root_hist(values):
    """Unit length square root histogram, robust to a few dominant bins."""
    v=np.sqrt(values.reshape(-1))
    return v/max(float(np.linalg.norm(v)),1e-6)


def _descriptors(bgr):
    frame=cv.resize(bgr,(72,128),interpolation=cv.INTER_AREA)
    gray=cv.cvtColor(frame,cv.COLOR_BGR2GRAY)
    x=cv.Sobel(gray,cv.CV_32F,1,0)
    y=cv.Sobel(gray,cv.CV_32F,0,1)
    strength=cv.magnitude(x,y)
    direction=(cv.phase(x,y,angleInDegrees=True)+15)%180//30
    # Unsigned edge direction distinguishes a horizontal from an upright
    # device while retaining its contour when the reflection inverts.
    hist=np.stack([cv.resize(strength*(direction==i),(12,16),interpolation=cv.INTER_AREA)
                   for i in range(6)],axis=2)
    layout=_root_hist(hist*_CENTER[:,:,None])
    hsv=cv.cvtColor(frame[30:98],cv.COLOR_BGR2HSV)
    obj=_root_hist(cv.calcHist([hsv],[0,1],None,[16,5],[0,180,0,256]))
    middle=_root_hist(cv.calcHist([frame[28:100,4:68]],[0,1,2],None,[8,8,8],[0,256]*3))
    return layout,obj,middle


@lru_cache(maxsize=2048)
def _read(path,mtime_ns,size):
    # Both stat fields belong to the cache key: a rebuilt proxy can keep its URL.
    im=cv.imread(str(path),cv.IMREAD_REDUCED_COLOR_8)
    return _descriptors(im) if im is not None else None


def _match(card,query,kind):
    prefix='/media/'+card['sha']+'/'
    frames=[]
    for sample in card.get('frames',()):
        if not card['start']<=sample['t']<card['end']:continue
        url=sample['url']
        if not url.startswith(prefix):continue
        name=url[len(prefix):]
        if not _FILE.fullmatch(name):continue
        try:
            path=local(card['sha'])/name
            info=path.stat()
            feature=_read(path,info.st_mtime_ns,info.st_size)
        except (OSError,ValueError,cv.error):
            continue
        if feature is not None:frames.append(float(query@feature[kind]))
    if not frames:return None
    # A short gesture can appear in just one frame, but surrounding evidence
    # should still prefer it to an isolated photometric coincidence.
    return .85*max(frames)+.15*sum(frames)/len(frames)


def _scale(values):
    """Comparable within the same search only. Do not amplify numerical noise."""
    out=np.asarray(values,dtype=np.float64)
    mean=float(out.mean())
    return (out-mean)/max(.012,float(out.std()))


def integrate(cards,img,mode,scores,cross_img):
    """Return ranking weights for the existing IDs; inputs are never changed."""
    if not scores:return {}
    cross_img=cross_img or {}
    if mode not in _WEIGHTS or len(scores)<3 or not cross_img:
        weight={'scene':.46,'light':.12,'layout':.43,'mix':.46,'object':.3,'color':.19}.get(mode,.36)
        return {k:(1-weight)*score+weight*cross_img.get(k,score) for k,score in scores.items()}
    keys=list(scores)
    gallery={c['id']:c for c in cards if c['id'] in scores}
    visual,base,detail=_WEIGHTS[mode]
    semantic=[cross_img.get(k) for k in keys]
    present=[i for i,v in enumerate(semantic) if v is not None and math.isfinite(v)]
    first=_scale([scores[k] for k in keys])
    mixed=first.copy()
    if len(present)>2:
        vision=_scale([semantic[i] for i in present])
        mixed[present]=(base*first[present]+visual*vision)/(base+visual)
    if detail:
        # Bound both I/O and CPU. Missing or stale frames leave the base order
        # intact; this path never opens the source video or any external URL.
        kind=_DETAIL[mode]
        query=_descriptors(cv.cvtColor(np.asarray(img.convert('RGB')),cv.COLOR_RGB2BGR))[kind]
        ids=[];values=[]
        # A layout cue is weak when the subject changes, so look further.
        limit=120 if mode=='layout' else 24
        for i in np.argsort(-mixed,kind='stable')[:limit]:
            card=gallery.get(keys[i])
            if not card:continue
            score=_match(card,query,kind)
            if score is not None:
                ids.append(i);values.append(score)
        if len(ids)>2:
            extras=np.clip(_scale(values),-2.,4.)
            mixed[ids]+=extras*(detail/(1-detail))
    return {key:float(value) for key,value in zip(keys,mixed)}
