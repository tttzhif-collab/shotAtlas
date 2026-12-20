/* Offline isolated logic and dialog contracts. No App process, user files or network.
   Run from ShotAtlas with node --test studio_tests/v14_timeline_test.cjs */
const {test}=require('node:test')
const assert=require('node:assert/strict')
const path=require('node:path'),fs=require('node:fs'),vm=require('node:vm')
const {execFileSync}=require('node:child_process')
const timeline=require('../web/studio_timeline.js')
const root=path.resolve(__dirname,'..')
const web=file=>fs.readFileSync(path.join(root,'web',file),'utf8')
const close=(a,b)=>assert.ok(Math.abs(a-b)<1e-6,a+' ≠ '+b)
const make=(fps=30)=>({
 fps,markers:[],clips:[],gaps:[],rough:[],
 tracks:[['v1','video'],['sub','text'],['v2','overlay'],['voice','voice'],['bgm','music'],['fx','effect']]
  .map(([id,kind])=>({id,name:kind,kind}))
})
const source=(id,track='voice',start=0,speed=1)=>({
 id,track,kind:track==='v1'?'video':'audio',asset:'sample',name:'sample',hasAudio:true,
 in:2,out:2+speed*6,minIn:1,maxOut:18,start,duration:6,keys:[],props:{speed}
})
const parse=()=>{
 const w=vm.createContext({addEventListener(){},crypto,console,AbortController,atob,btoa})
 w.window=w
 for(const [,src] of web('index.html').matchAll(/<script defer src="\/([^"]+)"><\/script>/g)){
  if(src==='app.js')break
  vm.runInContext(web(src),w,{filename:src})
 }
 return w
}
test('实际脚本按 index.html 的顺序加载，不调用网络或桌面服务',()=>{
 const w=parse()
 for(const module of ['StudioAudio','StudioLive','StudioPlayer','StudioTools','openVoicePanel'])assert.equal(typeof w[module],'function',module)
 for(const k of ['agent','enter','flush','leave'])assert.equal(typeof w.Studio[k],'function',k)
 assert.equal(typeof w.StudioTimeline.removePauses,'function')
 assert.equal(typeof w.StudioLooks.insertHold,'function')
})
test('本地解析器可识别界面内置的 Agent 预设，七类四档粗剪模板生成连续分镜',()=>{
 const app=web('studio.js')
 const examples=vm.runInNewContext(app.slice(app.indexOf('const examples='),app.indexOf('const providers='))+';examples')
 const py=String.raw`
import json,os,sys,tempfile
with tempfile.TemporaryDirectory() as tmp:
 os.environ['SHOTATLAS_DATA']=tmp
 import studio_smart as s
 project=dict(clips=[dict(start=0,duration=30)])
 plans=[[m['op'] for m in s.intent(prompt,project)] for _,prompt in json.load(sys.stdin)]
 names=[]
 for template in s.templates():
  names.append(template['name'])
  for dur in (15,30,45,60):
   data=dict(template=template['name'],duration=dur,avg=0,pace='normal',offset=0,repeat=0,language='auto',asset='',script='')
   rows,_=s._prepare(data,[])
   assert rows
   end=0
   for r in rows:
    assert r['duration']>0 and abs(end-r['start'])<.001
    end=r['start']+r['duration']
   assert abs(end-dur)<.001
 print(json.dumps(dict(plans=plans,names=names)))
`
 const data=JSON.parse(execFileSync(path.join(root,'runtime/py/bin/python3'),['-B','-c',py],{cwd:root,input:JSON.stringify(examples),encoding:'utf8'}))
 assert.equal(new Set(data.names).size,7)
 assert.ok(data.plans.length>=4&&data.plans.every(plan=>plan.length))
})
test('只压紧选定口播，五种帧率及变速仍准确保留源时间和手工剪点',()=>{
 for(const fps of [24,25,30,50,60])for(const speed of [.5,1,1.5,2]){
  const p=make(fps),voice=source('v','voice',2,speed),other=source('a','voice',8),bgm=source('b','bgm',2)
  voice.keys=[{t:0,volume:.2},{t:6,volume:.8}]
  p.clips=[voice,other,bgm]
  p.markers=[{time:6,label:'第 6 秒'}]
  const ids=timeline.removePauses(p,voice.id,[[3,4],[5,6]],false)
  const edited=ids.map(id=>p.clips.find(x=>x.id===id))
  assert.equal(new Set(ids).size,3)
  assert.deepEqual(edited.map(c=>[c.start,c.duration]),[[2,1],[3,1],[4,2]])
  for(let n=0;n<4*fps;n++){
   const time=n/fps,c=edited.find(x=>x.start<=2+time&&x.start+x.duration>2+time)
   const original=time+(time>=1)+(time>=2)
   close(timeline.sourceTime(c,2+time-c.start),timeline.sourceTime(voice,original))
   close(c.out-c.in,speed*c.duration)
   close(c.keys[0].volume,.2+.1*(c.in-2)/speed)
  }
  assert.deepEqual(p.clips.slice(-2),[other,bgm])
  assert.equal(p.markers[0].time,6)
 }
})
test('全轨同步涵盖原声分离、字幕、配乐、标记、缺镜和分镜，不破坏源片关系',()=>{
 const p=make()
 const video=source('v','v1'),audio={...source('a'),syncTo:'v'}
 const text={kind:'text',track:'sub',text:'TORRAS',start:1.5,duration:3,keys:[],props:{},id:'sub'}
 const skipped={...text,id:'skip',start:1.2,duration:.25}
 p.clips=[video,audio,text,skipped,source('m','bgm'),source('tail','v1',6)]
 p.markers=[{time:4.5,label:'对齐'}]
 p.gaps=[{start:2,duration:4,line:'补拍'}]
 p.rough=[{start:0,duration:6,line:'总分镜'}]
 const cuts=[[1,2],[3,4]]
 assert.throws(()=>timeline.removePauses(p,'v',cuts,false),/同步/)
 timeline.removePauses(p,'a',cuts,true)
 const byId=id=>p.clips.find(c=>c.id===id)
 for(const a of p.clips.filter(c=>c.track==='voice')){
  const v=byId(a.syncTo)
  assert.ok(v&&v.kind==='video')
  for(const key of ['start','duration','in','out'])close(a[key],v[key])
 }
 assert.equal(new Set(p.clips.map(c=>c.id)).size,p.clips.length)
 assert.equal(byId('skip'),undefined)
 close(byId('sub').start,1);close(byId('sub').duration,1.5)
 close(byId('tail').start,4);close(p.markers[0].time,2.5)
 close(p.gaps[0].start,1);close(p.gaps[0].duration,3);close(p.rough[0].duration,4)
})
test('禁止跨锁定区域和误剪，失败后工程原封不动',()=>{
 const p=make()
 p.clips=[source('a'),{...source('l','bgm'),locked:true}]
 const initial=JSON.stringify(p)
 for(const cuts of [[],[[0,1]],[[1,6]],[[1,2],[1.8,3]],[[3,4],[1,2]],[[2,2.001]],[[NaN,2]]]){
  assert.throws(()=>timeline.removePauses(p,'a',cuts,false))
 }
 assert.throws(()=>timeline.removePauses(p,'a',[[1,2]],true),/锁定/)
 assert.equal(JSON.stringify(p),initial)
})
test('后续片段不能从零重复入场，否则每处气口都会闪黑',()=>{
 const p=make(),v=source('v','v1')
 v.props.animation='rise';v.props.entrySeconds=.25
 p.clips=[v]
 timeline.removePauses(p,'v',[[1,2],[3,4]],true)
 for(const c of p.clips.slice(1))assert.ok(c.props.animation==='none'||c.props.entryOffset>=.25,'气口后重新入场')
})
test('临时工程中 18 个内置音效都能通过本地注册与解析，覆盖 24 至 60 fps',()=>{
 const py=String.raw`
import os,tempfile,json
from pathlib import Path
with tempfile.TemporaryDirectory() as tmp:
 os.environ['SHOTATLAS_DATA']=tmp
 import storage,studio
 assert studio.DATA.resolve()==Path(tmp).resolve()
 storage.init()
 def run(op,**kw):return studio.handle(dict(op=op,**kw),True)
 bank=run('soundbank')['items']
 items=[dict(id=run('effect',sound=x['id'])['id'],track='sfx') for x in bank]
 print(json.dumps(run('resolve',items=items)['clips']))
`
 const rows=JSON.parse(execFileSync(path.join(root,'runtime/py/bin/python3'),['-B','-c',py],{cwd:root,encoding:'utf8'}))
 assert.equal(new Set(rows.map(c=>c.asset)).size,18)
 for(const fps of [24,25,30,50,60]){
  const p=make(fps)
  p.tracks.push({id:'sfx',name:'音效',kind:'sound'})
  rows.forEach((c,i)=>{
   assert.equal(c.kind,'audio')
   assert.doesNotThrow(()=>timeline.place(p,{...c,start:i}),c.name+' '+fps+' fps')
  })
  assert.equal(p.clips.length,rows.length)
 }
})

// Minimal element stand-ins let us invoke the actual asynchronous listeners
// without starting a browser or authorizing a media path or external provider.
function toolsHarness(p,reply){
 const w=parse(),nodes=new Map(),calls=[],commits=[],sounds=[],prompts=[],changes=[]
 const el=id=>nodes.get(id)
 const create=id=>{
  const node={id,isConnected:true,value:'',disabled:false,checked:false,textContent:'',play:async()=>node.played=true,
   pause:()=>node.played=false,addEventListener(){},removeAttribute(){},
   querySelectorAll:s=>s==='input'?[...nodes.values()].filter(x=>/^gap\d+$/.test(x.id)):[],
   parentElement:{querySelector:()=>node.change},after:change=>node.change=change,
   set innerHTML(html){for(const [key] of nodes)if(/^gap\d+$/.test(key))nodes.delete(key);mount(html)}}
  nodes.set(id,node);return node
 }
 const mount=html=>{
  for(const [,tag,id] of html.matchAll(/(<[^>]*?\bid="([^"]+)"[^>]*>)/g)){
   const n=create(id);n.checked=tag.includes('checked')
   n.value=tag.match(/\bvalue="([^"]*)"/)?.[1]||''
  }
 }
 create('stDialog');create('stError')
 w.document={getElementById:el,createElement:()=>({remove(){}})}
 w.esc=v=>String(v).replaceAll('<','&lt;')
 w.confirm=()=>prompts.shift()??false
 const tools=w.StudioTools({
  call:async(op,params)=>{calls.push([op,params]);return reply(op,params)},
  dialog:(title,html,foot='')=>{mount(html+foot);el('stDialog').open=true},
  close:()=>el('stDialog').open=false,
  B:()=>'',L:(name,s)=>s,select:(name,items,value)=>'<select id="'+name+'" value="'+value+'"></select>',
  guard:fn=>fn(),commit:(message,fn)=>{fn(p);commits.push(message)},
  notify(){},register:s=>sounds.push(s),add:(s,track)=>changes.push([s.id,track]),
  selectClips(){},need:()=>p.clips[0],lock:c=>c.locked,project:p})
 return {tools,el,mount,create,calls,commits,sounds,prompts,changes}
}
test('切气口分析、试听、阈值、全不选、全轨取消与确认',async()=>{
 const p=make()
 p.clips=[{...source('v','voice',2,2),preview:'/test/source.m4a'},source('next','voice',8)]
 const {tools,el,calls,commits,prompts}=toolsHarness(p,()=>({pauses:[[0,1],[4,5],[6,8],[14,16]]}))
 await tools.breaths()
 assert.equal(calls[0][0],'breaths')
 assert.match(el('cutTotal').textContent,/2 处/)
 await el('listen0').onclick()
 assert.equal(el('breathAudio').played,true)
 await el('skipGaps').onclick()
 assert.ok(el('cutGaps').disabled)
 await el('pickGaps').onclick()
 assert.equal(el('cutGaps').disabled,false)
 el('minGap').value='.6';el('minGap').onchange()
 assert.match(el('cutTotal').textContent,/1 处/)
 el('cutScope').value='sync';el('cutScope').onchange()
 assert.match(el('scopeNote').textContent,/音乐/)
 await el('cutGaps').onclick()
 assert.equal(commits.length,0)
 prompts.push(true);await el('cutGaps').onclick()
 assert.equal(commits.length,1)
 assert.equal(el('stDialog').open,false)
 assert.equal(el('breathAudio').played,false)
 assert.equal(p.clips.length,3)
 close(p.clips[0].out,6.2)
 close(p.clips[1].in,7.8)
 close(p.clips[2].start,7.2)
})
test('按稿校对仅写草稿并可恢复，词库和音效事件分别调用各自接口',async()=>{
 const reply=(op,params)=>{
  if(op==='proofread')return {rows:[{text:'TORRAS',check:true}]}
  if(op==='vocabulary')return {enabled:true,text:'Ostand',default:'TORRAS',count:1}
  if(op==='soundbank')return {items:[{name:'测试',source:'本机',id:'a'}]}
  if(op==='effect')return {id:'audio-a',preview:'/test/example.m4a'}
  assert.fail('意外的请求 '+op)
 }
 const {tools,el,mount,create,calls,commits,changes}=toolsHarness(make(),reply)
 mount(tools.proofFields())
 create('cap0').value='Taurus';el('proofScript').value='TORRAS'
 tools.proof('cap',[{}])
 await el('compareCopy').onclick();assert.equal(el('cap0').value,'TORRAS')
 await el('restoreCopy').onclick();assert.equal(el('cap0').value,'Taurus')
 assert.equal(commits.length,0)
 await tools.vocabulary()
 await el('resetWords').onclick();assert.equal(el('vocabBody').value,'TORRAS')
 await el('saveWords').onclick();assert.equal(calls.at(-1)[1].text,'TORRAS')
 await tools.effects();await el('hear0').onclick()
 assert.equal(el('sfxAudio').played,true)
 await el('use0').onclick();assert.deepEqual(changes,[['audio-a','sfx']])
})
