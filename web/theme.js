(function(){
  try{
    var t=localStorage.getItem('shotatlas.theme')||'fresh';
    document.documentElement.dataset.theme=t==='dark'?'dark':'fresh';
    var m=document.querySelector('meta[name="color-scheme"]');
    if(m)m.content=t==='dark'?'dark':'light';
    var tc=document.querySelector('meta[name="theme-color"]');
    if(tc)tc.content=t==='dark'?'#090b10':'#f3f5f4';
  }catch(e){
    document.documentElement.dataset.theme='fresh';
  }
})();
