"""In-memory model state. Querying this module never loads model weights."""
from collections import Counter
from contextlib import contextmanager, suppress
import subprocess
import threading

# The indexing and rendering paths share this lock with cold embedding requests.
# Status uses a separate lock so the UI can still poll during a long inference.
RESOURCE_LOCK = threading.RLock()
_guard = threading.Lock()
_active = Counter()
SEARCH_IDLE_SECONDS = 15
ACTION = '动作识别 · Qwen3-VL 4B'
SEARCH = '图文检索 · Qwen3-VL Embedding 2B'
IMAGE = '画面识别 · CLIP'
SPEECH = '语音识别 · Whisper'
OCR = '文字识别 · Vision'


@contextmanager
def activity(name):
    with _guard:
        _active[name] += 1
    try:
        yield
    finally:
        with _guard:
            _active[name] -= 1
            if not _active[name]:
                del _active[name]


def stop_worker(proc, wait=True):
    """Reap the exact detached child, never a subsequently started process."""
    if proc.poll() is None:
        proc.terminate()

    def reap():
        try:
            proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        finally:
            for pipe in (proc.stdin, proc.stdout):
                if pipe is not None:
                    # A failed encoder may have closed its input before a
                    # buffered write was flushed. Preserve the original error.
                    with suppress(OSError):
                        pipe.close()
    if wait:
        reap()
    else:
        threading.Thread(target=reap, name='model-reap', daemon=True).start()


def status():
    import vectors, action_worker
    with _guard:
        names = set(_active)
    busy = bool(names)
    if action_worker.loaded():names.add(ACTION)
    proc = vectors.runtime
    if proc is not None and proc.poll() is None:
        names.add(SEARCH)
    return dict(loaded=sorted(names), busy=busy)


def release():
    """Never stop a live task."""
    if not RESOURCE_LOCK.acquire(blocking=False):
        return dict(status(), busy=True, released=[])
    try:
        before = status()
        if before['busy']:return dict(before, released=[])
        import vectors, action_worker
        if ACTION in before['loaded']:action_worker.close(wait=False)
        if SEARCH in before['loaded']:vectors.close(wait=False)
        return dict(status(), released=before['loaded'])
    finally:
        RESOURCE_LOCK.release()
