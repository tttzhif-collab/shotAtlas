/* Local model selector, resumable downloader, and memory manager panel. */
;(function(){
 'use strict'
 const fmtSize=n=>Number.isFinite(n)&&n>0?(n>=1e9?(n/1e9).toFixed(2)+' GB':n>=1e6?(n/1e6).toFixed(1)+' MB':Math.ceil(n/1e3)+' KB'):'—'
 const fmtSpeed=b=>b>0?(b>=1e6?(b/1e6).toFixed(1)+' MB/s':Math.round(b/1e3)+' KB/s'):''
 const kindLabels={vlm:'动作与画面理解（VLM）',embedding:'图文语义向量（Embedding）',whisper:'语音识别（Whisper）',clip:'基础画面识别（CLIP）'}

 window.openModelsPanel=function(){
  modal('本地模型管理',
   '<div id="mpRoot">'+
   '<p class="mp-intro">所有模型均在本机离线运行，不会自动联网下载。首次安装的同事可按电脑内存选择轻量或均衡版本，支持断点续传。</p>'+
   '<div class="mp-toolbar">'+
     '<div class="inline"><span>下载源</span>'+
       '<select id="mpMirror" aria-label="模型下载源"><option value="official">HuggingFace 官方</option><option value="mirror">HF-Mirror 国内镜像</option></select>'+
     '</div>'+
     '<div class="inline">'+
       '<button type="button" class="line tiny" id="mpUnload">释放空闲内存</button>'+
       '<button type="button" class="flat tiny" id="mpRefresh">'+I('refresh')+'刷新</button>'+
     '</div>'+
   '</div>'+
   '<div id="mpBanner" role="status" hidden></div>'+
   '<div id="mpList"><p class="loading">正在扫描本机模型…</p></div>'+
   '<div class="foot"><div class="inline">'+btn('返回库维护','settings','flat tiny')+'<small id="mpDir"></small></div>'+btn('完成','dismiss','primary tiny')+'</div>'+
   '</div>','models-panel')
  const root=$('mpRoot'),listEl=$('mpList'),banner=$('mpBanner'),mirrorEl=$('mpMirror'),unloadBtn=$('mpUnload'),refreshBtn=$('mpRefresh')
  const live=()=>root.isConnected&&$('modal').open
  let pollTimer=0,data=null,busy=false

  function showBanner(text,warn=false){
   if(!text){banner.hidden=true;banner.textContent='';return}
   banner.hidden=false
   banner.className='mp-banner'+(warn?' warn':'')
   banner.textContent=text
  }

  function render(d){
   data=d
   if(!live())return
   mirrorEl.value=d.mirror||'official'
   if($('mpDir'))$('mpDir').textContent='路径：runtime/models · runtime/voice'
   const loadedCount=d.live?.loaded?.length||0
   unloadBtn.disabled=!loadedCount||d.live?.busy
   unloadBtn.textContent=d.live?.busy?'推理使用中':loadedCount?'释放空闲内存 ('+loadedCount+')':'当前未加载'
   if(d.loading?.busy)showBanner(d.loading.message||'正在加载并核验模型…')
   else if(d.loading?.error)showBanner('加载失败：'+d.loading.error,true)
   else if(d.loading?.message)showBanner(d.loading.message,false)

   const groups=['vlm','embedding','whisper','clip']
   listEl.innerHTML=groups.map(kind=>{
    const items=d.models.filter(m=>m.kind===kind)
    if(!items.length)return ''
    const extra=kind==='embedding'?
     '<label class="checkline mp-vec-toggle"><input type="checkbox" id="mpVecToggle" '+(d.vectorsEnabled?'checked':'')+'><span>启用图文向量重排（关闭可省内存）</span></label>':
     kind==='whisper'?'<small class="mp-meta">人声检测 VAD：'+(d.vadInstalled?'已就绪':'下载语音模型时将自动补齐')+'</small>':''
    const cards=items.map(m=>{
     const j=m.job,running=j?.status==='running'
     const pct=running?Math.max(0,Math.min(100,Number(j.percent)||0)):0
     const stateBadge=running?'<span class="mp-badge dl">下载中 '+pct.toFixed(0)+'%</span>':
      m.loaded?'<span class="mp-badge on">已加载</span>':
      m.installed?(m.selected?'<span class="mp-badge sel">当前默认</span>':'<span class="mp-badge ok">已安装</span>'):
      '<span class="mp-badge">未下载</span>'
     const sizeInfo=m.installed?fmtSize(m.sizeBytes):'约 '+fmtSize(m.approxBytes)
     const actions=[]
     if(running){
      actions.push('<button type="button" class="flat tiny" data-mp="cancel" data-id="'+esc(m.id)+'">取消</button>')
     }else{
      if(!m.installed&&m.downloadable){
       actions.push('<button type="button" class="primary tiny" data-mp="dl" data-id="'+esc(m.id)+'">'+I('down')+'下载</button>')
      }
      if(m.installed){
       if(m.kind!=='clip'&&m.kind!=='embedding'&&!m.selected){
        actions.push('<button type="button" class="line tiny" data-mp="use" data-id="'+esc(m.id)+'">设为默认</button>')
       }
       actions.push('<button type="button" class="line tiny" data-mp="load" data-id="'+esc(m.id)+'"'+(d.loading?.busy?' disabled':'')+'>加载核验</button>')
      }
     }
     const prog=running?
      '<div class="mp-prog"><div class="ip-track"><div class="ip-bar" style="width:'+pct+'%"></div></div><div class="row wrap"><small>'+txt(j.phase||'下载中…')+(j.currentFile?' · '+txt(j.currentFile):'')+'</small><small class="mono">'+fmtSize(j.downloadedBytes)+' / '+fmtSize(j.totalBytes)+(j.speedBps?' · '+fmtSpeed(j.speedBps):'')+'</small></div></div>':
      (j?.status==='failed'?'<small class="warn mp-err">上次下载失败：'+txt(j.error||'未知错误')+'</small>':
       j?.status==='cancelled'?'<small class="mp-err">已取消（已保留 .part 断点，可继续下载）</small>':'')
     return '<article class="mp-card'+(m.selected&&m.installed?' is-active':'')+'">'+
      '<div class="mp-card-head"><div><b>'+txt(m.name)+'</b><span class="mp-tag">'+txt(m.tag)+'</span>'+stateBadge+'</div><small class="mono">'+sizeInfo+'</small></div>'+
      '<p>'+txt(m.desc)+'</p>'+
      '<div class="mp-card-foot"><small class="mono">'+txt(m.repo)+' · '+txt(m.license)+'</small><div class="inline">'+actions.join('')+'</div></div>'+
      prog+'</article>'
    }).join('')
    return '<section class="mp-group"><div class="row wrap"><h3>'+txt(kindLabels[kind]||kind)+'</h3>'+extra+'</div>'+cards+'</section>'
   }).join('')

   const vt=$('mpVecToggle')
   if(vt)vt.onchange=async()=>{
    try{render(await api('modelSelect',{enableVectors:vt.checked}));tell(vt.checked?'已启用图文向量重排':'已关闭图文向量重排')}
    catch(e){showBanner(e.message,true)}
   }
   const activePoll=d.models.some(m=>m.job?.status==='running')||d.loading?.busy
   clearTimeout(pollTimer)
   if(activePoll&&live())pollTimer=setTimeout(()=>load(true),800)
  }

  async function load(silent=false){
   if(!live())return
   try{render(await api('models'))}
   catch(e){if(!silent)listEl.innerHTML='<p class="warn">'+txt(e.message||'读取模型状态失败')+'</p>'}
  }

  mirrorEl.onchange=async()=>{
   try{render(await api('modelMirror',{mirror:mirrorEl.value}));tell('已切换下载源')}
   catch(e){showBanner(e.message,true)}
  }
  unloadBtn.onclick=async()=>{
   try{
    const r=await api('modelUnload')
    tell(r.released?.length?'已释放：'+r.released.join('、'):'当前没有可释放的空闲模型')
    load(true)
   }catch(e){showBanner(e.message,true)}
  }
  refreshBtn.onclick=()=>load(false)
  listEl.onclick=async e=>{
   const b=e.target.closest('button[data-mp]')
   if(!b||busy)return
   const act=b.dataset.mp,id=b.dataset.id
   busy=true;b.disabled=true
   try{
    if(act==='dl'){await api('modelDownload',{id,mirror:mirrorEl.value});showBanner('已开始后台下载，可关闭弹窗稍后回来查看进度。')}
    else if(act==='cancel'){await api('modelCancel',{id})}
    else if(act==='use'){render(await api('modelSelect',{id}));tell('已切换默认模型，下次任务自动生效');busy=false;return}
    else if(act==='load'){render(await api('modelLoad',{id}));busy=false;return}
    await load(true)
   }catch(err){showBanner(err.message||'操作失败',true)}
   finally{busy=false;if(b.isConnected)b.disabled=false}
  }
  $('modal').addEventListener('close',()=>{clearTimeout(pollTimer)},{once:true})
  load(false)
 }
})()
