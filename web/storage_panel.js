// Storage metrics are local. A clean operation can submit only a reviewed ticket.
;(function(){
 'use strict'
 const amount=n=>Number.isFinite(n)?(n===0?'0 B':bytes(n)):'—'
 const call=(action,data={})=>api('storage',{action,...data})
 const rows=[['models','本机模型'],['runtime','运行环境'],['cache','剪辑缓存'],['bench','测试资料'],['deliveries','交付与备份'],['data','素材库与工程'],['app','应用与源码']]
 const control=(id,text,cls='line')=>'<button type="button" class="tiny '+cls+'" id="sm'+id+'">'+text+'</button>'
 const cleanName={cache:'预览缓存',tests:'历史测试文件',auto:'自动清理'}
 const groups=summary=>Object.entries(summary.groups).map(([name,x])=>
   '<li><span>'+txt(name)+'</span><small>'+x.count+' 项</small><b>'+amount(x.size)+'</b></li>').join('')
 const cleaning=kind=>'<div class="sm-line"><div><b>'+cleanName[kind]+'</b><small id="sm'+kind+'Note">正在核对文件来源…</small></div>'+
    control(kind,kind==='tests'?'清理测试文件':'清理空闲缓存')+'</div>'

 window.openStoragePanel=function(){
  modal('储存与性能管理',
   '<div id="smRoot"><div class="sm-overview">'+
     '<div><small>应用内存</small><strong id="smMem">—</strong><small id="smProcess">正在读取进程…</small></div>'+
     '<div><small>本机可用空间</small><strong id="smFree">—</strong><small id="smCapacity"></small></div>'+
     '<div><small>shotAtlas 总占用</small><strong id="smTotal">—</strong><small>不含外部原片</small></div></div>'+
   '<div id="smStorage" aria-label="磁盘用量明细"><div class="sm-meter"></div><small>正在统计本机文件…</small></div>'+
   '<div class="sm-line sm-model"><div><b id="smModel">本机识别模型</b><small id="smModelNote">按需加载。动作模型空闲约 12 秒、检索模型空闲约 15 秒后卸载。</small></div>'+control('Release','释放空闲模型')+'</div>'+
   '<fieldset id="smPolicy" disabled><legend>预览缓存策略</legend>'+
   '<div class="sm-line"><label><input id="smAuto" type="checkbox"> 自动清理</label>'+
   '<label>保留 <input id="smDays" type="number" min="1" max="365" required step="1"> 天</label>'+
   '<label>上限 <input id="smLimit" type="number" min="1" max="512" required step="1"> GB</label>'+
   control('Save','保存设置','primary')+'</div>'+
   '<small>自动清理过期文件，超限时优先移除最久未使用的预览。工程、恢复稿、刚使用或无法重建的文件会保留，实际占用可能超过上限。</small></fieldset>'+
   '<section class="sm-clean" aria-label="安全清理">'+cleaning('cache')+cleaning('tests')+'</section>'+
   '<div id="smReview" hidden></div><div id="smMessage" role="status"></div>'+
   '<div class="sm-footer">'+btn('返回库维护','settings','tiny flat')+'<small id="smLast"></small>'+control('Refresh',I('refresh')+'重新统计')+'</div></div>', 'storage-panel')
  const root=$('smRoot'),get=id=>root.querySelector('#sm'+id)
  const live=()=>root.isConnected&&$('modal').open
  let state=null,pending=false,timer=0,canRelease=false,loaded=false
  function msg(value='',error=false){
   get('Message').textContent=value
   get('Message').classList.toggle('warn',error)
  }
  function controls(){
   for(const k of ['cache','tests'])get(k).disabled=pending||!state?.[k].count
   get('Refresh').disabled=pending
   get('Release').disabled=pending||!canRelease
   get('Policy').disabled=pending||!loaded
   if(get('Confirm'))get('Confirm').disabled=pending
  }
  async function operation(fn){
   if(pending||!live())return
   pending=true;controls();msg()
   try{await fn()}catch(e){if(live())msg(e.message||'操作未完成，请重试。',true)}
   finally{pending=false;if(live())controls()}
  }
  async function metrics(){
   try{
    const {memory:m,free,capacity,models}=await call('metrics')
    if(!live())return
    get('Mem').textContent=amount(m.used)
    get('Process').textContent=m.used==null?'暂时无法读取':'共 '+m.count+' 个进程'+(m.partial?' · 部分统计':'')+(m.method==='rss'?' · 常驻估算':'')+
      (m.total?' · '+(m.used*100/m.total).toFixed(1)+'%':'')
    get('Free').textContent=amount(free)
    get('Capacity').textContent='总容量 '+amount(capacity)
    get('Model').textContent=models.loaded.length?models.loaded.join('、'):'识别模型未加载'
    canRelease=models.loaded.length>0&&!models.busy
    get('Release').textContent=models.busy?'模型使用中':'释放空闲模型'
    controls()
   }catch{
    if(live()){
     get('Mem').textContent=get('Free').textContent='—'
     get('Process').textContent='等待本机服务恢复'
     canRelease=false;controls()
    }
   }
  }
  let diskTicks=0
  async function tick(){
   if(!live())return
   if(!document.hidden){
    await metrics()
    if(++diskTicks%5===0&&live()&&!pending&&loaded){
     const before=state
     try{
      const data=await call('disk')
      if(live()&&!pending&&before===state){state.disk=data.disk;drawDisk(state)}
     }catch{/* Metrics and the next visible poll can recover independently. */}
    }
   }
   if(live())timer=setTimeout(tick,3000)
  }
  function drawDisk(s){
   const total=Object.values(s.disk).reduce((n,k)=>n+k,0)
   get('Total').textContent=amount(total)
   get('Storage').innerHTML='<div class="sm-meter" aria-hidden="true">'+rows.map(([key])=>
    '<i class="sm-'+key+'" style="flex-grow:'+(s.disk[key]||0)+'"></i>').join('')+'</div><ul class="sm-legend">'+
    rows.map(([key,name])=>'<li><i class="sm-'+key+'"></i>'+name+' <b>'+amount(s.disk[key]||0)+'</b></li>').join('')+'</ul>'
  }
  function draw(s){
   state=s
   drawDisk(s)
   if(!loaded){
    get('Auto').checked=s.policy.enabled
    get('Days').value=s.policy.days
    get('Limit').value=s.policy.limitGB
    loaded=true
   }
   const protectedItems=Object.entries(s.protected).map(([why,v])=>why+' '+amount(v))
   const line=k=>s[k].count?s[k].count+' 项可释放 '+amount(s[k].size):'暂无可清理文件'
   get('cacheNote').textContent=[line('cache'),...protectedItems].join(' · ')+
     (s.managed>s.policy.limitGB*1e9?' · 当前超出上限':'')
   get('testsNote').textContent=line('tests')+' · 保留测试报告、识别结果和标注'
   if(s.last)get('Last').textContent=s.last.time.replace('T',' ').slice(5,16)+' 已清理 '+s.last.count+' 项 · '+amount(s.last.size)
   else get('Last').textContent='原片、工程和识别数据始终保留'
   controls()
  }
  async function refresh(){
   get('Refresh').textContent='统计中…'
   try{const info=await call('inspect',{refresh:true});if(live())draw(info)}
   finally{get('Refresh').innerHTML=I('refresh')+'重新统计'}
  }
  function cancel(){
   get('Review').hidden=true
   get('Review').replaceChildren()
   root.querySelector('.sm-clean').hidden=false
  }
  function review(kind){
   const s=state[kind]
   if(pending||!s.count||!s.ticket)return
   const panel=get('Review')
   root.querySelector('.sm-clean').hidden=true
   panel.hidden=false
   panel.innerHTML='<b>清理'+cleanName[kind]+' · '+s.count+' 项</b><ul>'+groups(s)+'</ul>'+
    '<small>仅移除以上已核实的临时文件，不移入废纸篓。'+(kind==='tests'?'部分历史测评再次运行时需要重新生成代理。':'重新预览时可按需生成。')+'</small>'+
    '<div class="sm-actions">'+control('Cancel','取消')+control('Confirm','确认清理 '+amount(s.size),'danger')+'</div>'
   get('Cancel').onclick=()=>{cancel();get(kind).focus()}
   get('Confirm').onclick=()=>operation(async()=>{
    get('Confirm').textContent='再次核对文件…'
    get('Cancel').disabled=true
    try{
     const out=await call('clean',{kind,ticket:s.ticket,confirm:true})
     if(!live())return
     msg('已清理 '+out.count+' 项，释放 '+amount(out.size)+(out.skipped?'，另有 '+out.skipped+' 项已跳过':''))
    }finally{if(live()){cancel();await Promise.all([refresh(),metrics()])}}
   })
   get('Cancel').focus({preventScroll:true});panel.scrollIntoView({block:'nearest'})
  }
  for(const k of ['cache','tests'])get(k).onclick=()=>review(k)
  get('Refresh').onclick=()=>operation(async()=>{cancel();await Promise.all([refresh(),metrics()])})
  get('Save').onclick=()=>{
   for(const id of ['Days','Limit'])if(!get(id).reportValidity())return
   return operation(async()=>{
   const policy={enabled:get('Auto').checked,days:+get('Days').value,limitGB:+get('Limit').value}
   const result=await call('settings',{policy})
   if(!live())return
   cancel()
   draw({...state,policy:result.policy})
   msg(policy.enabled?'已保存，空闲时按新策略清理。':'已关闭自动清理，仍可手动清理。')
   })
  }
  get('Release').onclick=()=>operation(async()=>{
   const r=await call('release')
   if(!live())return
   msg(r.busy?'正在识别或渲染，未中断任务。':r.released.length?'正在释放空闲模型。':'没有可释放的空闲模型。')
   await metrics()
  })
  $('modal').addEventListener('close',()=>clearTimeout(timer),{once:true})
  tick()
  operation(refresh)
 }
})()
