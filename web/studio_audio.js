/* Studio's native video path uses one Web Audio clock for all audible tracks.
   Fetch only upcoming PCM from the authenticated local session. Chunk numbers
   are source-time coordinates and survive edits, seeks and clip splits. */
window.StudioAudio=function StudioAudio(){
 'use strict'
 const RATE=48000, BLOCK=4, SAMPLES=RATE*BLOCK, MAX=32, HORIZON=2
 const buffers=new Map(),pending=new Map(),live=new Set(),failed=new Map()
 let ctx,bus,disposed=false,muted=false,run=null,queue=[],timer=0
 let loaded=0,errors=0,scheduled=0,late=0,maxLateMS=0,delay=0
 function stats(){
  return {playing:!!run,muted,clock:ctx?.state||'idle',cached:buffers.size,pending:pending.size,
   loaded,errors,scheduled,late,maxLateMS,active:live.size,outputLatencyMS:Math.round(1000*delay)}
 }
 function context(){
  if(ctx)return ctx
  const Audio=window.AudioContext||window.webkitAudioContext
  if(!Audio||disposed)return
  try{
   ctx=new Audio({latencyHint:'interactive',sampleRate:RATE})
   bus=ctx.createGain();bus.gain.value=muted?0:1;bus.connect(ctx.destination)
   return ctx
  }catch{errors++}
 }
 function mute(value){muted=!!value;if(bus)bus.gain.value=muted?0:1}
 function retain(key,b){
  buffers.delete(key);buffers.set(key,b)
  if(buffers.size>MAX)buffers.delete(buffers.keys().next().value)
  return b
 }
 function pcm(key,reverse){
  const b=buffers.get(key)
  if(!b)return
  retain(key,b)
  if(!reverse)return b
  const id=key+'R'
  if(buffers.has(id))return retain(id,buffers.get(id))
  const rev=ctx.createBuffer(2,SAMPLES,RATE)
  for(let c=0;c<2;++c){const x=rev.getChannelData(c);x.set(b.getChannelData(c));x.reverse()}
  return retain(id,rev)
 }
 async function load(key,signal){
  const r=await fetch('/studio/pcm/'+key+'.pcm',{mode:'same-origin',credentials:'same-origin',signal})
  if(!r.ok)throw Error('音频代理不可用')
  const data=await r.arrayBuffer()
  if(disposed||signal.aborted)return
  if(data.byteLength!==SAMPLES*4)throw Error('音频代理分块不完整')
  const x=new Int16Array(data),b=ctx.createBuffer(2,SAMPLES,RATE)
  const l=b.getChannelData(0),right=b.getChannelData(1)
  for(let i=0;i<SAMPLES;i++){l[i]=x[i*2]/32768;right[i]=x[i*2+1]/32768}
  retain(key,b);loaded++;failed.delete(key)
 }
 function fill(){
  while(!disposed&&queue.length&&pending.size<2){
   const key=queue.shift()
   if(buffers.has(key)||pending.has(key)||(failed.get(key)||0)>performance.now())continue
   const task=new AbortController()
   pending.set(key,task)
   load(key,task.signal).catch(()=>{
    if(!disposed&&!task.signal.aborted){errors++;failed.set(key,performance.now()+3000)}
   }).finally(()=>{
    pending.delete(key)
    if(!disposed){if(run)pump(run);else fill()}
   })
  }
 }
 // Compile constant-rate parts on the same output frame grid as studio_render.
 // Each part has its own source anchor so reversing a ramp or seeking inside
 // the second half does not reset the rate or the volume envelope.
 function compile(project){
  const fps=project.fps||30,grid=t=>Math.round(t*fps)/fps
  const tracks=new Map(project.tracks.map(t=>[t.id,t])),parts=[],voices=[]
  for(const clip of project.clips){
   const t=tracks.get(clip.track),p=clip.props||{}
   if(!t||t.hidden||t.muted||p.muted||p.freeze||!clip.hasAudio||
     !['video','audio'].includes(clip.kind)||!/^[a-f0-9]{64}$/.test(clip.sha)||
     !clip.preview||!clip.preview.includes(clip.sha))continue
   const keys=(clip.keys||[]).filter(k=>Number.isFinite(k.volume)).sort((a,b)=>a.t-b.t)
   if(keys.length?!keys.some(k=>k.volume>0):p.volume===0)continue
   const start=grid(clip.start),end=grid(clip.start+clip.duration)
   if(end<=start)continue
   const voice=t.kind==='voice',sign=p.reverse?-1:1,rate=p.speed||1
   if(voice)voices.push([start,end])
   const lo=Math.max(clip.in,clip.minIn||0),hi=Math.min(clip.out,clip.maxOut??clip.out)
   const spec={start,end,p,keys,voice,sha:clip.sha}
   function part(a,b,source,speed){
    if(!(speed>0)||!Number.isFinite(speed))return
    const first=Math.max(a,a+((sign>0?lo:hi)-source)/(sign*speed))
    const last=Math.min(b,a+((sign>0?hi:lo)-source)/(sign*speed))
    if(last<=first)return
    parts.push({...spec,id:parts.length,a:first,b:last,source:source+(first-a)*sign*speed,step:speed*sign})
   }
   const src=sign>0?clip.in:clip.out
   const factor=p.curve==='easeIn'?.5:p.curve==='easeOut'?1.5:1
   if(factor===1)part(start,end,src,rate)
   else{
    const mid=start+(end-start)/2
    part(start,mid,src,rate*factor)
    part(mid,end,src+sign*rate*factor*clip.duration/2,rate*(2-factor))
   }
  }
  return {parts:parts.sort((a,b)=>a.a-b.a),voices}
 }
 // A chunk may be shared by several cuts, even on different tracks. Schedule
 // each intersection once and cap its end at the clip, never the next timer.
 function upcoming(plan,position){
  const rows=[],until=position+HORIZON
  for(const part of plan.parts){
   const {a,b,step,source,sha}=part
   if(a>=until)break
   if(b<=position)continue
   const x=source+(Math.max(position,a)-a)*step,y=source+(Math.min(until,b)-a)*step
   const lo=Math.max(0,Math.floor(Math.min(x,y)/BLOCK)),hi=Math.ceil(Math.max(x,y)/BLOCK)
   for(let n=lo;n<hi;n++){
    const left=n*BLOCK,right=left+BLOCK
    const first=Math.max(a,a+((step<0?right:left)-source)/step)
    const last=Math.min(b,a+((step<0?left:right)-source)/step)
    if(last<=position||last-first<1/RATE)continue
    const src=source+(first-a)*step
    rows.push({part,first,last,key:sha+'/'+n,id:part.id+':'+n,offset:step<0?right-src:src-left})
   }
  }
  return rows.sort((x,y)=>x.first-y.first)
 }
 function request(rows){
  queue=[...new Set(rows.filter(r=>!buffers.has(r.key)&&!pending.has(r.key)).map(r=>r.key))]
  fill()
 }
 function prepare(project,position=0){
  if(disposed||run)return
  const rows=upcoming(compile(project),position)
  if(rows.length&&!context())return
  request(rows)
 }
 function gain(part,time,voices){
  const {p,keys,start,end,voice}=part,t=time-start
  let v=p.volume??1
  if(keys.length){
   let j=0
   while(j<keys.length&&keys[j].t<t)j++
   const a=keys[Math.max(0,j-1)],b=keys[Math.min(keys.length-1,j)]
   v=a.volume+(b.volume-a.volume)*(t-a.t)/(b.t-a.t||1)
  }
  if(p.fadeIn>0)v*=Math.min(1,t/p.fadeIn)
  if(p.fadeOut>0)v*=Math.min(1,(end-time)/p.fadeOut)
  // Realtime ducking follows audible voice clip ranges with short ramps.
  // The final export measures actual voice energy for sub-clip precision.
  if(p.duck&&!voice){
   let hold=0
   for(const [a,b] of voices)hold=Math.max(hold,Math.min(1,(time-a+.06)/.06,(b+.24-time)/.24))
   v*=1-.75*hold
  }
  return Math.max(0,Math.min(64,v))
 }
 function schedule(session,row,buffer){
  const {part,first,last,offset}=row,speed=Math.abs(part.step)
  const target=Math.max(first,session.position)
  const at=Math.max(target,ctx.currentTime-session.epoch+.003)
  const duration=last-at,skip=Math.max(0,offset+(at-first)*speed)
  if(at-target>.001){late++;maxLateMS=Math.max(maxLateMS,Math.round(1000*(at-target)))}
  if(duration<=1/RATE||skip>=BLOCK)return
  const when=session.epoch+at,node=ctx.createBufferSource(),volume=ctx.createGain()
  node.buffer=buffer;node.playbackRate.value=speed
  const {p}=part
  if(part.keys.length||p.fadeIn||p.fadeOut||p.duck){
   const curve=new Float32Array(Math.max(2,Math.ceil(duration*100)+1))
   for(let i=0;i<curve.length;i++)curve[i]=gain(part,at+i*duration/(curve.length-1),session.plan.voices)
   volume.gain.setValueCurveAtTime(curve,when,duration)
  }else volume.gain.value=gain(part,at,[])
  node.connect(volume);volume.connect(bus)
  node.onended=()=>{node.disconnect();volume.disconnect();live.delete(node)}
  node.start(when,skip);node.stop(session.epoch+last)
  live.add(node);scheduled++
 }
 function pump(session){
  if(run!==session||disposed)return
  const position=Math.max(session.position,ctx.currentTime-session.epoch)
  const rows=upcoming(session.plan,position).filter(r=>!session.booked.has(r.id))
  for(const row of rows){
   const b=pcm(row.key,row.part.step<0)
   if(!b)continue
   session.booked.add(row.id)
   try{schedule(session,row,b)}catch{errors++}
  }
  request(rows)
 }
 function pause(){
  run=null;clearInterval(timer);timer=0;queue=[]
  for(const node of live){
   try{node.stop()}catch{}
   node.disconnect()
  }
  live.clear()
 }
 function start(project,position=0,delaySeconds=0){
  if(disposed)return
  pause()
  const target=performance.now()+1000*delaySeconds
  const plan=compile(project)
  if(!plan.parts.length||!context())return
  const session={plan,position,booked:new Set()}
  run=session
  const begin=()=>{
   if(disposed||run!==session)return
   delay=Math.min(.25,Math.max(0,(ctx.outputLatency||0)+(ctx.baseLatency||0)))
   session.epoch=ctx.currentTime+(target-performance.now())/1000-delay-position
   pump(session)
   timer=setInterval(()=>pump(session),90)
  }
  if(ctx.state==='running')begin()
  else ctx.resume().then(begin,()=>{if(run===session){errors++;pause()}})
 }
 function destroy(){
  disposed=true;pause()
  for(const controller of pending.values())controller.abort()
  pending.clear();buffers.clear();failed.clear()
  if(ctx){bus?.disconnect();ctx.close().catch(()=>{})}
 }
 return {prepare,start,pause,destroy,mute,stats}
}
