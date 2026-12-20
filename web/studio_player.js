/* Metal is the default when verified editing proxies are ready. Canvas is the immediate fallback. */
window.StudioPlayer=function(A){
 const canvas=document.getElementById('stCanvas'),view=canvas.parentNode,g=canvas.getContext('2d',{alpha:false})
 const media=new Map(),clock=document.getElementById('stClock'),playBtn=document.getElementById('stPlay'),rate=document.getElementById('stFPS')
 const limit=(x,a,b)=>Math.max(a,Math.min(x,b)),stamp=(t,f)=>[Math.floor(t/3600),Math.floor(t/60)%60,Math.floor(t)%60,Math.floor((t%1)*f+.00001)].map(v=>String(v).padStart(2,'0')).join(':')
 let presented=0,measured=0,skimming=null,playing=false,base,epoch,raf,hd=null,request=0,grab,disposed=false,safe=false,zoom=1,last=0,count=0,cacheVersion=0
 const conf=()=>A.project
 let liveMode=false
 const live=window.StudioLive?.(A,canvas,()=>{
  if(disposed)return
  const resume=playing
  pause(false);liveMode=false
  document.getElementById('stQuality').textContent='即时 · 轻量'
  A.notice('实时代理暂不可用，已切换为轻量预览')
  draw();if(resume)play()
 })
 const sync=()=>{clock.textContent=stamp(skimming??A.time,conf().fps)+' / '+stamp(A.length(),conf().fps)}
 const keyed=(c,t)=>{
  const p={x:0,y:c.kind==='text'?.32:0,opacity:1,scale:1,rotation:0,...c.props}
  for(const k of ['x','y','opacity','scale','rotation','volume','contrast','brightness','saturation']){
   const keys=(c.keys||[]).filter(a=>Number.isFinite(a[k])).sort((a,b)=>a.t-b.t)
   if(!keys.length)continue
   const a=keys.filter(v=>v.t<=t).at(-1)||keys[0],b=keys.find(v=>v.t>=t)||keys.at(-1)
   p[k]=a[k]+(b[k]-a[k])*(t-a.t)/(b.t-a.t||1)
  }
  return p
 }
 function load(c){
  let entry=media.get(c.id)
  if(entry?.path!==c.preview){
   entry?.el.pause();entry?.el.remove()
   if(!/^\/media\/|^\/studio\/cache\//.test(c.preview||''))return
   const el=document.createElement(c.kind==='audio'&&c.asset?.startsWith('audio-')?'audio':'video')
   el.playsInline=true;el.muted=true;el.preload='auto';el.src=c.preview;el.className='stSource';view.append(el)
   const still=new Image();if(c.thumb)still.src=c.thumb
   el.onloadedmetadata=()=>{if(c.in&&el.duration>c.in)el.currentTime=c.in};el.onloadeddata=el.onseeked=still.onload=()=>{if(!playing&&!disposed&&entry?.stamp===cacheVersion)drawSoon()}
   entry={el,still,path:c.preview};media.set(c.id,entry)
  }
  entry.stamp=cacheVersion
  return entry
 }
 function inactive(){
  for(const [k,v] of media){
   if(v.stamp!==cacheVersion&&!v.el.paused)v.el.pause()
   if(media.size>5&&v.stamp!==cacheVersion){v.el.removeAttribute('src');v.el.load();v.el.remove();media.delete(k)}
  }
 }
 function drawSoon(){if(!request)request=requestAnimationFrame(()=>{request=0;draw()})}
 function source(c,t,p,track,voice,tail=false){
  const entry=load(c);if(!entry)return
  const el=entry.el,at=StudioTimeline.sourceTime(c,t)
  let speed=p.speed||1
  if(p.curve==='easeIn')speed*=t<c.duration/2?.5:1.5
  if(p.curve==='easeOut')speed*=t<c.duration/2?1.5:.5
  const moving=playing&&!tail&&!p.freeze&&!p.reverse&&speed>=.125&&speed<=8
  if(el.readyState>=1){
   const target=Math.min(Math.max(0,at),Math.max(0,el.duration-.025))
   if(!el.seeking&&Math.abs(el.currentTime-target)>(moving?.24:.012))el.currentTime=target
   if(moving&&el.playbackRate!==speed)el.playbackRate=speed
  }
  const fade=Math.min(1,t/(p.fadeIn||.000001),(c.duration-t)/(p.fadeOut||.000001))
  const muted=!!(tail||track.muted||p.muted||p.freeze||p.reverse||!c.hasAudio)
  if(el.muted!==muted)el.muted=muted
  const volume=limit((p.volume??1)*(p.duck&&voice?.28:1)*(p.fadeIn||p.fadeOut?fade:1),0,1)
  if(Math.abs(el.volume-volume)>.001)el.volume=volume
  if(moving){if(el.paused&&!entry.starting){entry.starting=true;el.play().catch(()=>{}).finally(()=>entry.starting=false)}}else el.pause()
  if(el.readyState>=2&&el.videoWidth>0)return el
  return entry.still.naturalWidth?entry.still:null
 }
 function paint(c,t,track,voice,tail=false){
  const p=keyed(c,t)
  if(grab?.id===c.id)Object.assign(p,grab.changes)
  const txt=c.kind==='text'||c.kind==='sticker'
  const im=txt||c.kind==='effect'?null:source(c,t,p,track,voice,tail)
  if(c.kind==='audio'||(!txt&&!im&&c.kind!=='effect'))return
  const w=canvas.width,h=canvas.height,phase=limit(t/.35,0,1)
  g.save()
  StudioLooks.motion(p,t)
  let slide=0,alpha=p.opacity
  if(p.fadeIn)alpha*=Math.min(1,t/p.fadeIn)
  if(p.fadeOut)alpha*=Math.min(1,(c.duration-t)/p.fadeOut)
  if(!tail&&phase<1&&['fade','slideLeft'].includes(p.transition)){
   const prev=conf().clips.find(x=>x!==c&&x.track===c.track&&Math.abs(x.start+x.duration-c.start)<.02)
   if(prev){paint(prev,Math.max(0,prev.duration-1/conf().fps),track,voice,true)
    if(p.transition==='fade')alpha*=phase;else slide=1-phase}
  }
  g.globalAlpha=limit(alpha,0,1)
  if(['screen','multiply'].includes(p.blend))g.globalCompositeOperation=p.blend
  if(c.kind==='effect'){
   g.drawImage(StudioLooks.canvasLook(canvas,w,h,p),0,0)
   g.restore();return
  }
  g.translate(w*(.5+p.x+slide),h*(.5+p.y))
  g.rotate(p.rotation*Math.PI/180);g.scale(p.scale*(p.flipX?-1:1),p.scale*(p.flipY?-1:1))
  if(txt){
   const size=(p.size||64)*w/conf().width
   g.font=StudioLooks.face(p.font,size);g.textBaseline='middle'
   if(p.shadow!==false){g.shadowColor='#000a';g.shadowBlur=size*.08;g.shadowOffsetY=size*.04}
   const text=p.animation==='type'?Array.from(c.text).slice(0,1+Math.floor(Array.from(c.text).length*t/c.duration)).join(''):c.text
   g.lineWidth=(p.strokeWidth??2)*2*w/conf().width;g.strokeStyle=p.stroke||'#000';g.lineJoin='round'
   const lines=text.split('\n')
   lines.forEach((l,j)=>{
    let x=-g.measureText(l).width/2,y=(j-(lines.length-1)/2)*size*1.23
    const parts=p.highlight?l.split(p.highlight).flatMap((s,i)=>i?[p.highlight,s]:[s]):[l]
    for(const part of parts){
     g.fillStyle=p.highlight&&part===p.highlight?p.highlightColor||'#ffdb42':p.color||'#fff'
     if(p.strokeWidth!==0)g.strokeText(part,x,y);g.fillText(part,x,y);x+=g.measureText(part).width
    }
   })
  }else{
   const iw=im.videoWidth||im.naturalWidth,ih=im.videoHeight||im.naturalHeight,s=Math.min(w/iw,h/ih)
   const W=iw*s,H=ih*s,l=W*((p.cropL||0)-.5),top=H*((p.cropT||0)-.5),rw=W*(1-(p.cropL||0)-(p.cropR||0)),rh=H*(1-(p.cropT||0)-(p.cropB||0))
   g.beginPath()
   if(p.mask==='circle')g.arc(l+rw/2,top+rh/2,Math.min(rw,rh)/2,0,Math.PI*2)
   else if(p.mask==='rect')g.rect(l+.1*rw,top+.1*rh,rw*.8,rh*.8)
   else g.rect(l,top,rw,rh)
   g.clip();g.drawImage(StudioLooks.canvasLook(im,W,H,p),-W/2,-H/2,W,H)
  }
  g.restore()
 }
 function draw(){
  if(disposed)return
  const p=conf(),t=Math.min(skimming??A.time,Math.max(0,A.length()-.5/p.fps))
  document.getElementById('stGuide').hidden=!safe
  document.getElementById('stBlank').hidden=!!p.clips.length
  if(!hd&&!grab&&live&&((playing&&liveMode)||(!playing&&live.seek(t,skimming!==null)))){
   liveMode=true
   if(canvas.width!==p.width||canvas.height!==p.height){canvas.width=p.width;canvas.height=p.height;fit()}
   for(const v of media.values())if(!v.el.paused)v.el.pause()
   sync();return
  }
  liveMode=false
  if(!hd&&p.clips.length)document.getElementById('stQuality').textContent='即时 · 轻量'
  const factor=hd?1:Math.min(1,960/Math.max(p.width,p.height))
  if(canvas.width!==Math.round(p.width*factor)||canvas.height!==Math.round(p.height*factor)){canvas.width=Math.round(p.width*factor);canvas.height=Math.round(p.height*factor);fit()}
  cacheVersion++
  g.fillStyle='#050608';g.fillRect(0,0,canvas.width,canvas.height)
  if(hd&&hd.readyState>=2){if(!playing)g.drawImage(hd,0,0,canvas.width,canvas.height)}
  else{
   const clips=p.clips.filter(c=>t>=c.start-.000001&&t<c.start+c.duration-.000001)
   const voice=clips.some(c=>c.track==='voice'&&!c.props?.muted)
   for(const track of p.tracks)if(!track.hidden)for(const c of clips)if(c.track===track.id)paint(c,Math.max(0,t-c.start),track,voice)
   if(playing)for(const c of p.clips)if(c.kind==='video'&&c.start>t&&c.start<t+1.35)load(c)
  }
  inactive()
  sync()
 }
 function fit(){
  const p=conf(),k=Math.min((view.clientWidth-16)/p.width,(view.clientHeight-14)/p.height)*zoom
  for(const el of [canvas,document.getElementById('stGuide'),hd].filter(Boolean)){el.style.width=p.width*k+'px';el.style.height=p.height*k+'px'}
  live?.layout()
 }
 const observer=new ResizeObserver(fit);observer.observe(view)
 function loop(ts){
  if(!playing)return
  const t=hd?hd.currentTime:Math.max(base,base+(ts-epoch)/1000)
  if(t>=A.length()||hd?.ended){const native=liveMode;pause(false);A.tick(A.length());if(native)sync();else draw();return}
  if(!liveMode&&ts-last>=1000){rate.textContent=hd&&hd.requestVideoFrameCallback?(1000*presented/(ts-last)).toFixed(0)+' fps':(1000*count/(ts-last)).toFixed(0)+' Hz';presented=0;last=ts;count=0}
  if(Math.floor(t*conf().fps)!==Math.floor(A.time*conf().fps)){A.tick(t);if(hd||liveMode)sync();else draw();count++}
  raf=requestAnimationFrame(loop)
 }
 let beat=0
 function setImportPriority(on){
  clearInterval(beat)
  if(!on&&!beat)return
  beat=0
  if(!window.shotAtlasPlaybackPriority)return
  window.shotAtlasPlaybackPriority(on)
  if(on)beat=setInterval(()=>window.shotAtlasPlaybackPriority(true),2000)
 }
 function pause(pin=true){
  setImportPriority(false)
  if(liveMode&&playing){live.pause();if(pin)live.seek(A.time,false)}
  playing=false;cancelAnimationFrame(raf);for(const v of media.values())v.el.pause()
  hd?.pause();playBtn.innerHTML=I('play');playBtn.title='播放 · 空格'
 }
 function seek(t){
  if(skimming!==null)A.stopSkim()
  pause(false);A.tick(limit(t,0,Math.max(A.length(),t)));if(hd)hd.currentTime=t;draw()
 }
 function skim(t){
  if(playing||disposed||grab||!A.length()||t!==null&&(t>A.length()||t<0))return false
  skimming=t
  clock.classList.toggle('sYellow',t!==null)
  if(hd)hd.currentTime=t??A.time
  if(liveMode&&!hd){live.seek(t??A.time,t!==null);sync()}else drawSoon()
  return true
 }
 function play(){
  if(skimming!==null)A.stopSkim()
  if(playing){pause();return}
  if(!A.length())return A.notice('请添加一个镜头')
  if(A.time>=A.length()-.001)seek(0)
  if(hd){
   const v=hd
   if(v.requestVideoFrameCallback){
    if(measured)v.cancelVideoFrameCallback(measured)
    presented=0
    const displayed=()=>{if(v!==hd||!playing)return;presented++;measured=v.requestVideoFrameCallback(displayed)}
    measured=v.requestVideoFrameCallback(displayed)
   }
   hd.play().catch(()=>{if(hd===v){pause();A.notice('点击播放继续，或切换为即时预览')}})
  }
  playing=true;setImportPriority(true);playBtn.innerHTML=I('pause');playBtn.title='暂停 · 空格'
  base=A.time;last=epoch=performance.now();count=0
  liveMode=!hd&&!!live?.play(base,stamp=>{if(playing&&liveMode)epoch=stamp})
  if(liveMode)epoch=Infinity
  draw();raf=requestAnimationFrame(loop)
 }
 function clear(){
  if(skimming!==null)A.stopSkim()
  pause(false);live?.reset();liveMode=false
  if(hd){hd.onloadeddata=hd.onseeked=hd.onended=null;hd.remove();hd.removeAttribute('src');hd.load();hd=null}
  document.getElementById('stQuality').textContent='播放方式'
  rate.textContent=''
 }
 function master(url){
  clear();hd=document.createElement('video');hd.playsInline=true;hd.id='stMaster';canvas.after(hd);fit();hd.src=url;hd.onended=()=>{pause();A.tick(A.length());sync()}
  hd.onloadedmetadata=()=>{if(hd&&A.time>0&&hd.paused)hd.currentTime=A.time};hd.onloadeddata=hd.onseeked=drawSoon;hd.currentTime=A.time;document.getElementById('stQuality').textContent='1080P 预渲染'
 }
 canvas.onpointerdown=e=>{
  const c=A.selected();if(!c||!['image','video','sticker','text'].includes(c.kind)||A.time<c.start||A.time>=c.start+c.duration)return
  clear();canvas.setPointerCapture(e.pointerId)
  grab={id:c.id,x:e.clientX,y:e.clientY,p:keyed(c,A.time-c.start),changes:{}}
 }
 canvas.onpointermove=e=>{
  if(!grab)return
  const box=canvas.getBoundingClientRect(),x=(e.clientX-grab.x)/box.width,y=(e.clientY-grab.y)/box.height,p=grab.p
  grab.changes=e.shiftKey?{scale:limit(p.scale*Math.exp(-y*3),.05,8)}:e.altKey?{rotation:p.rotation+x*180}:{x:p.x+x,y:p.y+y}
  draw()
 }
 canvas.onpointerup=()=>{if(grab){const v=grab.changes;grab=null;if(Object.keys(v).length)A.change(v);draw()}}
 canvas.onpointercancel=()=>{grab=null;draw()}
 return {hasMaster:()=>!!hd,isPlaying:()=>playing,draw,play,pause,skim,seek,clear,master,keyed,guide(){safe=!safe;draw()},zoom(f){zoom=f;fit()},metrics:()=>live?.stats(),snapshot:async()=>{
   if(liveMode){const img=await live.snapshot(skimming??A.time);if(img)return img;throw Error('请等待目标帧完成解码')}
   if(hd&&hd.readyState>=2)g.drawImage(hd,0,0,canvas.width,canvas.height);return canvas.toDataURL('image/jpeg',.9)},
  destroy(){setImportPriority(false);disposed=true;clear();live?.destroy();observer.disconnect();cancelAnimationFrame(request);for(const v of media.values()){v.el.removeAttribute('src');v.el.load();v.el.remove()}media.clear()}}
}
