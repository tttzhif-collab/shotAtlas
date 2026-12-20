/* ShotAtlas • local NLE timeline. Positions/durations are seconds, quantized on
 * the sequence frame grid. Source intervals stay in original media seconds.
 * Pure edit routines are also used by studio_timeline_test.cjs. */
(() => {
'use strict'
const uid=()=>crypto.randomUUID()
const EPS=1e-6
const clamp=(v,a,b)=>Math.max(a,Math.min(b,v))
const frame=(p,v)=>Math.round(v*p.fps)/p.fps
const end=c=>c.start+c.duration
const copy=v=>JSON.parse(JSON.stringify(v))
const need=(ok,msg)=>{if(!ok)throw new Error(msg)}
const trackFor=(p,id)=>p.tracks.find(t=>t.id===id)
const isMain=(p,id)=>trackFor(p,id)?.kind==='video'
const av=c=>['video','audio'].includes(c.kind)
const moving=c=>av(c)&&!c.props?.freeze
const curved=c=>moving(c)&&['easeIn','easeOut'].includes(c.props?.curve)
const compatible=(t,c)=>({
  video:['video','image'],overlay:['video','image','sticker','text'],
  text:['text','sticker'],effect:['effect','sticker'],voice:['audio'],music:['audio'],sound:['audio']
}[t?.kind]?.includes(c.kind))
const locked=(p,c)=>c.locked||trackFor(p,c.track)?.locked
// The library stores millisecond cue points. Adjacent cuts can differ by
// less than half a frame after snapping, without sharing an output frame.
const overlap=(p,a,b)=>a.track===b.track&&
  frame(p,end(b))>frame(p,a.start)&&frame(p,end(a))>frame(p,b.start)
const selected=(p,ids)=>{
  const groups=new Set(p.clips.filter(c=>ids.has(c.id)&&c.group).map(c=>c.group))
  return p.clips.filter(c=>ids.has(c.id)||(c.group&&groups.has(c.group)))
}
const ids=rows=>rows.map(c=>c.id)
function validTarget(p,c){
  const t=trackFor(p,c.track)
  need(t,'目标轨道不存在。请重新选择轨道')
  need(!t.locked,'请先解锁「'+t.name+'」')
  need(compatible(t,c),'「'+t.name+'」不支持这种素材，请换一条轨道')
  need(c.start>=-EPS&&c.duration>=1/p.fps-EPS,'片段至少保留一帧')
}
function assertFree(p,rows){
  const changing=new Set(ids(rows))
  for(const c of rows){
    validTarget(p,c)
    need(!p.clips.some(other=>!changing.has(other.id)&&overlap(p,c,other)),'同轨已有片段，请移到空白处或其他轨道')
  }
}
function sourceTime(c,t){
  const a=Number(c.in)||0
  if(!moving(c))return a
  const ratio=t/c.duration
  const slow=c.props?.curve==='easeIn'?.5:c.props?.curve==='easeOut'?1.5:1
  const phase=ratio<.5?ratio*slow:1-(1-ratio)*(2-slow)
  return c.props?.reverse?c.out-(c.out-a)*phase:a+(c.out-a)*phase
}
// Keep key values at both new cut edges, including sparsely keyed attributes.
function sliceKeys(keys,a,b){
  if(!keys?.length)return []
  const sorted=keys.slice().sort((l,r)=>l.t-r.t)
  const fields=['x','y','scale','rotation','opacity','volume','brightness','contrast','saturation']
  const inside=sorted.filter(k=>k.t>a+EPS&&k.t<b-EPS).map(k=>({...k,t:k.t-a}))
  const boundary=t=>{
    const key={t:t-a}
    for(const field of fields){
      const points=sorted.filter(k=>Number.isFinite(k[field]))
      if(!points.length)continue
      const left=points.filter(k=>k.t<=t).pop()||points[0]
      const right=points.find(k=>k.t>=t)||points.at(-1)
      const f=right.t===left.t?0:(t-left.t)/(right.t-left.t)
      key[field]=left[field]+(right[field]-left[field])*f
    }
    return key
  }
  return [boundary(a),...inside,boundary(b)]
}
// A two-rate ramp becomes constant-rate segments at its internal breakpoint
// when cut. Neither playback direction nor the original material is changed.
function slice(p,c,a,b){
  need(b-a>=1/p.fps-EPS&&c.start+a>=-EPS,'请至少保留一帧，并将片段放在时间线内')
  const points=[a,b],mid=frame(p,c.start+c.duration/2)-c.start
  if(curved(c)&&mid-a>=1/p.fps-EPS&&b-mid>=1/p.fps-EPS)points.splice(1,0,mid)
  return points.slice(1).map((hi,i)=>{
    const lo=points[i]
    const part={...c,props:{...c.props},id:i?uid():c.id,start:lo===0?c.start:frame(p,c.start+lo),
      duration:hi-lo,manual:true,keys:sliceKeys(c.keys,lo,hi)}
    if(moving(c)){
      const first=sourceTime(c,lo),last=sourceTime(c,hi)
      const low=c.minIn??c.in, high=c.maxOut??c.out
      part.in=Math.min(first,last)
      part.out=Math.max(first,last)
      need(part.in>=low-EPS&&part.out<=high+EPS,'已到可用原片边界')
      part.in=Math.max(low,part.in)
      part.out=Math.min(high,part.out)
      if(curved(c)){
        part.props.speed=(part.out-part.in)/part.duration
        part.props.curve='none'
      }
    }
    if(lo>EPS){
      part.props.transition='none';part.props.fadeIn=0
      if(c.props.animation&&!['none','type'].includes(c.props.animation))part.props.entryOffset=(c.props.entryOffset||0)+lo
    }
    if(hi<c.duration-EPS)part.props.fadeOut=0
    for(const k of ['fadeIn','fadeOut'])if(part.props[k])part.props[k]=Math.min(part.props[k],part.duration)
    return part
  })
}
function split(p,rows,time){
  const at=frame(p,time),after=[],groups=new Map(),splitIds=new Map()
  const target=rows.length?rows:p.clips.filter(c=>!locked(p,c))
  const crossing=target.filter(c=>at-c.start>=1/p.fps-EPS&&end(c)-at>=1/p.fps-EPS)
  need(crossing.length,'请将播放头移到所选片段内部')
  need(!crossing.some(c=>locked(p,c)),'请先解锁片段及轨道')
  p.clips=p.clips.flatMap(c=>{
    if(!crossing.includes(c))return c
    const cut=at-c.start
    const left=slice(p,c,0,cut),right=slice(p,c,cut,c.duration)
    right[0].id=uid()
    splitIds.set(c.id,right[0].id)
    if(c.group){
      if(!groups.has(c.group))groups.set(c.group,uid())
      right.forEach(item=>{item.group=groups.get(c.group)})
    }
    after.push(...right)
    return [...left,...right]
  })
  for(const c of after)if(c.syncTo&&splitIds.has(c.syncTo))c.syncTo=splitIds.get(c.syncTo)
  return ids(after)
}
function shift(p,rows,delta){
  if(Math.abs(delta)<EPS)return
  need(!rows.some(c=>locked(p,c)),'后方有锁定片段，操作已取消')
  for(const c of rows){
    const next=c.start+delta
    need(next>=-EPS,'此操作会将片段移动到时间线之前')
    c.start=Math.max(0,next);c.manual=true
  }
}
function erase(p,rows,ripple,magnet){
  const targets=new Set(ids(rows))
  const kept=p.clips.filter(c=>!targets.has(c.id))
  for(const c of kept){
    if(!ripple&&!(magnet&&isMain(p,c.track)))continue
    const removed=rows.filter(r=>r.track===c.track&&end(r)<=c.start+EPS)
    shift(p,[c],-removed.reduce((total,r)=>total+r.duration,0))
  }
  p.clips=kept
}
function magnetPlace(p,c){
  const sorted=p.clips.filter(other=>other.track===c.track).sort((l,r)=>l.start-r.start)
  const index=sorted.findIndex(other=>c.start<other.start+other.duration/2)
  const offset=index<0?sorted.length:index
  c.start=offset?end(sorted[offset-1]):0
  if(offset<sorted.length)shift(p,sorted.slice(offset),Math.max(0,end(c)-sorted[offset].start))
}
function place(p,c,magnet=false){
  validTarget(p,c)
  need(!p.clips.some(old=>old.id===c.id),'片段编号重复')
  if(magnet&&isMain(p,c.track))magnetPlace(p,c)
  assertFree(p,[c])
  p.clips.push(c)
  return c
}
function move(p,rows,delta,dest,magnet){
  const moved=rows.map(c=>({...c,start:rows.length>1?c.start+delta:frame(p,c.start+delta),track:dest||c.track,manual:true}))
  need(moved.every(c=>c.start>=-EPS),'片段不能移到时间线之前')
  for(const c of moved)c.start=Math.max(0,c.start)
  if(magnet&&rows.length===1&&(isMain(p,rows[0].track)||isMain(p,moved[0].track))){
    erase(p,rows,false,true)
    place(p,moved[0],true)
  }else{
    assertFree(p,moved)
    const byId=new Map(moved.map(c=>[c.id,c]))
    p.clips=p.clips.map(c=>byId.get(c.id)||c)
  }
  return ids(moved)
}
function trim(p,c,side,at,magnet){
  const t=frame(p,at)
  const parts=side==='left'?slice(p,c,t-c.start,c.duration):slice(p,c,0,t-c.start)
  p.clips=p.clips.filter(r=>r.id!==c.id)
  if(magnet&&isMain(p,c.track)){
    if(side==='left')shift(p,parts,c.start-parts[0].start)
    shift(p,p.clips.filter(other=>other.track===c.track&&other.start>=end(c)-EPS),end(parts.at(-1))-end(c))
  }
  assertFree(p,parts)
  p.clips.push(...parts)
  return ids(parts)
}
function paste(p,rows,time,magnet,dest){
  const start=Math.min(...rows.map(c=>c.start)),groups=new Map()
  const items=copy(rows).sort((l,r)=>l.start-r.start)
  const remap=new Map(items.map(c=>[c.id,uid()]))
  for(const c of items){
    c.id=remap.get(c.id);c.start=frame(p,time)+(c.start-start);c.manual=true
    if(c.syncTo)c.syncTo=remap.get(c.syncTo)||c.syncTo
    if(dest)c.track=dest
    if(c.group){if(!groups.has(c.group))groups.set(c.group,uid());c.group=groups.get(c.group)}
    place(p,c,magnet&&items.length===1)
  }
  return ids(items)
}
// A duplicate must not cover an adjacent edit. Find a common free span for
// every member of the selection while keeping cross-track offsets intact.
function duplicate(p,rows,magnet){
  const start=Math.min(...rows.map(c=>c.start))
  let at=Math.max(...rows.map(end))
  if(!magnet||rows.length>1){
    const nextByTrack=new Map()
    for(const c of p.clips){
      if(!nextByTrack.has(c.track))nextByTrack.set(c.track,[])
      nextByTrack.get(c.track).push(c)
    }
    const tracks=new Set(rows.map(r=>r.track))
    const blocked=Array.from(tracks).flatMap(track=>nextByTrack.get(track))
      .sort((a,b)=>a.start-b.start)
    const length=at-start
    for(const original of blocked){
      if(frame(p,original.start)>=frame(p,at+length))break
      if(frame(p,end(original))>frame(p,at))at=end(original)
    }
  }
  return paste(p,rows,at,magnet)
}
const trackTypes={overlay:'画中画',text:'字幕',effect:'特效',voice:'配音',music:'音乐',sound:'音效'}
function addTrack(p,kind){
  need(Object.hasOwn(trackTypes,kind),'未知轨道类型')
  need(p.tracks.length<80,'每个工程最多 80 条轨道')
  const suffix=p.tracks.filter(t=>t.kind===kind).length+1
  const t={id:'t'+uid().replaceAll('-',''),name:trackTypes[kind]+' '+suffix,kind,locked:false,muted:false,hidden:false}
  const prev=p.tracks.map(t=>t.kind).lastIndexOf(kind)
  p.tracks.splice(prev<0?p.tracks.length:prev+1,0,t)
  return t
}
function detach(p,rows){
  const result=[]
  for(const c of rows){
    need(c.kind==='video'&&c.hasAudio&&!c.props?.freeze&&!c.props?.detached,'请选择带原声且尚未分离的视频片段')
    const track=p.tracks.find(t=>['voice','sound'].includes(t.kind)&&!t.locked&&!t.muted&&!t.hidden&&
      !p.clips.some(other=>overlap(p,other,{...c,track:t.id})))||addTrack(p,'voice')
    const audio={...copy(c),track:track.id,id:uid(),group:'',kind:'audio',name:(c.name||'视频')+' · 原声',
      manual:true,syncTo:c.id,keys:(c.keys||[]).filter(k=>k.volume!=null).map(({t,volume})=>({t,volume})),
      props:{...c.props,muted:false,transition:'none'}}
    c.props={...c.props,muted:true,detached:true};c.manual=true
    place(p,audio);result.push(audio.id)
  }
  return result
}
function freeze(p,c,time){
  need(c.kind==='video'&&!c.props?.freeze,'请先选择普通视频')
  const offset=clamp(frame(p,time-c.start),0,Math.max(0,c.duration-1/p.fps))
  const still=clamp(sourceTime(c,offset),c.in,Math.max(c.in,c.out-1/p.fps))
  c.props={...c.props,freeze:true,reverse:false,speed:1,curve:'none',muted:true}
  c.in=still;c.manual=true
}
const titles={split:'分割',copy:'复制',cut:'剪切',paste:'粘贴',duplicate:'创建副本',delete:'删除',
  ripple:'波纹删除',group:'组合',ungroup:'解除组合',detach:'分离音频',reverse:'倒放',freeze:'定格当前帧',
  mark:'添加标记',markerEdit:'更新标记',move:'移动片段',trim:'调整入出点',newTrack:'添加轨道',reorder:'调整轨道顺序',
  removeTrack:'移除空轨道',locked:'锁定轨道',muted:'轨道静音',hidden:'隐藏轨道',unmark:'移除标记'}
// Apply edits transactionally on an isolated draft. A failed multi-clip edit
// must not move even one clip, or enter the host's undo stack.
function edit(project,selection,time,op,arg={},magnet=false){
  const p={...project,tracks:project.tracks.map(t=>({...t})),clips:project.clips.map(c=>({...c})),
    markers:[...(project.markers||[])]}
  const rows=selected(p,selection)
  let result=ids(rows)
  if(op==='mark'){
    const at=frame(p,time)
    need(!p.markers.some(m=>Math.abs(at-m.time)<EPS),'此处已经有标记')
    p.markers.push({time:at,label:'标记 '+(p.markers.length+1)})
    p.markers.sort((a,b)=>a.time-b.time)
  }else if(op==='markerEdit'){
    const item=p.markers[arg.index]
    need(item,'标记已变化，请重试')
    const at=frame(p,arg.at??item.time)
    need(at>=0&&!p.markers.some(m=>m!==item&&Math.abs(at-m.time)<EPS),'此处已经有标记')
    p.markers[arg.index]={...item,time:at,label:String(arg.label||item.label).slice(0,80)}
    p.markers.sort((a,b)=>a.time-b.time)
  }else if(op==='unmark')p.markers.splice(arg.index,1)
  else if(op==='newTrack')addTrack(p,arg.kind)
  else if(['hidden','locked','muted','reorder','removeTrack'].includes(op)){
    const track=trackFor(p,arg.id)
    need(track,'轨道已变化，请重试')
    if(op==='reorder'){
      const to=p.tracks.findIndex(t=>t.id===arg.to)
      need(to>=0,'请拖到目标轨道上')
      p.tracks.splice(p.tracks.indexOf(track),1);p.tracks.splice(to,0,track)
    }else if(op==='removeTrack'){
      need(!['v1','v2','sub','fx','voice','bgm','sfx'].includes(track.id)&&!track.locked&&!p.clips.some(c=>c.track===track.id),'只可移除空的扩展轨道')
      p.tracks.splice(p.tracks.indexOf(track),1)
    }else track[op]=!track[op]
  }else if(op==='paste'){
    need(arg.items?.length,'请先复制时间线上的片段')
    result=paste(p,arg.items,time,magnet,arg.track)
  }else if(op==='split')result=split(p,rows,time)
  else{
    need(rows.length,'请先选择片段')
    need(!rows.some(c=>locked(p,c)),'请先解锁片段及轨道')
    switch(op){
      case 'delete':case 'ripple':case 'cut':erase(p,rows,op==='ripple',magnet);result=[];break
      case 'duplicate':result=duplicate(p,rows,magnet);break
      case 'move':result=move(p,rows,arg.delta,arg.track,magnet);break
      case 'trim':{
        const c=rows.find(c=>c.id===arg.id)||rows[0]
        result=trim(p,c,arg.side,arg.at,magnet);break
      }
      case 'detach':result=detach(p,rows);break
      case 'group':case 'ungroup':{
        need(op==='ungroup'?rows.some(c=>c.group):rows.length>1,'请多选片段或选中一个组合')
        const group=op==='group'?uid():''
        for(const c of rows){c.group=group;c.manual=true}
        break
      }
      case 'reverse':
        need(rows.every(c=>moving(c)),'请选择普通视频或音频')
        for(const c of rows){c.props={...c.props,reverse:!c.props?.reverse};c.manual=true}
        break
      case 'freeze':
        need(rows.length===1,'请单选要定格的视频片段')
        freeze(p,rows[0],time);break
      default:throw new Error('未知时间线操作')
    }
  }
  return {clips:p.clips,tracks:p.tracks,markers:p.markers,selection:result}
}
function tc(seconds,fps,short=false){
  const n=Math.max(0,Math.round(seconds*fps)),s=Math.floor(n/fps)
  const pad=v=>String(v).padStart(2,'0')
  return ((s>=3600||!short)?pad(Math.floor(s/3600))+':':'')+pad(Math.floor(s/60)%60)+':'+pad(s%60)+(short&&!(n%fps)?'':':'+pad(n%fps))
}
function snap(p,at,anchors,px){
  let best=7,point=null
  for(const anchor of anchors){
    const distance=Math.abs(anchor-at)*px
    if(distance<best){point=anchor;best=distance}
  }
  return {t:Math.max(0,frame(p,point??at)),point}
}


// Decode one thumbnail and one envelope at a time, only around the viewport.
// No source paths are passed to media elements. The host supplies local proxy URLs.
const safeURL=url=>typeof url==='string'&&/^\/(?![\\/])[^\\\x00-\x20]+$/.test(url)?url:''
const enc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))
function mediaQueue(api){
  const images=new Map(),envelopes=new Map(),frames=[],waves=[]
  let disposed=false,sampling=false,analyzing=false,src='',abort,resume=0,boot=0
  const movie=document.createElement('video'),canvas=document.createElement('canvas')
  movie.muted=true;movie.playsInline=true;movie.preload='auto'
  function keep(cache,key,value,limit){
    cache.set(key,value)
    if(cache.size>limit)cache.delete(cache.keys().next().value)
  }
  // Reuse posters while playback owns the decoder. Do not start a second
  // seek, waveform process or JPEG encode until playback has stopped.
  function deferMedia(){
    if(!api.isPlaying?.())return false
    if(!resume)resume=setTimeout(()=>{
      resume=0
      if(!disposed){runFrames();runWaves()}
    },300)
    return true
  }
  function ready(event,set){
    return new Promise((resolve,reject)=>{
      const timer=setTimeout(()=>done(false),4000)
      const done=ok=>{
        clearTimeout(timer);movie['on'+event]=null;movie.onerror=null;abort=null
        ok?resolve():reject(Error())
      }
      abort=movie.onerror=()=>done(false)
      movie['on'+event]=()=>done(true)
      set()
    })
  }
  async function runFrames(){
    if(sampling||disposed)return
    sampling=true
    while(!disposed&&frames.length){
      if(deferMedia())break
      const job=frames.shift(),{img,url,t,key}=job
      if(!img.isConnected)continue
      try{
        if(!images.has(key)){
          if(src!==url){
            src=url
            await ready('loadeddata',()=>{movie.src=url})
          }
          if(disposed||!img.isConnected)continue
          if(deferMedia()){frames.unshift(job);break}
          const at=clamp(t,0,Math.max(0,movie.duration-.04))
          if(Math.abs(movie.currentTime-at)>.001)await ready('seeked',()=>{movie.currentTime=at})
          if(disposed||!img.isConnected||!movie.videoWidth)continue
          if(deferMedia()){frames.unshift(job);break}
          canvas.height=96;canvas.width=clamp(Math.round(96*movie.videoWidth/movie.videoHeight),32,192)
          canvas.getContext('2d').drawImage(movie,0,0,canvas.width,canvas.height)
          keep(images,key,canvas.toDataURL('image/jpeg',.8),420)
        }
        if(img.isConnected)img.src=images.get(key)
        await new Promise(r=>setTimeout(r,0))
      }catch{
        src=''
        for(let i=frames.length-1;i>=0;i--)if(frames[i].url===url)frames.splice(i,1)
      }
    }
    sampling=false
  }
  async function runWaves(){
    if(analyzing||disposed)return
    analyzing=true
    while(!disposed&&waves.length){
      if(deferMedia())break
      const {c,node,key,offset,scale}=waves.shift()
      if(!node.isConnected)continue
      try{
        if(!envelopes.has(key)){
          const peaks=await api.wave(c)
          if(disposed)break
          keep(envelopes,key,peaks,100)
        }
        if(!node.isConnected)continue
        const peaks=envelopes.get(key)
        if(!peaks?.length){node.title='没有可用的音轨波形';continue}
        const total=c.sourceDuration||c.originalDuration||c.maxOut||c.out
        const g=node.getContext('2d'),h=node.height
        const sample=x=>clamp(Math.floor(sourceTime(c,(offset+x)/scale)*peaks.length/total),0,peaks.length-1)
        g.fillStyle=c.kind==='audio'?'#92ede0':'#c0e7f7'
        const step=Math.max(1,Math.floor(node.width/3200))
        for(let x=0;x<node.width/2;x+=step){
          const a=sample(x),b=sample(x+step)
          let peak=0
          for(let i=Math.min(a,b);i<=Math.max(a,b);i++)peak=Math.max(peak,peaks[i])
          const amount=clamp(peak*(c.props?.volume??1),0,1)*h
          g.fillRect(x*2,(h-amount)/2,Math.max(1,step*2-1),Math.max(1,amount))
        }
      }catch{node.title='暂时无法读取波形，请检查原片状态'}
    }
    analyzing=false
  }
  return {
    reset(){clearTimeout(boot);boot=0;frames.length=0;waves.length=0},
    fill(node,c,scale,x1,x2){
      const left=Math.max(0,x1-c.start*scale),right=Math.min(c.duration*scale,x2-c.start*scale)
      if(left>=right)return
      const url=safeURL(c.preview),poster=safeURL(c.thumb)
      if((c.kind==='video'||c.kind==='image')&&(poster||url)){
        const reel=document.createElement('div')
        const step=c.duration*scale/Math.ceil(c.duration*scale/42)
        reel.className='satl-reel';reel.style.left=Math.floor(left/step)*step+'px'
        for(let i=Math.floor(left/step)*step;i<right;i+=step){
          const img=document.createElement('img')
          img.alt='';img.draggable=false;img.decoding='async'
          img.style.width=step+'px'
          const t=Math.max(0,sourceTime(c,Math.min(c.duration,(i+step/2)/scale)))
          const key=url+'@'+t.toFixed(3)
          if(images.has(key))img.src=images.get(key)
          else{
            if(poster)img.src=poster
            if(url)frames.push({img,url,t,key})
          }
          reel.append(img)
        }
        node.append(reel)
      }
      if((c.kind==='audio'||c.kind==='video'&&c.hasAudio)&&api.wave&&!c.props?.freeze&&!c.props?.muted){
        const wave=document.createElement('canvas')
        wave.className='satl-wave'
        const width=Math.max(1,Math.ceil(right-left))
        wave.width=2*width;wave.height=48
        wave.style.width=width+'px';wave.style.left=left+'px'
        node.append(wave)
        waves.push({node:wave,c,key:c.sha||c.path||c.id,offset:left,scale})
      }
    },
    start(){
      clearTimeout(boot)
      boot=setTimeout(()=>{boot=0;if(!disposed){runFrames();runWaves()}},180)
    },
    destroy(){
      disposed=true;clearTimeout(boot);clearTimeout(resume);abort?.()
      movie.pause();movie.removeAttribute('src');movie.load()
      canvas.width=canvas.height=0
      frames.length=waves.length=0;envelopes.clear();images.clear()
    }
  }
}
const paths={
  undo:'M9 5 3 11l6 6M3 11h11a7 7 0 0 1 7 7',
  redo:'m15 5 6 6-6 6M21 11H10a7 7 0 0 0-7 7',
  split:'M3 6h5v12H3zM16 6h5v12h-5zM12 2v20',
  delete:'M3 6h18M9 6V3h6v3M6 6l1 15h10l1-15M10 10v7m4-7v7',
  ripple:'M9 4v16m6-16v16M1 12h5l-3-3m3 3-3 3M23 12h-5l3-3m-3 3 3 3',
  freeze:'M4 5h16v14H4zM10 9v6m4-6v6',
  reverse:'M5 8A8 8 0 1 1 4 15M4 3v6h6m4 0-4 3 4 3z',
  detach:'M3 8v8m4-11v14m4-16v18m4-15v12m4-9v6m3-4v2',
  group:'M3 8V3h5m8 0h5v5M3 16v5h5m8 0h5v-5M7 8h6v6H7zm6 2h4v6h-6v-2',
  ungroup:'M2 3h8v8H2zm12 10h8v8h-8zM4 16v4h4M20 8V4h-4',
  mark:'M6 3h12v18l-6-4-6 4z',
  snap:'M12 2v4m0 3v6m0 3v4M2 12h6L5 9m3 3-3 3m17-3h-6l3-3m-3 3 3 3',
  magnet:'M4 4v9a8 8 0 0 0 16 0V4h-5v9a3 3 0 0 1-6 0V4zM4 9h5m6 0h5',
  plus:'M4 12h16M12 4v16',minus:'M4 12h16',
  fit:'M3 4v16M21 4v16M7 8h10v8H7z',
  locked:'M5 10h14v11H5zM8 10V7a4 4 0 0 1 8 0v3m-4 4v3',
  open:'M5 10h14v11H5zM8 10V7a4 4 0 0 1 8 0m-4 7v3',
  eye:'M2 12Q12-3 22 12 12 27 2 12M9 12a3 3 0 1 0 6 0 3 3 0 1 0-6 0',
  hidden:'M3 3l18 18M5 7l-3 5q7 10 14 7M9 5q7-2 13 7l-3 4M9 10a3 3 0 0 0 5 5',
  volume:'M3 9h4l5-4v14l-5-4H3zM16 8q4 4 0 8m3-11q6 7 0 14',
  muted:'M3 9h4l5-4v14l-5-4H3zM16 9l6 6m-6 0 6-6',
  video:'M3 5h18v14H3zM10 9l5 3-5 3z',
  text:'M4 7V4h16v3M12 4v16m-4 0h8',
  overlay:'M4 16H2V4h16v4M8 11h14v10H8z',
  effect:'M12 2l2.5 7.5L22 12l-7.5 2.5L12 22l-2.5-7.5L2 12l7.5-2.5z',
  voice:'M9 5a3 3 0 0 1 6 0v6a3 3 0 0 1-6 0zm-4 6a7 7 0 0 0 14 0m-7 7v4m-4 0h8',
  music:'M10 17V5l11-2v12M10 9l11-2M10 17a3 3 0 1 0-6 0 3 3 0 1 0 6 0m11-2a3 3 0 1 0-6 0 3 3 0 1 0 6 0',
  sound:'M3 12h3l3-8 5 16 3-8h4',
  diamond:'M12 3l9 9-9 9-9-9z',
  cross:'M3 5h18v14H3zM4 6l16 12M4 18 20 6',
  dots:'M5 12h1m5 0h1m5 0h1'
}
const svg=name=>'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="'+paths[name]+'"/></svg>'
function button(op,title,icon=op,show=false){
  return '<button type="button" data-tl="'+op+'" title="'+enc(title)+'" aria-label="'+enc(title)+'">'+
    svg(icon)+(show?'<span>'+enc(title.split(' · ')[0])+'</span>':'')+'</button>'
}
const labelOf=c=>c.text||c.name||'片段'
function mount(host,api){
  const cache=mediaQueue(api)
  let scale=58,snapping=true,magnetic=false,clipBoard=[],drag=null,menu=null,disposed=false
  let viewportStart=-1,drawing=0,extent=0,margin=0,headX=0,projectId='',lastTime=-1
  let skimTime=null,skimFrame=0,skimEvent=null,skimPoints=[]
  const root=document.createElement('div')
  root.className='satl'
  root.innerHTML='<div class="satl-tools" role="group" aria-label="时间线工具">'+
    button('undo','撤销 · ⌘Z')+button('redo','重做 · ⇧⌘Z')+'<i></i>'+
    button('split','分割 · B','split',true)+button('delete','删除 · ⌫')+button('ripple','波纹删除 · ⇧⌫')+
    button('freeze','定格当前帧')+button('reverse','倒放')+button('detach','分离音频')+
    button('group','组合 · ⌘G')+button('ungroup','解除组合 · ⇧⌘G')+button('mark','添加标记 · M')+
    '<span class="satl-note"></span>'+button('snap','自动吸附 · N','snap',true)+button('magnet','主轨磁吸 · 插入和删除时联动后续主轨片段','magnet',true)+
    '<i></i>'+button('fit','显示全部 · ⇧Z')+button('minus','缩小时间线 · -')+
    '<input class="satl-zoom" type="range" min="0" max="1000" step="1" aria-label="时间线缩放">'+
    button('plus','放大时间线 · +')+'</div>'+
    '<div class="satl-scroll" tabindex="0" aria-label="时间线 · 拖动标尺定位，拖动片段边缘调整入出点">'+
    '<div class="satl-world"><div class="satl-ruler"><div class="satl-corner"><time></time>'+button('add','新增轨道','plus')+'</div>'+
    '<div class="satl-scale"></div></div><div class="satl-lanes"></div><div class="satl-line"></div>'+
    '<div class="satl-guide" hidden></div><div class="satl-skim" aria-hidden="true" hidden></div><div class="satl-box" hidden></div></div></div>'
  host.replaceChildren(root)
  const $=name=>root.querySelector('.satl-'+name)
  const scroll=$('scroll'),world=$('world'),ruler=$('scale'),lanes=$('lanes')
  const line=$('line'),guide=$('guide'),box=$('box'),clock=root.querySelector('time'),zoom=$('zoom')
  const skimLine=$('skim')
  const p=()=>api.project
  const find=id=>p().clips.find(c=>c.id===id)
  const buttonFor=op=>root.querySelector('[data-tl="'+op+'"]')
  const sec=x=>Math.max(0,(x-headX)/scale)
  const point=e=>{
    const r=world.getBoundingClientRect()
    return {x:e.clientX-r.left,y:e.clientY-r.top}
  }
  const atPointer=e=>frame(p(),sec(point(e).x))
  const report=e=>api.notice(e?.message||String(e))
  const listener=new AbortController()
  function on(node,type,fn,options={}){
    node.addEventListener(type,fn,{...options,signal:listener.signal})
  }
  function select(next){
    api.select([...new Set(next)])
    paintSelection()
  }
  function paintSelection(){
    const rows=selected(p(),api.selection),chosen=new Set(ids(rows))
    const lockedSet=rows.some(c=>locked(p(),c))
    root.querySelectorAll('[data-cid]').forEach(el=>{
      const active=chosen.has(el.dataset.cid)
      el.setAttribute('aria-pressed',active)
      el.classList.toggle('is-selected',active)
    })
    buttonFor('snap').setAttribute('aria-pressed',String(snapping))
    buttonFor('magnet').setAttribute('aria-pressed',String(magnetic))
    const off=!rows.length||lockedSet
    const disabled={group:off||rows.length<2,ungroup:off||!rows.some(c=>c.group),
      delete:off,ripple:off,reverse:off||!rows.every(moving),
      freeze:off||rows.length!==1||rows[0].kind!=='video'||rows[0].props?.freeze,
      detach:off||!rows.every(c=>c.kind==='video'&&c.hasAudio&&!c.props?.freeze&&!c.props?.detached)}
    for(const [op,value] of Object.entries(disabled))buttonFor(op).disabled=!!value
    $('note').textContent=rows.length?'已选 '+rows.length+' 段':p().clips.length+' 段'
  }
  function adjustZoom(value,anchor){
    const center=anchor??(api.time*scale-scroll.scrollLeft)
    const pivot=center<0||center>scroll.clientWidth-headX?(scroll.clientWidth-headX)/2:center
    const target=(pivot+scroll.scrollLeft)/scale
    scale=clamp(value,1,720)
    render()
    scroll.scrollLeft=Math.max(0,target*scale-pivot)
    drawView()
  }
  function action(op,arg={}){
    try{
      clearSkim()
      if(op==='undo'||op==='redo'||op==='play'){api[op]();return true}
      if(op==='all'){select(ids(p().clips.filter(c=>!locked(p(),c))));return true}
      if(op==='snap'||op==='magnet'){
        if(op==='snap')snapping=!snapping
        else magnetic=!magnetic
        skimPoints=anchors([],false)
        paintSelection();return true
      }
      if(op==='fit'){
        scroll.scrollLeft=0
        adjustZoom((scroll.clientWidth-headX-28)/Math.max(1,extent),0)
        return true
      }
      if(op==='minus'||op==='plus'){adjustZoom(scale*(op==='plus'?1.35:1/1.35));return true}
      if(op==='copy'||op==='cut'){
        const rows=selected(p(),api.selection)
        need(rows.length,'请先选择片段')
        clipBoard=copy(rows)
        if(op==='copy'){api.notice('已复制 '+rows.length+' 段');return true}
      }
      if(op==='paste'&&!arg.items)arg={items:clipBoard,...arg}
      const {selection,...patch}=edit(p(),api.selection,api.time,op,arg,magnetic)
      api.commit(titles[op]||op,project=>Object.assign(project,patch))
      select(selection)
      render()
      if(['duplicate','paste'].includes(op)&&selection.length){
        const first=find(selection[0])
        if(first)api.seek(first.start)
      }
      return true
    }catch(error){report(error);return false}
  }

  function drawView(){
    if(disposed||!p())return
    const start=scroll.scrollLeft
    margin=Math.max(320,scroll.clientWidth/2)
    const x1=Math.max(0,start-margin),x2=start+scroll.clientWidth+margin
    viewportStart=start
    const fps=p().fps
    const step=[1,2,5,10,15,...[1,2,5,10,15,30,60,120,300,600,1800,3600].map(v=>v*fps)].find(v=>v/fps*scale>=82)||3600*fps
    const divisions=step%10===0&&step*scale/fps>140?10:step%5===0?5:step%4===0?4:step%2===0?2:1
    let ticks=''
    for(let i=Math.floor(x1/scale*fps/step);i<=x2/scale*fps/step;i++){
      const s=step*i/fps
      ticks+='<span class="satl-tick" style="left:'+s*scale+'px">'+tc(s,fps,true)+'</span>'
      for(let j=1;j<divisions;j++)ticks+='<i style="left:'+((s+j/divisions*step/fps)*scale)+'px"></i>'
    }
    for(const [index,m] of (p().markers||[]).entries()){
      const x=m.time*scale
      if(x>=x1&&x<=x2)ticks+='<button type="button" class="satl-marker" data-marker="'+index+'" style="left:'+x+'px" title="'+enc(m.label)+' · '+tc(m.time,fps)+' · 右键移除" aria-label="'+enc(m.label)+'">'+svg('mark')+'</button>'
    }
    ruler.innerHTML=ticks
    const rows=new Map(Array.from(lanes.querySelectorAll('.satl-lane'),el=>[el.dataset.track,el.querySelector('.satl-media')]))
    const grouped=new Map()
    for(const c of p().clips){
      if(end(c)*scale<x1||c.start*scale>x2)continue
      if(!grouped.has(c.track))grouped.set(c.track,[])
      grouped.get(c.track).push(c)
    }
    cache.reset()
    for(const [track,node] of rows){
      const fragment=document.createDocumentFragment()
      if(isMain(p(),track)){
        if(!p().clips.length){
          const hint=document.createElement('span')
          hint.className='satl-hint';hint.textContent='从镜头库拖入镜头，保留动作入出点'
          fragment.append(hint)
        }
        for(const gap of p().gaps||[]){
          const missing=document.createElement('span')
          missing.className='satl-missing';missing.style.left=gap.start*scale+'px';missing.style.width=gap.duration*scale+'px'
          missing.textContent='缺镜 · '+(gap.line||'待补拍');missing.title=missing.textContent
          fragment.append(missing)
        }
      }
      for(const c of grouped.get(track)||[]){
        const el=document.createElement('div')
        el.className='satl-clip'
        el.dataset.cid=c.id;el.dataset.kind=c.kind;el.tabIndex=0;el.setAttribute('role','button')
        el.style.left=c.start*scale+'px'
        el.style.width=Math.max(1,c.duration*scale)+'px'
        const prop=c.props||{},w=c.duration*scale
        const flags=[c.reviewNeeded?'待核对':'',c.locked?'已锁定':'',prop.reverse?'倒放':'',prop.freeze?'定格':'',
          prop.speed&&prop.speed!==1?Number(prop.speed.toFixed(2))+'×':'',curved(c)?'曲线变速':'',prop.muted?'静音':''].filter(Boolean)
        const name=labelOf(c)
        el.title=[name,...flags,'时间线 '+tc(c.start,fps)+' – '+tc(end(c),fps),av(c)?'原片 '+Number(c.in).toFixed(3)+' – '+Number(c.out).toFixed(3)+' 秒':''].filter(Boolean).join('\n')
        el.setAttribute('aria-label',el.title)
        const transition=prop.transition&&prop.transition!=='none'
        const markers=(c.keys||[]).map(k=>'<i class="satl-kf" style="left:'+clamp(Number(k.t)*scale,2,w-4)+'px"></i>').join('')
        el.innerHTML='<span class="satl-label">'+(c.locked?svg('locked'):'')+(c.group?svg('group'):'')+
          (transition?svg('cross'):'')+(c.reviewNeeded?'<b>待核对</b>':'')+
          '<span>'+enc([flags.filter(f=>!['待核对','已锁定','静音'].includes(f)).join(' '),name].filter(Boolean).join(' '))+
          '</span>'+(prop.muted&&w>=96?svg('muted'):'')+'</span>'+
          markers+'<i data-side="left" title="拖动调整入点"></i><i data-side="right" title="拖动调整出点"></i>'
        if(c.reviewNeeded)el.classList.add('is-review')
        if(c.group)el.classList.add('is-grouped')
        cache.fill(el,c,scale,x1,x2)
        fragment.append(el)
      }
      node.replaceChildren(fragment)
    }
    paintSelection()
    cache.start()
  }
  function tick(){
    if(disposed||!p())return
    const time=api.time||0,x=time*scale
    if(skimTime!==null&&time!==lastTime)clearSkim()
    const label=tc(time,p().fps),left=scroll.scrollLeft,width=scroll.clientWidth
    if(label!==clock.textContent)clock.textContent=label
    if(line.hidden!==(x<left))line.hidden=x<left
    line.style.transform='translate3d('+(x+headX)+'px,0,0)'
    if(!drag&&time!==lastTime&&width&&(x<left-1||x>left+width-headX-10)){
      scroll.scrollLeft=Math.max(0,x-(width-headX)*.16)
    }
    lastTime=time
  }
  function render(){
    if(disposed||!p())return
    clearSkim()
    skimPoints=anchors([],false)
    if(projectId!==p().id){
      projectId=p().id
      scroll.scrollTop=scroll.scrollLeft=0
      lastTime=-1;clipBoard=[]
    }
    headX=$('corner').offsetWidth+9
    root.style.setProperty('--satl-zero',headX+'px')
    extent=Math.max(0,...p().clips.map(end),...(p().gaps||[]).map(end))
    const total=Math.max(extent,...(p().markers||[]).map(m=>m.time),api.time||0)
    world.style.width=Math.ceil(Math.max(total*scale+headX+scroll.clientWidth*.42,scroll.clientWidth))+'px'
    zoom.value=String(Math.round(Math.log(scale)/Math.log(720)*1000))
    lanes.innerHTML=p().tracks.map(t=>{
      const type=t.kind
      return '<div class="satl-lane'+(t.locked?' is-locked':'')+(t.hidden?' is-hidden':'')+(t.muted?' is-muted':'')+
        '" data-track="'+enc(t.id)+'" data-kind="'+enc(type)+'">'+
        '<div class="satl-track"><span class="satl-trackname" title="'+enc(t.name)+' · 拖动排列轨道">'+
        svg(type)+'<span>'+enc(t.name)+'</span></span>'+
        button('locked',(t.locked?'解锁':'锁定')+'轨道',t.locked?'locked':'open')+
        button('hidden',(t.hidden?'显示':'隐藏')+'轨道',t.hidden?'hidden':'eye')+
        (!['text','effect'].includes(type)?button('muted',t.muted?'恢复声音':'轨道静音',t.muted?'muted':'volume'):'<span class="satl-spacer"></span>')+
        '</div><div class="satl-media"></div></div>'
    }).join('')
    drawView()
    tick()
  }
  function hideMenu(){menu?.remove();menu=null}
  function editMarker(index,x,y){
    hideMenu()
    const marker=p().markers[index]
    if(!marker)return
    menu=document.createElement('form')
    menu.className='satl-popup satl-mark-form'
    menu.innerHTML='<label>标记名称<input type="text" maxlength="80" required></label><button type="submit">保存</button>'
    const input=menu.querySelector('input')
    input.value=marker.label
    menu.onsubmit=e=>{
      e.preventDefault()
      if(!input.value.trim())return
      if(marker===p().markers[index])action('markerEdit',{index,label:input.value.trim()})
      hideMenu()
    }
    menu.onkeydown=e=>{if(e.key==='Escape')hideMenu()}
    document.body.append(menu)
    menu.style.left=clamp(x,6,innerWidth-menu.offsetWidth-6)+'px'
    menu.style.top=clamp(y,6,innerHeight-menu.offsetHeight-6)+'px'
    input.focus();input.select()
  }
  function showMenu(x,y,items){
    hideMenu()
    menu=document.createElement('div');menu.className='satl-popup';menu.setAttribute('role','group')
    for(const [text,fn] of items){
      const entry=document.createElement('button');entry.type='button';entry.textContent=text
      entry.onclick=()=>{hideMenu();fn()}
      menu.append(entry)
    }
    document.body.append(menu)
    menu.style.left=clamp(x,6,innerWidth-menu.offsetWidth-6)+'px'
    menu.style.top=clamp(y,6,innerHeight-menu.offsetHeight-6)+'px'
    menu.firstElementChild?.focus({preventScroll:true})
  }
  function key(e){
    if(disposed||!p()||e.defaultPrevented||e.isComposing||document.querySelector('dialog[open]'))return false
    if(e.target?.closest?.('input,select,textarea,[contenteditable=true]'))return false
    const k=e.key.toLowerCase(),cmd=e.metaKey||e.ctrlKey
    let op=cmd?({b:'split',k:'split',g:e.shiftKey?'ungroup':'group',z:e.shiftKey?'redo':'undo',a:'all',
      c:'copy',x:'cut',v:'paste',d:'duplicate',y:'redo','=':'plus','+':'plus','-':'minus'}[k]):
      ({b:'split',m:'mark',n:'snap',delete:e.shiftKey?'ripple':'delete',backspace:e.shiftKey?'ripple':'delete',
        ' ':'play','-':'minus','+':'plus','=':'plus',z:e.shiftKey?'fit':'',escape:'cancel',
        arrowleft:'left',arrowright:'right',home:'home',end:'end',arrowup:'previous',arrowdown:'next'}[k])
    if(!op)return false
    e.preventDefault()
    clearSkim()
    if(op==='cancel'){if(menu)hideMenu();else if(drag)release(true);else select([]);return true}
    if(drag)return true
    if(op==='home'||op==='end')api.seek(op==='home'?0:extent)
    else if(op==='left'||op==='right'){
      const delta=(op==='left'?-1:1)*(e.shiftKey?10:1)/p().fps
      if(e.altKey)action('move',{delta})
      else api.seek(clamp(frame(p(),api.time+delta),0,extent))
    }else if(op==='previous'||op==='next'){
      const points=[0,...p().clips.flatMap(c=>[c.start,end(c)]),...(p().markers||[]).map(m=>m.time)].sort((l,r)=>l-r)
      api.seek(op==='previous'?(points.filter(t=>t<api.time-EPS).pop()??0):(points.find(t=>t>api.time+EPS)??extent))
    }else action(op)
    return true
  }
  function anchors(skip=[],playhead=true){
    if(!snapping)return []
    const ignored=new Set(skip)
    return [0,...(playhead?[api.time]:[]),...(p().markers||[]).map(m=>m.time),
      ...p().clips.flatMap(c=>ignored.has(c.id)?[]:[c.start,end(c)])]
  }
  // The skimmer is deliberately independent from the playhead, selection,
  // dirty flag and history. Preview is opt-in and owned by the player.
  function clearSkim(){
    if(skimFrame)cancelAnimationFrame(skimFrame)
    skimFrame=0;skimEvent=null
    const restore=skimTime!==null
    skimTime=null;skimLine.hidden=true
    if(restore)api.skim?.(null)
  }
  function skim(e){
    if(!api.skim||disposed||drag||e.buttons||e.pointerType==='touch'||
      e.target.closest('.satl-track,.satl-corner')||
      !e.target.closest('.satl-ruler,.satl-lane,.satl-line')){
      clearSkim();return
    }
    skimEvent={clientX:e.clientX,clientY:e.clientY,free:e.altKey}
    if(skimFrame)return
    skimFrame=requestAnimationFrame(()=>{
      skimFrame=0
      const pos=skimEvent
      if(disposed||!pos||drag||!p())return
      const x=point(pos).x
      if(x<headX+scroll.scrollLeft||x>scroll.scrollLeft+scroll.clientWidth){clearSkim();return}
      const {t}=snap(p(),sec(x),pos.free?[]:skimPoints,scale)
      if(t===skimTime)return
      if(api.skim(t)!==true){clearSkim();return}
      skimTime=t
      skimLine.style.transform='translate3d('+(headX+t*scale)+'px,0,0)'
      skimLine.hidden=false
    })
  }
  function indicate(x){
    guide.hidden=x==null
    if(x!=null)guide.style.left=headX+x*scale+'px'
  }
  function trackAt(y){
    for(const el of lanes.children){
      const r=el.getBoundingClientRect()
      if(r.top<=y&&r.bottom>y)return el
    }
    return null
  }
  function ghost(c){
    const g=document.createElement('div');g.className='satl-ghost'
    g.textContent=labelOf(c);world.append(g)
    return g
  }
  function highlight(el){
    lanes.querySelector('.is-target')?.classList.remove('is-target')
    el?.classList.add('is-target')
  }
  function release(cancel=false){
    if(!drag)return
    const d=drag;drag=null
    if(scroll.hasPointerCapture(d.pointer))scroll.releasePointerCapture(d.pointer)
    root.classList.remove('is-dragging')
    world.querySelectorAll('.satl-ghost').forEach(g=>g.remove())
    box.hidden=guide.hidden=true;highlight(null)
    if(cancel){paintSelection();return}
    if(d.type==='track'){
      if(d.to&&d.id!==d.to)action('reorder',{id:d.id,to:d.to})
    }else if(d.type==='marker'){
      if(d.moved&&Number.isFinite(d.at))action('markerEdit',{index:d.index,at:d.at})
      else api.seek(p().markers[d.index].time)
    }else if(d.type==='box'){
      if(d.next)select(d.next)
      else{select([]);api.seek(d.t)}
    }else if(d.type==='trim'||d.type==='move'){
      if(d.args)action(d.type,d.args)
      else if(!d.multi&&!d.moved){select(ids(selected(p(),new Set([d.c.id]))));api.seek(d.t)}
    }
    paintSelection()
  }
  function down(e){
    clearSkim()
    if(e.button!==0||e.ctrlKey||drag||e.target.closest('button:not([data-marker]),input'))return
    const clip=e.target.closest('[data-cid]'),lane=e.target.closest('.satl-lane')
    const xy=point(e),t=atPointer(e),multi=e.shiftKey||e.metaKey
    const marker=e.target.closest('[data-marker]')
    if(marker){
      const index=Number(marker.dataset.marker)
      drag={type:'marker',index,anchors:anchors().filter(t=>t!==p().markers[index].time)}
    }else if(e.target.closest('.satl-ruler,.satl-line')){
      if(xy.x<headX-6)return
      drag={type:'scrub'}
      api.seek(t)
    }else if(e.target.closest('.satl-trackname')&&lane){
      drag={type:'track',id:lane.dataset.track}
    }else if(clip){
      const c=find(clip.dataset.cid)
      if(!c)return
      const group=ids(selected(p(),new Set([c.id])))
      if(multi&&api.selection.has(c.id)){select([...api.selection].filter(id=>!group.includes(id)));return}
      if(!api.selection.has(c.id))select(multi?[...api.selection,...group]:group)
      const rows=selected(p(),api.selection)
      if(rows.some(row=>locked(p(),row))){api.seek(t);return}
      const side=e.target.dataset.side
      drag={type:side?'trim':'move',side,c,rows,multi,anchors:anchors(ids(rows)),ghosts:[]}
    }else if(xy.x>=headX&&!e.target.closest('.satl-track')){
      drag={type:'box',prior:multi?[...api.selection]:[]}
    }else return
    Object.assign(drag,{pointer:e.pointerId,xy,t})
    e.preventDefault();scroll.focus({preventScroll:true});scroll.setPointerCapture(e.pointerId)
  }
  function motion(e){
    const d=drag
    if(!d||d.pointer!==e.pointerId)return
    const rect=scroll.getBoundingClientRect()
    if(d.type!=='track'){
      if(e.clientX>rect.right-12)scroll.scrollLeft+=18
      if(e.clientX<rect.left+headX+5)scroll.scrollLeft-=18
    }
    const xy=point(e),at=sec(xy.x)
    if(d.type==='scrub'){api.seek(frame(p(),at));return}
    if(!d.moved&&Math.abs(xy.x-d.xy.x)+Math.abs(xy.y-d.xy.y)<3)return
    d.moved=true;root.classList.add('is-dragging')
    if(d.type==='marker'){
      d.at=snap(p(),at,e.altKey?[]:d.anchors,scale).t
      indicate(d.at)
      $('note').textContent=tc(d.at,p().fps)
      return
    }
    const lane=trackAt(e.clientY)
    if(d.type==='track'){highlight(lane);d.to=lane?.dataset.track;return}
    if(d.type==='box'){
      const x=Math.max(headX,Math.min(xy.x,d.xy.x)),y=Math.min(xy.y,d.xy.y)
      const right=Math.max(xy.x,d.xy.x),bottom=Math.max(xy.y,d.xy.y)
      box.hidden=false;box.style.cssText='left:'+x+'px;top:'+y+'px;width:'+Math.max(0,right-x)+'px;height:'+(bottom-y)+'px'
      const hit=new Set(d.prior)
      const a=sec(x),b=sec(right)
      for(const row of lanes.children){
        const top=row.offsetTop+lanes.offsetTop
        if(top>=bottom||top+row.offsetHeight<=y)continue
        for(const c of p().clips)if(c.track===row.dataset.track&&c.start<b&&end(c)>a&&!locked(p(),c))hit.add(c.id)
      }
      d.next=ids(selected(p(),hit));const next=new Set(d.next)
      lanes.querySelectorAll('[data-cid]').forEach(el=>el.classList.toggle('is-selected',next.has(el.dataset.cid)))
      return
    }
    const c=d.c,offset=(xy.x-d.xy.x)/scale
    const guides=e.altKey?[]:d.anchors
    let change=0,dest
    const rows=d.type==='trim'?[c]:d.rows
    if(!d.ghosts.length)d.ghosts=rows.map(ghost)
    if(d.type==='trim'){
      const edge=d.side==='left'?c.start:end(c)
      const hit=snap(p(),edge+offset,guides,scale)
      const bound=d.side==='left'?Math.min(hit.t,end(c)-1/p().fps):Math.max(hit.t,c.start+1/p().fps)
      d.args={side:d.side,at:bound,id:c.id}
      indicate(hit.point)
      $('note').textContent=(d.side==='left'?'入点 ':'出点 ')+tc(bound,p().fps)
    }else{
      const hit=snap(p(),c.start+offset,guides,scale)
      const tail=snap(p(),end(c)+offset,guides,scale)
      const useTail=tail.point!=null&&(hit.point==null||Math.abs(tail.point-end(c)-offset)<Math.abs(hit.point-c.start-offset))
      change=frame(p(),useTail?tail.t-end(c):hit.t-c.start)
      change=Math.max(change,-Math.min(...rows.map(r=>r.start)))
      dest=rows.length===1?lane?.dataset.track:undefined
      d.args={delta:change,track:dest}
      highlight(dest?lane:null)
      indicate(useTail?tail.point:hit.point)
      $('note').textContent=tc(c.start+change,p().fps)
    }
    rows.forEach((r,i)=>{
      const track=Array.from(lanes.children).find(el=>el.dataset.track===(dest||r.track))
      if(!track)return
      const left=d.side==='left'?d.args.at:r.start+change
      const right=d.side==='right'?d.args.at:end(r)+change
      const el=d.ghosts[i]
      el.style.cssText='left:'+(headX+left*scale)+'px;top:'+(lanes.offsetTop+track.offsetTop+3)+'px;width:'+Math.max(2,(right-left)*scale)+'px;height:'+(track.offsetHeight-6)+'px'
      el.classList.toggle('is-invalid',!compatible(trackFor(p(),dest||r.track),r))
    })
  }

  function dropPoint(e){
    const lane=e.target.closest('.satl-lane')
    if(!lane||!Array.from(e.dataTransfer?.types||[]).includes('application/json'))return null
    e.preventDefault();e.stopPropagation()
    const hit=snap(p(),sec(point(e).x),e.altKey?[]:anchors(),scale)
    return {lane,t:hit.t}
  }
  on(scroll,'dragover',e=>{
    clearSkim()
    const target=dropPoint(e)
    if(!target)return
    const id=target.lane.dataset.track
    e.dataTransfer.dropEffect=trackFor(p(),id)?.locked?'none':'copy'
    highlight(target.lane);indicate(target.t)
  })
  function clearDrop(){highlight(null);guide.hidden=true}
  on(scroll,'dragleave',e=>{if(!scroll.contains(e.relatedTarget))clearDrop()})
  on(document,'dragend',clearDrop)
  on(scroll,'drop',async e=>{
    const target=dropPoint(e);clearDrop()
    if(!target)return
    try{
      const id=target.lane.dataset.track
      need(!trackFor(p(),id)?.locked,'请先解锁目标轨道')
      const payload=JSON.parse(e.dataTransfer.getData('application/json'))
      await api.drop(payload,id,target.t)
    }catch(error){report(error)}
  })
  on(scroll,'pointerdown',down)
  on(scroll,'pointermove',motion)
  on(scroll,'pointermove',skim)
  on(scroll,'pointerleave',clearSkim)
  on(scroll,'pointercancel',clearSkim)
  on(window,'blur',clearSkim)
  on(scroll,'pointerup',e=>{if(drag?.pointer===e.pointerId)release()})
  on(scroll,'pointercancel',()=>release(true))
  on(scroll,'lostpointercapture',()=>release(true))
  on(window,'blur',()=>release(true))
  on(document,'pointerdown',e=>{if(menu&&!menu.contains(e.target))hideMenu()},{capture:true})
  on(root,'contextmenu',e=>{
    e.preventDefault();clearSkim();hideMenu()
    const clip=e.target.closest('[data-cid]'),marker=e.target.closest('[data-marker]'),track=e.target.closest('.satl-track')
    const x=e.clientX,y=e.clientY
    if(clip){
      const id=clip.dataset.cid
      const expanded=ids(selected(p(),new Set([id])))
      if(!api.selection.has(id))select([id,...expanded])
      api.context(id,x,y)
    }else if(marker){
      const index=Number(marker.dataset.marker)
      showMenu(x,y,[['重命名标记',()=>editMarker(index,x,y)],['移除标记',()=>action('unmark',{index})]])
    }else if(track){
      const id=track.parentElement.dataset.track,t=trackFor(p(),id)
      const entries=[['新增轨道',()=>showTracks(x,y)],[t.locked?'解锁轨道':'锁定轨道',()=>action('locked',{id})]]
      if(!['v1','v2','sub','fx','voice','bgm','sfx'].includes(id)&&!t.locked&&!p().clips.some(c=>c.track===id)){
        entries.push(['移除空轨道',()=>action('removeTrack',{id})])
      }
      showMenu(x,y,entries)
    }else if(scroll.contains(e.target)){
      const sec=atPointer(e)
      api.seek(sec)
      const entries=[['在此添加标记',()=>action('mark')]]
      if(clipBoard.length)entries.push(['粘贴片段',()=>action('paste')])
      showMenu(x,y,entries)
    }
  })
  function showTracks(x,y){
    showMenu(x,y,Object.entries(trackTypes).map(([kind,name])=>['添加'+name+'轨道',()=>action('newTrack',{kind})]))
  }
  on(root,'click',e=>{
    const marker=e.target.closest('[data-marker]')
    if(marker){if(e.detail===0)api.seek(p().markers[+marker.dataset.marker].time);return}
    const b=e.target.closest('[data-tl]')
    if(!b)return
    if(b.dataset.tl==='add'){
      const r=b.getBoundingClientRect();showTracks(r.left,r.bottom)
    }else action(b.dataset.tl,{id:b.closest('.satl-lane')?.dataset.track})
  })
  on(root,'keydown',e=>{
    if(e.defaultPrevented||e.key!=='Enter'||!e.target.dataset.cid)return
    const c=find(e.target.dataset.cid)
    if(c){select([c.id]);api.seek(c.start)}
  })
  on(scroll,'wheel',e=>{
    if(!e.metaKey&&!e.ctrlKey)return
    e.preventDefault()
    if(!drag)adjustZoom(scale*Math.exp(-e.deltaY*.008),e.clientX-scroll.getBoundingClientRect().left-headX)
  },{passive:false})
  on(scroll,'scroll',()=>{
    clearSkim()
    line.hidden=(api.time||0)*scale<scroll.scrollLeft
    if(drawing||Math.abs(scroll.scrollLeft-viewportStart)<margin*.55)return
    drawing=requestAnimationFrame(()=>{drawing=0;drawView()})
  },{passive:true})
  on(zoom,'input',()=>adjustZoom(Math.pow(720,Number(zoom.value)/1000)))
  const observer=new ResizeObserver(()=>{if(!disposed&&scroll.clientWidth)render()})
  observer.observe(scroll)
  render()
  return {render,tick,key,action,clearSkim,place:(project,c)=>place(project,c,magnetic),destroy(){
    clearSkim()
    disposed=true
    listener.abort();observer.disconnect();cancelAnimationFrame(drawing)
    hideMenu();cache.destroy();root.remove()
  }}
}
// Remove approved pauses from right to left, maintaining original source references.
function removePauses(p,id,cuts,all=false){
  const target=p.clips.find(c=>c.id===id)
  need(target&&moving(target)&&!curved(target)&&!target.props.reverse,'请选择正向匀速的口播视频或配音')
  need(cuts.length&&cuts.length<501,'一次请选择 1 到 500 处停顿')
  let next=end(target),step=1/p.fps
  for(const [a,b] of [...cuts].reverse()){
    need(a>=target.start+step-EPS&&b<=next-step+EPS&&b-a>=step-EPS,'气口间距不足，请减少选中项')
    next=a
  }
  const detached=p.clips.some(c=>c.syncTo===target.id||target.syncTo===c.id)
  need(all||(!target.group&&!detached),'已组合或分离音视频，请选「全轨同步」避免错位')
  const rows=p.clips.slice()
  const touched=c=>all||c.id===id
  need(!rows.some(c=>touched(c)&&end(c)>cuts[0][0]+EPS&&locked(p,c)),'受影响的轨道或片段已锁定，请先解锁')
  const mapped=t=>t-cuts.reduce((acc,[a,b])=>acc+clamp(t-a,0,b-a),0)
  const parts=new Map()
  const result=[]
  for(const c of rows){
    if(!touched(c)||end(c)<=cuts[0][0]+EPS){result.push(c);continue}
    const s=c.start,e=end(c)
    if(!moving(c)){
      const duration=mapped(e)-mapped(s)
      if(duration>=step-EPS)result.push({...c,start:mapped(s),duration,manual:true,
        keys:(c.keys||[]).map(k=>({...k,t:mapped(k.t+s)-mapped(s)}))})
      continue
    }
    const spans=[]
    let at=s
    for(const [a,b] of cuts){
      if(b<=at+EPS||a>=e-EPS)continue
      if(a-at>=step-EPS)spans.push([at,a])
      at=Math.max(at,b)
    }
    if(e-at>=step-EPS)spans.push([at,e])
    const pieces=[]
    for(const [lo,hi] of spans){
      const chunk=lo===s&&hi===e?[{...c}]:slice(p,c,lo-s,hi-s)
      for(const part of chunk){
        const t=part.start
        if(pieces.length)part.id=uid()
        part.start=mapped(t);part.manual=true
        pieces.push(part);result.push(part)
      }
    }
    parts.set(c.id,pieces)
  }
  for(const c of result)if(c.syncTo&&parts.has(c.syncTo)){
    const same=parts.get(c.syncTo).find(v=>Math.abs(v.start-c.start)<.51*step)
    need(same,'分离的声音与原画面不齐，请先手动对齐')
    c.syncTo=same.id
  }
  need(result.length<=5000,'切分后超过工程片段上限，请分时间线处理')
  p.clips=result
  if(all){
    for(const m of p.markers||[])m.time=mapped(m.time)
    for(const name of ['gaps','rough'])if(Array.isArray(p[name])){
      p[name]=p[name].map(c=>({...c,duration:mapped(end(c))-mapped(c.start),start:mapped(c.start)})).filter(c=>c.duration>=step-EPS)
    }
  }
  return ids(parts.get(id)||[])
}
const exported={removePauses,mount,sourceTime,edit,place,snap,selected,tc}
if(typeof module!=='undefined'&&module.exports)module.exports=exported
else window.StudioTimeline=Object.freeze(exported)
})()
