"""Persistent ShotAtlas catalogue. Originals are opened read-only. All state stays under data/."""
import contextlib, datetime as dt, hashlib, json, math, os, re, sqlite3, subprocess, sys, threading, time, uuid, shutil, tempfile
from pathlib import Path
import engine
ROOT=Path(__file__).resolve().parent
DATA=Path(os.getenv('SHOTATLAS_DATA',str(ROOT/'data'))).resolve()
DB=DATA/'library.sqlite3'
MEDIA=DATA/'media'
OUT=DATA/'exports'
BACK=DATA/'backups'
REF=DATA/'references'
MODEL='Qwen3-VL 4B · MLX 4bit'
DEFAULT=['无界 AR','无界 HD','鹰眼镜头膜','Ostand 支点壳']
VIDEO={'.mov','.mp4','.avi','.m4v','.mkv','.mxf','.webm','.mts','.m2ts','.mpg','.mpeg',
       '.ts','.wmv','.flv','.3gp','.3g2','.ogv'}
STOP=threading.Event()
LOCK=threading.RLock()
PROGRESS_LOCK=threading.Lock()
PROGRESS={
    'batchName':'',
    'batchTotal':0,
    'batchDone':0,
    'batchFailed':0,
    'batchSkipped':0,
    'batchClipsAdded':0,
    'batchStartedAt':0.0,
    'batchFinishedAt':0.0,
    'dismissed':False,
    'currentSha':'',
    'currentFile':'',
    'currentPath':'',
    'currentStage':'',
    'currentStartedAt':0.0,
}
def progress_update(**kw):
    with PROGRESS_LOCK:PROGRESS.update(kw)
def progress_add(key,delta=1):
    with PROGRESS_LOCK:PROGRESS[key]=PROGRESS.get(key,0)+delta
def progress_snapshot():
    with PROGRESS_LOCK:return dict(PROGRESS)
def dump(x):return json.dumps(x,ensure_ascii=False,separators=(',',':'),allow_nan=False)
def uid():return uuid.uuid4().hex
def now():return dt.datetime.now().isoformat(timespec='seconds')
def sha256(path):
    with open(path,'rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def safe(name):return (re.sub(r'[^\w\u4e00-\u9fff .-]+','_',str(name or '选片')).strip(' ._') or '选片')[:56]
def local(s):
    if not re.fullmatch('[a-f0-9]{64}',str(s)):raise ValueError('无效原片标识')
    return MEDIA/s
def ident(p):
    s=Path(p).stat();return f'{s.st_dev}:{s.st_ino}:{s.st_size}:{s.st_mtime_ns}:{s.st_ctime_ns}'
def dateof(path):
    p=Path(path);fallback=dt.datetime.fromtimestamp(p.stat().st_mtime)
    for part in (p.parent.name,p.parent.parent.name,p.stem):
        m=re.match(r'^(?:(20\d\d)[._-]?)?(0[1-9]|1[012])[._-]?([0-3]\d)(?!\d)',part)
        if m:
            with contextlib.suppress(ValueError):return dt.date(int(m[1] or fallback.year),int(m[2]),int(m[3])).isoformat()
    meta_date=engine.media_creation_date(p)
    if meta_date:return meta_date
    return fallback.date().isoformat()
def marked(p):
    return bool(re.search(r'成片|已剪辑|已导出|混剪|带字幕|有字幕|精剪|完成版|终版|(?:^|[ /_\-])(final|export[s]?|rendered|output[s]?)(?:[ ._/\-]|$)',str(p),re.I))
@contextlib.contextmanager
def db():
    conn=sqlite3.connect(DB,timeout=30);conn.row_factory=sqlite3.Row
    try:
        with conn:yield conn
    finally:conn.close()
def rows(sql,args=()):
    with db() as c:return [dict(r) for r in c.execute(sql,args)]
def one(sql,args=()):
    with db() as c:
        r=c.execute(sql,args).fetchone();return dict(r) if r else {}
def put(sql,args=()):
    with db() as c:return c.execute(sql,args).rowcount
def settings(key,default=''):
    return one('select value from prefs where key=?',(key,)).get('value',default)
def pref(key,value):put('insert or replace into prefs values(?,?)',(key,str(value)))
def init():
    for p in (DATA,MEDIA,BACK,OUT,REF,DATA/'jobs'):p.mkdir(parents=True,exist_ok=True,mode=0o700)
    DATA.chmod(0o700)
    with db() as c:
        c.executescript("""
        pragma journal_mode=wal;
        create table if not exists originals(sha text primary key,date text,status text,reason text,created text,priority int default 0,meta text default '{}',review text default '',model text default '',elapsed real default 0);
        create table if not exists locations(path text primary key,sha text,stamp text);
        create index if not exists content on locations(sha);
        create table if not exists clips(id text primary key,sha text,body text);
        create index if not exists sha_idx on clips(sha);
        create virtual table if not exists words using fts5(id unindexed,terms,tokenize='trigram');
        create table if not exists prefs(key text primary key,value text);
        create table if not exists folders(path text primary key,watch int);
        create table if not exists products(id text primary key,name text unique,notes text,refs text);
        create table if not exists projects(id text primary key,name text,data text,updated text);
        create table if not exists edits(id text primary key,created text,reason text,targets text,patch text,undone int default 0);
        create table if not exists usage(id text,sha text,start real,end real,project text,name text,created text,record text);
        create table if not exists renders(sha text primary key);
        create table if not exists failures(path text primary key,reason text,created text);
        create table if not exists tasks(path text primary key,date text,expected text,added text);
        """)
        for i,name in enumerate(DEFAULT):
            c.execute("insert or ignore into products values(?,?,?,?)",(str(i+1),name,['强光反光对比可描述场景，型号须核对包装。','贴膜与排气过程无法单独证明型号。','核对镜头环结构和包装。','核对支架结构和系列名称。'][i],'[]'))
        c.execute("update originals set status='pending',reason='恢复中断任务' where status='processing'")
def live():
    locs={}
    for row in rows('select * from locations order by rowid'):
        try:
            if ident(row['path'])==row['stamp']:locs.setdefault(row['sha'],[]).append(row['path'])
        except OSError:continue
    return locs
def good(s):
    for p in rows('select path,stamp from locations where sha=?',(s,)):
        with contextlib.suppress(OSError):
            if ident(p['path'])==p['stamp']:return p['path']
    raise ValueError('原片失联或文件已变化，请重新扫描')
def queue(paths,watch=False,dates=None,expected=None):
    n=0;allpaths=[]
    for p in paths:
        p=Path(p).expanduser().resolve(strict=True)
        if not p.is_dir() and not p.is_file():raise ValueError('请选择常规文件或目录')
        if p==Path('/') or p==Path.home() or p.is_relative_to(ROOT):raise ValueError('请选择独立的原片目录，不能导入应用、缓存或导出目录')
        if p.is_dir():
            put('insert into folders values(?,?) on conflict(path) do update set watch=max(watch,excluded.watch)',(str(p),int(watch)))
            for base,dirs,names in os.walk(p):
                dirs[:]=[x for x in dirs if not x.startswith('.') and not x.endswith(('.app','.photoslibrary')) and not (Path(base)/x).is_relative_to(ROOT) and x!='torras-workbench']
                allpaths.extend(Path(base)/x for x in names if not x.startswith('.'))
        else:allpaths.append(p)
    known={r['path']:r['stamp'] for r in rows('select path,stamp from locations')}
    skipped=0
    with db() as c:
        for f in allpaths:
            if f.suffix.lower() not in VIDEO|engine.IMAGES or f.is_symlink() or not f.is_file():continue
            p=str(f)
            try:
                if known.get(p)==ident(f):skipped+=1;continue
                n+=c.execute('insert or ignore into tasks values(?,?,?,?)',(p,(dates or {}).get(p,''),(expected or {}).get(p,''),now())).rowcount
            except OSError:pass
    label=Path(paths[0]).name if len(paths)==1 else f'{len(paths)} 个路径'
    with PROGRESS_LOCK:
        active_now=bool(PROGRESS['currentSha'] or PROGRESS['currentFile'])
        idle_count=one('select count(*) n from tasks')['n']+one("select count(*) n from originals where status in ('pending','processing')")['n']
        if n>0:
            if not active_now and idle_count<=n:
                PROGRESS.update(batchName=label,batchTotal=n,batchDone=0,batchFailed=0,batchSkipped=skipped,batchClipsAdded=0,batchStartedAt=time.time(),batchFinishedAt=0.0,dismissed=False)
            else:
                PROGRESS['batchTotal']=max(PROGRESS['batchTotal']+n,idle_count+PROGRESS['batchDone']+PROGRESS['batchFailed'])
                PROGRESS['batchSkipped']+=skipped
                PROGRESS['batchFinishedAt']=0.0
                PROGRESS['dismissed']=False
                if not PROGRESS['batchName']:PROGRESS['batchName']=label
    return {'ok':True,'queued':n,'skipped':skipped,'label':label}
def ingest(p,date='',expected=''):
    p=str(Path(p).resolve(strict=True))
    stamp=ident(p);s=sha256(p)
    if stamp!=ident(p) or (expected and expected!=s):raise ValueError('原件与通过检查时的内容不符')
    with db() as c:
        blocked=marked(p) or c.execute('select 1 from renders where sha=?',(s,)).fetchone()
        status='finished' if blocked else 'pending'
        c.execute('insert or ignore into originals(sha,date,status,reason,created) values(?,?,?,?,?)',(s,date or dateof(p),status,'检测到成片来源' if blocked else '等待分析',now()))
        if blocked:c.execute("update originals set status='finished',review='finished',reason='检测到成片来源或导出指纹' where sha=?",(s,))
        c.execute('insert or replace into locations values(?,?,?)',(p,s,stamp))
        c.execute('delete from failures where path=?',(p,))
        c.execute("update originals set status='pending' where sha=? and status='missing'",(s,))
    return s
def enqueue_snapshot():
    data=json.loads((ROOT/'benchmark/sources.json').read_text())
    return queue([x['path'] for x in data],dates={x['path']:x['date'] for x in data},expected={x['path']:x['sha256'] for x in data})
def next_task(foreground=True,priority='',verified=None):
    f=(one('select * from tasks where path=?',(priority,)) if priority else {}) or one('select * from tasks order by rowid limit 1')
    if not f:return False
    if foreground:progress_update(currentSha='',currentFile=Path(f['path']).name,currentPath=f['path'],currentStage='校验文件指纹',currentStartedAt=time.time())
    try:
        sha=ingest(f['path'],f['date'],f['expected'])
        if verified is not None:
            entry=one('select stamp from locations where path=? and sha=?',(f['path'],sha))
            if entry and one('select 1 from originals where sha=? and status=?',(sha,'pending')):
                verified[sha]=(f['path'],entry['stamp'])
            else:progress_add('batchDone',1)
    except Exception as e:
        put('insert or replace into failures values(?,?,?)',(f['path'],str(e),now()))
        progress_add('batchFailed',1)
    finally:
        if foreground:progress_update(currentFile='',currentPath='',currentStage='',currentStartedAt=0.0)
    put('delete from tasks where path=?',(f['path'],));return True
def log_use(items,project,name):
    with db() as c:
        rec=uid();created=now()
        c.executemany('insert into usage values(?,?,?,?,?,?,?,?)',[(x['id'],x['sha'],x['start'],x['end'],str(project or ''),str(name or '手动确认'),created,rec) for x in items])
def history():
    return [dict(id=x['id'],created=x['created'],reason=x['reason'],count=len(json.loads(x['targets']))) for x in rows('select * from edits where undone=0 order by rowid desc limit 150')]
def backup():
    name=dt.datetime.now().strftime('%Y%m%d-%H%M%S')+'-'+uid()[:4]+'.sqlite3'
    with db() as c,contextlib.closing(sqlite3.connect(BACK/name)) as target:c.backup(target)
    return str(BACK/name)
def restore(name):
    if Path(name).name!=name or not name.endswith('.sqlite3') or not (BACK/name).is_file():raise ValueError('备份不存在')
    if settings('paused')!='1' or one("select sha from originals where status='processing'"):raise ValueError('请暂停队列并等待当前任务结束')
    with LOCK:
        previous=backup()
        with db() as c,contextlib.closing(sqlite3.connect(BACK/name)) as saved:
            if saved.execute('pragma integrity_check').fetchone()[0]!='ok':raise ValueError('备份校验失败')
            saved.backup(c)
        pref('paused','1')
        put("update originals set status='pending',reason='恢复后重新核验' where status in ('processing','clean')")
        return {'ok':True,'path':previous}
