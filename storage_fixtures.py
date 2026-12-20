"""Read-only inventory of disposable shotAtlas test artifacts.

No file from the live library, a user's project, a model or the frozen answers
is a candidate. Historical artifacts are pinned by relative path, size and
digest. The caller must recheck project references and file identities at use.
"""
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat

_V2 = Path('benchmark/v2')
_QA = Path('deliveries/qa')
_SHA = r'[a-f0-9]{64}'
_MOVIE = re.compile(r'[0-9a-f]{12}4[0-9a-f]{3}[89ab][0-9a-f]{15}\.mp4')
_SKIP = (OSError, ValueError, KeyError, TypeError, IndexError, sqlite3.Error, RecursionError)


def _dir(p):
    return stat.S_ISDIR(p.lstat().st_mode)


def _file(p):
    s = p.lstat()
    if not stat.S_ISREG(s.st_mode) or s.st_nlink != 1:
        raise ValueError('Not a private regular file')
    return s


def _stamp(s):
    return f'{s.st_dev}:{s.st_ino}:{s.st_size}:{s.st_mtime_ns}:{s.st_ctime_ns}'


def _path(root, rel):
    p = root
    for name in Path(rel).parts:
        if not _dir(p) or name in ('..', '/'):
            raise ValueError('Unexpected directory')
        p = p / name
    return p


def _hash(p):
    s = _file(p)
    with os.fdopen(os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as f:
        if _stamp(os.fstat(f.fileno())) != _stamp(s):
            raise ValueError('File changed')
        digest = hashlib.file_digest(f, 'sha256').hexdigest()
    if _stamp(_file(p)) != _stamp(s):
        raise ValueError('File changed')
    return digest


def _known(root, files, rel):
    p = _path(root, rel)
    size, digest = files[str(rel)]
    if _file(p).st_size != size or _hash(p) != digest:
        raise ValueError('Not an archived test artifact')
    return p


def _qa(root, files):
    folder = _path(root, _QA / 'studio/cache')
    if not _dir(folder):
        return
    # Never traverse qa/media, a link to the production media directory.
    lock = _path(root, _QA / 'instance.lock')
    _file(lock)
    with lock.open('rb') as f:
        fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
        movies = {}
        entries = list(folder.iterdir())
        for p in entries:
            if not _MOVIE.fullmatch(p.name):
                continue
            with contextlib.suppress(*_SKIP):
                key = str(p.relative_to(root))
                s = _file(p)
                if key in files:
                    _known(root, files, key)
                else:
                    # New QA previews produced by studio_render.py. Do not treat
                    # an arbitrary similarly named MP4 as a render.
                    with p.open('rb') as stream:
                        header = stream.read(1024 * 1024)
                    if header[4:12] != b'ftypisom' or b'ShotAtlas finished export' not in header:
                        continue
                movies[p.stem] = _stamp(s)
        for p in entries:
            if not re.fullmatch(_SHA + r'\.manifest', p.name):
                continue
            with contextlib.suppress(*_SKIP):
                if _file(p).st_size > 1024:
                    continue
                obj = json.loads(p.read_bytes())
                if (isinstance(obj, dict) and set(obj) == {'id', 'stamp'}
                        and obj['id'] in movies and obj['stamp'] == movies[obj['id']]):
                    yield p, '测试预渲染索引'
        for key in movies:
            yield folder / (key + '.mp4'), '测试预渲染'


def _sources(root, files, group):
    base = _V2 / group
    src = _known(root, files, base / 'sources.json')
    db = _known(root, files, base / 'store/library.sqlite3')
    _known(root, files, base / 'first/run.json')
    with contextlib.closing(sqlite3.connect(db.as_uri() + '?mode=ro&immutable=1', uri=True)) as con:
        con.execute('pragma trusted_schema=OFF')
        stamps = {(p, h): t for p, h, t in con.execute('select path,sha,stamp from locations')}
    for index, row in enumerate(json.loads(src.read_bytes())):
        with contextlib.suppress(*_SKIP):
            raw, sha = Path(row['path']), row['sha256']
            if not raw.is_absolute() or '..' in raw.parts or raw.is_relative_to(root) or not re.fullmatch(_SHA, sha):
                continue
            # Stat only, never decode or hash a source recording here.
            s = raw.lstat()
            if stat.S_ISREG(s.st_mode) and _stamp(s) == stamps[(str(raw), sha)]:
                yield index, sha


def _linked(root):
    # Test replays can point at an earlier run's media. Inspect link names
    # without opening their targets or descending through linked directories.
    todo = [_path(root, _V2)]
    targets = set()
    while todo:
        folder = todo.pop()
        if not _dir(folder):
            raise ValueError('Expected a real directory')
        with os.scandir(folder) as items:
            for item in items:
                if item.is_symlink():
                    target = os.readlink(item.path)
                    targets.add(Path(os.path.normpath(folder / target)))
                elif item.is_dir(follow_symlinks=False):
                    todo.append(Path(item.path))
    return targets


def _image_inputs(root):
    """Digest all inputs needed for the small RGB array, without loading pickle."""
    a = _V2 / 'a'
    digest = hashlib.sha256()
    paths = [a / 'sources.json', a / 'tasks.json', a / 'store/library.sqlite3']
    refs = _path(root, a / 'reference')
    media = _path(root, a / 'store/media')
    if not _dir(refs) or not _dir(media):
        raise ValueError('Missing A inputs')
    paths.extend(p.relative_to(root) for p in refs.iterdir() if p.suffix == '.jpg')
    for d in media.iterdir():
        if _dir(d) and re.fullmatch(_SHA, d.name):
            paths.append((d / 'base.json').relative_to(root))
            paths.extend(p.relative_to(root) for p in d.iterdir() if p.suffix == '.jpg')
    for rel in sorted(paths):
        digest.update(str(rel).encode() + b'\0' + _hash(root / rel).encode())
    return digest.hexdigest()


def _inventory():
    return json.loads(Path(__file__).with_suffix('.json').read_bytes())


def candidates(root: Path):
    """Yield (absolute path, Chinese category). Fail closed on missing provenance."""
    root = Path(root).absolute()
    try:
        inventory = _inventory()
        files = inventory['files']
        if not _dir(root) or not isinstance(files, dict):
            return
    except _SKIP:
        return
    with contextlib.suppress(*_SKIP):
        yield from _qa(root, files)

    # Only these three old QA renders have verified replacement deliverables.
    for sub, width in [('before-hlg', 1080), ('before-hlg', 2160), ('before-zoom', 1080)]:
        with contextlib.suppress(*_SKIP):
            filename = f'ShotAtlas-{width}.mp4'
            old = _known(root, files, _QA / sub / filename)
            _known(root, files, _QA / sub / f'bench-{width}.json')
            _known(root, files, Path('deliveries') / filename)
            yield old, '已替换的测试样片'

    for rel in files:
        if re.fullmatch(r'benchmark/v2/[ab]/store/media/' + _SHA + r'/tmp[a-z0-9_]{8}/clip\.mp4', rel):
            with contextlib.suppress(*_SKIP):
                part = _known(root, files, rel)
                _known(root, files, Path(rel).parents[1] / 'proxy.mp4')
                yield part, '中断的测试转码'

    with contextlib.suppress(*_SKIP):
        available = dict(_sources(root, files, 'a'))
        for rel in files:
            match = re.fullmatch(r'benchmark/v2/product-dev/frames/(22|31|35)/[0-9]+\.[0-9]+\.png', rel)
            if match and int(match[1]) in available:
                with contextlib.suppress(*_SKIP):
                    yield _known(root, files, rel), '产品测试抽帧'

    with contextlib.suppress(*_SKIP):
        array = _known(root, files, _V2 / 'image-dev/a.npy')
        if _image_inputs(root) == inventory['imageInputs']:
            yield array, '参考图测试缩略缓存'

    # A/B proxies serve archived replay links. C alone is eligible.
    with contextlib.suppress(*_SKIP):
        links = _linked(root)
        for _, sha in _sources(root, files, 'c'):
            with contextlib.suppress(*_SKIP):
                rel = _V2 / 'c/store/media' / sha / 'proxy.mp4'
                p = _path(root, rel)
                if p not in links and links.isdisjoint(p.parents):
                    yield _known(root, files, rel), '补测预览代理'
