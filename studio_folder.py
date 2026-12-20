"""Project-local imports. Only studio's authorised browser route may call start.

The manifest records references, never eligibility. Re-read the catalogue on
each listing and let studio.resolve perform the full digest check at insertion.
"""
from collections import defaultdict
import logging
import os
from pathlib import Path
import re
import stat
import threading
import time

import engine
import ops
import storage as db
import studio


_PACKAGES = ('.app', '.bundle', '.framework', '.photoslibrary', '.photolibrary',
             '.aplibrary', '.imovielibrary', '.fcpbundle', '.fcpproject', '.band',
             '.logicx', '.rtfd', '.pkg', '.xcodeproj', '.xcworkspace', '.playground',
             '.key', '.pages', '.numbers', '.wdgt', '.plugin', '.kext', '.lproj')
_SKIP = {'torras-workbench', 'shotatlas', 'node_modules', '__pycache__'}
_BATCH = 64
_HIDDEN = getattr(stat, 'UF_HIDDEN', 0)
_ACTIVE = ('running', 'queued')


def _file(pid):
    path = studio.HOME / 'bins' / (studio.token(pid) + '.json')
    if path.is_symlink() or path.parent.is_symlink() or path.parent.resolve() != db.DATA/'studio'/'bins':
        raise ValueError('导入清单目录异常')
    return path


def _save(pid, data):
    path = _file(pid)
    path.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
    studio.atomic(path, data)


def copy_bin(src_pid, dst_pid):
    src = _file(src_pid)
    if src.is_file() and not _file(dst_pid).exists():
        _save(dst_pid, studio.read(src))


def _load(pid):
    path = _file(pid)
    return studio.read(path) if path.is_file() else dict(version=1, roots=[], entries=[])


def _forbidden(name):
    name = name.casefold()
    return name.startswith('.') or name in _SKIP or name.endswith(_PACKAGES)


def _kind(path):
    suffix = path.suffix.lower()
    if suffix in engine.AUDIO:
        return 'audio'
    if suffix in db.VIDEO:
        return '视频'
    if suffix in engine.IMAGES:
        return '图片'
    return ''


def _root(raw):
    p = Path(raw)
    if not p.is_absolute() or '..' in p.parts or any(_forbidden(n) for n in p.parts[1:]):
        raise ValueError('请选择独立素材目录，不能导入隐藏目录、应用包或工程')
    if (p in (Path('/'), Path.home()) or p.is_relative_to(db.ROOT) or p.is_relative_to(db.DATA)
            or p.resolve(strict=True) != p):
        raise ValueError('不能导入系统根目录、个人主目录、shotAtlas 工程、缓存或符号链接')
    info = p.lstat()
    if getattr(info, 'st_flags', 0) & _HIDDEN:
        raise ValueError('已忽略隐藏路径')
    if stat.S_ISDIR(info.st_mode):
        return p, True
    if stat.S_ISREG(info.st_mode) and _kind(p):
        return p, False
    raise ValueError('请选择文件夹、音频、视频或图片')


def _stamp(p):
    # Check again before queuing, including parents replaced during enumeration.
    if not stat.S_ISREG(p.lstat().st_mode) or p.resolve(strict=True) != p:
        raise ValueError('文件类型或位置发生变化，已跳过')
    return db.ident(p)


def _cancelled(job):
    return job.get('cancel') or db.STOP.is_set()


def _error(job, path, exc):
    job['failed'] += 1
    if len(job['errors']) < 20:
        job['errors'] = [*job['errors'], f'{Path(path).name} · {str(exc)[:240]}']


def _walk(root, job):
    todo = [root]
    while todo and not _cancelled(job):
        directory = todo.pop()
        job['current'] = directory.name
        try:
            if directory.resolve(strict=True) != directory:
                continue
            children = []
            with os.scandir(directory) as it:
                for child in it:
                    if _cancelled(job):
                        return
                    children.append(child)
            children.sort(key=lambda e: e.name.casefold())
        except (ValueError, OSError, RuntimeError) as exc:
            _error(job, directory, exc)
            continue
        dirs = []
        for child in children:
            if _cancelled(job):
                return
            p = Path(child.path)
            job['scanned'] += 1
            try:
                if (_forbidden(child.name) or child.is_symlink() or p in (db.ROOT, db.DATA)
                        or getattr(child.stat(follow_symlinks=False), 'st_flags', 0) & _HIDDEN):
                    continue
                if child.is_dir(follow_symlinks=False):
                    dirs.append(p)
                elif child.is_file(follow_symlinks=False) and _kind(p):
                    yield p
                else:
                    job['skipped'] += 1
            except OSError as exc:
                _error(job, p, exc)
        todo.extend(reversed(dirs))


def _enumerate(paths, roots, job):
    found = {}
    for raw in paths:
        if _cancelled(job):
            break
        try:
            p, folder = _root(raw)
        except (ValueError, OSError, RuntimeError) as exc:
            _error(job, raw, exc)
            continue
        base = str(p if folder else p.parent)
        if base not in roots:
            roots.append(base)
        if not folder:
            job['scanned'] += 1
        for child in _walk(p, job) if folder else (p,):
            if child in found:
                job['skipped'] += 1
                continue
            found[child] = dict(path=str(child), root=base, kind=_kind(child))
            job['total'] = len(found)
    return list(found.values())


def _failed(entry, job, exc):
    _error(job, entry['path'], exc)
    entry['error'] = str(exc)[:300] or '导入失败'


def _enqueue(entries, job):
    """Use the same task queue as 原片管理, without adding watched folders."""
    if not entries or _cancelled(job):
        return
    try:
        for entry in entries:
            stamp = _stamp(Path(entry['path']))
            if entry.setdefault('stamp', stamp) != stamp:
                raise ValueError('文件已变化，请重新导入')
        result = ops.dispatch('import', dict(paths=[e['path'] for e in entries], watch=False))
        job['queued'] += result['queued']
        job['skipped'] += len(entries) - result['queued']
    except Exception as exc:
        if len(entries) > 1:
            half = len(entries)//2
            yield from _enqueue(entries[:half], job)
            yield from _enqueue(entries[half:], job)
            return
        _failed(entries[0], job, exc)
    yield from entries


def _audio_card(entry):
    asset = entry['asset']
    if not re.fullmatch('audio-[a-f0-9]{64}', asset):
        raise ValueError('音频登记编号异常')
    record = studio.read(studio.SOUNDS/(asset[6:]+'.json'))
    proxy = studio.CACHE/(asset[6:]+'.m4a')
    if (record['id'] != asset or record['sha'] != asset[6:] or not proxy.is_file()
            or proxy.is_symlink() or db.ident(record['path']) != record['stamp']):
        raise ValueError('音频已变化，请重新导入')
    return dict(id=asset, sha=record['sha'], preview=record['preview'], hasAudio=True,
                start=0, end=record['duration'], duration=record['duration'])


def _register(found, job, previous):
    # Queue pictures/video first so analysis can run while audio is converted.
    visuals = [e for e in found if e['kind'] != 'audio']
    for k in range(0, len(visuals), _BATCH):
        if _cancelled(job):
            return
        job.update(phase='提交原片审核', current=Path(visuals[k]['path']).name)
        yield from _enqueue(visuals[k:k+_BATCH], job)
    for entry in found:
        if _cancelled(job):
            return
        if entry['kind'] != 'audio':
            continue
        path = Path(entry['path'])
        job.update(phase='登记音频', current=path.name)
        try:
            entry['stamp'] = _stamp(path)
            old = previous.get(str(path))
            if old and old.get('asset') and old.get('stamp') == entry['stamp']:
                try:
                    entry['asset'] = _audio_card(old)['id']
                    job['skipped'] += 1
                except (ValueError, OSError, KeyError, TypeError):
                    pass  # Missing registry or proxy can be repaired by sound().
            if not entry.get('asset'):
                sound = studio.sound(str(path))
                if sound['stamp'] != entry['stamp']:
                    raise ValueError('音频发生变化，请重新导入')
                entry['asset'] = sound['id']
                job['audio'] += 1
        except Exception as exc:
            _failed(entry, job, exc)
        yield entry


def _run(paths, job):
    try:
        pid = job['project']
        data = _load(pid)
        entries = {e['path']: e for e in data['entries']}
        job.update(status='running', phase='扫描文件夹')
        found = _enumerate(paths, data['roots'], job)
        checkpoint = 0.
        for entry in _register(found, job, entries):
            entries[entry['path']] = entry
            job['done'] += 1
            job['progress'] = round(job['done']/job['total'], 4)
            if time.monotonic() >= checkpoint:
                _save(pid, dict(data, entries=list(entries.values())))
                checkpoint = time.monotonic()+1.
        _save(pid, dict(data, entries=list(entries.values())))
        if _cancelled(job):
            job.update(status='cancelled', phase='已取消', message='已导入的文件保留，已提交的原片继续审核')
        else:
            job.update(status='done', phase='导入完成', progress=1., current='',
                       message='视频和图片通过镜头库审核后即可使用' if found else '未发现可导入文件')
    except Exception as exc:
        logging.exception('文件夹导入中止')
        job.update(status='failed', message=str(exc)[:500] or '文件夹导入中止')


def _latest(pid):
    with studio.MUTEX:
        return next((dict(j) for j in reversed(studio.JOBS.values())
                     if j['op'] == 'folder' and j['project'] == pid), None)


def start(pid, paths):
    """Caller has validated all roots against the native selection."""
    if not isinstance(paths, list) or not paths or not all(isinstance(p, str) and p for p in paths):
        raise ValueError('请先选择文件夹或本地文件')
    studio.get(pid)
    job = dict(id=db.uid(), project=pid, op='folder', status='queued', progress=0.,
               phase='等待导入', current='', scanned=0, total=0, done=0, audio=0,
               queued=0, skipped=0, failed=0, errors=[])
    with studio.MUTEX:
        if (_latest(pid) or {}).get('status') in _ACTIVE:
            raise ValueError('当前工程正在导入，请等待完成或取消后再试')
        studio.JOBS[job['id']] = job
    threading.Thread(target=_run, args=(list(paths), job), name='studio-folder', daemon=True).start()
    return dict(job, job=job['id'])


def _states(paths):
    # A single snapshot avoids reporting an offline original while next_task
    # moves a file from the persistent queue to locations.
    states = {}
    if not paths:
        return states
    with db.db() as conn:
        for k in range(0, len(paths), 300):
            batch = paths[k:k+300]
            placeholders = ','.join(['(?)']*len(batch))
            rows = conn.execute(f"""
                WITH wanted(path) AS (VALUES {placeholders})
                SELECT w.path,l.sha,l.stamp,o.status,o.reason,o.review,
                       t.path AS queued, f.reason AS failure, r.sha AS rendered
                FROM wanted w LEFT JOIN locations l ON l.path=w.path
                LEFT JOIN originals o ON o.sha=l.sha LEFT JOIN tasks t ON t.path=w.path
                LEFT JOIN failures f ON f.path=w.path LEFT JOIN renders r ON r.sha=l.sha
            """, batch)
            states.update((row['path'], dict(row)) for row in rows)
    return states


def _classify(entry, state):
    if entry.get('error'):
        return 'failed', entry['error']
    path = Path(entry['path'])
    if _stamp(path) != entry['stamp']:
        return 'missing', '文件指纹已变化，请重新导入'
    if entry['kind'] == 'audio':
        return 'ready', ''
    if state['queued']:
        return 'pending', '等待镜头库校验指纹'
    if state['failure']:
        return 'failed', state['failure']
    if not state['sha']:
        return 'missing', '镜头库中没有对应原片，请重新导入'
    if state['stamp'] != entry['stamp']:
        return 'missing', '镜头库原片已变更，请重新导入'
    status = state['status']
    reason = state['reason']
    if status in ('pending', 'processing'):
        return 'pending', reason or '镜头库审核中'
    if status in ('missing', 'failed'):
        return status, reason or '原片不可用'
    if (status != 'clean' or state['review'] not in (None, '', 'clean')
            or state['rendered'] or db.marked(path)):
        return 'blocked', reason if status != 'clean' and reason else '未通过原片准入检查'
    return 'ready', ''


def _cards(entry, clips, gate):
    if entry['kind'] == 'audio':
        return [_audio_card(entry)]
    cards = []
    for clip in clips:
        try:
            source = gate.source(clip['id'])
            if not source['minIn']-.001 <= clip['start'] < clip['end'] <= source['maxOut']+.001:
                continue
            card = dict(source['info'], id=clip['id'], sha=source['sha'], name=source['name'],
                        duration=source['sourceDuration'], preview=source['preview'],
                        thumb=source['thumb'], hasAudio=source['hasAudio'])
            cards.append(card)
        except (ValueError, OSError):
            continue
    return sorted(cards, key=lambda c: (c['start'], c['end']))


def listing(pid):
    # Snapshot the job first: a final save racing this read must still prompt
    # another poll rather than reporting "done" with the previous manifest.
    job = _latest(pid)
    data = _load(pid)
    counts = dict(files=len(data['entries']), ready=0, pending=0, blocked=0, failed=0, missing=0, clips=0)
    items = []
    states = _states([e['path'] for e in data['entries'] if e['kind'] != 'audio'])
    scope = {r['sha'] for r in states.values() if r['status'] == 'clean'}
    gate = studio.Gate(scope=scope) if scope else None
    groups = defaultdict(list)
    if gate:
        for clip in gate.index.cs:
            groups[clip['sha']].append(clip)
    for entry in data['entries']:
        path = Path(entry['path'])
        state = states.get(entry['path'], {})
        row = dict(id='', path=str(path), file=path.name, name=path.name, action='',
                   kind=entry['kind'], folder=str(path.parent), root=entry['root'],
                   relative=str(path.relative_to(entry['root'])), preview='', thumb='',
                   start=0, end=0, duration=0)
        cards = []
        try:
            status, reason = _classify(entry, state)
            if status == 'ready':
                cards = _cards(entry, groups.get(state.get('sha'), ()), gate)
                if not cards:
                    status, reason = 'blocked', '没有可用的已审核区间'
        except (ValueError, OSError, RuntimeError, KeyError, TypeError):
            status, reason = 'missing', '文件失联或已变化，请重新导入'
        counts[status] += 1
        counts['clips'] += len(cards)
        row.update(status=status, reason=reason, waiting=bool(state.get('queued')))
        if cards:
            for card in cards:
                card.pop('file', None)
                card.pop('folder', None)
                items.append(dict(row, **card))
        else:
            items.append(row)
    import ingest_preview
    ingest_preview.decorate(items)
    return dict(roots=data['roots'], items=items, counts=counts, job=job)
