"""One offline 4B process for successive imports, with an interruptible idle lease."""
import atexit
import contextlib
import json
import os
from pathlib import Path
import selectors
import stat
import subprocess
import sys
import tempfile
import threading
import time

import model_lifecycle as _models
import storage as db


IDLE_SECONDS = 12
TIMEOUT = 2700
_worker = None
_timer = None
_generation = 0


def _inputs(sha):
    """Only derived inputs belonging to this store may be inspected."""
    folder = db.local(sha)
    if folder.resolve(strict=True) != folder:
        raise ValueError('动作分析目录异常')
    proxy, base = folder/'proxy.mp4', folder/'base.json'
    if any(p.is_symlink() or not p.is_file() for p in (proxy, base)):
        raise ValueError('动作分析缺少代理或基础检测结果')
    return folder, db.ident(proxy), db.ident(base)


def _playing():
    marker = db.DATA/'jobs'/'ingest-playback'
    try:
        if marker.parent.is_symlink():
            return False
        s = marker.lstat()
        return (stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and s.st_size == 0
                and 0 <= time.time() - s.st_mtime < 5)
    except OSError:
        return False


def _yield_playback(parent):
    # Never pause an inference mid-generation. Check between sheets, including
    # retries and secondary reviews. The service enforces the request deadline.
    while True:
        if parent <= 1 or os.getppid() != parent:
            raise SystemExit(0)
        if not _playing():
            return
        time.sleep(.2)


def _serve():
    parent = os.getppid()
    # Reserve stdout for the response. Even native model diagnostics go to the log.
    with os.fdopen(os.dup(sys.stdout.fileno()), 'wb') as reply:
        os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
        import events
        import semantic
        generate = semantic.converse

        def cooperative_converse(*args, **kwargs):
            _yield_playback(parent)
            return generate(*args, **kwargs)

        semantic.converse = cooperative_converse
        for line in sys.stdin.buffer:
            sha = line.strip().decode('ascii')
            folder, _, _ = _inputs(sha)
            # Same sampling, motion peaks, secondary review and recovery as events.py.
            # semantic.init() retains only this worker's model between requests.
            result = events.inspect(folder/'proxy.mp4', json.loads((folder/'base.json').read_bytes()))
            reply.write(sha.encode('ascii') + b' ' + db.dump(result).encode('utf8') + b'\n')
            reply.flush()
            del result


def loaded():
    worker = _worker
    return worker is not None and worker.poll() is None


def _cancel_timer():
    global _timer
    if _timer is not None:
        _timer.cancel()
        _timer = None


def close(wait=True):
    """Release an idle worker. Calls from other threads wait for active inference."""
    global _worker
    with _models.RESOURCE_LOCK:
        _cancel_timer()
        worker, _worker = _worker, None
        if worker is not None:
            _models.stop_worker(worker, wait=wait)


def _expire():
    with _models.RESOURCE_LOCK:
        # A previous timer may already have fired and be waiting on the lock.
        if threading.current_thread() is _timer:
            close()


def stop():
    """Service shutdown. Never wait behind an in-flight inference on the UI thread."""
    global _generation
    _generation += 1
    if _models.RESOURCE_LOCK.acquire(blocking=False):
        try:
            close(wait=False)
        finally:
            _models.RESOURCE_LOCK.release()
    else:
        worker = _worker
        if worker is not None:
            with contextlib.suppress(OSError):
                worker.terminate()
        # The owner of run() reaps the child and closes the pipes.


def _check(generation):
    if db.STOP.is_set() or generation != _generation:
        raise InterruptedError('动作分析已中断')


def _spawn():
    with (db.DATA/'model.log').open('ab') as log:
        return subprocess.Popen(
            [sys.executable, '-B', str(Path(__file__).resolve()), '--serve'],
            cwd=db.ROOT, env=dict(os.environ, SHOTATLAS_DATA=str(db.DATA)),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log, bufsize=0)


def _receive(worker, sha, generation):
    """A deadline covers the entire response, including a stalled partial line."""
    prefix = sha.encode('ascii')
    deadline = time.monotonic() + TIMEOUT
    worker.stdin.write(prefix + b'\n')
    data = bytearray()
    with selectors.DefaultSelector() as selector:
        selector.register(worker.stdout, selectors.EVENT_READ)
        while True:
            _check(generation)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError('本机动作识别超时')
            if not selector.select(min(.5, remaining)):
                continue
            chunk = os.read(worker.stdout.fileno(), 65536)
            if not chunk:
                raise RuntimeError('本机动作识别进程退出，请查看 data/model.log')
            data.extend(chunk)
            if b'\n' in chunk:
                break
    if not data.startswith(prefix + b' '):
        raise RuntimeError('动作结果与当前素材不一致')
    body = data[len(prefix)+1:-1]
    result = json.loads(body)
    if not isinstance(result, dict) or not isinstance(result.get('chunks'), list) or not result['chunks']:
        raise RuntimeError('动作识别未返回有效画面')
    return body


def run(sha):
    """Publish visual.json atomically only after a successful, matching reply."""
    global _worker, _timer
    import vectors
    generation = _generation
    with _models.RESOURCE_LOCK, _models.activity(_models.ACTION):
        _check(generation)
        inputs = _inputs(sha)
        folder = inputs[0]
        vectors.close()
        db.pref('deep', 1)
        try:
            _cancel_timer()
            if not loaded():
                close()
                _worker = _spawn()
            _check(generation)
            body = _receive(_worker, sha, generation)
            _check(generation)
            if inputs != _inputs(sha):
                raise ValueError('动作分析期间代理或基础检测结果发生变化')
            target = folder/'visual.json'
            if target.is_symlink():
                raise ValueError('动作结果路径异常')
            with tempfile.NamedTemporaryFile(dir=folder, delete=False) as temp:
                path = Path(temp.name)
                try:
                    temp.write(body)
                    temp.flush()
                    _check(generation)
                    path.replace(target)
                finally:
                    path.unlink(missing_ok=True)
            _timer = threading.Timer(IDLE_SECONDS, _expire)
            _timer.daemon = True
            _timer.start()
        except BaseException:
            close()
            _check(generation)
            raise
        finally:
            db.pref('deep', 0)


if __name__ == '__main__':
    if sys.argv[1:] == ['--serve']:
        _serve()
    else:
        raise SystemExit('仅供 shotAtlas 本地导入服务使用')
else:
    atexit.register(close)
