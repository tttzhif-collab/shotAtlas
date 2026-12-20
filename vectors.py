"""Quantised multimodal retrieval sidecar. One MLX activity at a time, idle unload."""
from storage import *
import numpy as np,base64,atexit,logging,selectors,signal
import model_lifecycle as _models
mutex=_models.RESOURCE_LOCK
runtime=None
timer=None
def close(wait=True):
    global runtime,timer
    with mutex:
        if timer is not None:
            timer.cancel()
            timer=None
        if runtime is not None:
            proc,runtime=runtime,None
            _models.stop_worker(proc,wait=wait)
def _expire():
    # A callback may already have fired before cancellation and be waiting
    # behind a new request. Only the currently scheduled Timer owns this lease.
    with mutex:
        if threading.current_thread() is timer:close()
atexit.register(close)
def request(texts,image=None,images=None):
    global runtime,timer
    with mutex,_models.activity(_models.SEARCH):
        import action_worker
        action_worker.close()
        if timer:
            timer.cancel()
            timer=None
        if runtime is None or runtime.poll() is not None:
            if runtime is not None:close()
            with (DATA/'encoder.log').open('a') as lg:
                runtime=subprocess.Popen([sys.executable,str(ROOT/'encoder.py')],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=lg,cwd=ROOT,bufsize=1,text=True)
        try:
            payload={'images':images} if images else {'texts':texts,'image':str(image) if image else ''}
            runtime.stdin.write(dump(payload)+'\n');runtime.stdin.flush()
            with selectors.DefaultSelector() as selector:
                selector.register(runtime.stdout,selectors.EVENT_READ)
                while True:
                    if not selector.select(150):raise RuntimeError('向量模型加载超时')
                    line=runtime.stdout.readline()
                    if not line:raise RuntimeError('本地向量进程退出，请查看 data/encoder.log')
                    if line.startswith('@@'):break
            obj=json.loads(line[2:])
            if 'error' in obj:raise RuntimeError(obj['error'])
            return [base64.b64decode(x) for x in obj['rows']]
        except Exception:close();raise
        finally:
            if runtime is not None:
                timer=threading.Timer(_models.SEARCH_IDLE_SECONDS,_expire)
                timer.daemon=True
                timer.start()
def encode(texts,image=None):
    out={};todo={}
    with db() as c:
        c.execute('create table if not exists embeddings(key text primary key,vec blob)')
        for text in texts:
            key=hashlib.sha256(('v1:'+text).encode()).hexdigest()
            if image:key=key+sha256(image)
            r=c.execute('select vec from embeddings where key=?',(key,)).fetchone()
            if r:out[text]=r[0]
            else:todo[text]=key
    keys=list(todo)
    for i in range(0,len(keys),6):
        batch=keys[i:i+6]
        vectors=request(batch,image)
        with db() as c:
            for t,v in zip(batch,vectors):
                c.execute('insert or replace into embeddings values(?,?)',(todo[t],v));out[t]=v
    return np.array([np.frombuffer(out[t],dtype='<f2') for t in texts],dtype=np.float32)
def caption(x):return ' '.join([x['place'],x['shot'],x['action'],x['description'],*x['tags']])[:270]
def rerank(q,items):
    if len(items)<2 or settings('vectors')!='1' or settings('deep')=='1':return
    z=encode([q]+[caption(x) for x in items])
    sim=z[1:]@z[0]
    for x,v in zip(items,sim):x['_rank']+=float(v)*7
def build(cards):
    vals=[caption(x) for x in cards]
    for n in range(0,len(vals),36):
        encode(vals[n:n+36]);print('indexed',min(n+36,len(vals)),flush=True)
    pref('vectors','1')
if __name__=='__main__':
    from catalog import active
    build(active())
