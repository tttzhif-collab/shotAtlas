/* Single transport for the Mac editor. Only source proxies, clip time and edit
   properties cross this bridge. The native view is transparent to pointer input. */
window.StudioLive=function(A,canvas,onError){
 'use strict'
 const native=window.webkit?.messageHandlers?.atlasPlayback
 if(!native)return null
 const audio=StudioAudio(),view=canvas.parentNode,splash=document.getElementById('splash')
 // A sibling Metal layer is outside the DOM stacking context. Keep it covered
 // through the entire fade, including first launch and logo replay.
 function covered(){
  if(!splash)return false
  const style=getComputedStyle(splash)
  return style.display!=='none'&&(!splash.classList.contains('out')||style.visibility!=='hidden')
 }
 if(window.webkit.messageHandlers.playbackTest)audio.mute(true)
 let active=false,disposed=false,rev=0,failed=false,prev='',monitoring=0
 const time=t=>Math.max(0,Math.min(t,Math.max(0,A.length()-.51/A.project.fps)))
 const send=(op,args={})=>native.postMessage({op,...args})
 const quality=()=>document.getElementById('stQuality')
 function geometry(){
  const rect=el=>{const b=el.getBoundingClientRect();return [b.left,b.top,b.width,b.height]}
  return {box:[...rect(canvas),...rect(view),innerWidth,innerHeight,document.getElementById('stGuide').hidden?0:1],
   obscured:covered()||document.getElementById('st')?.hidden||!!document.querySelector('dialog[open],#stMenu:not([hidden]),.satl-popup')||document.hidden}
 }
 function layout(){
  if(!active||disposed)return
  const g=geometry(),k=JSON.stringify(g)
  if(prev!==k){prev=k;send('layout',g).catch(()=>{})}
 }
 let shelter=0
 function visibility(){
  clearTimeout(shelter);layout()
  if(covered()&&splash.classList.contains('out'))shelter=setTimeout(visibility,90)
 }
 const overlays=new MutationObserver(visibility)
 if(splash){
  overlays.observe(splash,{attributes:true,attributeFilter:['class']})
  splash.addEventListener('transitionend',visibility)
 }
 overlays.observe(document.getElementById('st'),{attributes:true,attributeFilter:['hidden']})
 window.addEventListener('pagehide',hide)
 for(const e of [document.getElementById('stDialog'),document.getElementById('modal'),document.getElementById('stMenu'),document.getElementById('stGuide')])if(e)overlays.observe(e,{attributes:true,attributeFilter:['open','hidden']})
 const resize=new ResizeObserver(layout)
 resize.observe(view);resize.observe(canvas)
 document.addEventListener('visibilitychange',layout)
 function stop(){
  if(active)send('pause').catch(()=>{})
  audio.pause()
  clearInterval(monitoring)
 }
 function hide(){
  stop()
  if(active)send('hide').catch(()=>{})
  active=false;rev++;prev=''
 }
 function error(local){
  if(local!==rev||disposed)return
  failed=true;hide();onError()
 }
 function enable(){
  if(disposed||failed)return false
  if(active)return true
  const p=A.project
  if(!p.clips.length||p.offline?.length)return false
  const visible=new Set(p.tracks.filter(t=>!t.hidden).map(t=>t.id))
  const clips=[]
  for(const c of p.clips)if(visible.has(c.track)&&c.kind!=='audio'){
   if(c.kind==='image'||c.kind==='video'&&(!c.sha||c.preview!=='/studio/cache/'+c.sha+'-1080.mp4'))return false
   const {track,kind,sha,start,duration,props,keys,text,preview,minIn,maxOut,sourceDuration}=c
   clips.push({track,kind,sha,start,duration,props,keys,text,preview,minIn,maxOut,sourceDuration,in:c.in,out:c.out})
  }
  if(!clips.length)return false
  const local=++rev
  active=true
  if(covered())visibility()
  const project={tracks:p.tracks.map(({id,hidden})=>({id,hidden})),clips,fps:p.fps,width:p.width,height:p.height}
  send('configure',{project:JSON.parse(JSON.stringify(project)),...geometry()}).then(ok=>{if(!ok)error(local)}).catch(()=>error(local))
  quality().textContent='实时 · 1080P'
  return true
 }
 function seek(t,hover=false){
  if(!enable())return false
  const local=rev
  if(!hover)audio.prepare(A.project,t)
  send('seek',{time:time(t),hover,...geometry()}).catch(()=>error(local))
  return true
 }
 function play(position,started){
  if(!enable())return false
  const local=++rev,start=performance.now(),p=A.project
  send('play',{time:position,end:A.length(),...geometry()}).then(report=>{
   if(disposed||rev!==local)return
   if(!report||!Number.isFinite(report.lead))return error(local)
   const elapsed=(performance.now()-start)*.0005,delay=Math.max(0,report.lead-elapsed)
   audio.start(p,position,delay)
   started(performance.now()+delay*1000)
   let count=0,last=0
   clearInterval(monitoring)
   monitoring=setInterval(async()=>{
    if(rev!==local)return
    const r=await send('stats').catch(()=>null)
    if(rev!==local||!r)return
    if(r.failed)return error(local)
    if(count!==r.presented){
     const fps=last&&r.span>last?(r.presented-count)/(r.span-last):r.fps
     document.getElementById('stFPS').textContent=Math.round(fps)+' fps'
     count=r.presented;last=r.span
    }
   },530)
  }).catch(()=>error(local))
  return true
 }
 function destroy(){
  disposed=true;hide();audio.destroy()
  clearTimeout(shelter);splash?.removeEventListener('transitionend',visibility);window.removeEventListener('pagehide',hide)
  overlays.disconnect();resize.disconnect();document.removeEventListener('visibilitychange',layout)
  send('reset').catch(()=>{})
 }
 return {playing:()=>active,seek,play,layout,pause(){rev++;stop()},hide,reset(){failed=false;hide()},destroy,
  snapshot:async t=>active?send('snapshot',{time:time(t)}):'',
  stats:async()=>({...await send('stats',{details:true}),audio:audio.stats()})}
}
