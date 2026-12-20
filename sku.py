"""Second pass for printed TORRAS installer badges only. Neither read nor follow QR data."""
import json
from pathlib import Path
import re
import tempfile
import itertools
import os
import engine
import cv2 as cv
import numpy as np
cv.setNumThreads(1)
ROOT=Path(__file__).resolve().parent
def markers(im):
    gray=cv.cvtColor(im,cv.COLOR_BGR2GRAY)
    bw=cv.adaptiveThreshold(gray,255,cv.ADAPTIVE_THRESH_GAUSSIAN_C,cv.THRESH_BINARY_INV,max(25,im.shape[1]//16|1),5)
    contours,h=cv.findContours(bw,cv.RETR_TREE,cv.CHAIN_APPROX_SIMPLE)
    rings=[]
    if h is None:return []
    for i,contour in enumerate(contours):
        j=h[0,i,2]
        if j<0 or h[0,j,2]<0:continue
        k=h[0,j,2]
        center,(w,t),ang=cv.minAreaRect(contour)
        size=(w+t)/2
        if not 5<size<.14*im.shape[1] or abs(w-t)>.48*size:continue
        if not .51*size**2<cv.contourArea(contour)<1.28*size**2:continue
        if not .045*size**2<cv.contourArea(contours[k])<.42*size**2:continue
        rings.append((np.array(center),size))
    out=[]
    for (a,sa),(b,sb),(c,sc) in itertools.permutations(rings[:30],3):
        if max(sa,sb,sc)>1.85*min(sa,sb,sc): continue
        x,y=b-a,c-a
        if x[0]*y[1]-x[1]*y[0]<=0 or x[0]<=abs(x[1]) or y[1]<=abs(y[0]): continue
        u,v=np.linalg.norm(x),np.linalg.norm(y)
        if not (1.6*sa<u<5.1*sa and 1.6*sa<v<5.1*sa and .64<u/v<1.53):continue
        if abs(np.dot(x,y))>.33*u*v:continue
        out.append((a,b,c))
    return out

def panel(im,triangle):
    # Finder center coordinates anchor the title, pill-shaped model field and QR.
    a,b,c=triangle
    dst=np.float32([[175,365],[425,365],[175,615]])
    matrix=cv.getAffineTransform(np.float32([a,b,c]),dst)
    return cv.warpAffine(im,matrix,(600,610),flags=cv.INTER_CUBIC,borderMode=cv.BORDER_REPLICATE)

def inputs():
    entries=json.loads((ROOT/'benchmark/sources.json').read_text())
    for i,r in enumerate(entries):
        folder=ROOT/'data/media'/r['sha256']
        base=json.loads((folder/'base.json').read_text())
        if base['status']!='clean':continue
        yield i,r,folder,base

def locate(folder,base):
    picks=[]
    for f in base['frames']:
        im=cv.imread(str(folder/f['file']))
        parts=markers(im)
        if parts:
            picks.append((f['t'],len(parts),max(np.linalg.norm(t[0]-t[1]) for t in parts)))
    return picks

def full(path,t):
    meta=engine.probe(path)
    args=[engine.FFMPEG,'-nostdin',*engine._GUARD,'-threads','1','-filter_threads','1']
    if meta['pixFmt'] in ('yuv420p','yuv420p10le'):
        args+=['-hwaccel','videotoolbox']
    data=engine._run([*args,'-ss',str(t),'-i',path,'-map',f"0:{meta['index']}",'-frames:v','1','-an','-pix_fmt','bgr24','-f','rawvideo','pipe:1'],30)
    return np.frombuffer(data,np.uint8).reshape(meta['height'],meta['width'],3)

def _norm(text):
    return re.sub("[^A-Z0-9]", "", text.upper())


def evidence(path, folder, base, t):
    im=full(str(path),t)
    pts=markers(im)
    if not pts:
        f=min(base['frames'],key=lambda f:abs(f['t']-t))
        small=cv.imread(str(folder/f['file']))
        pts=[np.array(x)*im.shape[1]/small.shape[1] for x in markers(small)]
    results=[]
    with tempfile.TemporaryDirectory() as work:
        photos=[]
        for tri in pts[:3]:
            crop=panel(im,tri)[:330]
            gray=cv.createCLAHE(clipLimit=2).apply(cv.cvtColor(crop,cv.COLOR_BGR2GRAY))
            for pic in [gray,cv.resize(gray[165:292,155:445],(870,381),interpolation=cv.INTER_CUBIC)]:
                name=str(len(photos))+'.jpg'
                cv.imwrite(str(Path(work)/name),pic)
                photos.append(dict(t=len(photos),file=name))
        if not photos:return []
        lines,n,errors=engine._recognize(Path(work),photos)
        if errors or n!=len(photos):return []
        for j,tri in enumerate(pts[:3]):
            area=[x for x in lines if x['t']==2*j]
            logo=max((x['confidence'] for x in area if _norm(x['text']).endswith('TORRAS')
                      and x['box'][1]<.48), default=0)
            if logo<.3:continue
            candidates=[x for x in area if x['box'][1]+x['box'][3]/2>.45]
            candidates.extend(x for x in lines if x['t']==2*j+1)
            a,b,c=tri
            origin=a-.70*(b-a)-1.46*(c-a)
            hull=np.array([origin,origin+2.4*(b-a),origin+1.32*(c-a),origin+2.4*(b-a)+1.32*(c-a)])
            hull=np.clip(hull/[im.shape[1],im.shape[0]],0,1)
            box=[round(float(x),5) for x in [*hull.min(0),*np.ptp(hull,axis=0)]]
            for x in candidates:
                label={'SUNVIEWAR':'SunView AR','HD':'HD'}.get(_norm(x['text']))
                if label and x['confidence']>=.3:
                    results.append(dict(t=t,text=x['text'],label=label,confidence=x['confidence'],
                                        brandConfidence=logo,box=box))
    return results


def inspect(path,folder,base):
    """Report printed installer family only. Do not infer installed film or phone model."""
    result=dict(status='unknown',brand='',label='',scope='installer',evidence=[],version=1)
    if base['status']!='clean' or base['kind']!='video':return result
    folder=Path(folder)
    picks=sorted(locate(folder,base),key=lambda x:-x[2])
    if len(picks)<2:return result
    selected=[]
    for t,n,size in picks:
        if all(abs(t-old)>.55 for old in selected):selected.append(t)
        if len(selected)>=3:break
    hits={}
    for t in selected:
        for line in evidence(path,folder,base,t):
            key=t,line['label']
            if key not in hits or hits[key]['confidence']<line['confidence']:hits[key]=line
    records=sorted(hits.values(),key=lambda row:row['t'])
    result['evidence']=records
    labels={r['label'] for r in records}
    if len(labels)>1:
        result['status']='conflict'
    elif len(records)>=2 and max(r['confidence'] for r in records)>=.5:
        if records[0]['label']!='HD' or min(r['confidence'] for r in records)>=.5:
            result.update(status='corroborated',label=records[0]['label'],brand='TORRAS')
    return result


if __name__=='__main__':
    import sys
    for i,r,d,b in inputs():
        if sys.argv[1:] and str(i) not in sys.argv[1:]:continue
        result=inspect(r['path'],d,b)
        print(i,result['status'],[(v['t'],v['label'],v['confidence']) for v in result['evidence']],flush=True)
        if result['status']!='unknown':
            dest=d/'identity.json'
            temp=dest.with_suffix('.json.tmp')
            temp.write_text(json.dumps(result,ensure_ascii=False))
            os.replace(temp,dest)
