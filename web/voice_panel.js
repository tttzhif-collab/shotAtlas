/* ShotAtlas · Modal editing uses the same dialog observed by the Metal preview.
   No provider request is made when opening or switching engines. */
(() => {
 'use strict'
 const moods={auto:'自然',happy:'愉快',calm:'平静',sad:'悲伤',surprised:'惊喜',angry:'愤怒'}
 const labels={mac:'Mac 系统语音 · 个人试听',vs:'VoiceStudio · 本机',hosted:'VoiceStudio · 云端自托管',
               eleven:'ElevenLabs · 云端',mini:'MiniMax · 中国大陆', 'mini-intl':'MiniMax · 国际'}
 const hints={
  mac:'本机离线合成，情绪用音高模拟。系统音色仅限个人非商用试听，不能用于广告或公开分享。',
  vs:'仅按需连接本机 127.0.0.1:3900，shotAtlas 不会启动模型。配音后可在 VoiceStudio 中释放模型或退出服务，腾出剪辑内存。',
  hosted:'仅连接你管理的 HTTPS 公网域名，固定端口 443。读取音色成功后仅记住域名。请使用独立的 VoiceStudio 令牌。',
  eleven:'使用 Eleven v3。情绪标签会添加到每段开头，也可在稿件中插入 [laughs] 等标签。',
  mini:'使用中国大陆账户和 Speech 2.8 HD。可在稿件中插入 (laughs) 等标签。',
  'mini-intl':'使用国际账户和 Speech 2.8 HD。可在稿件中插入 (laughs) 等标签。'
 }
 const initial={
  mac:[],
  vs:[{id:'default',name:'当前模型默认音色'}],
  hosted:[{id:'default',name:'当前模型默认音色'}],
  eleven:[{id:'JBFqnCBsd6RMkjVDRZzb',name:'George'}],
  mini:[{id:'male-qn-qingse',name:'青涩青年音'}, {id:'English_expressive_narrator',name:'English Narrator'}]
 }
 initial['mini-intl']=initial.mini
 const entries=o=>Object.entries(o).map(([id,name])=>({id,name}))
 function options(select,items,selected){
  select.replaceChildren(...items.map(x=>new Option(x.name,x.id)))
  if(items.some(x=>x.id===selected))select.value=selected
 }
 function player(el,src){
  el.pause()
  if(/^\/studio\/cache\/[0-9a-f]{64}\.m4a$/.test(src||''))el.src=src
  else el.removeAttribute('src')
  el.load()
 }

 window.openVoicePanel=async function({call,add,toast,register,match=null}){
  const dialog=document.getElementById(match?'modal':'stDialog')
  if(!dialog||dialog.open)return
  const box=document.createElement('div')
  box.className='vt'
  box.innerHTML='<div class="shead"><strong id="vtTitle">配音工作室</strong><div class="sgrow"></div><button type="button" id="vtClose">关闭</button></div>'+
   '<div class="sdcontent"><div id="vtEdit">'+
    '<div class="vtTop"><label>配音引擎 <select id="vtProvider"></select></label>'+
    '<button type="button" id="vtFetch">读取音色</button><div class="sgrow"></div><div class="vtTabs"><button type="button" id="vtSpeech" aria-pressed="true">文字配音</button><button type="button" id="vtSample" aria-pressed="false">克隆音色</button></div></div>'+
    '<div id="vtKeyManager" class="vtRow" hidden><span id="vtKeyState" role="status" class="sgrow"></span><button type="button" id="vtSaveKey">配置 API Key</button><button type="button" id="vtRemoveKey" hidden>移除密钥</button></div>'+
    '<label class="sfield" id="vtDomainLabel" hidden><span>自托管地址</span><input id="vtDomain" type="url" spellcheck="false" autocomplete="off" placeholder="https:// 开头的 VoiceStudio 域名"></label>'+
    '<p id="vtHint" class="shint"></p><p class="swarn" id="vtLicense" hidden>VoiceStudio 默认 OmniVoice 模型仅限非商用。商用前请确认当前引擎、模型和音色许可。情绪用音高模拟。</p>'+
    '<div id="vtText"><div id="vtLines"></div><div class="vtRow"><button type="button" id="vtAppend">添加一段</button><small id="vtCount"></small></div></div>'+
    '<div id="vtClone" hidden>'+
     '<p class="shint">请先在「音频」中导入授权的单人原始录音。只会发送所选片段的单声道 WAV 和音色名称。请选择没有音乐和杂音的连续人声。</p>'+
     '<label class="sfield"><span>样本录音</span><select id="vtAsset"></select></label>'+
     '<div class="vtRow"><label>起点（秒） <input type="number" id="vtFrom" step="0.1" min="0" value="0"></label>'+
     '<label>时长（秒） <input type="number" id="vtLen" step="0.1" min="3" max="120"></label>'+
     '<button type="button" id="vtListen">试听选区</button></div>'+
     '<audio id="vtSource" preload="none"></audio>'+
     '<label class="sfield"><span id="vtLabel">音色名称</span><input id="vtName" maxlength="64" spellcheck="false" autocomplete="off"></label>'+
     '<label class="vtAgree"><input type="checkbox" id="vtRights">这是我的声音，或我已取得说话人对此次克隆和使用的明确授权。</label>'+
    '</div>'+
    '<div id="vtPreview" hidden><div class="vtRow"><strong id="vtGenerated"></strong><audio id="vtOutput" controls preload="metadata"></audio></div></div>'+
   '</div><div id="vtReview" hidden>'+
    '<strong id="vtDestination"></strong><p class="swarn" id="vtWarning"></p>'+
    '<div id="vtSummary"></div>'+
    '<label id="vtKeyLabel" class="sfield"><span id="vtKeyName">API 密钥</span><input type="password" autocomplete="off" id="vtKey" spellcheck="false" autocapitalize="none"></label>'+
    '<small id="vtKeyNote">本次输入会在提交或返回时清除。</small>'+
   '</div></div>'+
   '<div class="sfoot"><span role="status" id="vtStatus" class="sgrow"></span><button type="button" id="vtBack" hidden>返回修改</button><button type="button" id="vtInsert" hidden>添加到配音轨</button><button type="button" id="vtGo" class="sprimary">生成试听</button></div>'
  const originalLabel=dialog.getAttribute('aria-labelledby')
  if(match){
   dialog.className='script-voice'
   document.getElementById('pop').replaceChildren(box)
  }else dialog.replaceChildren(box)
  dialog.setAttribute('aria-labelledby','vtTitle')
  const $=id=>box.querySelector('#vt'+id), chooser=$('Provider'), host=$('Domain')
  let info, clone=false, busy=false, approval=null, result=null
  let voices=[], custom=[], loadedDomain='', textJob=[]
  if(match){
   $('Insert').textContent='用于配镜'
   $('Insert').classList.add('primary')
   $('Clone').querySelector('.shint').textContent='请先在「剪辑台 → 音频」导入已授权的单人录音。仅发送所选片段和音色名称。'
   $('Preview').insertAdjacentHTML('beforeend','<label class="vtAgree" id="vtSyncLabel" hidden><input id="vtSync" type="checkbox">同时用新台词替换原文案（含分镜提示）</label>')
  }
  const provider=()=>chooser.value
  const mac=()=>provider()==='mac'
  const vs=()=>['vs','hosted'].includes(provider())
  const vault=window.webkit?.messageHandlers?.atlasEleven
  const managed=()=>provider()==='eleven'&&!!vault
  let saved=false,checkingKey=false
  function keyControls(){
   $('KeyManager').hidden=!managed()
   $('RemoveKey').hidden=!saved
   $('SaveKey').textContent=saved?'更换密钥':'配置 API Key'
   $('KeyState').textContent=checkingKey?'正在检查本机钥匙串…':saved?'已保存到本机钥匙串':'可保存到本机钥匙串，两个入口共用'
   $('SaveKey').disabled=$('RemoveKey').disabled=checkingKey||busy
   $('Fetch').disabled=checkingKey||busy
  }
  async function manageKey(action){
   if(!managed()||checkingKey||busy||approval)return
   checkingKey=true
   controls()
   try{
    const state=await vault.postMessage({action})
    if(!current()||!managed())return
    saved=state.saved===true
    if(action!=='status'&&!state.cancelled){
     // Drop account-specific voices after changing credentials.
     custom=[]
     voices=initial.eleven.slice()
     rows().forEach(line=>{line.querySelector('.vtID').value='';chooseVoice(line)})
     resetOutput()
     status(saved?'已保存。点击「读取音色」可验证账户权限。':'已从本机钥匙串移除。')
    }
   }catch(e){
    if(current()&&managed())status(e.message||'无法访问本机钥匙串，请重试。',true)
   }finally{
    checkingKey=false
    if(current())controls()
   }
  }
  $('SaveKey').onclick=()=>manageKey('save')
  $('RemoveKey').onclick=()=>manageKey('remove')
  const rows=()=>[...$('Lines').children]
  const current=()=>dialog.open&&box.isConnected
  const valid=()=>!busy&&!approval
  function status(t='',error=false){
   $('Status').textContent=t
   $('Status').classList.toggle('vtError',error)
  }
  function controls(){
   $('Edit').hidden=!!approval
   $('Review').hidden=!approval
   keyControls()
   $('Edit').inert=$('Review').inert=busy||checkingKey
   $('Back').hidden=!approval
   $('Back').disabled=busy
   $('Insert').hidden=!result||clone||!!approval
   $('Insert').disabled=busy
   $('Append').disabled=rows().length>=10
   $('Go').disabled=busy||checkingKey||!info||(!approval&&clone&&(!$('Asset').value||!$('Rights').checked))
   $('Go').textContent=busy?'处理中…':approval?
    (approval.job.mode==='clone'?'确认发送并克隆':approval.job.mode==='voices'?'确认读取':'确认发送并合成'):
    (clone?'核对录音':mac()?'生成试听':'核对配音稿')
   $('Preview').hidden=!result||clone
  }
  function resetOutput(){
   if(result)player($('Output'),'')
   result=null
   controls()
  }
  const stopSample=()=>{$('Source').pause();$('Listen').textContent='试听选区'}
  function cleanup(){
   player($('Source'),'')
   player($('Output'),'')
   $('Key').value=''
   approval=null
   if(!dialog.open){
    if(match)dialog.classList.remove('script-voice')
    if(originalLabel)dialog.setAttribute('aria-labelledby',originalLabel)
    else dialog.removeAttribute('aria-labelledby')
   }
  }
  dialog.addEventListener('close',cleanup,{once:true})
  $('Close').onclick=()=>dialog.close()
  dialog.showModal()
  options(chooser,entries(labels),'mac')
  function chooseVoice(line,voice){
   const input=line.querySelector('.vtID'),sel=line.querySelector('.vtProfile')
   const items=voices.slice()
   if(!mac())items.push({id:'',name:'填写音色 ID…'})
   options(sel,items,voice)
   if(voice&&!mac()&&!items.find(v=>v.id===voice)){sel.value='';input.value=voice}
   input.hidden=sel.value!==''||mac()
   sel.onchange=()=>{input.hidden=sel.value!==''||mac();if(!input.hidden)input.focus();resetOutput()}
  }
  function getVoice(line){
   return line.querySelector('.vtProfile').value||line.querySelector('.vtID').value.trim()
  }
  function counter(){
   const n=rows().reduce((sum,row)=>sum+row.querySelector('textarea').value.length,0)
   $('Count').textContent=rows().length+' / 10 段 · '+n+' / 3000 字'
   $('Append').disabled=rows().length>=10
   rows().forEach((line,i)=>{
    line.querySelector('b').textContent=String(i+1).padStart(2,'0')
    line.querySelector('button').disabled=rows().length===1
   })
  }
  function preferredVoice(text,index){
   if(!mac())return undefined
   const english=match&&text?/[A-Za-z]/.test(text)&&!/[\u3400-\u9fff]/.test(text):index===1
   return english?'Samantha':'Tingting'
  }
  function append(text=''){
   const line=document.createElement('div')
   line.className='vtLine'
   line.innerHTML='<div class="vtRow"><b></b><label>音色 <select class="vtProfile"></select></label>'+
    '<label>情绪 <select class="vtMood"></select></label>'+
    '<label>语速 <input class="vtSpeed" type="range" min="0.7" max="1.2" step="0.05" value="1"><output>1.00×</output></label>'+
    '<div class="sgrow"></div><button type="button">移除</button></div>'+
    '<input class="vtID" aria-label="音色 ID" placeholder="输入该服务的音色 ID" spellcheck="false" autocomplete="off" hidden>'+
    '<textarea rows="3" maxlength="1200" placeholder="输入本段台词，可逐段更换音色和语速" aria-label="本段台词"></textarea>'
   const speed=line.querySelector('.vtSpeed')
   speed.oninput=()=>line.querySelector('output').value=Number(speed.value).toFixed(2)+'×'
   chooseVoice(line,preferredVoice(text,rows().length))
   line.querySelector('textarea').value=text
   options(line.querySelector('.vtMood'),entries(moods),'auto')
   line.querySelector('button').onclick=()=>{
    if(valid()&&rows().length>1){line.remove();counter();resetOutput()}
   }
   $('Lines').append(line)
   counter()
   if(!text)line.querySelector('textarea').focus()
  }
  function setMode(sample){
   clone=sample&&!mac()
   $('Speech').setAttribute('aria-pressed',String(!clone))
   $('Sample').setAttribute('aria-pressed',String(clone))
   $('Clone').hidden=!clone
   $('Text').hidden=clone
   $('Rights').checked=false
   stopSample()
   $('Output').pause()
   status()
   controls()
  }
  function sampleChanged(){
   stopSample()
   const v=info.sounds.find(x=>x.id===$('Asset').value)
   $('Rights').checked=false
   $('From').value=0
   $('Len').value=v?Math.min(30,Math.floor(v.duration*10)/10):0
   $('Listen').disabled=!v
   player($('Source'),v?.preview)
   controls()
  }
  function setProvider(){
   saved=false
   $('Key').value=''
   voices=mac()?info.voices:initial[provider()].slice()
   loadedDomain=''
   custom=[]
   const mini=provider().startsWith('mini')
   $('DomainLabel').hidden=provider()!=='hosted'
   $('License').hidden=!vs()
   $('Fetch').hidden=mac()
   $('Sample').disabled=mac()
   $('Sample').title=mac()?'选择 VoiceStudio、ElevenLabs 或 MiniMax 后可克隆':'使用已授权录音'
   $('Hint').textContent=hints[provider()]
   $('Name').value=''
   $('Name').placeholder=mini?'8 至 64 位，英文开头，如 StudioVoice01':'为新音色起名'
   $('Label').textContent=mini?'新音色 ID':'音色名称'
   $('Len').min=mini?10:3
   const sounds=info.sounds.filter(x=>x.duration>=(mini?10:3)).map(x=>({id:x.id,name:x.name+' · '+x.duration.toFixed(1)+' 秒'}))
   options($('Asset'),[{id:'',name:sounds.length?'选择已导入的录音':'暂无符合时长的录音，请先导入音频'},...sounds],'')
   sampleChanged()
   rows().forEach((line,i)=>{line.querySelector('.vtID').value='';chooseVoice(line,preferredVoice(line.querySelector('textarea').value,i))})
   setMode(clone)
   resetOutput()
   if(managed())manageKey('status')
  }
  function data(mode){
   const d={provider:provider(),mode}
   if(d.provider==='hosted')d.domain=host.value.trim()
   if(mode==='tts')d.lines=rows().map(row=>({voice:getVoice(row),emotion:row.querySelector('.vtMood').value,
      speed:+row.querySelector('.vtSpeed').value,text:row.querySelector('textarea').value}))
   if(mode==='clone')Object.assign(d,{name:$('Name').value.trim(),asset:$('Asset').value,
     rights:$('Rights').checked,start:+$('From').value,length:+$('Len').value})
   return d
  }
  function review(job,{ticket,review:r}){
   approval={job,ticket,useSaved:managed()&&saved}
   let note
   $('Destination').textContent=labels[r.provider]+' · '+r.destination
   if(job.mode==='voices')note='仅查询音色列表，不发送文案或录音。'
   else if(job.mode==='clone')note='将发送选中的录音片段和新音色名称。该服务可能留存音频并创建音色。请核对授权和用途。'
   else note='将分 '+r.lines.length+' 次发送下列稿件、音色 ID 和配音参数。不会发送工程或录音。'
   if(provider()!=='vs')note+=' 服务可能计费，已完成的请求即使后续失败也可能消耗额度。'
   if(provider().startsWith('mini')&&job.mode==='clone')note+=' MiniMax 首次用新音色合成时可能收取克隆费，未使用的音色会在 7 天后失效。'
   if(provider()==='hosted')note+=' 先验证服务拒绝匿名访问。请确认你信任并控制以上域名。'
   $('Warning').textContent=note
   $('Summary').replaceChildren()
   let messages=(r.lines||[]).map((x,i)=>[i+1,x.voice,moods[x.emotion],x.speed+'×'].join(' · ')+'\n'+x.text)
   if(job.mode==='clone')messages=[r.source+' · '+r.start+' 至 '+(r.start+r.length).toFixed(2)+' 秒\n新音色 '+r.name]
   for(const message of messages){const p=document.createElement('p');p.textContent=message;$('Summary').append(p)}
   $('KeyLabel').hidden=provider()==='vs'||approval.useSaved
   $('KeyNote').hidden=provider()==='vs'
   $('KeyNote').textContent=approval.useSaved?'将使用本机钥匙串中保存的 ElevenLabs API Key。':
     managed()?'仅本次使用。需要记住密钥时，点「返回修改」后选择「配置 API Key」。':'仅用于本次请求，提交或返回时清除。shotAtlas 不会保存这次输入。'
   $('KeyName').textContent=provider()==='hosted'?'自托管令牌':'API 密钥'
   $('Key').placeholder=provider()==='hosted'?'仅输入自托管专用令牌，勿填第三方服务密钥':'仅本次使用'
   status('请核对本次请求。授权窗口有效 3 分钟。')
  }
  function refreshVoices(items,force=''){
   const before=rows().map(getVoice)
   if(provider()==='hosted')loadedDomain=host.value.trim()
   voices=[...new Map([...items,...custom,...voices].map(v=>[v.id,v])).values()]
   rows().forEach((row,i)=>chooseVoice(row,i===0&&force?force:before[i]))
  }
  async function act(mode){
   if(busy||checkingKey||!info)return
   const job=approval?.job||data(mode)
   const approved=approval
   if(approved&&!approved.useSaved&&provider()!=='vs'&&!$('Key').value.trim())return status('请输入本次所需的密钥',true)
   stopSample()
   $('Output').pause()
   busy=true
   controls()
   status(approved?'正在处理。关闭窗口不会取消已提交的请求。':'正在处理，请稍候…')
   try{
    if(!mac()&&!approved){
     const checked=await call('voice.review',job)
     if(current())review(job,checked)
     return
    }
    const payload=approved?{...job,authorizeOnce:true,ticket:approved.ticket}:job
    if(approved&&!approved.useSaved)payload.key=$('Key').value.trim()
    $('Key').value=''
    let out
    try{
     if(approved?.useSaved){
      if(!managed()||job.provider!=='eleven')throw Error('服务已变化，请重新核对。')
      out=await vault.postMessage({action:'run',payload})
     }else out=await call('voice.run',payload)
    }finally{delete payload.key}
    if(job.mode==='tts')await register?.(out.sound)
    if(!current())return
    if(job.mode==='voices'){
     refreshVoices(out.voices)
     status('已读取 '+out.voices.length+' 个音色'+(out.more?'。其余可手动输入 ID。':''))
    }else if(job.mode==='clone'){
     custom.push({id:out.voice,name:job.name})
     refreshVoices(custom,out.voice)
     setMode(false)
     resetOutput()
     status((out.verification?'请先在服务端验证新音色。':'新音色已选入第一段。')+'ID '+out.voice)
     $('Rights').checked=false
    }else{
     result=out.sound
     textJob=job.lines.map((x,i)=>({...out.timings[i],text:x.text}))
     player($('Output'),out.sound.preview)
     $('Generated').textContent='配音试听 · '+out.sound.duration.toFixed(2)+' 秒'
     if(match){
      const changed=textJob.map(r=>r.text.trim()).join('\n')!==match.seed.join('\n')
      $('Sync').checked=false
      $('SyncLabel').hidden=!match.hasDraft||!changed
      status(!match.hasDraft?'用于配镜时会同时带入台词。':'试听后可用于配镜，默认保留原文案。')
     }else status('已保存到音频库，试听后可添加到配音轨。')
    }
   }catch(e){if(current())status(e.message||'操作未完成，请检查输入',true)}
   finally{
    if(approved)approval=null
    busy=false
    controls()
    if(current()&&approval&&!$('KeyLabel').hidden)$('Key').focus()
    if(current()&&result&&!$('Preview').hidden)$('Preview').scrollIntoView({block:'nearest'})
   }
  }
  $('Append').onclick=()=>{append();resetOutput()}
  $('Lines').oninput=()=>{counter();resetOutput()}
  $('Lines').onchange=()=>resetOutput()
  $('Asset').onchange=sampleChanged
  $('Sample').onclick=()=>setMode(true)
  $('Speech').onclick=()=>setMode(false)
  $('Clone').oninput=e=>{
   if(e.target!==$('Rights')){$('Rights').checked=false;stopSample()}
   controls()
  }
  $('Listen').onclick=async()=>{
   const a=$('Source')
   if(!a.paused)return stopSample()
   const d=data('clone')
   if(d.start<0||d.length<=0)return status('请填写有效的起点和时长',true)
   a.currentTime=d.start
   a.ontimeupdate=()=>{if(a.currentTime>=d.start+d.length)stopSample()}
   a.onended=stopSample
   try{await a.play();$('Listen').textContent='停止试听'}catch{status('录音无法播放，请重新导入',true)}
  }
  $('Fetch').onclick=()=>act('voices')
  $('Go').onclick=()=>act(clone?'clone':'tts')
  $('Back').onclick=()=>{approval=null;$('Key').value='';status();controls()}
  $('Insert').onclick=async()=>{
   if(!valid()||!result)return
   $('Output').pause()
   busy=true
   controls()
   try{
    if(await add(result,textJob,match&&!$('SyncLabel').hidden&&$('Sync').checked)===false)return
    if(current()){
     dialog.close()
     if(match)toast?.('已关联配音，点击配镜按钮匹配镜头')
    }
   }
   catch(e){status(e.message,true)}
   finally{busy=false;controls()}
  }
  host.oninput=()=>{
   if(loadedDomain&&loadedDomain!==host.value.trim()){
    loadedDomain='';custom=[];voices=initial.hosted.slice()
    rows().forEach(line=>{line.querySelector('.vtID').value='';chooseVoice(line)})
   }
   resetOutput()
  }
  chooser.onchange=setProvider
  controls()
  $('Edit').inert=true
  status('正在读取系统音色…')
  try{
   info=await call('voice.list',{})
   if(!current())return
   host.value=info.domain||''
   $('Edit').inert=false
   setProvider()
   if(match?.seed.length){
    for(const text of match.seed)append(text)
    $('Lines').querySelector('textarea').focus({preventScroll:true})
   }else{
    append()
    if(match?.hasDraft)status('未带入文案。请填写要朗读的台词，单次最多 3000 字。')
   }
   controls()
  }catch(e){if(current())status(e.message||'无法读取本机音色',true)}
 }
})()
