"""Small, read-only pending cards. They never have clip IDs or select permissions."""
import collections
import logging
import secrets
import threading
import time
from pathlib import Path
import storage as db
import engine

MODES={'smart':'智能','speed':'极速','precise':'精准'}
_lock=threading.RLock()
_covers=collections.OrderedDict()
_keys={}
_requests=collections.OrderedDict()
_wake=threading.Event()
_first=''
_until=0.
_busy_until=0.
_rev=0
_capacity=256

def mode():
    name=db.settings('importMode','smart')
    return name if name in MODES else 'smart'

def configure(name):
    if not isinstance(name,str) or name not in MODES:raise ValueError('请选择导入模式')
    db.pref('importMode',name)
    _wake.set()
    return {'importMode':name}

def playback(active):
    global _busy_until
    if type(active) is not bool:raise ValueError('播放状态无效')
    _busy_until=time.monotonic()+5 if active else 0.
    marker=db.DATA/'jobs'/'ingest-playback'
    if marker.parent.resolve()==marker.parent:
        try:
            if not marker.exists() and active:
                with marker.open('xb'):pass
            elif marker.exists() and not marker.is_symlink() and marker.is_file() and marker.stat().st_size==0 and marker.stat().st_nlink==1:
                import os
                os.utime(marker,None if active else (0,0),follow_symlinks=False)
        except OSError:pass
    return {'ok':True}

def playing():
    return time.monotonic()<_busy_until

def wait_idle():
    while playing() and db.settings('paused')!='1' and not db.STOP.wait(.2):pass
    if db.STOP.is_set():raise InterruptedError()

def prioritize(path):
    global _first,_until
    with db.LOCK:
        if not isinstance(path,str) or not db.one('select 1 from tasks where path=?',(path,)):
            raise ValueError('该文件已进入检测或不在等待列表，请刷新')
        _first=path
        _until=time.monotonic()+3600
        _wake.set()
    return {'ok':True}

def preferred():
    return _first if time.monotonic()<_until else ''

def revision():
    return _rev

def decorate(items):
    """Only schedule files already in a server-owned queue/list. No client path here."""
    with _lock:
        for row in items:
            if row.get('status') not in ('pending','processing'):continue
            p=row.get('path')
            if not p:continue
            if p==preferred():row['reason']='已优先排队'
            info=_covers.get(p)
            if info:
                try:
                    if db.ident(p)==info[0]:
                        row.update(info[1])
                        _covers.move_to_end(p)
                        continue
                except OSError:continue
            if len(_requests)<_capacity:_requests.setdefault(p,None)
    if _requests:_wake.set()

def cover(key):
    with _lock:
        path=_keys.get(key)
        cached=_covers.get(path)
        if not cached or cached[2]!=key or not cached[3]:return None
        try:
            if db.ident(path)==cached[0]:return cached[3]
        except OSError:pass
    return None

def scan(path):
    global _rev
    src=Path(path)
    if not src.is_absolute() or src.is_symlink() or not src.is_file() or src.resolve()!=src:return
    stamp=db.ident(path)
    with _lock:
        if _covers.get(path,(None,))[0]==stamp:return
    if not db.one("""select 1 from tasks where path=? union all
        select 1 from locations join originals using(sha) where path=? and status in ('pending','processing')""",(path,path)):return
    small={}
    img=None
    key=secrets.token_hex(16)
    try:
        meta=engine.probe(src)
        small={k:meta[k] for k in ('width','height','duration','fps','kind','codec')}
        opts=['-noautorotate','-display_rotation','0'] if meta['kind']=='video' else []
        img=engine._run([engine.FFMPEG,'-nostdin',*engine._GUARD,'-threads','1','-filter_threads','1',*opts,
            '-i',path,'-map',f"0:{meta['index']}",'-an','-frames:v','1','-vf',','.join(engine._convert(meta,256)),
            '-q:v','5','-c:v','mjpeg','-f','image2pipe','-'],15)
        if not img.startswith(b'\xff\xd8') or len(img)>192000:img=None
        if img:small['thumb']='/incoming/'+key+'.jpg'
    except Exception:pass  # The authoritative ingest task reports failures.
    if db.ident(path)!=stamp:return
    with _lock:
        if path in _covers:_keys.pop(_covers.pop(path)[2],None)
        _covers[path]=(stamp,small,key,img)
        _keys[key]=path
        while len(_covers)>_capacity:
            _,old=_covers.popitem(last=False)
            _keys.pop(old[2],None)
        _rev+=1

def under_load():
    import os
    return os.getloadavg()[0]>max(6,(os.cpu_count() or 8)*1.4)

def background():
    missed={}
    while not db.STOP.is_set():
        try:
            if playing() or db.settings('paused')=='1':
                db.STOP.wait(.45)
                continue
            with _lock:
                p=_requests.popitem(last=False)[0] if _requests else None
            if not p:
                current=mode()
                if current!='precise':
                    limit=200 if current=='speed' else 16
                    ahead=db.rows('select path from tasks order by rowid limit ?',(limit,))
                    with _lock:
                        p=next((r['path'] for r in ahead if r['path'] not in _covers and
                                missed.get(r['path'],0)<time.monotonic()),None)
            if p:
                scan(p)
                with _lock:
                    if p not in _covers:
                        if len(missed)>=_capacity:missed.clear()
                        missed[p]=time.monotonic()+30
                if under_load():db.STOP.wait(.5)
            else:
                _wake.wait(2)
                _wake.clear()
        except (OSError,ValueError):
            db.STOP.wait(.2)
        except Exception:
            logging.exception('暂时无法准备原片封面')
            db.STOP.wait(2)

