"""Local-only disk accounting and conservative, identity-bound preview eviction."""
import collections
import contextlib
import fcntl
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import threading
import time

import storage as db
import studio
import model_lifecycle
import performance_meter

GB = 10**9
DEFAULT = dict(enabled=True, days=7, limitGB=6)
RULES = studio.HOME/'storage-policy.json'
HISTORY = studio.HOME/'storage-last.json'
_NATIVE = db.DATA == db.ROOT/'data'
_CONTROL = threading.RLock()
_VISITS = {}
_TICKETS = {}
_KINDS = ('cache', 'tests')
_HASH = re.compile('[0-9a-f]{64}')
_PROXY = re.compile(r'([0-9a-f]{64})-1080\.mp4')
_MOVIE = re.compile(r'([0-9a-f]{32})\.(mp4|jpg)')
_MANIFEST = re.compile(r'([0-9a-f]{64})\.manifest')
_LABELS = {'proxy':'高清代理', 'preview':'时间线预览', 'frame':'预览帧', 'sidecar':'预览关联'}
_disk = (0, {})
_WAKE = threading.Event()


def _regular(path):
    try:
        s = path.lstat()
        return stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and path.resolve(strict=True) == path
    except (OSError, RuntimeError):
        return False


def _read(path, default):
    if not path.exists() and not path.is_symlink():
        return default
    if not _regular(path):
        raise ValueError('管理文件路径异常，已停止操作')
    return json.loads(path.read_text())


def _validated(data):
    if (not isinstance(data, dict) or set(data) != set(DEFAULT) or type(data['enabled']) is not bool
        or type(data['days']) is not int or not 1 <= data['days'] <= 365
        or type(data['limitGB']) is not int or not 1 <= data['limitGB'] <= 512):
        raise ValueError('保留时间应为 1 至 365 天，缓存上限应为 1 至 512 GB 的整数')
    return data


def policy():
    return _validated(_read(RULES, DEFAULT.copy()))


def _write(path, data):
    studio.setup()
    if path.is_symlink() or (path.exists() and not _regular(path)):
        raise ValueError('管理文件路径异常')
    studio.atomic(path, data)


def _allocated(s):
    return getattr(s,'st_blocks',0)*512 if hasattr(s,'st_blocks') else s.st_size


def _inventory():
    # No path from a project, a media index or a browser is ever traversed here.
    totals = collections.Counter()
    seen = set()
    def scan(base, key, local=False):
        try:
            with os.scandir(base) as entries:
                for entry in entries:
                    try:
                        s = entry.stat(follow_symlinks=False)
                        if stat.S_ISLNK(s.st_mode): continue
                        path = Path(entry.path)
                        bucket = key
                        if local:
                            if path == db.DATA: bucket='data'
                            elif path == studio.CACHE: bucket='cache'
                            elif path == db.ROOT/'runtime': bucket='runtime'
                            elif (path == db.ROOT/'runtime/models' or
                                  path in (db.ROOT/'runtime/clip/vision.onnx',db.ROOT/'runtime/voice/ggml-base-q8_0.bin',
                                           db.ROOT/'runtime/voice/ggml-silero-v6.2.0.bin')): bucket='models'
                            elif path == db.ROOT/'benchmark': bucket='bench'
                            elif path == db.ROOT/'deliveries': bucket='deliveries'
                        if stat.S_ISDIR(s.st_mode):
                            scan(path,bucket,local)
                        elif stat.S_ISREG(s.st_mode):
                            if s.st_nlink>1:
                                inode=(s.st_dev,s.st_ino)
                                if inode in seen: continue
                                seen.add(inode)
                            totals[bucket]+=_allocated(s)
                    except FileNotFoundError:continue
        except FileNotFoundError:pass
    if _NATIVE:
        import build_app
        scan(db.ROOT,'app',True)
        bundle=build_app.installed_app()
        if build_app.owned_app(bundle) and not bundle.is_relative_to(db.ROOT):
            scan(bundle,'app')
    else:
        scan(db.DATA,'data',True)
    return dict(totals)


def visit(name):
    if not (_MOVIE.fullmatch(name) or _PROXY.fullmatch(name)):return
    with studio.MUTEX:
        _VISITS[name] = time.time()


def restore_visits():
    # Remember the last playback across normal app restarts without changing
    # the timestamps used to authenticate a generated preview.
    with studio.MUTEX:
        try:
            history=_read(studio.HOME/'storage-visits.json',{})
            if not isinstance(history,dict):raise ValueError()
            now=time.time()
            for name,t in history.items():
                if (type(t) in (float,int) and now-365*86400<=t<=now and
                    (_MOVIE.fullmatch(name) or _PROXY.fullmatch(name))):
                    _VISITS[name]=max(t,_VISITS.get(name,0))
        except (OSError,ValueError):
            logging.warning('无法读取最近预览时间')


def save_visits():
    if not _VISITS:return
    try:
        if not studio.MUTEX.acquire(timeout=.2):return
        try:
            cutoff=time.time()-365*86400
            snapshot={name:t for name,t in _VISITS.items() if t>=cutoff and
                      (_MOVIE.fullmatch(name) or _PROXY.fullmatch(name))}
        finally:studio.MUTEX.release()
        _write(studio.HOME/'storage-visits.json',snapshot)
    except (OSError,ValueError):
        logging.warning('无法记录最近预览时间')


def register(path):
    """Only our renderer can issue receipts for new unlabelled frame and movie files."""
    if path.parent!=studio.CACHE or not _MOVIE.fullmatch(path.name):return
    visit(path.name)
    try:
        studio.atomic(path.with_name(path.name+'.receipt'),dict(stamp=db.ident(path)))
    except OSError:logging.warning('预览来源登记失败，将保留文件')


def _protected():
    names, hashes, previews, strings = set(), set(), set(), set()
    def walk(v):
        if isinstance(v,dict):
            for child in v.values():walk(child)
        elif isinstance(v,list):
            for child in v:walk(child)
        elif isinstance(v,str):
            if _HASH.fullmatch(v):hashes.add(v)
            if '/' in v or v.endswith(('.mp4','.jpg','.manifest','.png','.npy')):
                strings.add(v)
                names.add(v.split('/')[-1].split('?')[0])
    def protect(doc):
        for seq in [doc,*doc.get('sequences',[])]:
            previews.add(studio.preview_key(seq))
        walk(doc)
    for folder in (studio.STORE,studio.SOUNDS,studio.HOME/'bins'):
        if folder.is_symlink() or folder.resolve()!=folder:raise ValueError('工程目录异常')
        if not folder.exists():continue
        for path in folder.iterdir():
            if path.suffix not in ('.json','.previous'):continue
            obj=_read(path,None)
            if not isinstance(obj,dict):raise ValueError('工程文件不可读')
            if folder==studio.STORE:protect(obj)
            else:walk(obj)
    for entry in db.rows('select data from projects'):
        walk(json.loads(entry['data']))
    for entry in db.rows('select path from locations'):
        if str(db.ROOT) in entry['path'] or str(db.DATA) in entry['path']:walk(entry['path'])
    for created, plan in studio.PLANS.values():
        if time.time()-created<900:protect(plan)
    for sha,until in list(studio.PROXY_LEASES.items()):
        if until>time.monotonic():hashes.add(sha)
        else:studio.PROXY_LEASES.pop(sha,None)
    return names,hashes,previews,strings


def _record(path, label, age=0):
    s=path.lstat()
    if not stat.S_ISREG(s.st_mode) or s.st_nlink!=1 or path.resolve(strict=True)!=path:return None
    identity=(s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns)
    return (path,label,_allocated(s),identity,age)


def _marked(path, marker):
    # ffmpeg puts metadata near the beginning with +faststart.
    with path.open('rb') as f:
        head=f.read(1024*1024)
    return head[4:8]==b'ftyp' and marker in head


def _cache(refs, auto=False):
    names,hashes,previews,_=refs
    blocked=collections.Counter()
    candidates=[]
    related={}
    now=time.time()
    base=studio.CACHE
    if base.resolve()!=base or base.is_symlink():raise ValueError('缓存目录异常')
    if not base.exists():return [],{},0
    paths=list(base.iterdir())
    sidecars=collections.defaultdict(list)
    for path in paths:
        m=_MANIFEST.fullmatch(path.name)
        if not m:continue
        try:
            if not _regular(path) or path.stat().st_size>1024:raise ValueError()
            obj=_read(path,{})
            mid=studio.token(obj['id'])+'.mp4'
            if m[1] in previews or path.name in names:names.add(mid)
            if (set(obj)=={'id','stamp'} and _regular(base/mid)
                    and obj['stamp']==db.ident(base/mid)):
                sidecars[mid].append(path)
            elif (base/mid).exists():names.add(mid)
        except (KeyError,TypeError,ValueError,OSError):
            if m[1] in previews:raise ValueError('工程预览关联异常，已停止清理') from None
    total=0
    for path in paths:
        name=path.name
        proxy=_PROXY.fullmatch(name)
        movie=_MOVIE.fullmatch(name)
        if not (proxy or movie) or not _regular(path):continue
        s=path.stat()
        size=_allocated(s)
        total+=size
        if name in names or (proxy and proxy[1] in hashes):
            blocked['工程及恢复稿']+=size
            continue
        age=now-max(s.st_mtime,_VISITS.get(name,0))
        if age<3600:
            blocked['最近一小时使用']+=size
            continue
        receipt=base/(name+'.receipt')
        attachments=list(sidecars[name])
        if proxy:
            try:
                source=db.good(proxy[1])
                if not Path(source).is_file() or Path(source).resolve().is_relative_to(base):raise ValueError()
            except (OSError,ValueError):
                blocked['暂不可重建']+=size
                continue
            known=_marked(path,b'ShotAtlas Studio 1080p proxy v1 '+proxy[1].encode())
            kind='proxy'
        else:
            known=False
            if _regular(receipt) and receipt.stat().st_size<=1024:
                with contextlib.suppress(OSError,ValueError):
                    known=_read(receipt,{})=={'stamp':db.ident(path)}
                if known:attachments.append(receipt)
            kind='frame' if movie[2]=='jpg' else 'preview'
            if not known and kind=='preview':
                known=bool(sidecars[name]) and _marked(path,b'ShotAtlas finished export')
        if not known:
            blocked['来源未确认']+=size
            continue
        entry=_record(path,_LABELS[kind],age)
        if entry:
            candidates.append(entry)
            related[path.name]=attachments
    candidates.sort(key=lambda row:-row[4])
    remaining=total
    rules=policy()
    chosen=[]
    for row in candidates:
        if auto and row[4]<rules['days']*86400 and remaining<=rules['limitGB']*GB:continue
        path=row[0]
        remaining-=row[2]
        chosen.append(row)
        for link in related[path.name]:
            if _regular(link) and link.name not in names:
                child=_record(link,_LABELS['sidecar'])
                if child:chosen.append(child)
    for name,t in list(_VISITS.items()):
        if now-t>3600 and not (base/name).exists():_VISITS.pop(name,None)
    return chosen,dict(blocked),total


def _test_files(refs):
    # The QA service and isolated test stores must never touch production fixtures.
    if not _NATIVE:return []
    import storage_fixtures
    names,_,_,strings=refs
    rows=[]
    roots=(db.ROOT/'benchmark/v2',db.ROOT/'deliveries/qa')
    for path,label in storage_fixtures.candidates(db.ROOT):
        if not path.is_relative_to(roots[0]) and not path.is_relative_to(roots[1]):continue
        if path.name in names and any(s.split('?')[0].endswith(str(path.relative_to(db.ROOT))) or s==path.name for s in strings):continue
        if str(path) in strings or not _regular(path):continue
        rec=_record(path,label)
        if rec:rows.append(rec)
    return rows


def _summary(rows):
    parts={}
    for _,label,size,_,_ in rows:
        x=parts.setdefault(label,dict(size=0,count=0))
        x['size']+=size
        x['count']+=1
    return dict(size=sum(row[2] for row in rows),count=len(rows),groups=parts)


def _sign(rows):
    return hashlib.sha256(repr(sorted((str(p),stamp) for p,_,_,stamp,_ in rows)).encode()).digest()


def _review(kind,rows):
    now=time.monotonic()
    for k,(expiry,*_) in list(_TICKETS.items()):
        if expiry<now or len(_TICKETS)>=12:_TICKETS.pop(k,None)
    ticket=secrets.token_hex(24)
    if rows:_TICKETS[ticket]=(now+180,kind,_sign(rows))
    return dict(_summary(rows),ticket=ticket if rows else None)


def _unlink(row):
    path,_,_,identity,_=row
    # Pin each directory without following symlinks, including intermediate ones.
    root=next((p for p in (db.DATA,db.ROOT) if path.is_relative_to(p)),None)
    if root is None or '..' in path.parts or root.resolve()!=root:return False
    flags=os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW
    with contextlib.ExitStack() as stack:
        fd=os.open(root,flags)
        stack.callback(os.close,fd)
        for name in path.relative_to(root).parts[:-1]:
            fd=os.open(name,flags,dir_fd=fd)
            stack.callback(os.close,fd)
        s=os.stat(path.name,dir_fd=fd,follow_symlinks=False)
        if (not stat.S_ISREG(s.st_mode) or s.st_nlink!=1 or
            (s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns)!=identity):return False
        os.unlink(path.name,dir_fd=fd)
    return True


def _apply(kind,rows):
    global _disk
    done=[]
    for row in rows:
        try:
            if _unlink(row):done.append(row)
        except OSError:continue
    _disk=(0,{})
    report=dict(_summary(done),kind=kind,skipped=len(rows)-len(done),time=db.now())
    if done:
        try:_write(HISTORY,report)
        except (OSError,ValueError):logging.warning('无法记录储存清理统计')
    return report


@contextlib.contextmanager
def _idle():
    locks=[model_lifecycle.RESOURCE_LOCK,studio.MUTEX,db.LOCK]
    with contextlib.ExitStack() as stack:
        for lock in locks:
            if not lock.acquire(blocking=False):raise ValueError('后台正在处理，请等任务结束后再清理')
            stack.callback(lock.release)
        if (any(j['status'] in ('running','queued') for j in studio.JOBS.values())
            or db.one("select 1 from originals where status='processing'")
            or model_lifecycle.status()['busy']):
            raise ValueError('检测或渲染进行中，已暂停清理')
        yield


def _refs():
    try:return _protected()
    except Exception:
        raise ValueError('工程或素材引用暂时无法核对，已停止清理') from None


@contextlib.contextmanager
def _test_guard(kind):
    lock = db.ROOT/'deliveries/qa/instance.lock'
    if kind!='tests' or not _NATIVE or not lock.exists():
        yield
        return
    if not _regular(lock):raise ValueError('测试目录异常，已跳过')
    with lock.open('rb') as f:
        try:fcntl.flock(f,fcntl.LOCK_SH|fcntl.LOCK_NB)
        except OSError:raise ValueError('测试服务运行中，请稍后再试') from None
        yield


def cleanup(kind,ticket):
    if kind not in _KINDS or not isinstance(ticket,str):raise ValueError('请先预览清理范围')
    with _CONTROL,_idle(),_test_guard(kind):
        saved=_TICKETS.pop(ticket,None)
        if not saved or saved[0]<time.monotonic() or saved[1]!=kind:raise ValueError('确认已失效，请重新检查清理范围')
        refs=_refs()
        rows=_cache(refs)[0] if kind=='cache' else _test_files(refs)
        if saved[2]!=_sign(rows):raise ValueError('文件或引用已变化，已停止清理，请刷新后重试')
        return _apply(kind,rows)


def automatic():
    """Best effort. No test data, no media indexes, no concurrent render or playback."""
    if not _CONTROL.acquire(blocking=False):return
    try:
        if not policy()['enabled'] or not studio.CACHE.exists():return
        with _idle():
            rows,_,_=_cache(_refs(),auto=True)
            if rows:return _apply('auto',rows)
    except ValueError:return
    except Exception:logging.exception('跳过本次预览缓存维护')
    finally:_CONTROL.release()


def schedule():
    _WAKE.set()


def background():
    while not db.STOP.is_set():
        _WAKE.wait(900)
        _WAKE.clear()
        if db.STOP.wait(15):return
        automatic()


def metrics():
    usage=shutil.disk_usage(db.DATA)
    return dict(memory=performance_meter.memory(),free=usage.free,capacity=usage.total,
                models=model_lifecycle.status())


def inspect(refresh=False):
    global _disk
    with _CONTROL:
        if refresh or not _disk[1] or time.monotonic()-_disk[0]>60:
            _disk=(time.monotonic(),_inventory())
        with studio.MUTEX:
            refs=_refs()
            cache,blocked,managed=_cache(refs)
        tests=_test_files(refs)
        return dict(disk=_disk[1],policy=policy(),last=_read(HISTORY,None),managed=managed,
                    protected=blocked,cache=_review('cache',cache),tests=_review('tests',tests))


def handle(payload):
    action=payload.get('action')
    if action=='metrics':return metrics()
    if action=='inspect':return inspect(payload.get('refresh') is True)
    if action=='disk':return dict(disk=_inventory())
    if action=='release':return model_lifecycle.release()
    if action=='settings':
        with _CONTROL:_write(RULES,_validated(payload.get('policy')))
        schedule()
        return dict(policy=policy())
    if action=='clean' and payload.get('confirm') is True:
        return cleanup(payload.get('kind'),payload.get('ticket'))
    raise ValueError('储存管理请求无效')
