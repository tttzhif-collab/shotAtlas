"""Cross-modal search for actual frames. Vectors are cached by image digest, never by the name of the video."""
from vectors import *
import collections
def frames(items,extra=0):
    names=list(dict.fromkeys(x['thumb'] for x in items))
    if extra:
        names=list(dict.fromkeys(names+[r['url'] for x in items for r in x['frames']]))
    return names
def build_pictures(items,extra=0):
    names=frames(items,extra)
    paths={name:DATA/name[1:] for name in names}
    start=time.time()
    with db() as c:
        c.execute('create table if not exists pictures(url text primary key,digest text,vec blob)')
        cached=dict(c.execute('select url,digest from pictures'))
    n=0
    pending=[]
    for name,p in paths.items():
        key=sha256(p)
        if cached.get(name)!=key:pending.append((name,p,key))
    from encoder_batch import checked_chunks
    def encode_group(paths):
        if len(paths)==1:return request([''],paths[0])
        return request([],images=paths)
    size=2 if os.environ.get('ATLAS_BATCH_IMAGES','2')=='2' else 1
    while n<len(pending):
        try:
            for chunk in checked_chunks(pending[n:],encode_group,sha256,size):
                with db() as c:
                    c.executemany('insert or replace into pictures values(?,?,?)',chunk)
                n+=len(chunk)
                if (n-1)%40<len(chunk):print('images',n,'of',len(pending),round(time.time()-start,1),flush=True)
        except (ValueError,RuntimeError,AssertionError) as e:
            if size==1:raise
            print('image batching disabled',type(e).__name__,flush=True);size=1
    print('finished',n,len(names),round(time.time()-start,1),flush=True)
if __name__=='__main__':
    from catalog import active
    items=active()
    build_pictures(items,'--all' in sys.argv)
