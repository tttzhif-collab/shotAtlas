"""On-device product evidence from visible printing. Never decode QR data or read path text."""
from __future__ import annotations

import itertools
import re
import tempfile
import unicodedata
from pathlib import Path
import engine
import cv2 as cv
import numpy as np

cv.setNumThreads(1)


def _rings(gray,scale=1.0):
    """Nested borders and dark centres at approximately QR finder proportions."""
    h,w=gray.shape
    block=max(13,min(101,round(.065*w)|1))
    BW=cv.adaptiveThreshold(gray,255,cv.ADAPTIVE_THRESH_GAUSSIAN_C,cv.THRESH_BINARY_INV,block,4)
    contours,hierarchy=cv.findContours(BW,cv.RETR_TREE,cv.CHAIN_APPROX_SIMPLE)
    if hierarchy is None:
        return []
    indices=hierarchy[0,:,2]
    result=[]
    for i in np.flatnonzero(indices>=0):
        j=indices[i]; k=indices[j]
        if k<0:continue
        center,(a,b),_=cv.minAreaRect(contours[i])
        size=(a+b)*.5
        if not max(4,.009*min(h,w)) < size < .16*min(h,w) or abs(a-b)>.67*size:continue
        area=cv.contourArea(contours[i])
        if area<.50*size**2:continue
        inner,(_a,_b),_=cv.minAreaRect(contours[k])
        if np.hypot(center[0]-inner[0],center[1]-inner[1])>.19*size:continue
        if not .023<cv.contourArea(contours[k])/max(area,1)<.47:continue
        result.append((np.asarray(center)/scale,size/scale))
    return sorted(result,key=lambda p:-p[1])[:25]


def _triangles(rings):
    """Fit an oriented triplet to the three QR finder centres."""
    hits=[]
    for (a,s),(b,u),(c,v) in itertools.permutations(rings,3):
        if max(s,u,v)>1.78*min(s,u,v):continue
        x,y=b-a,c-a
        if x[0]*y[1]<=x[1]*y[0] or x[0]<.46*abs(x[1]) or y[1]<.46*abs(y[0]):continue
        sx,sy=np.hypot(*x),np.hypot(*y)
        size=(s+u+v)/3
        if not 1.72*size<sx<4.6*size or not 1.72*size<sy<4.6*size:continue
        cos=abs(np.dot(x,y))/(sx*sy)
        if cos>.38 or not .60<sx/sy<1.64:continue
        rank=np.sqrt(sx*sy)/(1+cos+abs((sx+sy)/size-6.25)*.13)
        hits.append((float(rank),np.float32([a,b,c])))
    return sorted(hits,key=lambda row:-row[0])


def _detector(bgr):
    gray=cv.cvtColor(bgr,cv.COLOR_BGR2GRAY)
    if min(gray.shape)<520:
        gray=cv.resize(gray,None,fx=2,fy=2,interpolation=cv.INTER_CUBIC)
        return _triangles(_rings(gray,2))
    return _triangles(_rings(gray))


def _pick(folder,base):
    """Rank times by marker size and geometry. No source name or action labels."""
    times=[]
    for f in base['frames']:
        small=cv.imread(str(folder/f['file']))
        if small is None:continue
        matches=_detector(small)
        if matches:
            rank=matches[0][0]*(1.12 if len(matches)>1 else 1)
            times.append((rank,f['t']))
    best=[]
    for rank,t in sorted(times,reverse=True):
        if all(abs(t-o)>=.5 for o in best):best.append(t)
        if len(best)>=5:break
    return best


def _frame(source,t,meta):
    args=[engine.FFMPEG,'-nostdin',*engine._GUARD,'-threads','1','-filter_threads','1']
    if meta.get('pixFmt') in {'yuv420p','yuv420p10le'}:
        args+=['-hwaccel','videotoolbox']
    w,h=meta['width'],meta['height']
    # Decode one display-oriented source frame. Limit working size for very large sources.
    ratio=min(1,4096/max(w,h))
    w,h=round(w*ratio),round(h*ratio)
    raw=engine._run([*args,'-ss',str(t),'-i',str(source),'-map',f"0:{meta['index']}",
                     '-frames:v','1','-an','-vf',f'scale={w}:{h}:flags=bicubic',
                     '-pix_fmt','bgr24','-f','rawvideo','pipe:1'],35)
    if len(raw)!=w*h*3:return None
    return np.frombuffer(raw,np.uint8).reshape(h,w,3)


def _fix(original):
    """Return QR-registered logo and model badge crops with source-coordinate boxes."""
    h,w=original.shape[:2]
    factor=min(1,860/min(w,h))
    im=cv.resize(original,None,fx=factor,fy=factor,interpolation=cv.INTER_AREA)
    matches=_detector(im)
    if not matches:
        eq=cv.createCLAHE(clipLimit=3).apply(cv.cvtColor(im,cv.COLOR_BGR2GRAY))
        matches=_triangles(_rings(eq))
    out=[]
    for rank,tri in matches[:3]:
        a,b,c=tri/factor
        origin=a-.70*(b-a)-1.46*(c-a)
        hull=np.array([origin,origin+2.40*(b-a),origin+1.32*(c-a),origin+2.4*(b-a)+1.32*(c-a)])
        hull=np.clip(hull/[w,h],0,1)
        box=[round(float(x),6) for x in [*hull.min(0),*np.ptp(hull,axis=0)]]
        if min(box[2:])<.018:continue
        dst=np.float32([[175,365],[425,365],[175,615]])
        M=cv.getAffineTransform(np.float32([a,b,c]),dst)
        pic=cv.warpAffine(original,M,(600,330),flags=cv.INTER_CUBIC,borderMode=cv.BORDER_REPLICATE)
        out.append((pic,box))
    return out


def _priority(times,duration):
    if not times:return []
    # A single locator only directs a second independent frame read. It cannot confirm a model.
    selected=list(times)
    if len(selected)<3:
        for delta in (-.62,.62):
            t=round(times[0]+delta,4)
            if 0<t<duration-.05 and all(abs(t-p)>=.48 for p in selected):selected.append(t)
    # _pick has already separated up to five views. A late sharp badge
    # is often the second legible view after an occlusion.
    return selected[:5]


def _stretch(plane,low=3.,high=98.):
    a,b=np.percentile(plane,(low,high))
    gain=255/max(10.,b-a)
    return np.clip((plane.astype(np.float32)-a)*gain,0,255).astype(np.uint8)


def _variants(panel):
    """Independent views of the *same* pixels. Never count these as distinct times."""
    mono=cv.cvtColor(panel,cv.COLOR_BGR2GRAY)
    base=cv.createCLAHE(clipLimit=2).apply(mono)
    # A sky/lockscreen reflection can dominate luminance. Separate the warm
    # printing from its surround, without synthesising letters or replacing them.
    b,g,r=cv.split(panel[:165].astype(np.float32))
    chroma=r-.5*(b+g)
    surround=cv.GaussianBlur(chroma,(0,0),20.)
    colour=255-_stretch(chroma-surround,20,98)
    model=mono[165:292,128:472]
    ink=cv.morphologyEx(model,cv.MORPH_BLACKHAT,cv.getStructuringElement(cv.MORPH_ELLIPSE,(23,23)))
    local=255-_stretch(ink,8,99.5)
    yield 1, np.vstack((colour,np.pad(local,((0,38),(128,128)),constant_values=255)))
    yield 0,base

def _needs_original(region):
    found=list(_installer([region]))
    return not found or max(x["confidence"] for x in found)<.5


def _read(regions):
    """Read the contrast-normalized panel first. Recheck only weak/unread panels."""
    if not regions:return []
    grouped=[dict(t=t,box=box,lines=[]) for t,im,box in regions]
    generators=[_variants(im) for _,im,_ in regions]
    with tempfile.TemporaryDirectory(prefix="atlas-print-") as work:
        for view in (1,0):
            photos=[]
            for i,region in enumerate(grouped):
                if view==0 and not _needs_original(region):continue
                idx,img=next(generators[i])
                name=f'{i}-{idx}.png'
                if not cv.imwrite(str(Path(work)/name),img):raise OSError('无法暂存型号局部')
                photos.append(dict(t=i,file=name))
            if not photos:break
            lines,n,errors=engine._recognize(Path(work),photos)
            if n!=len(photos) or errors:
                raise RuntimeError("本机文字识别不完整，型号待确认")
            for line in lines:
                region=grouped[int(line['t'])]
                region['lines'].append({**line,'view':view,'t':region['t']})
    return grouped


_FAMILIES = {
    'HD': '无界 HD',
    'SunView AR': '',  # Literal print only. No approved product mapping.
    '无界 AR': '无界 AR',
    'Ostand': 'Ostand 支点壳',
    'Eagle Eye': '鹰眼镜头膜',
}


def _norm(text):
    return re.sub(r'[^A-Z0-9\u3400-\u9fff]','',unicodedata.normalize('NFKC',text).upper())


def _record(t,label,word,logo,box,scope):
    return dict(t=round(float(t),5),label=label,brand='TORRAS',text=word['text'],
                confidence=float(word['confidence']),brandConfidence=float(logo['confidence']),
                brandText=logo['text'],box=[round(float(x),6) for x in box],scope=scope)


def _installer(regions):
    """Require the logo and the model field on the same rectified installer."""
    for region in regions:
        logos=[]
        labels=[]
        for row in region['lines']:
            x,y,w,h=row['box']
            norm=_norm(row['text'])
            if row['confidence']<.3 or abs(row['tilt'])>.47:continue
            if (.10<=y+h/2<=.46 and w>.34 and
                    re.fullmatch('[A-Z0-9]?TORRAS',norm)):
                logos.append(row)
            if abs(x+w/2-.5)>.17:continue
            if not .53<y+h/2<.88:continue
            if norm=='HD' and w<.32:labels.append(('HD',row))
            if norm=='SUNVIEWAR' and w>.17:labels.append(('SunView AR',row))
        if not logos:continue
        logo=max(logos,key=lambda r:r['confidence'])
        for label,row in labels:
            yield _record(region['t'],label,row,logo,region['box'],'installer')


def _packaging_label(text):
    """Require a family and its object type. 'Ostand' alone may refer to a charger."""
    value=_norm(text)
    matches=[]
    if ('OSTAND' in value or '支点壳' in value) and re.search('手机壳|保护壳|支点壳|CASE',value):
        matches.append('Ostand')
    if ('EAGLEEYE' in value or '鹰眼' in value) and re.search('LENS(?:GLASS|PROTECTOR)|镜头膜|镜头保护膜',value):
        matches.append('Eagle Eye')
    if ('SUNVIEWAR' in value or '无界AR' in value) and re.search('SCREENPROTECTOR|屏幕膜|钢化膜|保护膜',value):
        matches.append('无界 AR' if '无界AR' in value else 'SunView AR')
    if '无界HD' in value and re.search('SCREENPROTECTOR|屏幕膜|钢化膜|保护膜',value):
        matches.append('HD')
    return set(matches)


def _package_rows(lines):
    """Read only tightly grouped packaging type, series, and manufacturer text."""
    frames={}
    for line in lines:
        if line.get('captionCandidate') or line.get('confidence',0)<.5:continue
        if not line.get('box') or len(line['box'])!=4:continue
        frames.setdefault(line['t'],[]).append(line)
    for t,rows in frames.items():
        if len(rows)>30:continue
        for logo in rows:
            name=_norm(logo['text'])
            if not re.match(r'^[A-Z0-9]?TORRAS',name):continue
            x,y,w,h=logo['box']
            nearby=[logo]
            for line in rows:
                a,b,c,d=line['box']
                if (line is not logo and abs(line.get('tilt',0)-logo.get('tilt',0))<.24
                    and abs(b+d/2-y-h/2)<min(.16,4*max(d,h))
                    and (abs(x-a)<.085 or abs((x+w/2)-(a+c/2))<.09)):
                    nearby.append(line)
            if len(nearby)>4:continue
            phrases=' '.join(row['text'] for row in nearby)
            for label in _packaging_label(phrases):
                words=[row for row in nearby if re.search('OSTAND|支点壳|EAGLEEYE|鹰眼|无界|SUNVIEWAR',_norm(row['text']))]
                if not words:continue
                rect=np.asarray([row['box'] for row in nearby])
                lo=rect[:,:2].min(0)
                hi=(rect[:,:2]+rect[:,2:]).max(0)
                word=dict(text=phrases,confidence=min(row['confidence'] for row in nearby))
                yield _record(t,label,word,logo,[*lo,*(hi-lo)],'package')


def _combine(rows):
    """Duplicate views/regions never count as additional temporal evidence."""
    result=dict(status='unknown',version=2,brand='',label='',sku='',scope='installer',
                evidence=[],reason='未见两处独立且一致的品牌与型号印字')
    by_source={}
    for rec in rows:
        key=rec['t'],rec['label'],rec['scope']
        old=by_source.get(key)
        if old is None or (rec['confidence'],rec['brandConfidence'])>(old['confidence'],old['brandConfidence']):
            by_source[key]=rec
    evidence=sorted(by_source.values(),key=lambda item:item['t'])
    result['evidence']=evidence
    if len({item['label'] for item in evidence})>1:
        result.update(status='conflict',reason='同一原片出现不同的型号印字，请逐个区间核对')
        return result
    # An isolated weak reading never cancels a corroborated one of the same
    # label. It also cannot be used to satisfy the independent-frame rule.
    usable=[row for row in evidence if row['confidence']>=.5 and row['brandConfidence']>=.3]
    for scope in ('installer','package','lens-card'):
        proof=[row for row in usable if row['scope']==scope]
        if len(proof)<2 or proof[-1]['t']-proof[0]['t']<.48:continue
        if scope=='package' and not any(row['confidence']>=.75 for row in proof):continue
        label=proof[0]['label']
        name=_FAMILIES[label]
        mapping=f'按产品档案对应{name}' if name else '未核实与产品档案的对应关系，仅保留印字原文'
        if scope=='lens-card':
            reason=f'{len(proof)} 帧均能核对 TORRAS 印字、橙色缺角安装卡及三环结构。按档案归为{name}，未读到系列名，手机机型和实际装配状态未确认。'
        elif scope=='package':
            reason=f'{len(proof)} 帧均读到 TORRAS 和相邻的包装品名。{mapping}，仅指包装。'
        else:
            reason=f'{len(proof)} 帧均读到 TORRAS，安装器二维码上方的印字均为 {label}。{mapping}，仅指安装器。'
        result.update(status='corroborated',brand='TORRAS',label=label,sku=name,scope=scope,
                      evidence=proof,reason=reason)
        return result
    return result


# Additional probes operate only on pixels and aligned OCR from the current
# video. The card's family is a catalogue inference, never a literal OCR hit.
_CARD_DST=np.float32([[130,340],[300,430],[130,520]])
_CARD_SIZE=(520,700)


def _lens_cards(img):
    """Detect a die-cut three-aperture applicator; phone backs alone do not qualify."""
    h,w=img.shape[:2]
    warm=cv.inRange(cv.cvtColor(img,cv.COLOR_BGR2HSV),(0,97,105),(20,255,255))
    if cv.countNonZero(warm)<h*w*.007:return []
    kernel=cv.getStructuringElement(cv.MORPH_ELLIPSE,(3,3))
    mask=cv.morphologyEx(warm,cv.MORPH_CLOSE,kernel)
    contours,hier=cv.findContours(mask,cv.RETR_CCOMP,cv.CHAIN_APPROX_SIMPLE)
    found=[]
    if hier is None:return found
    for outer,contour in enumerate(contours):
        if hier[0,outer,2]<0 or hier[0,outer,3]>=0:continue
        area=cv.contourArea(contour)
        if not .009*h*w<area<.72*h*w:continue
        holes=[]
        for idx in np.flatnonzero(hier[0,:,3]==outer):
            ring=contours[idx]
            if len(ring)<6:continue
            a=cv.contourArea(ring)
            if not .016*area<a<.22*area or a<.001*h*w:continue
            (x,y),(u,v),_=cv.fitEllipse(ring)
            if min(u,v)<.52*max(u,v) or min(u,v)<4:continue
            if not .83<a/(np.pi*u*v*.25)<1.12:continue
            holes.append((np.array([x,y]),np.sqrt(u*v),min(u,v)/max(u,v)))
        if len(holes)!=3:continue
        for (tl,u,s1),(tr,v,s2),(bl,z,s3) in itertools.permutations(holes):
            if max(u,v,z)>1.32*min(u,v,z):continue
            x,y=tr-.5*(tl+bl),bl-tl
            if x[0]*y[1]<=x[1]*y[0] or min(x[0],y[1])<=0:continue
            width,height=np.hypot(*x),np.hypot(*y)
            size=(u+v+z)/3
            if not .62*height<width<1.56*height:continue
            if not .93*size<height<1.62*size or not .8*size<width<1.42*size:continue
            cosine=abs(np.dot(x,y))/(width*height)
            if cosine>.40:continue
            tri=np.float32([tl,tr,bl])
            M=cv.getAffineTransform(tri,_CARD_DST)
            plate=cv.warpAffine(warm,M,_CARD_SIZE)
            # Require a coloured header and footer, plus a missing corner
            # opposite the logo. A triangular array of camera rings is insufficient.
            if plate[81:214,218:390].mean()<152 or plate[604:652,92:376].mean()<122:continue
            if plate[93:189,73:146].mean()>92:continue
            rank=float(size*(s1+s2+s3)/(1+cosine))
            found.append((rank,tri/[w,h]))
    return sorted(found,key=lambda item:-item[0])


def _case_regions(lines):
    """A localized bilingual package needs a full-size second reading."""
    for line in lines:
        if line.get('confidence',0)<.3 or line.get('captionCandidate'):continue
        if _norm(line['text']) not in ('TORRASSTANDCASE','TORRASOSTANDCASE'):continue
        x,y,w,h=line['box']
        if w<.065 or h<.008:continue
        # Include the Chinese title just above the English one. Do not pool
        # across arbitrary positions, times, captions or nearby accessories.
        yield float(line['confidence']*w),line['t'],line


def _ranked_regions(rows,count=4):
    best=[]
    for _,t,box in sorted(rows,key=lambda row:-row[0]):
        if all(abs(t-k)>=.48 for k,_ in best):
            best.append((t,box))
            if len(best)>=count:break
    return best


def _panels(regions):
    if not regions:return []
    with tempfile.TemporaryDirectory(prefix='atlas-surfaces-') as raw:
        root=Path(raw);photos=[]
        for i,(_,_,image) in enumerate(regions):
            name=str(i)+'.png'
            if not cv.imwrite(str(root/name),image):raise OSError('无法暂存型号印字')
            photos.append(dict(t=i,file=name))
        lines,n,errors=engine._recognize(root,photos)
        if n!=len(photos) or errors:raise RuntimeError('印字复查未完成')
    return [[r for r in lines if r['t']==i] for i in range(len(regions))]


def _lens_evidence(folder,frames):
    choices=[];files={}
    for f in frames:
        p=folder/f['file'];files[f['t']]=p
        img=cv.imread(str(p))
        if img is None:raise OSError('缺少型号核对画面')
        for score,tri in _lens_cards(img)[:1]:
            choices.append((score,f['t'],tri))
    selected=_ranked_regions(choices,6)
    if len(selected)<2:return
    panels=[]
    for t,tri in selected:
        im=cv.imread(str(files[t]))
        M=cv.getAffineTransform(np.float32(tri*im.shape[1::-1]),_CARD_DST)
        panel=cv.warpAffine(im,M,_CARD_SIZE,flags=cv.INTER_CUBIC)
        panels.append((t,tri,panel))
    for (t,tri,_),lines in zip(panels,_panels(panels)):
        for row in lines:
            x,y,w,h=row['box']
            if _norm(row['text'])!='TORRAS' or row['confidence']<.75:continue
            if not .48<x+w/2<.79 or not .085<y+h/2<.265 or not .24<w<.64:continue
            inverse=cv.getAffineTransform(_CARD_DST,np.float32(tri))
            corners=np.float32([[20,55],[466,55],[466,670],[20,670]])
            bounds=np.clip(cv.transform(corners[None],inverse)[0],0,1)
            rec=_record(t,'Eagle Eye',row,row,[*bounds.min(0),*np.ptp(bounds,axis=0)],'lens-card')
            rec.update(basis='TORRAS 印字、橙色缺角安装卡及三个等径环孔',
                       ringCenters=tri.round(6).tolist(),inferredFamily=True)
            yield rec
            break


def _stand_case(t,box,lines):
    for product in lines:
        if _norm(product['text']) not in ('TORRASSTANDCASE','TORRASOSTANDCASE'):continue
        if product['confidence']<.5:continue
        x,y,w,h=product['box']
        for sub in lines:
            if '支点壳' not in _norm(sub['text']) or sub['confidence']<.5:continue
            a,b,c,d=sub['box']
            if not 0<y+h/2-b-d/2<2.6*max(h,d) or min(x+w,a+c)<=max(a,x):continue
            rec=_record(t,'Ostand',product,product,box,'package')
            rec.update(supportText=sub['text'],supportConfidence=sub['confidence'],
                       basis='同一包装的中英文品名及品牌')
            return rec


def _case_evidence(path,base):
    selected=_ranked_regions(_case_regions(base.get('ocr',[])))
    if len(selected)<2:return
    meta=base if 'index' in base else engine.probe(path)
    panels=[]
    for t,line in selected:
        frame=_frame(path,t,meta)
        if frame is None:continue
        H,W=frame.shape[:2]
        x,y,w,h=line['box']
        a,b=(x+w/2)*W,(y+h/2)*H
        # Vision tilt is signed baseline rise divided by the bounding-box
        # height. Preserve the original glyph aspect ratio in this new view.
        angle=np.degrees(np.arctan2(-line.get('tilt',0)*h*H,w*W))
        M=cv.getRotationMatrix2D((a,b),float(angle),680/(w*W))
        M[:,2]+=np.array([530-a,400-b])
        crop=cv.warpAffine(frame,M,(1060,620),flags=cv.INTER_CUBIC)
        inv=cv.invertAffineTransform(M)
        corners=np.float32([[0,0],[1060,0],[1060,620],[0,620]])
        bounds=np.clip(cv.transform(corners[None],inv)[0]/[W,H],0,1)
        panels.append((t,[*bounds.min(0),*np.ptp(bounds,axis=0)],crop))
        del frame
    for (t,box,_),lines in zip(panels,_panels(panels)):
        proof=_stand_case(t,box,lines)
        if proof:yield proof


def enrich(path,folder,base,prior):
    """Apply new structure and bilingual checks to an existing v2 readout."""
    if base.get('status')!='clean' or base.get('kind')!='video':return _combine([])
    if prior.get('error') or prior.get('version')!=2:raise ValueError('需先完成基础型号识别')
    extra=list(_lens_evidence(Path(folder),base.get('frames',[])))
    extra.extend(_case_evidence(path,base))
    result=_combine([*prior['evidence'],*extra]) if extra else dict(prior)
    result['surfaceRevision']=1
    return result


def inspect(path,folder,base):
    """Return series evidence only. Caller controls index writeback and time overlap."""
    folder=Path(folder)
    if base.get('status')!='clean' or base.get('kind')!='video':
        return dict(_combine([]),reason='仅对已核准的视频原片执行跨帧型号识别')
    rows=list(_package_rows(base.get('ocr',[])))
    try:
        times=_priority(_pick(folder,base),base['duration'])
        if times:
            meta=base if 'index' in base else engine.probe(path)
            crops=[]
            for t in times:
                frame=_frame(path,t,meta)
                if frame is None:continue
                crops.extend((t,view,box) for view,box in _fix(frame))
                del frame
            rows.extend(_installer(_read(crops)))
        return enrich(path,folder,base,_combine(rows))
    except Exception as exc:
        return dict(_combine([]),reason='未完成本机型号识别，请人工复核',error=type(exc).__name__)
