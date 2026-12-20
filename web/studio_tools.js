/* Local review tools, mounted inside the existing editor dialog. */
window.StudioTools=function(env){
 const {call,dialog,close,B,L,select,guard,commit,notify,register,add,selectClips,lock,need}=env
 const el=id=>document.getElementById(id)
 const d=n=>Number(n).toFixed(2)
 const hook=(id,fn)=>{const b=el(id);b.onclick=()=>guard(async()=>{if(b.disabled)return;b.disabled=true;el('stError').textContent='';try{await fn()}finally{b.disabled=false}})}
 const btn=(id,label,primary=false)=>'<button type="button" id="'+id+'" class="'+(primary?'sprimary':'')+'">'+label+'</button>'
 async function vocabulary(){
  const cfg=await call('vocabulary')
  dialog('专业词库','<label class="sat-check"><input type="checkbox" id="wordOn" '+(cfg.enabled?'checked':'')+'> 启用本地专业词库</label>'+
   '<p class="shint">每行一个标准词。用等号添加常见误听，用竖线分隔。型号需写全，避免把不同代际合并。常用词放在前面。</p>'+
   '<textarea rows="13" spellcheck="false" aria-label="标准词和误听写法" id="vocabBody"></textarea>'+
   '<p class="shint">例如 Ostand Q3 = O Stand Q3 | Ostand Q Three。保存后对新识别生效，不改已有字幕或标注。</p>',
   btn('resetWords','填回默认值')+btn('saveWords','保存词库',true))
  el('vocabBody').value=cfg.text
  hook('resetWords',()=>{el('vocabBody').value=cfg.default})
  hook('saveWords',async()=>{
   const area=el('vocabBody'),s=await call('vocabulary',{enabled:el('wordOn').checked,text:area.value})
   if(!area.isConnected)return
   close();notify(s.enabled?'已启用 '+s.count+' 个专业词':'已停用专业词库')
  })
 }
 function proofFields(){
  return '<details class="sat-proof"><summary>按配音稿校对错字</summary><textarea id="proofScript" aria-label="配音定稿" rows="4" maxlength="14000" placeholder="粘贴与下方字幕对应的定稿，时间和样式保持不变"></textarea><div class="sline">'+btn('compareCopy','对比定稿')+btn('restoreCopy','恢复对比前文字')+'</div><p id="proofResult" role="status"></p></details>'
 }
 function proof(prefix,rows){
  const fields=rows.map((r,i)=>el(prefix+i))
  let prev=null
  function clear(){for(const f of fields)f.parentElement.querySelector('.sat-change')?.remove()}
  hook('compareCopy',async()=>{
   const lines=fields.map(f=>f.value),script=el('proofScript').value
   const res=await call('proofread',{lines,script})
   if(!fields[0].isConnected)return
   if(lines.some((s,i)=>fields[i].value!==s))throw Error('文字已更改，请重新比对')
   prev=lines;clear();let count=0
   res.rows.forEach((r,i)=>{
    if(r.text===lines[i]&&!r.check)return
    const old=document.createElement('small')
    old.className='sat-change'+(r.check?' swarn':'')
    old.textContent=(r.check?'需核对 · ':'原文 · ')+lines[i]
    fields[i].after(old);if(r.text!==lines[i]){fields[i].value=r.text;count++}
   })
   el('proofResult').textContent='已在草稿中修正 '+count+' 段，'+res.rows.filter(r=>r.check).length+' 段需核对。保存后可撤销。'
  })
  hook('restoreCopy',()=>{if(prev){fields.forEach((f,i)=>f.value=prev[i]);clear();prev=null;el('proofResult').textContent='已恢复对比前文字'}})
 }
 async function breaths(){
  const c=need(),p=env.project
  if(!c.hasAudio||lock(c)||c.props.freeze||c.props.reverse||c.props.curve&&c.props.curve!=='none')throw Error('请选中未锁定、正向匀速的配音或口播视频')
  dialog('智能切气口','<p id="breathWait">正在分析人声停顿和背景底噪…</p>')
  const wait=el('breathWait'),data=await call('breaths',{asset:c.asset})
  if(!wait.isConnected||!el('stDialog').open||p!==env.project)return
  const speed=c.props.speed||1,rows=data.pauses.filter(([a,b])=>a>c.in&&b<c.out).map(pair=>pair.map(t=>c.start+(t-c.in)/speed))
  if(!rows.length)return dialog('智能切气口','<p>这段音频里没有可安全缩短的停顿。配乐较重时可改用单独的人声轨。</p>',B('close','完成'))
  dialog('智能切气口','<div class="sat-settings">'+L('停顿超过',select('minGap',[[.25,'0.25 秒'],[.4,'0.40 秒'],[.6,'0.60 秒'],[1,'1.00 秒']],.4))+
   L('保留呼吸',select('keepGap',[[.1,'0.10 秒'],[.18,'0.18 秒'],[.3,'0.30 秒'],[.5,'0.50 秒']],.18))+'</div>'+
   L('联动',select('cutScope',[['one','仅此片段 · 后续片段不动'],['sync','全轨同步 · 删除相同时间并前移']],p.clips.some(x=>x.syncTo===c.id||c.syncTo===x.id)||c.group?'sync':'one'))+
   '<p class="swarn" id="scopeNote"></p><div class="sline"><strong id="cutTotal"></strong><div class="sgrow"></div>'+btn('pickGaps','全选')+btn('skipGaps','全不选')+'</div><div id="gapList"></div><audio id="breathAudio" preload="none"></audio>',
   B('close','取消')+btn('cutGaps','确认裁切',true))
  const audio=el('breathAudio')
  if(c.preview)audio.src=c.preview
  let cuts=[]
  const chosen=()=>cuts.filter((v,i)=>el('gap'+i).checked)
  function count(){
   const chosenCuts=chosen(),sec=chosenCuts.reduce((s,[a,b])=>s+b-a,0)
   el('cutTotal').textContent=chosenCuts.length+' 处 · 缩短 '+d(sec)+' 秒'
   el('cutGaps').disabled=!chosenCuts.length
   el('scopeNote').textContent=el('cutScope').value==='sync'?'将同时裁掉其他轨道同一时间内的内容，包括音乐。锁定内容会阻止操作。':'仅压紧所选片段，原片不变。其他轨道与后续镜头可能需要重新对齐。'
  }
  function redraw(){
   let last=c.start
   const frame=v=>Math.round(v*p.fps)/p.fps,hold=+el('keepGap').value/2
   cuts=rows.filter(([a,b])=>b-a>=+el('minGap').value-1e-5).map(([a,b])=>[frame(a+hold),frame(b-hold)]).filter(([a,b])=>{
    if(a-last<1/p.fps||b-a<1/p.fps||c.start+c.duration-b<1/p.fps)return false
    last=b;return true
   })
   el('gapList').innerHTML=cuts.map(([a,b],i)=>'<div class="srow"><label class="sat-check"><input id="gap'+i+'" type="checkbox" checked>'+d(a)+' – '+d(b)+' 秒</label><div>裁去 '+d(b-a)+' 秒</div>'+(c.preview?btn('listen'+i,'试听前后'):'')+'</div>').join('')||'<p>未找到符合条件的停顿，可降低阈值或减少保留时长。</p>'
   if(c.preview)cuts.forEach(([a,b],i)=>hook('listen'+i,async()=>{
    audio.pause();audio.playbackRate=Math.min(4,Math.max(.25,speed));audio.currentTime=Math.max(c.in,c.in+(a-c.start-.55)*speed)
    audio.ontimeupdate=()=>{if(audio.currentTime>=Math.min(c.out,c.in+(b-c.start+.55)*speed))audio.pause()}
    await audio.play()
   }))
   count()
  }
  el('stDialog').addEventListener('close',()=>{audio.pause();audio.removeAttribute('src')},{once:true})
  el('gapList').onchange=el('cutScope').onchange=count
  el('keepGap').onchange=el('minGap').onchange=redraw
  for(const id of ['pickGaps','skipGaps'])hook(id,()=>{for(const input of el('gapList').querySelectorAll('input'))input.checked=id==='pickGaps';count()})
  redraw()
  hook('cutGaps',()=>{
   const approved=chosen(),all=el('cutScope').value==='sync'
   if(all&&!confirm('将同步删除所有轨道上选定的 '+approved.length+' 处区间，继续吗？'))return
   audio.pause()
   let ids=[]
   commit('智能切气口',doc=>{ids=StudioTimeline.removePauses(doc,c.id,approved,all)})
   close();selectClips(ids.slice(0,1));notify('已裁掉 '+approved.length+' 处停顿 · ⌘Z 撤销')
  })
 }
 async function effects(){
  const {items}=await call('soundbank')
  dialog('音效库','<p class="shint">试听后可插入音效轨。原始音效均在本机，Kenney 素材使用 CC0 授权。</p><audio id="sfxAudio" preload="none" controls></audio>'+
   items.map(({name,source},i)=>'<div class="srow"><div><b>'+esc(name)+'</b>　'+esc(source)+'</div>'+btn('hear'+i,'试听')+btn('use'+i,'加入音效轨')+'</div>').join(''),B('close','完成'))
  const audio=el('sfxAudio')
  el('stDialog').addEventListener('close',()=>audio.pause(),{once:true})
  items.forEach(({id},i)=>{
   for(const type of ['hear','use'])hook(type+i,async()=>{
    audio.pause()
    const sound=await call('effect',{sound:id})
    if(!audio.isConnected)return
    register(sound)
    if(type==='hear'){audio.src=sound.preview;await audio.play();return}
    await add(sound,'sfx');close()
   })
  })
 }
 return {effects,proofFields,proof,breaths,vocabulary}
}

