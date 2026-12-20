// Run offline with node --test studio_timeline_test.cjs. No library files or network.
const { test }=require('node:test')
const assert=require('node:assert/strict')
const { edit,place,snap,sourceTime,tc }=require('./web/studio_timeline.js')
const makeProject=()=>({
  id:'test',fps:30,markers:[],gaps:[],
  tracks:[['v1','video'],['v2','overlay'],['sub','text'],['fx','effect'],['voice','voice'],['bgm','music'],['sfx','sound']]
    .map(([id,kind])=>({id,kind,name:kind})),
  clips:[],
})
const clip=(id,start=0,props={})=>({id,track:'v1',kind:'video',name:id,asset:'test',hasAudio:true,
  minIn:1,maxOut:9,in:3,out:7,duration:4,start,props,keys:[]})
const close=(a,b)=>assert.ok(Math.abs(a-b)<1e-6,a+' != '+b)
function apply(p,chosen,op,time=0,arg={},magnet=false){
  const {selection,...patch}=edit(p,new Set(chosen),time,op,arg,magnet)
  Object.assign(p,patch)
  return selection
}
test('原片入点不随移动变化，拖动左边缘可扩展至合规边界',()=>{
  const p=makeProject()
  place(p,clip('a',2))
  apply(p,['a'],'move',0,{delta:3,track:'v2'})
  assert.equal(p.clips[0].in,3)
  apply(p,['a'],'trim',0,{side:'left',at:3})
  const c=p.clips[0]
  assert.deepEqual([c.in,c.out,c.duration,c.start,c.track],[1,7,6,3,'v2'])
  assert.throws(()=>apply(p,['a'],'trim',0,{side:'left',at:2.91}),/边界/)
  assert.throws(()=>apply(p,['a'],'trim',0,{side:'right',at:11.04}),/边界/)
  assert.throws(()=>apply(p,['a'],'trim',0,{side:'right',at:3}),/帧/)
})
test('分割后保留两侧稀疏关键帧，转场仅出现在原片段开头',()=>{
  const p=makeProject()
  const c=place(p,clip('a',0,{transition:'fade',fadeIn:1,fadeOut:1}))
  c.keys=[{t:0,x:.1},{t:1,y:12},{t:4,x:.9,y:18}]
  const [id]=apply(p,['a'],'split',2)
  const [l,r]=p.clips
  assert.equal(r.id,id)
  assert.deepEqual([l.out,r.in,l.duration,r.duration],[5,5,2,2])
  close(l.keys.at(-1).x,.5);close(r.keys[0].x,.5);close(r.keys[0].y,14)
  assert.deepEqual([l.props.transition,r.props.transition,l.props.fadeOut,r.props.fadeIn],['fade','none',0,0])
  assert.deepEqual(c.keys,[{t:0,x:.1},{t:1,y:12},{t:4,x:.9,y:18}])
})
test('五种帧率和正倒向曲线变速任意位置分割，逐帧核对原片映射',()=>{
  for(const fps of [24,25,30,50,60])for(const reverse of [false,true])for(const curve of ['none','easeIn','easeOut']){
    const p=makeProject();p.fps=fps
    const c=place(p,clip('a',0,{reverse,curve}))
    apply(p,['a'],'split',1+1/fps)
    const pieces=p.clips
    close(pieces.reduce((sum,piece)=>sum+piece.duration,0),c.duration)
    for(let i=0;i<4*fps;i++){
      const t=i/fps
      const piece=pieces.find(c=>c.start<=t+1e-8&&t<c.start+c.duration-1e-8)
      close(sourceTime(c,t),sourceTime(piece,t-piece.start))
      close(piece.out-piece.in,piece.duration*(piece.props.speed||1))
    }
  }
})
test('批量组合移动、复制、解除、波纹与跨轨锁定原子性',()=>{
  const p=makeProject()
  for(const [id,t] of [['a',0],['b',4],['c',8]])place(p,clip(id,t))
  place(p,{...clip('d',4),track:'v2'})
  apply(p,['b','d'],'group')
  apply(p,[],'locked',0,{id:'v2'})
  const before=JSON.stringify(p)
  assert.throws(()=>apply(p,['b'],'delete'),/锁/)
  assert.throws(()=>apply(p,['b'],'move',0,{delta:2}),/锁/)
  assert.equal(JSON.stringify(p),before)
  apply(p,[],'locked',0,{id:'v2'})
  const group=apply(p,['b'],'move',0,{delta:8})
  assert.equal(group.length,2)
  const pasted=apply(p,group,'duplicate')
  assert.equal(pasted.length,2)
  assert.notEqual(p.clips[1].group,p.clips.at(-1).group)
  apply(p,[pasted[0]],'ungroup')
  assert.equal(p.clips.at(-1).group,'')
  apply(p,['a'],'ripple')
  assert.equal(p.clips.find(c=>c.id==='c').start,4)
  assert.equal(p.clips.find(c=>c.id==='d').start,12)
})
test('主轨磁吸先插入、重排再删除，锁定后禁止波纹位移',()=>{
  const p=makeProject()
  place(p,clip('a'));place(p,clip('b',4))
  place(p,clip('c',.5),true)
  const sequence=()=>p.clips.slice().sort((a,b)=>a.start-b.start).map(c=>[c.id,c.start])
  assert.deepEqual(sequence(),[['c',0],['a',4],['b',8]])
  apply(p,['a'],'move',0,{delta:10},true)
  assert.deepEqual(sequence(),[['c',0],['b',4],['a',8]])
  apply(p,['b'],'delete',0,{},true)
  assert.deepEqual(sequence(),[['c',0],['a',4]])
  p.clips.find(c=>c.id==='a').locked=true
  assert.throws(()=>apply(p,['c'],'delete',0,{},true),/锁/)
  assert.deepEqual(sequence(),[['c',0],['a',4]])
})
test('音视频分离对齐区间、自动扩展空闲声轨、定格和倒放',()=>{
  const p=makeProject()
  const c=place(p,clip('a',3))
  for(const id of ['voice','sfx'])place(p,{...clip(id,3),track:id,kind:'audio'})
  apply(p,['a'],'reverse')
  const [id]=apply(p,['a'],'detach')
  const video=p.clips.find(x=>x.id===c.id),audio=p.clips.find(x=>x.id===id)
  assert.equal(p.tracks.length,8)
  assert.ok(video.props.muted&&!audio.props.muted)
  for(const k of ['start','duration','asset','in','out'])assert.equal(audio[k],video[k])
  assert.throws(()=>apply(p,['a'],'detach'))
  apply(p,['a'],'freeze',4)
  assert.equal(p.clips[0].in,6)
  assert.equal(p.clips[0].duration,4)
  assert.ok(p.clips[0].props.freeze)
})
test('跨轨添加、隐藏静音、标记吸附、分秒帧和 30 段工程',()=>{
  const p=makeProject()
  for(let i=0;i<30;i++)place(p,clip('c'+i,i*4))
  assert.throws(()=>place(p,{...clip('audio'),track:'voice'}))
  assert.throws(()=>place(p,clip('dup',2)))
  for(const name of ['hidden','muted','locked'])apply(p,[],name,0,{id:'v1'})
  assert.equal(p.tracks[0].hidden,true)
  assert.equal(p.tracks[0].muted,true)
  assert.throws(()=>place(p,clip('d',120)))
  apply(p,[],'mark',4.005)
  assert.equal(p.markers[0].time,4)
  assert.equal(snap(p,4.09,[2,4],50).t,4)
  assert.equal(snap(p,4.18,[2,4],50).point,null)
  assert.equal(tc(3670+7/30,30),'01:01:10:07')
  assert.equal(p.clips.length,30)
  assert.equal(p.tracks.length,7)
})


test('在原片毫秒边界追加、粘贴和复制，避免累计帧误差及组内偏移',()=>{
  const p=makeProject()
  const part=(id,start)=>({...clip(id,start),duration:1.009,out:4.009})
  for(let i=0;i<100;i++)place(p,part(String(i),i*1.009))
  const [dupe]=apply(p,['0'],'duplicate')
  close(p.clips.find(c=>c.id===dupe).start,100.9)
  const rows=[part('first',1.009),part('next',2.018)]
  const ids=apply(p,[],'paste',120.01,{items:rows})
  const pasted=ids.map(id=>p.clips.find(c=>c.id===id))
  close(pasted[1].start-pasted[0].start,1.009)
  const c=p.clips[1]
  apply(p,[c.id],'split',1.5)
  const [l,r]=p.clips.slice(1,3)
  close(l.start,c.start)
  close(l.start+l.duration,r.start)
  close(r.start+r.duration,c.start+c.duration)
  close(l.out,r.in)
})
test('分离音频后分割或复制，保留新片段的音画同步引用',()=>{
  const p=makeProject()
  place(p,clip('a',0))
  const [audio]=apply(p,['a'],'detach')
  const pair=apply(p,['a',audio],'split',1)
  const [videoID,audioID]=pair
  assert.equal(p.clips.find(c=>c.id===audioID).syncTo,videoID)
  const [newVideo,newAudio]=apply(p,pair,'duplicate')
  assert.equal(p.clips.find(c=>c.id===newAudio).syncTo,newVideo)
})
test('移动标记后重新排序，取消重名位置，允许安全标记文本',()=>{
  const p=makeProject()
  apply(p,[],'mark',1)
  apply(p,[],'mark',2)
  apply(p,[],'markerEdit',0,{index:0,at:3.002,label:'<客户给的文本>'})
  assert.equal(p.markers[1].time,3)
  assert.equal(p.markers[1].label,'<客户给的文本>')
  assert.throws(()=>apply(p,[],'markerEdit',0,{index:0,at:3.001}),/标记/)
  apply(p,[],'unmark',0,{index:1})
  assert.equal(p.markers.length,1)
})
