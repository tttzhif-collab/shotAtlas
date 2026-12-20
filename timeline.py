"""Refine video event edges with timestamped motion, independently of language queries."""
import re,functools
import numpy as np

# Constrain edits to less than one adjacent sample. Motion can localize a
# transition but cannot name it or prove a product claim.
STILL=re.compile(r'无动作|静止|没有明显|无明显|静态|静置|无变化|待确认|保持|固定|不动')
TRANSITION=re.compile(r'拔|推|掀|翻|转|揭|撕|滑|擦|抽|拉|拔|刮|开|合|装|拆|卸|扣|滴|落|摔|扔|压|点|按|划|取|移|拿|提|放|捡|举|抬|切换|靠近|远离|剥|砸|敲|抛')
def refine(block):
    rows=sorted((dict(e) for e in block['events'] if e['end']>e['start']),key=lambda e:e['start'])
    trace=block.get('motion')
    if not trace or len(trace)<5:return rows
    t,m,c=np.asarray(trace,dtype=float).T
    lo,hi=block['lo'],block['hi']
    step=float(np.median(np.diff(t)))
    v=np.convolve(np.minimum(m,72)+c*17,[.23,.54,.23],'same')
    quiet,loud=np.percentile(v,[20,90])
    active=v>max(2.8,quiet*1.65,quiet+.20*(loud-quiet))
    # Bridge a single low-motion frame and reject isolated noise.
    active[1:-1]|=active[:-2]&active[2:]
    active[1:-1]&=active[2:]|active[:-2]
    edges=np.diff(np.r_[0,active,0].astype('i'))
    bursts=[(t[i]-step,t[j-1]+step) for i,j in zip(np.flatnonzero(edges==1),np.flatnonzero(edges==-1)) if j-i>=2]
    for n,row in enumerate(rows):
        a,b=row['start'],row['end']
        act=row['action']
        # A single projected sample represents an interval, not a point.
        if not STILL.search(act) and TRANSITION.search(act):
            overlaps=[(s,e) for s,e in bursts if min(b,e)-max(a,s)>=min(.15,(b-a)*.42)]
            if overlaps:
                start,stop=overlaps[0][0],overlaps[-1][1]
                limit=.44 if len(overlaps)>1 else min(1.,.38+(b-a)*.15)
                if abs(start-a)<=limit:a=start
                if abs(stop-b)<=limit:b=stop
                if b-a>.52 and len(overlaps)==1 and stop-start>.32 and (stop-start)/(b-a)>.32:
                    a=max(a,start-.18);b=min(b,stop+.18)
        if b-a<.56:
            mid=(a+b)/2
            a,b=mid-.29,mid+.29
        row.update(start=round(max(lo,float(a)),3),end=round(min(hi,float(b)),3))
    for prev,nxt in zip(rows,rows[1:]):
        # Adjacent labels may straddle the same keyframe. Retain both
        # observations but isolate changes at a local low-motion point.
        a,b=prev['end'],nxt['start']
        if -.1<=a-b<=.76 and prev['start']<nxt['start'] and prev['end']<nxt['end']:
            middle=(a+b)/2
            k=np.argmin(np.abs(t-middle)*max(loud,5)*2.6+v*.55)
            edge=round(float(t[k]),3)
            if abs(edge-middle)<.22 and prev['start']+.51<=edge<=nxt['end']-.51:
                prev['end']=nxt['start']=edge
    return rows

@functools.lru_cache(maxsize=192)
def _movement(path,stamp):
    import json
    meta=json.loads(path.read_text())
    arr=[(float(t),float(m)+12*float(c)) for z in meta.get('chunks',[]) for t,m,c in z.get('motion',[])]
    if not arr:arr=[(f['t'],f.get('motion',0)) for f in meta.get('frames',[])]
    return np.array(arr,dtype=float)

def focus(clip,query,minimum=0):
    """Find the visible operation inside a long observation.
    Never cross an indexed boundary. A stationary shot or a weak peak
    does not justify manufacturing a tight edit.
    """
    from storage import local
    from director import _event
    a,b=clip['start'],clip['end']
    if not query or clip.get('corrected') or clip.get('_manual') or b-a<1.05:return a,b
    event=_event(query)
    if re.search('先.+再|然后|全程|完整|反复|来回|一直|连续|持续|不剪',query):return a,b
    fast=bool(re.search('跌|摔|掉落|落地|摔下|滑落|坠落|解锁|点亮|亮起|熄灭|扣上|按下|推开|合上|抽出',query))
    if not fast and event not in {'套框','取框','揭膜','抽拉','开盒','取壳','装壳','清理','支架展开','支架合拢','捡起','液体移动','磁吸'}:return a,b
    d=local(clip['sha'])
    try:
        p=d/'visual.json'
        trace=_movement(p,p.stat().st_mtime_ns)
        if not len(trace):
            p=d/'base.json'
            trace=_movement(p,p.stat().st_mtime_ns)
    except (OSError,KeyError,ValueError):return a,b
    if len(trace)<3:return a,b
    within=trace[(trace[:,0]>=a)&(trace[:,0]<b)]
    if len(within)<3:return a,b
    times,values=within.T
    step=float(np.median(np.diff(times)))
    if step<=0:return a,b
    power=values if step>.22 else np.convolve(values,[.2,.6,.2],'same')
    anchor=next((f['t'] for f in clip['frames'] if f['url']==clip.get('_peak')),None)
    baseline=np.percentile(power,20)
    strength=power if anchor is None else power*(.55+.45*np.exp(-np.square((times-anchor)/1.15)))
    k=int(strength.argmax());peak=power[k]
    if peak<max(5.5,baseline*1.65):return a,b
    floor=baseline+(peak-baseline)*(.37 if fast else .23)
    l=h=k
    while l>0 and power[l-1]>=floor:l-=1
    while h+1<len(power) and power[h+1]>=floor:h+=1
    pad=.14 if fast else .36
    left=times[l]-step/2-pad;right=times[h]+step/2+pad
    span=max(minimum,.85 if fast else 1.5,right-left)
    if span>=b-a-.16:return a,b
    if anchor is not None and (anchor<left-.65 or anchor>right+.65):return a,b
    start=round(float(max(a,min(b-span,(left+right-span)*.5))),3)
    stop=round(float(min(b,start+span)),3)
    if not any(start<=f['t']<stop for f in clip['frames']):return a,b
    if clip.get('sku') and not any(start<=f['t']<stop for f in clip.get('badgeEvidence',[])):return a,b
    return start,stop

def uncovered(block,min_sec=.75):
    """Holes in the model's time ranges, not silent changes of the segment status."""
    cursor=block['lo']
    for ev in sorted(block.get('events',[]),key=lambda e:e['start']):
        if ev['start']>=cursor+min_sec:yield cursor,ev['start']
        cursor=max(cursor,ev['end'])
    if block['hi']>=cursor+min_sec:yield cursor,block['hi']

def visual_window(clip,query,profile):
    """Select a connected run of high-scoring frames within a long event.
    Keep a lead and tail around the supporting images. Never change a verified
    range, a product proof, or an instruction requiring the complete take.
    """
    a,b=clip['start'],clip['end']
    if b-a<2.6 or clip.get('_manual') or clip.get('sku') or clip.get('corrected') or clip.get('badgeEvidence'):return a,b
    if re.search('全程|保持|持续|先.+再|完整|反复|来回|不剪|从头到尾|一直|连续|再接着|然后|随后|一直到|全过程',query):return a,b
    frames=sorted((f['t'],profile[f['url']]) for f in clip['frames'] if a<=f['t']<b and f['url'] in profile)
    if len(frames)<3:return a,b
    times,scores=zip(*frames)
    peak=max(scores)
    if peak-min(scores)<.06:return a,b
    lo=hi=scores.index(peak)
    while lo and scores[lo-1]>=peak-.06:lo-=1
    while hi+1<len(scores) and scores[hi+1]>=peak-.06:hi+=1
    left,right=times[lo]-.55,times[hi]+.55
    span=max(1.2,right-left)
    if span>=b-a-.3:return a,b
    start=max(a,min(b-span,(right+left-span)/2))
    return round(start,3),round(min(b,start+span),3)
