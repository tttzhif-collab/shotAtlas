/* No audio output or network. Simulate the Web Audio clock and boundary seeks. */
const assert=require('node:assert/strict'),test=require('node:test')
const fs=require('node:fs'),vm=require('node:vm')
const script=fs.readFileSync(require.resolve('../web/studio_audio.js'),'utf8')
const sha='a'.repeat(64),other='b'.repeat(64)
const clip=(extra={})=>({kind:'audio',track:'bgm',start:0,duration:6,in:3,out:9,hasAudio:true,
 sha,preview:'/studio/cache/'+sha+'.m4a',props:{},...extra})
function project(clips){
 return {fps:30,tracks:[{id:'bgm',kind:'music'},{id:'voice',kind:'voice'},
  {id:'hidden',hidden:true},{id:'mute',muted:true}],clips}
}
const settle=()=>new Promise(resolve=>setImmediate(resolve))
function make(){
 const nodes=[],requests=[],gains=[]
 let timer,ctx
 class Context{
  state='running';destination={};currentTime=10;baseLatency=.005;outputLatency=.01
  constructor(){ctx=this}
  createGain(){
   const gain={value:0,setValueCurveAtTime(c){this.curve=c}}
   gains.push(gain)
   return {gain,connect(){},disconnect(){}}
  }
  createBuffer(ch,n){const a=Array.from({length:ch},()=>new Float32Array(n));return {getChannelData:i=>a[i]}}
  createBufferSource(){
   const node={playbackRate:{value:1},connect(target){this.gain=target.gain},disconnect(){this.off=true},
    start(t,o){this.startAt=t;this.offset=o},stop(t){this.endAt=t}}
   nodes.push(node)
   return node
  }
  async close(){this.state='closed'}
 }
 const window={AudioContext:Context}
 vm.runInNewContext(script,{window,AbortController,performance:{now:()=>1000},
  setInterval(fn){timer=fn;return 1},clearInterval(){timer=null},
  async fetch(url){requests.push(url);return {ok:true,async arrayBuffer(){
   const v=new Int16Array(48000*4*2);v[0]=16384;v[v.length-2]=8192;return v.buffer
  }}}})
 return {audio:window.StudioAudio(),nodes,requests,gains,advance(t){ctx.currentTime=t;timer?.()}}
}
function near(a,b){assert(Math.abs(a-b)<1e-6,a+' != '+b)}
test('roll forward across chunk boundaries without timing gaps or repeat starts',async()=>{
 const {audio,nodes,requests,advance}=make(),p=project([clip()])
 audio.prepare(p,0);await settle();assert.equal(requests.length,2)
 audio.start(p,0,.075)
 assert.equal(nodes.length,2);near(nodes[0].startAt,10.06);near(nodes[0].offset,3)
 near(nodes[0].endAt,nodes[1].startAt);near(nodes[1].offset,0)
 advance(13.4);await settle();assert.equal(nodes.length,3);near(nodes[1].endAt,nodes[2].startAt)
 near(nodes[2].endAt,16.06);assert.equal(audio.stats().late,0)
 audio.pause();assert(nodes.every(n=>n.off));audio.start(p,1.25,.075)
 near(nodes[3].offset,.25);assert.equal(requests.length,3)
 audio.destroy();assert.equal(audio.stats().clock,'closed')
})
test('hidden tracks, mute, invalid SHA, freeze and video-only excluded; one download shared by layers',async()=>{
 const {audio,nodes,requests,gains}=make()
 const p=project([clip({track:'hidden'}),clip({track:'mute'}),clip({props:{freeze:true}}),
  clip({props:{muted:true}}),clip({hasAudio:false}),clip({sha:'bad'}),clip({track:'voice'}),
  clip({props:{duck:true,fadeIn:.25},keys:[{t:0,volume:1},{t:1,volume:2}]})])
 audio.mute(true);audio.start(p,0,.075);await settle()
 assert.equal(requests.length,2);assert.equal(nodes.length,4);near(gains[0].value,0)
 const curve=nodes.find(n=>n.gain.curve&&n.offset===3).gain.curve
 near(curve[0],0);near(curve.at(-1),.5)
 audio.mute(false);near(gains[0].value,1);audio.destroy()
})
test('reverse a two-rate ramp and seek into its second half',async()=>{
 const {audio,nodes}=make(),p=project([clip({in:0,out:4,duration:2,props:{speed:2,curve:'easeIn',reverse:true}})])
 audio.start(p,.5,.075);await settle()
 assert.equal(nodes.length,2);near(nodes[0].offset,.5)
 near(nodes[0].buffer.getChannelData(0)[0],.25)
 near(nodes[0].playbackRate.value,1);near(nodes[1].playbackRate.value,3)
 near(nodes[0].endAt,nodes[1].startAt)
 audio.start(p,1.5,.075);near(nodes[2].offset,2.5);near(nodes[2].playbackRate.value,3)
 audio.destroy()
})
test('pausing while buffers arrive must never resurrect old tracks',async()=>{
 const {audio,nodes,requests}=make()
 audio.start(project([clip()]),0,.075);audio.pause()
 const p=project([clip({sha:other,preview:'/studio/cache/'+other+'-1080.mp4'})])
 audio.start(p,2,.075);await settle()
 assert.equal(requests.length,3);assert.equal(nodes.length,1);near(nodes[0].offset,1)
 audio.destroy()
})
test('late decode skips elapsed source audio instead of shifting the soundtrack',async()=>{
 const {audio,nodes,advance}=make(),p=project([clip()])
 audio.start(p,0,.075);advance(10.16);await settle()
 assert.equal(audio.stats().late,1);near(nodes[0].offset,3.103)
 near(nodes[0].endAt,nodes[1].startAt);audio.destroy()
})
