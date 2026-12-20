"""Agent and command-line entry point. One policy gate for browser and CLI."""
import sys,json,subprocess,time,argparse,base64,mimetypes,urllib.request,urllib.error,os
import fcntl
from pathlib import Path
ROOT=Path(__file__).resolve().parent
SESSION=ROOT/'data/session.json'
def running():
    # An abandoned session file after a forced quit does not mean the service is up.
    try:
        with (SESSION.parent/'instance.lock').open('a') as f:
            try:fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:
                obj=json.loads(SESSION.read_text())
                os.kill(int(obj['pid']),0)
                return obj
    except (ValueError,KeyError,OSError):pass
def api(name,data):
    if name=='open':
        from build_app import installed_app
        subprocess.run(['/usr/bin/open',str(installed_app())],check=True)
        return {'ok':True}
    obj=running()
    if not obj:
        subprocess.Popen([sys.executable,str(ROOT/'server.py'),'--cli'],cwd=ROOT,start_new_session=True,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        for _ in range(100):
            time.sleep(.2)
            obj=running()
            if obj:break
    if not obj:raise ValueError('本机服务启动失败，请检查 data/server.log')
    url='http://127.0.0.1:'+str(int(obj['port']))
    headers={'X-ShotAtlas':'1','Authorization':'Bearer '+obj['token'],'Content-Type':'application/json'}
    req=urllib.request.Request(url+'/api/'+name,json.dumps(data).encode(),headers)
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req,timeout=3600) as r:return json.load(r)
    except urllib.error.HTTPError as e:raise ValueError(json.load(e)['error'])
def cli():
    p=argparse.ArgumentParser(description='shotAtlas · 仅连接本机')
    p.add_argument('command',choices=['open','stats','search','match','import','assets','render','pause','resume','backup','usage','call','studio'])
    p.add_argument('value',nargs='?',default='');p.add_argument('--ref');p.add_argument('--watch',action='store_true')
    p.add_argument('--avoid-days',type=int,default=0);p.add_argument('--unused',action='store_true');p.add_argument('--date',default='')
    p.add_argument('--limit',type=int,default=12);p.add_argument('--sku',default='');p.add_argument('--out');p.add_argument('--name',default='shotAtlas 预剪')
    p.add_argument('--mute',action='store_true');p.add_argument('--aspect',default='9:16');p.add_argument('--data',default='{}')
    a=p.parse_args();m=a.command
    d={}
    if m=='stats':m='state'
    elif m in ('search','match'):
        d=dict(avoidDays=a.avoid_days,unused=a.unused,date=a.date,sku=a.sku)
        if m=='search':
            d.update(q=a.value,limit=a.limit)
            if a.ref:
                src=Path(a.ref);d.update(ref='data:'+(mimetypes.guess_type(src.name)[0] or 'image/jpeg')+';base64,'+base64.b64encode(src.read_bytes()).decode())
        else:d['script']=a.value
    elif m=='assets':d=dict(status=a.value,limit=a.limit)
    elif m=='import':d=dict(paths=[str(Path(a.value).expanduser().resolve(strict=True))],watch=a.watch)
    elif m=='usage':d=dict(id=a.value)
    elif m in ('pause','resume'):d={'paused':m=='pause'};m='pause'
    elif m=='render':
        src=json.load(open(a.value));items=src.get('clips',src.get('items',[]))
        if 'rows' in src:items=[dict(id=r['clip']['id'],start=r['start'],end=r['end'],line=r['line']) for r in src['rows'] if r.get('clip')]
        d=dict(items=items,unmatched=src.get('unmatched',[]),format='mp4',name=a.name,mute=a.mute,aspect=a.aspect);m='export'
    elif m=='studio':d=dict(json.loads(sys.stdin.read() if a.data=='-' else a.data),op=a.value)
    elif m=='call':m=a.value;d=json.loads(a.data)
    result=api(m,d)
    txt=json.dumps(result,ensure_ascii=False,indent=2)
    if a.out:
        with open(a.out,'x') as f:f.write(txt)
    else:print(txt)
if __name__=='__main__':
    try:cli()
    except Exception as e:sys.exit(str(e))
