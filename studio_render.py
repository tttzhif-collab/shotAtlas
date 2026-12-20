"""Offline, read-only-source compositor for validated ShotAtlas studio projects.

The caller resolves catalogue IDs, hashes and legal ranges before invoking us.
No model, catalogue write, user-defined filter string, shell or network access.
All raster and audio times originate in the same integer output frame clock.
"""
from __future__ import annotations

import base64
import contextlib
from functools import lru_cache
import json
import math
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import time

import engine
import cv2 as cv
import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps, ImageFilter

RATE = 48000
FF = [engine.FFMPEG, "-nostdin", "-hide_banner", "-v", "error", "-filter_threads", "2"]
_SOURCE = {"video", "audio", "image"}
_VIDEO = {"video", "image"}
# Serialize full encodes while allowing one independent still preview.
_RENDER = threading.Lock()
_FRAME = threading.Semaphore(1)
_AUDIO = threading.Semaphore(2)


def _finite(value, lo=-1e7, hi=1e7):
    n = float(value)
    if not math.isfinite(n) or not lo <= n <= hi:
        raise ValueError(f"剪辑参数超出范围 {lo}–{hi}")
    return n


def _file(path):
    if not path or not Path(path).is_absolute():
        raise ValueError("需要已核实的本机原片路径")
    p = Path(path).resolve(strict=True)
    if not p.is_file():
        raise ValueError("素材不可用，请重新关联")
    return str(p)


def _stamp(path):
    stat = Path(path).stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def _target(path, suffixes):
    p = Path(path).absolute()
    if p.suffix.lower() not in suffixes:
        raise ValueError("请选择输出文件格式 " + " / ".join(suffixes))
    if p.exists() or p.is_symlink():
        raise ValueError("目标已存在，请选择新文件")
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    return p


def _publish(part, target, stamps):
    for path, stamp in stamps.items():
        if _stamp(path) != stamp:
            raise ValueError("渲染期间素材发生变化，请重新检查")
    part.chmod(0o600)
    os.link(part, target)  # same volume, atomic and no replacement


def _timeline(project, options):
    w, h = (_finite(project[k], 1, 16384) for k in ("width", "height"))
    base = int(_finite(options.get("height") or min(w, h), 64, 2160))
    size = tuple(2 * round(k * base / min(w, h) / 2) for k in (w, h))
    if max(size) > 4096:
        raise ValueError("画幅超出 4K 范围")
    fps = int(options.get("fps") or project["fps"])
    if fps not in (24, 25, 30, 50, 60):
        raise ValueError("帧率需为 24、25、30、50 或 60")
    tracks = {t["id"]: (order, t) for order, t in enumerate(project["tracks"])}
    clips, stamps, total = [], {}, 0
    for c in project["clips"]:
        order, track = tracks[c["track"]]
        first = _finite(c["start"], 0)
        dur = _finite(c["duration"], .00001)
        a = math.floor(first * fps + .5)
        b = math.floor((first + dur) * fps + .5)
        total = max(total, b)
        if b <= a:
            raise ValueError("存在不足一个输出帧的片段，请延长或提高帧率")
        if track.get("hidden"):
            continue
        props = c.get("props") or {}
        item = dict(c, props=props, a=a, b=b, z=order, trackKind=track["kind"],
                    silent=bool(track.get("muted") or props.get("muted") or props.get("freeze")))
        if c["kind"] in _SOURCE:
            path = _file(c["path"])
            preview = c.get("proxyPath") if options.get("proxy") and c["kind"] == "video" else None
            visual = _file(preview) if preview and Path(preview).is_file() else path
            item.update(path=path, visual=visual)
            for f in {visual, path}:
                if f not in stamps:
                    stamps[f] = _stamp(f)
            if c["kind"] != "image":
                lo = _finite(c.get("in", 0), 0)
                hi = _finite(c["out"], 0)
                speed = _finite(props.get("speed", 1), .01, 100)
                if (lo < float(c.get("minIn", 0)) - .001 or hi < lo or
                        hi > float(c.get("maxOut", hi)) + .001):
                    raise ValueError("素材超出合规入出点")
                # Parse tolerance is only for decimal roundoff. Neither
                # decoder may seek past an excluded interval by that amount.
                lo = item["in"] = max(lo, float(c.get("minIn", 0)))
                hi = item["out"] = min(hi, float(c.get("maxOut", hi)))
                if props.get("freeze"):
                    # Some commands record the still with in == out. Restrict
                    # its decoder to a short window inside the allowed clip.
                    item["out"] = min(float(c.get("maxOut", hi)), max(hi, lo + .16))
                    if item["out"] <= lo:
                        raise ValueError("定格画面越界")
                elif hi <= lo or abs(dur - (hi - lo)/speed) > .002:
                    raise ValueError(f"{c.get('name', '素材')} 原片区间不足，请手动调整剪点")
        clips.append(item)
    for gap in project.get("gaps", []):
        end = _finite(gap["start"], 0) + _finite(gap["duration"], 0)
        total = max(total, math.floor(end * fps + .5))
    if not total or total > fps * 86400:
        raise ValueError("时间线为空或超过 24 小时")
    clips.sort(key=lambda c: (c["z"], c["a"]))
    return clips, stamps, size, fps, total


def _segments(c, count):
    """Output [a,b), source [lo,hi), playback rate. Same map for audio/video."""
    p = c["props"]
    rate = float(p.get("speed", 1))
    edge = c["duration"] / 2
    curve = p.get("curve")
    slope = {"easeIn": (.5, 1.5), "easeOut": (1.5, .5)}.get(curve)
    parts = [(0, count, rate, 0, c["duration"] * rate)]
    if slope:
        half = int(count / 2 + .5)
        mid = edge * rate * slope[0]
        parts = [(0, half, rate * slope[0], 0, mid),
                 (half, count, rate * slope[1], mid, c["duration"] * rate)]
    for first, last, speed, lo, hi in parts:
        if first >= last:
            continue
        if p.get("reverse"):
            yield first, last, speed, max(c["in"], c["out"] - hi), c["out"] - lo
        else:
            yield first, last, speed, c["in"] + lo, min(c["out"], c["in"] + hi)


def _values(c, t):
    p = c["props"]
    if not c.get("keys"):
        return p
    p = p.copy()
    keys = sorted(c["keys"], key=lambda k: k["t"])
    for key in ("x", "y", "scale", "rotation", "opacity", "brightness", "contrast", "saturation", "volume"):
        points = [(k["t"], k[key]) for k in keys if key in k]
        if points:
            times, values = zip(*points)
            p[key] = float(np.interp(t, times, values))
    return p


# ---- Audio analysis and stereo mixing -------------------------------------


@lru_cache(maxsize=20)
def _envelope(path, stamp):
    """20 ms mono peak, RMS and onset envelopes. No full-duration PCM cache."""
    with _AUDIO, tempfile.TemporaryFile() as err:
        cmd = [*FF, *engine._GUARD, "-threads", "2", "-i", path, "-map", "0:a:0",
               "-vn", "-af", "aresample=12000:async=1:first_pts=0", "-ac", "1", "-f", "f32le", "pipe:1"]
        windows, last = [], np.zeros(121, np.float32)
        taper = np.hanning(240).astype(np.float32)
        with subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=err) as proc:
            try:
                while buf := proc.stdout.read(240 * 4 * 1024):
                    x = np.frombuffer(buf, "<f4")
                    x = np.pad(x, (0, -len(x) % 240)).reshape(-1, 240)
                    spec = np.abs(np.fft.rfft(x * taper, axis=1))
                    flux = np.maximum(0, np.diff(spec, axis=0, prepend=last[None])).sum(1)
                    last = spec[-1].copy()
                    windows.append(np.stack((np.abs(x).max(1), np.sqrt(np.mean(x*x, axis=1)), flux)))
                if proc.wait(timeout=20):
                    err.seek(0)
                    if b"matches no streams" in err.read():
                        return np.empty((3, 0))
                    raise ValueError("无法解码所选音轨")
            finally:
                if proc.poll() is None:
                    proc.kill()
    if stamp != _stamp(path):
        raise ValueError("音频分析期间素材已变化")
    return np.concatenate(windows, axis=1) if windows else np.empty((3, 0))


def waveform(path, bins=1200):
    path = _file(path)
    peaks = _envelope(path, _stamp(path))[0]
    if not peaks.size:
        return []
    bins = int(_finite(bins, 1, 20000))
    starts = (np.arange(bins) * len(peaks)) // bins
    envelope = np.maximum.reduceat(peaks, starts)
    return np.round(envelope.astype(float) / max(1e-5, float(peaks.max())), 4).tolist()


def analyze_audio(path):
    path = _file(path)
    _, rms, flux = _envelope(path, _stamp(path))
    if not len(rms):
        return dict(silence=[], beats=[], bpm=0)
    edges = np.flatnonzero(np.diff(np.r_[False, rms < .005, False]))
    pauses = [[int(a)/50, int(b)/50] for a, b in edges.reshape(-1, 2) if b-a >= 15]
    # Local transient threshold, then non-maximum suppression and IOI voting.
    smooth = np.convolve(np.pad(flux, (15, 15)), np.ones(31)/31, mode="valid")
    valid = (flux > 1.65 * smooth + .01 * np.max(flux)) & (rms > .004)
    maxima = np.flatnonzero(valid & (flux > np.r_[0, flux[:-1]]) & (flux >= np.r_[flux[1:], 0]))
    hits = []
    for n in maxima:
        if hits and n - hits[-1] < 10:
            if flux[n] > flux[hits[-1]]:
                hits[-1] = n
        else:
            hits.append(n)
    intervals = np.diff(hits)
    viable = intervals[(intervals >= 15) & (intervals <= 50)]
    bpm = 0
    if len(viable) >= 2:
        hist = np.bincount(viable)
        period = np.argmax(np.convolve(hist, [1, 3, 1], mode="same"))
        bpm = round(3000 / float(np.median(viable[np.abs(viable - period) <= 1])), 2)
    return dict(silence=pauses, beats=[int(x)/50 for x in hits], bpm=bpm)


def _tempo(speed):
    while speed < .5:
        yield "atempo=0.5"
        speed *= 2
    while speed > 2:
        yield "atempo=2"
        speed /= 2
    if abs(speed - 1) > 1e-7:
        yield f"atempo={speed:.9f}"


def _sound(c, n):
    p = c["props"]
    for a, b, speed, lo, hi in _segments(c, n):
        # Bound the decoder and areverse's temporary storage even on a long clip.
        step = min(24 * RATE, max(1, int(24 * RATE / speed)))
        for start in range(a, b, step):
            samples = min(step, b-start)
            src = max(lo, hi-(start+samples-a)*speed/RATE) if p.get("reverse") else lo+(start-a)*speed/RATE
            span = min(samples*speed/RATE, hi-src)
            if span <= 0:
                raise ValueError("片段音频长度不足")
            filters = ["aresample=48000:async=1:first_pts=0", "aformat=channel_layouts=stereo"]
            if p.get("denoise"):
                filters += ["afftdn=nr=10:nf=-42:tn=1"]
            if p.get("reverse"):
                filters += ["areverse"]
            filters += [*_tempo(speed), f"apad=whole_len={samples}", f"atrim=end_sample={samples}"]
            data = engine._run([*FF, *engine._GUARD, "-threads", "2", "-ss", f"{src:.9f}",
                                "-t", f"{span:.9f}", "-i", c["path"], "-vn", "-map", "0:a:0",
                                "-af", ",".join(filters), "-ar", str(RATE), "-ac", "2",
                                "-f", "f32le", "pipe:1"], 120)
            wave = np.frombuffer(data, "<f4").reshape(-1, 2)
            if len(wave) != samples:
                raise ValueError(f"{c.get('name', '素材')} 声轨不完整，请检查原片或分离音频")
            t = (np.arange(samples) + start) / RATE
            gain = np.full(samples, _finite(p.get("volume", 1), 0, 64), "float32")
            keys = sorted((k["t"], k["volume"]) for k in c.get("keys", []) if "volume" in k)
            if keys:
                gain[:] = np.interp(t, *zip(*keys))
            if p.get("fadeIn"):
                gain *= np.clip(t / float(p["fadeIn"]), 0, 1)
            if p.get("fadeOut"):
                gain *= np.clip((n/RATE-t) / float(p["fadeOut"]), 0, 1)
            yield start, wave * gain[:, None]


def _mix(clips, folder, frames, fps, progress, cancelled):
    audio = [c for c in clips if not c["silent"] and
             (c["kind"] == "audio" or c["kind"] == "video" and c.get("hasAudio"))]
    if not audio:
        return None
    audio.sort(key=lambda c: c["trackKind"] != "voice")
    unit, length = RATE // fps, frames * (RATE // fps)
    data = folder / "mix.f32"
    mix = np.memmap(data, mode="w+", dtype="<f4", shape=(length, 2))
    envelope = None
    for i, c in enumerate(audio):
        if envelope is None and c["trackKind"] != "voice":
            # Detect voice activity before adding music and production sound.
            # 10 ms windows with a short lookahead and 240 ms release.
            chunks = []
            for j in range(0, length, RATE * 10):
                x = mix[j:j+RATE*10]
                x = np.pad(x, ((0, -len(x) % 480), (0, 0)))
                chunks.append(np.mean(x.reshape(-1, 960)**2, axis=1) > .00005)
            active = np.concatenate(chunks).astype("float32")
            hold = cv.dilate(active[None], np.ones((1, 31), "uint8"), anchor=(24, 0))[0]
            envelope = 1 - .75 * cv.blur(hold[None], (13, 1))[0]
        for offset, samples in _sound(c, (c["b"]-c["a"])*unit):
            if cancelled():
                raise InterruptedError("已取消渲染")
            start = c["a"]*unit + offset
            if envelope is not None and c["props"].get("duck") and c["trackKind"] != "voice":
                samples *= envelope[(start + np.arange(len(samples))) // 480, None]
            mix[start:start+len(samples)] += samples
        progress(.01 + .11 * (i+1) / len(audio))
    peak = max(float(np.max(np.abs(mix[j:j+RATE*10]))) for j in range(0, length, RATE*10))
    if peak > .98:
        mix *= .98/peak
    mix.flush()
    del mix
    return data


# ---- Presentation-time decoding -------------------------------------------


def _decoder(c, meta, size, preview):
    """Scale in encoded orientation, then apply the source display matrix once."""
    sw, sh = meta["width"], meta["height"]
    zoom = max([1, float(c["props"].get("scale", 1))] +
               [float(k.get("scale", 1)) for k in c.get("keys", [])])
    ratio = min(1., min(size[0]/sw, size[1]/sh) * zoom, 4096/max(sw, sh))
    edge = min(max(sw, sh), max(2, round(max(sw, sh)*ratio)))
    filters = engine._convert(meta, edge)
    # The raw pipe must follow the decoder's *exact* integer raster. Repeating
    # its scale calculation with a different rounding order can shift a tie by
    # two rows at 1.065x and misalign every subsequent frame in the stream.
    raster = re.match(r"scale=(\d+):(\d+):", filters[0])
    if not raster:
        raise ValueError("未知解码画幅")
    width, height = map(int, raster.groups())
    if meta["rotation"] in (90, 270):
        width, height = height, width
    flags = "bilinear" if preview else "lanczos"
    filters[0] = filters[0].replace("fast_bilinear", flags)
    # Preserve 4:2:2 throughout scaling when decoding Sony 10-bit XAVC inputs.
    hdr = meta["transfer"] in {"smpte2084", "arib-std-b67"}
    if not hdr:
        filters = [f for f in filters if f != "format=yuv420p"]
        filters[0] += ":in_color_matrix=bt709" if meta["matrix"] == "bt709" else ""
        filters.insert(1, "format=bgr24")
    else:
        if meta["transfer"] == "arib-std-b67":
            # iPhone HLG, 1000-nit reference on a 100-nit SDR display.
            # The proxy's generic Mobius/desaturation setting clips white
            # packaging and washes out red lettering in these camera files.
            filters = ["tonemap=hable:desat=0:peak=10" if f.startswith("tonemap=") else f
                       for f in filters]
        filters += ["scale=in_color_matrix=bt709", "format=bgr24"]
    return width, height, filters


def _read_pixels(cmd, width, height, count):
    with tempfile.TemporaryFile() as err, subprocess.Popen(
            cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=err) as proc:
        try:
            for i in range(count):
                raw = proc.stdout.read(width*height*3)
                if len(raw) != width*height*3:
                    err.seek(0)
                    raise RuntimeError("视频解码缺帧，请检查原片和入出点 " +
                                       err.read().decode(errors="replace")[-280:])
                if i + 1 == count:
                    if proc.stdout.read(1):
                        raise ValueError("解码画幅或帧数不符")
                    if proc.wait(timeout=30):
                        err.seek(0)
                        raise RuntimeError("本机解码失败 " + err.read().decode(errors="replace")[-280:])
                yield np.frombuffer(raw, np.uint8).reshape(height, width, 3)
        finally:
            if proc.poll() is None:
                proc.kill()


def _decode(c, meta, params, lo, hi, first, step, count):
    width, height, filters = params
    # Seek within the authorized range. Rebasing on *requested time* instead
    # of the first available PTS keeps VFR and off-grid cuts in sync.
    source_tick = 1 / max(1., meta["fps"])
    seek = max(lo, first - max(.08, source_tick*2))
    span = hi - seek
    if span <= 0:
        raise ValueError("视频区间过短")
    # MPEG transport/program streams have no reliable keyframe index. Allow
    # decoder preroll, discarding it *before* resampling the approved interval.
    mpeg = meta.get("container") in ("mpegts", "mpeg")
    origin = max(0., seek-4) if mpeg else seek
    seek_args = [] if mpeg and not origin else ["-ss", f"{origin:.9f}"]
    trim = f"trim=start={seek-origin:.9f}:end={hi-origin:.9f}" if mpeg else f"trim=end={span:.9f}"
    vf = [trim, f"setpts=PTS-{first-origin:.9f}/TB",
          f"fps={1/step:.10f}:start_time=0:round=up:eof_action=pass",
          *filters, f"tpad=stop_mode=clone:stop={max(2, math.ceil(source_tick*2/step))}"]
    vt = (os.environ.get("ATLAS_SOFTWARE") != "1" and meta["codec"] in {"hevc", "h264"}
          and meta["pixFmt"] in {"yuv420p", "yuv420p10le"} and max(meta["width"],meta["height"]) >= 1080)
    for hardware in ([True, False] if vt else [False]):
        accel = ["-hwaccel", "videotoolbox"] if hardware else []
        cmd = [*FF, "-xerror", *engine._GUARD, "-threads", "4", *accel, "-noautorotate", "-display_rotation", "0",
               *seek_args, "-t", f"{hi-origin:.9f}", "-i", c["visual"], "-map", f"0:{meta['index']}",
               "-an", "-vf", ",".join(vf), "-frames:v", str(count), "-threads:v", "1",
               "-pix_fmt", "bgr24", "-f", "rawvideo", "pipe:1"]
        emitted = False
        try:
            with contextlib.closing(_read_pixels(cmd, width, height, count)) as it:
                for sample in it:
                    emitted = True
                    yield sample
            return
        except RuntimeError:
            if emitted or not hardware:
                raise


def _image(c):
    try:
        with Image.open(c["path"]) as im:
            if im.width*im.height > 100_000_000:
                raise ValueError("图片尺寸过大")
            image = ImageOps.exif_transpose(im)
            image.thumbnail((4096, 4096), Image.Resampling.LANCZOS)
            pixels = cv.cvtColor(np.asarray(image.convert("RGBA")), cv.COLOR_RGBA2BGRA)
    except OSError:
        pixels = engine._read_image(Path(c["path"]))
    return pixels


def _visual(c, start, stop, size, fps, metadata, preview):
    if c["kind"] == "image":
        still = _image(c)
        for _ in range(start, stop):
            yield still
        return
    if c["visual"] != c["path"]:
        # Sparse analysis proxies may not have a single timestamp in an
        # unusually short trim. Retry the missing frames from the vetted source.
        current = start
        try:
            with contextlib.closing(_movie_frames(c, start, stop, size, fps, metadata, preview)) as stream:
                for sample in stream:
                    current += 1
                    yield sample
            return
        except (RuntimeError, ValueError, subprocess.TimeoutExpired):
            start, c = current, dict(c, visual=c["path"])
    yield from _movie_frames(c, start, stop, size, fps, metadata, preview)


def _movie_frames(c, start, stop, size, fps, metadata, preview):
    source = c["visual"]
    if source not in metadata:
        metadata[source] = engine.probe(source)
    meta = metadata[source]
    if c["out"] > meta["duration"] + (.2 if source != c["path"] else .002):
        raise ValueError(f"{c.get('name', '视频')} 的区间超过媒体时长")
    params = _decoder(c, meta, size, preview)
    props = c["props"]
    if props.get("freeze"):
        still, = _decode(c, meta, params, c["in"], c["out"], c["in"], 1/fps, 1)
        for _ in range(start, stop):
            yield still
        return
    for a, b, rate, lo, hi in _segments(c, c["b"]-c["a"]):
        left, right = max(start, a), min(stop, b)
        if right <= left:
            continue
        step = rate/fps
        if not props.get("reverse"):
            yield from _decode(c, meta, params, lo, hi, lo + (left-a)*step, step, right-left)
        else:
            # Reverse bounded batches, not whole source videos.
            batch = max(1, (112 << 20) // (params[0]*params[1]*3))
            while left < right:
                end = min(right, left+batch)
                first = max(lo, hi - (end-a)*step)
                frames = list(_decode(c, meta, params, lo, hi, first, step, end-left))
                while frames:
                    yield frames.pop()
                left = end


# ---- Text and graphic layers ----------------------------------------------


_LATIN = {
    "Arial": ("Supplemental/Arial Bold.ttf", 0), "Arial Bold": ("Supplemental/Arial Bold.ttf", 0),
    "Helvetica": ("Helvetica.ttc", 1), "Impact": ("Supplemental/Impact.ttf", 0),
    "Avenir Heavy": ("Avenir Next.ttc", 8), "Georgia": ("Supplemental/Georgia Bold.ttf", 0),
    "Menlo": ("Menlo.ttc", 1), "Trebuchet MS": ("Supplemental/Trebuchet MS Bold.ttf", 0),
    "Times New Roman": ("Supplemental/Times New Roman Bold.ttf", 0),
}


@lru_cache(maxsize=30)
def _font(name, pixels, symbols=False):
    root = Path("/System/Library/Fonts")
    choices = []
    if symbols:
        choices += [(root/"ZapfDingbats.ttf", 0), (root/"Apple Symbols.ttf", 0)]
    if name in ("宋体", "Songti SC", "Songti", "song", "serif"):
        choices.append((root/"Supplemental/Songti.ttc", 6))
    elif name in ("Songti SC Black", "Songti SC Light"):
        choices.append((root/"Supplemental/Songti.ttc", 0 if name.endswith("Black") else 3))
    elif name == "Hiragino Sans GB":
        choices.append((root/"Hiragino Sans GB.ttc", 2))
    elif name in ("黑体", "Heiti SC", "heiti"):
        choices.append((root/"STHeiti Medium.ttc", 1))
    elif name in _LATIN:
        file, index = _LATIN[name]
        choices.append((root/file, index))
    pf_index = {"PingFang SC Regular": 3, "PingFang SC Light": 15}.get(name, 11)
    choices += [(root/"PingFang.ttc", pf_index)]
    choices += [(path, pf_index) for path in Path("/System/Library/AssetsV2").glob(
        "com_apple_MobileAsset_Font*/*.asset/AssetData/PingFang.ttc")]
    choices.append((root/"STHeiti Medium.ttc", 1))
    for file, index in choices:
        try:
            return ImageFont.truetype(str(file), pixels, index=index)
        except OSError:
            continue
    raise ValueError("未找到可用的系统中文字体")


def _hex(value, default):
    return value if re.fullmatch(r"#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?", str(value)) else default


@lru_cache(maxsize=6)
def _raster(text, visible, width, height, name, pixels, color, stroke, sw, shadow,
            highlight, accent, sticker):
    """Draw bounded RGBA layers, keeping typewriter line positions stable."""
    font = _font(name, pixels, sticker and text in ("★", "✓", "➜", "→", "♥", "◆", "●", "✦"))
    fallback = _font("PingFang SC", pixels) if name in _LATIN and not text.isascii() else font
    faces = {ch: fallback if ord(ch) > 255 else font for ch in set(text) if ch != "\n"}
    char_width = {ch: face.getlength(ch) for ch, face in faces.items()}
    line, lines, length = [], [], 0
    wmax = max(pixels, width*.92 - 2*sw)
    for i, ch in enumerate(text):
        advance = char_width.get(ch, 0)
        if ch == "\n" or length + advance > wmax:
            lines.append((line, length))
            line, length = [], 0
        if ch != "\n":
            line.append((i, ch, advance))
            length += advance
    lines.append((line, length))
    margin = max(3, sw + round(pixels*.22))
    stride = round(pixels*1.35)
    w = max(1, math.ceil(max(n for _, n in lines))) + 2*margin
    h = stride*len(lines) + 2*margin
    if h > height*1.5 or w*h > 12_000_000:
        raise ValueError("单段字幕超出画幅，请减小字号或拆分字幕")
    selected = set()
    if highlight:
        words = [x.strip() for x in re.split(r"[,，、|\n]", highlight) if x.strip()]
        for word in words:
            for hit in re.finditer(re.escape(word), text):
                selected.update(range(*hit.span()))
    layer = Image.new("RGBA", (w, h))
    draw = ImageDraw.Draw(layer)
    for row, (line, length) in enumerate(lines):
        x = (w-length)/2
        y = margin + stride * (row+.5)
        for i, ch, advance in line:
            if i >= visible:
                break
            font = faces[ch]
            if shadow:
                offset = max(1, round(pixels*.06))
                draw.text((x+offset, y+offset), ch, (0, 0, 0, 145), font=font, anchor="lm",
                          stroke_width=sw, stroke_fill=(0, 0, 0, 145))
            draw.text((x, y), ch, accent if i in selected else color, font=font,
                      anchor="lm", stroke_width=sw, stroke_fill=stroke)
            x += advance
    return cv.cvtColor(np.asarray(layer), cv.COLOR_RGBA2BGRA)


def _caption(c, p, t, size, base):
    text = str(c.get("text", "")).replace("\r", "")
    if len(text) > 4096:
        raise ValueError("单段字幕过长，请拆分")
    visible = len(text)
    if p.get("animation") == "type":
        visible = min(len(text), 1 + int(len(text)*t/c["duration"]))
    zoom = min(size) / base
    font = str(p.get("font", "PingFang SC"))
    return _raster(text, visible, *size, font, max(2, round(_finite(p.get("size", 64), 1, 1024)*zoom)),
                   _hex(p.get("color"), "#ffffff"), _hex(p.get("stroke"), "#000000"),
                   round(_finite(p.get("strokeWidth", 2), 0, 80)*zoom), bool(p.get("shadow", True)),
                   str(p.get("highlight", "")), _hex(p.get("highlightColor"), "#ffdb42"),
                   c["kind"] == "sticker")


@lru_cache(maxsize=16)
def _cube_table(n, encoded):
    # The project embeds RGB8 samples. No dynamic LUT filenames or expressions.
    if not isinstance(n, int) or not 2 <= n <= 33 or not isinstance(encoded, str) or len(encoded) != 4 * n**3:
        raise ValueError("工程内的三维色表尺寸无效，请重新导入")
    try:
        raw = base64.b64decode(encoded, validate=True)
        points = np.frombuffer(raw, dtype=np.uint8).reshape(n, n, n, 3)
    except ValueError as exc:
        raise ValueError("工程内的三维色表损坏，请重新导入") from exc
    # PIL treats the first channel as the fast axis. The source buffers are BGR,
    # so interchange the two grid axes and the output channels once per preset.
    table = np.ascontiguousarray(points.transpose(2, 1, 0, 3)[..., ::-1], dtype=np.float32) / 255
    return ImageFilter.Color3DLUT(n, table.reshape(-1), channels=3)


def _adjust(frame, p):
    kind = p.get("filter", "none")
    if p.get("lookRGB"):
        mix = _finite(p.get("lookMix", 1), 0, 1)
        table = _cube_table(p.get("lookSize"), p["lookRGB"])
        if mix:
            adjusted = np.asarray(Image.fromarray(frame).filter(table))
            frame = adjusted if mix == 1 else cv.addWeighted(adjusted, mix, frame, 1-mix, 0)
    bright = _finite(p.get("brightness", 0), -4, 4)
    contrast = _finite(p.get("contrast", 1), 0, 8)
    strength = _finite(p.get("lookMix", 1), 0, 1)
    sat = _finite(p.get("saturation", 1), 0, 8) * ((1-strength) if kind == "mono" else 1)
    if bright == 0 and contrast == sat == 1 and kind not in ("warm", "cool"):
        return frame
    # BGR luma and chroma in one affine pass, without clipping intermediates.
    matrix = np.eye(3)*sat + (1-sat)*np.array([[.0722, .7152, .2126]])
    if kind in ("warm", "cool"):
        heat = (.08 if kind == "warm" else -.08) * strength
        matrix *= np.array([1-heat, 1, 1+heat])[:, None]
    # Same multiplicative brightness after contrast as the WebKit preview.
    transform = (1 + bright) * np.column_stack((matrix * contrast, np.full(3, (1-contrast)*127.5)))
    return cv.transform(frame, transform.astype("float32"))


def _paint(canvas, src, c, p, t, slide=0):
    h, w = canvas.shape[:2]
    sh, sw = src.shape[:2]
    caption = c["kind"] in ("text", "sticker")
    opacity = _finite(p.get("opacity", 1), 0, 1)
    zoom = _finite(p.get("scale", 1), 0, 100)
    anim = p.get("animation")
    r = 1 - min(1, (t + _finite(p.get("entryOffset", 0), 0, 86400)) / _finite(p.get("entrySeconds", .25), .01, 5))
    q = r**3
    delta_x = delta_y = turn = 0.
    if anim == "pop":
        zoom *= 1 - .35*r
    elif anim == "fade":
        opacity *= 1 - r
    elif anim in ("rise", "drop"):
        delta_y = (.14 if anim == "rise" else -.2)*q
        opacity *= 1 - q
    elif anim in ("fromLeft", "fromRight"):
        delta_x = -q if anim == "fromLeft" else q
    elif anim == "push":
        zoom *= 1 - .18*q
        opacity *= 1 - q
    elif anim == "pull":
        zoom *= 1 + .32*q
    elif anim == "bounce":
        zoom *= 1 + 1.85*r*r - 2.55*q
    elif anim == "tilt":
        turn = -13*q
        zoom *= 1 - .25*q
        opacity *= 1 - q
    if p.get("fadeIn"):
        opacity *= min(1, t / float(p["fadeIn"]))
    if p.get("fadeOut"):
        opacity *= min(1, (c["duration"] - t) / float(p["fadeOut"]))
    if opacity <= 0 or zoom <= 0:
        return
    left, right = round(sw*p.get("cropL", 0)), sw-round(sw*p.get("cropR", 0))
    top, bottom = round(sh*p.get("cropT", 0)), sh-round(sh*p.get("cropB", 0))
    if not (0 <= left < right <= sw and 0 <= top < bottom <= sh):
        raise ValueError("裁剪范围无效")
    src = src[top:bottom, left:right]
    rh, rw = src.shape[:2]
    angle = (_finite(p.get("rotation", 0)) + turn) % 360
    ratio = zoom if caption else zoom * min(w/sw, h/sh)
    offset = np.array([(.5 + float(p.get("x", 0)) + slide + delta_x)*w,
                       (.5 + float(p.get("y", .32 if c["kind"] == "text" else 0)) + delta_y)*h])
    matrix = cv.getRotationMatrix2D((0, 0), -angle, ratio)
    if p.get("flipX"):
        matrix[:, 0] *= -1
    if p.get("flipY"):
        matrix[:, 1] *= -1
    matrix[:, 2] = offset - .5 + matrix[:, :2] @ [left-(sw-1)/2, top-(sh-1)/2]
    corners = cv.transform(np.array([[(0, 0), (rw-1, 0), (rw-1, rh-1), (0, rh-1)]],
                                    dtype="float64"), matrix)[0]
    x, y = np.maximum(0, np.floor(corners.min(0))).astype(int)
    x2, y2 = np.minimum((w, h), np.ceil(corners.max(0))+1).astype(int)
    if x >= x2 or y >= y2:
        return
    mask = src[:, :, 3] if src.shape[2] == 4 else None
    src = src[:, :, :3]
    if p.get("mask") in ("rect", "circle"):
        shape = np.zeros((rh, rw), "uint8")
        if p["mask"] == "circle":
            cv.circle(shape, (rw//2, rh//2), min(rw, rh)//2, 255, -1, cv.LINE_AA)
        else:
            cv.rectangle(shape, (rw//10, rh//10), (rw-1-rw//10, rh-1-rh//10), 255, -1)
        mask = shape if mask is None else cv.min(mask, shape)
    if ratio == 1 and not angle and not p.get("flipX") and not p.get("flipY"):
        # No resampling or alpha allocation on the common whole-frame path.
        px, py = np.rint(matrix[:, 2]).astype(int)
        x, y = max(px, 0), max(py, 0)
        x2, y2 = min(px+rw, w), min(py+rh, h)
        if x >= x2 or y >= y2:
            return
        region = np.s_[y-py:y2-py, x-px:x2-px]
        src = src[region]
        if mask is not None:
            mask = mask[region]
    else:
        matrix[:, 2] -= [x, y]
        extent = (int(x2-x), int(y2-y))
        if mask is None:
            mask = np.full((rh, rw), 255, "uint8")
        src = cv.warpAffine(src, matrix, extent, flags=cv.INTER_LINEAR, borderMode=cv.BORDER_REPLICATE)
        mask = cv.warpAffine(mask, matrix, extent, flags=cv.INTER_LINEAR)
    src = _adjust(src, p)
    dest = canvas[y:y2, x:x2]
    if p.get("blend") == "multiply":
        src = cv.multiply(src, dest, scale=1/255)
    elif p.get("blend") == "screen":
        src = cv.bitwise_not(cv.multiply(cv.bitwise_not(src), cv.bitwise_not(dest), scale=1/255))
    if mask is None:
        if opacity >= 1:
            dest[:] = src
        else:
            cv.addWeighted(src, opacity, dest, 1-opacity, 0, dst=dest)
    else:
        alpha = mask.astype("float32") * (opacity / 255)
        cv.blendLinear(src, dest, alpha, 1-alpha, dst=dest)


def _frames(project, clips, size, fps, start, stop, preview):
    width, height = size
    base = min(project["width"], project["height"])
    metadata, streams, tails = {}, {}, {}
    by_start, by_end, transitions = {}, {}, {}
    previous, need_tail = {}, set()
    for c in clips:
        if c["kind"] == "audio":
            continue
        a, b = c["a"], c["b"]
        prior = previous.get(c["track"])
        if (prior and prior["b"] == a and c["kind"] in _VIDEO and prior["kind"] in _VIDEO and
                c["props"].get("transition") in ("fade", "slideLeft")):
            transitions[c["id"]] = prior
            need_tail.add(prior["id"])
        previous[c["track"]] = c
        if a < stop and b > start:
            by_start.setdefault(max(start, a), []).append(c)
            by_end.setdefault(b, []).append(c)
    active = []
    try:
        for n in range(start, stop):
            for c in by_end.get(n, []):
                active.remove(c)
                if c["id"] in streams:
                    streams.pop(c["id"]).close()
            if n in by_start:
                for c in by_start[n]:
                    active.append(c)
                    if c["kind"] in _VIDEO:
                        streams[c["id"]] = _visual(c, n-c["a"], min(stop,c["b"])-c["a"],
                                                    size, fps, metadata, preview)
                active.sort(key=lambda c: (c["z"], c["a"]))
            frame = np.zeros((height, width, 3), "uint8")
            for c in active:
                key = c["id"]
                t = (n-c["a"])/fps
                p = _values(c, t)
                if c["kind"] == "effect":
                    amount = _finite(p.get("opacity", 1), 0, 1)
                    result = _adjust(frame, p)
                    frame = result if amount == 1 else cv.addWeighted(result, amount, frame, 1-amount, 0)
                    continue
                if c["kind"] in _VIDEO:
                    pixels = next(streams[key])
                    if key in need_tail and n == c["b"]-1:
                        tails[key] = pixels
                else:
                    pixels = _caption(c, p, t, size, base)
                prior = transitions.get(key)
                if prior is not None:
                    prev = prior["id"]
                    amount = min(1., (n-c["a"]+1) / max(1, min(c["b"]-c["a"], round(fps*.35))))
                    if amount < 1:
                        last = prior["b"]-prior["a"]-1
                        if prev not in tails:
                            with contextlib.closing(_visual(prior, last, last+1, size, fps, metadata, preview)) as it:
                                tails[prev] = next(it)
                        outgoing = _values(prior, last/fps)
                        if p["transition"] == "fade":
                            bottom = frame.copy()
                            _paint(bottom, tails[prev], prior, outgoing, last/fps)
                            _paint(frame, pixels, c, p, t)
                            cv.addWeighted(frame, amount, bottom, 1-amount, 0, dst=frame)
                        else:
                            _paint(frame, tails[prev], prior, outgoing, last/fps, -amount)
                            _paint(frame, pixels, c, p, t, 1-amount)
                        continue
                    tails.pop(prev, None)
                _paint(frame, pixels, c, p, t)
            yield frame
    finally:
        for stream in streams.values():
            stream.close()


# ---- Hardware detection, encode and publication ---------------------------


def _format(codec, hardware, bitrate, fps, preview):
    sw = {"h264": "libx264", "hevc": "libx265", "prores": "prores_ks"}
    name = codec + "_videotoolbox" if hardware else sw[codec]
    flags = ["-c:v", name]
    if hardware:
        flags += ["-allow_sw", "0"]
    if codec == "prores":
        flags += ["-pix_fmt", "p210le" if hardware else "yuv422p10le", "-profile:v", "2"]
    else:
        flags += ["-pix_fmt", "yuv420p", "-b:v", str(bitrate), "-g", str(fps)]
        if codec == "hevc":
            flags += ["-tag:v", "hvc1"]
        if not hardware:
            flags += ["-preset", "ultrafast" if preview else "veryfast"]
            if codec == "hevc":
                flags += ["-x265-params", "pools=3:frame-threads=2:log-level=error"]
    if not hardware:
        flags += ["-threads:v", "3"]
    return flags


@lru_cache(maxsize=12)
def _supports(codec, size, fps, bitrate):
    width, height = size
    try:
        engine._run([*FF, "-f", "lavfi", "-i", f"color=s={width}x{height}:r={fps}",
                     "-frames:v", "1", *_format(codec, True, bitrate, fps, False), "-f", "null", "-"], 12)
        return True
    except (RuntimeError, subprocess.TimeoutExpired):
        return False


def _encode(project, clips, size, fps, total, mix, part, options, progress, cancelled, hardware):
    w, h = size
    codec = options.get("codec", "h264")
    proxy = bool(options.get("proxy", False))
    bitrate = _bitrate(options, size, fps)
    flags = _format(codec, hardware, bitrate, fps, proxy)
    cmd = [*FF, "-n", "-f", "rawvideo", "-pix_fmt", "bgr24", "-video_size", f"{w}x{h}",
           "-framerate", str(fps), "-i", "pipe:0"]
    if mix:
        cmd += ["-protocol_whitelist", "file", "-f", "f32le", "-ar", str(RATE), "-ac", "2", "-i", str(mix),
                "-map", "0:v:0", "-map", "1:a:0"]
        cmd += ["-c:a", "pcm_s24le"] if codec == "prores" else ["-c:a", "aac", "-b:a", "192k"]
    else:
        cmd += ["-map", "0:v:0", "-an"]
    cmd += ["-vf", "scale=out_color_matrix=bt709:out_range=tv,setsar=1", *flags,
            "-colorspace", "bt709", "-color_trc", "bt709", "-color_primaries", "bt709",
            "-video_track_timescale", "90000", "-movie_timescale", str(RATE),
            "-map_metadata", "-1", "-map_chapters", "-1", "-metadata", "comment=ShotAtlas finished export",
            "-movflags", "+faststart", "-t", f"{total/fps:.9f}", str(part)]
    with tempfile.TemporaryFile() as err, subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stderr=err, stdout=subprocess.DEVNULL) as proc:
        try:
            with contextlib.closing(_frames(project, clips, size, fps, 0, total, proxy)) as source:
                for i, pixels in enumerate(source, 1):
                    if cancelled():
                        raise InterruptedError("已取消渲染")
                    proc.stdin.write(memoryview(pixels).cast("B"))
                    if i % 3 == 0 or i == total:
                        progress(.12 + .85*i/total)
            proc.stdin.close()
            if proc.wait(timeout=max(120, total/fps)):
                raise BrokenPipeError
        except BrokenPipeError as e:
            err.seek(0)
            raise _EncoderError("视频编码失败 " + err.read().decode(errors="replace")[-450:]) from e
        finally:
            if proc.poll() is None:
                proc.kill()
    return flags[1]


class _EncoderError(RuntimeError):
    pass


def _bitrate(options, size, fps):
    default = 5 if options.get("proxy") else max(8, round(size[0]*size[1]*fps*.32/1e6))
    return round(_finite(options.get("bitrate") or default, .1, 1000) * 1e6)


def _verify(path, fps, total, size, audio):
    data = json.loads(engine._run([engine.FFPROBE, *engine._GUARD, "-show_entries",
                                   "stream=codec_type,nb_frames,start_time,duration,width,height",
                                   "-of", "json", "-i", str(path)], 30))
    streams = {row["codec_type"]: row for row in data["streams"]}
    v, a = streams["video"], streams.get("audio")
    if (size != (v["width"], v["height"]) or int(v["nb_frames"]) != total or
            abs(float(v["duration"]) - total/fps) > .0002 or bool(a) != audio):
        raise ValueError("导出画幅、总帧数、时长或音轨校验失败")
    drift = 0
    if a:
        drift = max(abs(float(v[k])-float(a[k])) for k in ("start_time", "duration"))
        if drift > 1/fps + .000001:
            raise ValueError("导出音画轨道时间误差超过一帧")
    return drift


def render(project, target, options=None, progress=lambda fraction: None, cancelled=lambda: False):
    """Render a validated snapshot. Progress is in [0,1]. Never overwrite files."""
    options = options or {}
    codec = options.get("codec", "h264")
    if codec not in ("h264", "hevc", "prores"):
        raise ValueError("不支持的编码器")
    target = _target(target, [".mov"] if codec == "prores" else [".mp4", ".mov"])
    with _RENDER, tempfile.TemporaryDirectory(prefix=".studio-", dir=target.parent) as tmp:
        begin = time.monotonic()
        if cancelled():
            raise InterruptedError("已取消渲染")
        clips, stamps, size, fps, total = _timeline(project, options)
        progress(.01)
        work = Path(tmp)
        mix = _mix(clips, work, total, fps, progress, cancelled)
        bitrate = _bitrate(options, size, fps)
        hardware = os.environ.get("ATLAS_SOFTWARE") != "1" and _supports(codec, size, fps, bitrate)
        for accel in ([True, False] if hardware else [False]):
            part = work / (("vt" if accel else "cpu") + target.suffix)
            try:
                encoder = _encode(project, clips, size, fps, total, mix, part, options, progress, cancelled, accel)
                break
            except _EncoderError:
                if not accel:
                    raise
                _supports.cache_clear()
        progress(.98)
        drift = _verify(part, fps, total, size, mix is not None)
        if cancelled():
            raise InterruptedError("已取消渲染")
        _publish(part, target, stamps)
    progress(1.)
    return dict(path=str(target), width=size[0], height=size[1], fps=fps, frames=total, seconds=total/fps,
                audio=mix is not None, encoder=encoder, trackDrift=drift, elapsed=round(time.monotonic()-begin, 3))


def frame(project, sec, target, options=None):
    """Same compositing path as movie export. Step in exact output frame units."""
    options = options or {}
    target = _target(target, [".jpg", ".jpeg", ".png"])
    with _FRAME, tempfile.TemporaryDirectory(prefix=".still-", dir=target.parent) as tmp:
        clips, stamps, size, fps, total = _timeline(project, options)
        pos = min(total-1, math.floor(_finite(sec, 0, total/fps+1/fps)*fps + 1e-6))
        with contextlib.closing(_frames(project, clips, size, fps, pos, pos+1, bool(options.get("proxy")))) as src:
            pixels = next(src)
        part = Path(tmp) / ("frame" + target.suffix)
        flags = [] if part.suffix.lower() == ".png" else [cv.IMWRITE_JPEG_QUALITY, 96]
        if not cv.imwrite(str(part), pixels, flags):
            raise RuntimeError("帧图像保存失败")
        _publish(part, target, stamps)
    return dict(path=str(target), width=size[0], height=size[1], fps=fps, frame=pos, seconds=pos/fps)

