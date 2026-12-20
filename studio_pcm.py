"""Read small, clock-aligned stereo blocks from registered local proxies only."""
from functools import lru_cache
import json
import math
import re
import threading

import engine
from storage import DATA, good, ident, local, marked, one, rows

RATE = 48_000
SECONDS = 4
SAMPLES = SECONDS * RATE
CACHE = DATA / 'studio' / 'cache'
SOUNDS = DATA / 'studio' / 'sounds'
_JOBS = threading.BoundedSemaphore(2)


def _proxy(sha):
    # Never accept a path from the browser. Check the current media record,
    # including the source stamp, even for a block already in the LRU.
    if CACHE.is_symlink() or SOUNDS.is_symlink() or (DATA/'studio').is_symlink():
        raise ValueError('缓存目录不可用')
    record = SOUNDS / (sha+'.json')
    if record.is_file() and not record.is_symlink():
        sound = json.loads(record.read_text())
        if (sound['sha'] != sha or sound['id'] != 'audio-'+sha
                or ident(sound['path']) != sound['stamp']):
            raise ValueError('音频已变化，请重新登记')
        return CACHE / (sha+'.m4a'), sound['duration'], False
    row = one("""select meta from originals where sha=? and status='clean'
                 and coalesce(review,'') in ('','clean')
                 and not exists(select 1 from renders where sha=originals.sha)""", (sha,))
    meta = json.loads(row.get('meta') or '{}')
    if not meta.get('hasAudio') or meta.get('subtitleTrack') or marked(good(sha)):
        raise ValueError('原片未通过审核或无可用音轨')
    proxy = CACHE / (sha+'-1080.mp4')
    if not proxy.exists():
        proxy = local(sha) / 'proxy.mp4'
    return proxy, meta['duration'], True


def _exclusions(sha):
    # Same active-patch semantics as studio.Gate, without building the search index.
    edits = {}
    for row in rows("select targets,patch from edits where undone=0 order by rowid"):
        patch = json.loads(row['patch'])
        for key in json.loads(row['targets']):
            edits.setdefault(key, {}).update(patch)
    for key, patch in edits.items():
        if not patch.get('exclude'):
            continue
        m = re.match(r'^([a-f0-9]{64})-(\d+)-(\d+)', key)
        if m and m[1] == sha:
            yield int(m[2])/1000, int(m[3])/1000
        elif not m and patch.get('_custom', {}).get('sha') == sha:
            yield patch['_custom']['start'], patch['_custom']['end']


@lru_cache(maxsize=24)
def _decode(path, stamp, sec):
    # Decode one extra second before each boundary so the AAC state and
    # sample-rate conversion are primed before taking the exact 4 s interval.
    seek = max(0, sec-1)
    offset = RATE * (sec-seek)
    filters = (f'aresample={RATE}:async=1:first_pts=0,aformat=channel_layouts=stereo,'
               f'atrim=start_sample={offset}:end_sample={offset+SAMPLES}')
    with _JOBS:
        pcm = engine._run([engine.FFMPEG, '-nostdin', *engine._GUARD, '-threads', '1',
                           '-filter_threads', '1', '-vn', *(['-ss', str(seek)] if seek else []),
                           '-t', str(sec-seek+SECONDS+1),
                           '-i', str(path), '-map', '0:a:0', '-vn', '-af', filters,
                           '-ac', '2', '-ar', str(RATE), '-f', 's16le', 'pipe:1'], 12)
    if ident(path) != stamp:
        raise ValueError('音频代理已变化')
    return pcm[:4*SAMPLES].ljust(4*SAMPLES, b'\0')


def read(sha, index):
    """Return 192000 stereo sample pairs as little-endian signed 16-bit PCM."""
    if (not isinstance(sha, str) or not re.fullmatch('[a-f0-9]{64}', sha)
            or type(index) is not int or not 0 <= index < 86400 // SECONDS):
        raise ValueError('音频标识或时间无效')
    path, duration, from_video = _proxy(sha)
    sec = index * SECONDS
    if sec >= duration or not path.is_file() or path.is_symlink() or path.parent.is_symlink():
        raise ValueError('代理不可用或时间超出范围')
    pcm = _decode(path, ident(path), sec)
    # Zero AAC tail padding and any excluded source ranges sharing this block.
    spans = [(duration, sec + SECONDS)]
    if from_video:
        spans.extend(_exclusions(sha))
    for a, b in spans:
        first = max(0, math.floor((a-sec)*RATE))
        last = min(SAMPLES, math.ceil((b-sec)*RATE))
        if last > first:
            pcm = pcm[:4*first] + bytes(4*(last-first)) + pcm[4*last:]
    return pcm
