"""Current shotAtlas process memory (bytes). Never sample the entire process list."""
import ctypes as C
import os
from pathlib import Path
import plistlib
import re
import subprocess
import sys
import threading
import time


_ROOT = Path(__file__).resolve().parent
_LOCK = threading.Lock()
_TTL = 2.0
_cached = None


class _Usage(C.Structure):
    # macOS <sys/resource.h>, rusage_info_v0. Keep the full ABI-sized buffer.
    _fields_ = [('uuid', C.c_uint8 * 16)] + [
        (name, C.c_uint64) for name in (
            'user', 'system', 'idle_wakeups', 'irq_wakeups', 'pageins',
            'wired', 'resident', 'physical', 'started', 'exited')]


def _libproc():
    if sys.platform != 'darwin':
        return None
    try:
        lib = C.CDLL('/usr/lib/libproc.dylib', use_errno=True)
        lib.proc_pid_rusage.argtypes = [C.c_int, C.c_int, C.POINTER(_Usage)]
        lib.proc_pidpath.argtypes = [C.c_int, C.c_void_p, C.c_uint32]
        lib.proc_listchildpids.argtypes = [C.c_int, C.c_void_p, C.c_int]
        return lib
    except (OSError, AttributeError):
        return None


_PROC = _libproc()


def _capacity():
    try:
        pages, size = os.sysconf('SC_PHYS_PAGES'), os.sysconf('SC_PAGE_SIZE')
        if pages > 0 and size > 0:
            return pages * size
    except (ValueError, OSError, AttributeError):
        pass
    return None


def _path(pid):
    buf = C.create_string_buffer(4096)
    if _PROC and _PROC.proc_pidpath(pid, buf, len(buf)) > 0:
        return Path(os.fsdecode(buf.value))
    return None


def _is_launcher(pid):
    # A CLI or test process can be launched by Terminal or another host.
    # Only a real macOS bundle pointing to this installation counts.
    try:
        path = _path(pid)
        if not path or path.parts[-3:] != ('Contents', 'MacOS', 'ShotAtlas'):
            return False
        if path.resolve(strict=True) != path or path.parents[2].suffix != '.app':
            return False
        with (path.parents[1] / 'Info.plist').open('rb') as f:
            info = plistlib.load(f)
        return (isinstance(info, dict)
                and info.get('CFBundleIdentifier') == 'local.shotatlas.gallery'
                and info.get('CFBundleExecutable') == path.name
                and info.get('ShotAtlasProjectRoot') == str(_ROOT))
    except (OSError, ValueError, RuntimeError, plistlib.InvalidFileException):
        return False


def _descendants(pid):
    seen, todo, incomplete = {pid}, [pid], False
    if not _PROC:
        return seen, True
    while todo:
        parent = todo.pop()
        children = (C.c_int * 256)()
        n = _PROC.proc_listchildpids(parent, children, C.sizeof(children))
        if n < 0 or n >= len(children):
            incomplete = True
        for child in children[:max(0, n)]:
            if child > 1 and child not in seen:
                seen.add(child)
                todo.append(child)
    return seen, incomplete


_WEBKIT = re.compile(
    r'^\s*([1-9][0-9]*)\s+[-0-9]+\s+'
    r'(com\.apple\.WebKit\.(?:WebContent|GPU|Networking)(?:[.][^\s]+)?)\s*$')


def _output(command):
    try:
        return subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, timeout=.8, check=True,
                              encoding='utf-8', errors='replace').stdout
    except (OSError, subprocess.SubprocessError):
        return ''


def _webkit(parent):
    # XPC helpers have launchd as their parent. Match only running services
    # in this app's launchd domain, and recheck each executable's name.
    lines = _output(['/bin/launchctl', 'print', 'pid/' + str(parent)])
    found, incomplete = set(), False
    for line in lines.splitlines():
        entry = _WEBKIT.fullmatch(line)
        if entry is None:
            continue
        pid, label = int(entry[1]), entry[2]
        path = _path(pid)
        if (path and path.name.startswith('com.apple.WebKit.')
                and (label == path.name or label.startswith(path.name + '.'))):
            found.add(pid)
        else:
            incomplete = True
    return found, incomplete or not found


def _physical(pid):
    info = _Usage()
    if _PROC and _PROC.proc_pid_rusage(pid, 0, C.byref(info)) == 0 and info.physical:
        return info.physical
    return None


def _rss(pids):
    # One method for the entire set; do not add RSS and physical footprints.
    rows = _output(['/bin/ps', '-p', ','.join(map(str, sorted(pids))), '-o', 'pid=,rss='])
    values = {}
    for row in rows.splitlines():
        fields = row.split()
        if len(fields) == 2 and all(s.isdecimal() for s in fields):
            pid, kib = map(int, fields)
            if pid in pids and kib > 0:
                values[pid] = kib * 1024
    return values


def _sample():
    pids, partial = _descendants(os.getpid())
    if '--desktop' in sys.argv[1:]:
        parent = os.getppid()
        if parent > 1 and _is_launcher(parent):
            web, incomplete = _webkit(parent)
            if os.getppid() == parent:
                pids.update(web)
                pids.add(parent)
                partial |= incomplete
            else:
                partial = True
        else:
            partial = True
    values = {p: v for p in pids if (v := _physical(p)) is not None}
    method = 'footprint'
    if len(values) != len(pids):
        rss = _rss(pids)
        if len(rss) > len(values):
            method, values = 'rss', rss
    return dict(used=sum(values.values()) if values else None, total=_capacity(),
                method=method if values else 'unavailable', count=len(values),
                partial=partial or len(values) != len(pids))


def memory():
    """Coalesce concurrent UI polls; callers receive independent dictionaries."""
    global _cached
    with _LOCK:
        pid = os.getpid()
        if not _cached or _cached[0] != pid or time.monotonic() >= _cached[1]:
            reading = _sample()
            _cached = (pid, time.monotonic() + _TTL, reading)
        return dict(_cached[2])
