"""Rank complete natural language requests against actual frames and time-specific evidence."""
from catalog import *
import vectors, logging, visual_traits, adapt
def ready():
    return settings('vectors')=='1' and settings('deep')!='1'
def query_vector(text):
    with vectors.mutex:
        if not ready():return None
        return vectors.encode([text])[0]
class FrameIndex:
    def __init__(self,clips):
        self.clips=clips
        table=one("select 1 from sqlite_master where type='table' and name='pictures'")
        if not table:raise RuntimeError('尚未完成画面索引')
        pictures={r['url']:np.frombuffer(r['vec'],dtype='<f2') for r in rows('select * from pictures')}
        caps={r['key']:np.frombuffer(r['vec'],dtype='<f2') for r in rows('select * from embeddings')}
        keys=sorted(set(k for c in clips for k in [c['thumb'],*[f['url'] for f in c['frames']]] if k in pictures))
        if not keys:raise RuntimeError('尚未完成画面索引')
        lookup={k:i for i,k in enumerate(keys)}
        self.urls=keys
        self.vectors=unit(np.array([pictures[k] for k in keys],dtype='f'))
        self.ids=[];self.rows=[];self.text=[];self.sources=[]
        zero=np.zeros(2048,dtype='f')
        for x in self.clips:
            names=[x['thumb'],*[f['url'] for f in x['frames']]]
            indices=list(dict.fromkeys(lookup[n] for n in names if n in lookup))
            if not indices:continue
            self.ids.append(x['id']);self.sources.append(x['sha'])
            self.rows.append(indices)
            self.text.append(caps.get(hashlib.sha256(('v1:'+x.get('_old_caption',vectors.caption(x))).encode()).hexdigest(),zero))
        if not self.rows:raise ValueError('当前区间没有画面向量')
        width=max(map(len,self.rows))
        self.mask=np.arange(width)<np.array(list(map(len,self.rows)))[:,None]
        self.rows=np.array([x+[x[0]]*(width-len(x)) for x in self.rows])
        self.text=unit(np.array(self.text,dtype='f'))
        self.traits=visual_traits.load(self.vectors,self.rows,self.mask)
        self.cues={}
    def images(self,z):
        scores=(self.vectors@z)[self.rows]
        return .78*scores.max(1)+.22*(scores*self.mask).sum(1)/self.mask.sum(1)
    def compare(self,q):
        z=query_vector(q)
        if z is None:return {}
        imgs=self.images(z);txt=self.text@z
        frame_values=self.vectors@z
        frame_scores=frame_values[self.rows]
        v=adapt.projected(z)
        self.boost={}
        if v is not None:
            correction=self.vectors@v
            correction-=correction.mean()
            frame_values+=correction
            frame_scores=frame_scores+correction[self.rows]
            adjusted=.78*frame_scores.max(1)+.22*(frame_scores*self.mask).sum(1)/self.mask.sum(1)
            self.boost=dict(zip(self.ids,np.clip(adjusted-imgs,-.16,.16).tolist()))
        self.profile=dict(zip(self.urls,frame_values.tolist()))
        self.peaks={k:self.urls[self.rows[i,j]] for i,(k,j) in enumerate(zip(self.ids,frame_scores.argmax(1)))}
        best=collections.defaultdict(float)
        for s,k in zip(self.sources,imgs):best[s]=max(best[s],float(k))
        scores={}
        appropriate=visual_traits.hints(q,self.traits)
        self.cues={k:{tag:float(v[i]) for tag,v in appropriate.items()} for i,k in enumerate(self.ids)} if appropriate else {}
        for i,k in enumerate(self.ids):
            a=float(imgs[i]);b=float(txt[i])
            scores[k]=(.74*a+.16*b+.10*best[self.sources[i]],a,b)
        return scores
    def reference(self,img):
        with vectors.mutex:
            if not ready():return {}
            with tempfile.TemporaryDirectory(dir=DATA/'jobs') as d:
                p=Path(d)/'ref.jpg';img.save(p,quality=94)
                z=np.frombuffer(vectors.request([''],p)[0],dtype='<f2').astype('f')
        return dict(zip(self.ids,map(float,self.images(z))))
def lookup(engine,text=None,image=None):
    if not ready() or not engine.cs:return {}
    try:
        if not hasattr(engine,'frameindex'):engine.frameindex=FrameIndex(engine.cs)
        if image is not None:return engine.frameindex.reference(image)
        return engine.frameindex.compare(text)
    except (OSError,RuntimeError,ValueError,KeyError,IndexError,sqlite3.Error):
        logging.exception('未能使用图文模型，暂时按可核实标签检索')
        return {}
