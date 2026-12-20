"""Full-source 30 fps editing proxies for Gate-validated ShotAtlas video clips.

Callers own admission, exclusion ranges and the shared model/render lock. Only
this explicitly supplied cache is writable. Never use these files for export.
"""
from __future__ import annotations

import hashlib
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
from exporter import _sound_filter
from studio_render import FF, _decoder, _file, _stamp

_LOCK = threading.Lock()
_FPS = 30
_RATE = 48000
_MARK = "ShotAtlas Studio 1080p proxy v1 "


def _check(cancelled):
    if cancelled():
        raise InterruptedError("已取消生成剪辑代理")


def _verify_source(source, sha, cancelled):
    digest = hashlib.sha256()
    with source.open("rb") as f:
        while block := f.read(4*1024**2):
            _check(cancelled)
            digest.update(block)
    if digest.hexdigest() != sha:
        raise ValueError("源文件指纹与镜头库不符，请重新关联")


def _validated(movie, sha, size, count, sound):
    fields = ("format_tags=comment:stream=codec_type,codec_name,pix_fmt,duration,"
              "start_time,nb_frames,width,height,avg_frame_rate,sample_rate,color_space:"
              "stream_side_data=rotation")
    try:
        info = json.loads(engine._run([engine.FFPROBE, *engine._GUARD, "-show_entries", fields,
                                      "-of", "json", "-i", str(movie)], 30))
        streams = {s["codec_type"]:s for s in info["streams"]}
        v, a = streams["video"], streams.get("audio")
        if (info["format"]["tags"]["comment"] != _MARK+sha or
                v["codec_name"] != "h264" or v["pix_fmt"] != "yuv420p" or
                v.get("color_space") != "bt709" or (v["width"], v["height"]) != size or
                any(r.get("rotation") for r in v.get("side_data_list", [])) or
                v["avg_frame_rate"] != "30/1" or int(v["nb_frames"]) != count or
                abs(float(v["duration"])-count/_FPS) > .0001 or
                abs(float(v["start_time"])) > .0001 or bool(a) != bool(sound)):
            return False
        return not a or (a["codec_name"] == "aac" and int(a["sample_rate"]) == _RATE and
                         abs(float(a["start_time"])) < .0001 and
                         abs(float(a["duration"])-count/_FPS) <= 1/_FPS)
    except (OSError, RuntimeError, KeyError, ValueError, subprocess.TimeoutExpired):
        return False


def _encode(source, part, sha, meta, filters, count, hardware, cancelled):
    accel = []
    if hardware and meta["codec"] in ("hevc", "h264") and meta["pixFmt"] in ("yuv420p", "yuv420p10le"):
        accel = ["-hwaccel", "videotoolbox"]
    # Keep native presentation timestamps until the 30 fps resampler has
    # consumed them. Frame zero and audio sample zero share the media clock.
    vf = ["fps=30:start_time=0:round=up:eof_action=pass", *filters,
          "scale=out_color_matrix=bt709:out_range=tv", "format=yuv420p",
          "tpad=stop_mode=clone:stop=3", f"trim=end_frame={count}", "settb=1/30", "setpts=N",
          "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709"]
    cmd = [*FF, "-n", "-xerror", *engine._GUARD, "-threads", "4", *accel,
           "-noautorotate", "-display_rotation", "0", "-i", str(source),
           "-map", f"0:{meta['index']}", "-vf", ",".join(vf)]
    if meta["hasAudio"]:
        cmd += ["-map", "0:a:0", "-af", _sound_filter(count * (_RATE // _FPS)),
                "-c:a", "aac", "-ar", str(_RATE), "-ac", "2", "-b:a", "160k"]
    else:
        cmd += ["-an"]
    if hardware:
        cmd += ["-c:v", "h264_videotoolbox", "-allow_sw", "0", "-b:v", "12M"]
    else:
        cmd += ["-c:v", "libx264", "-threads:v", "3", "-preset", "veryfast", "-crf", "18",
                "-x264-params", "scenecut=0:open-gop=0:colorprim=bt709:transfer=bt709:colormatrix=bt709"]
    cmd += ["-r", "30", "-fps_mode", "cfr", "-g", "15", "-bf", "0", "-pix_fmt", "yuv420p",
            "-color_trc", "bt709", "-colorspace", "bt709", "-color_primaries", "bt709",
            "-video_track_timescale", "90000", "-movie_timescale", str(_RATE),
            "-map_metadata", "-1", "-map_chapters", "-1", "-metadata", "comment="+_MARK+sha,
            "-movflags", "+faststart", "-t", f"{count/_FPS:.9f}", str(part)]
    deadline = time.monotonic() + max(120., 36 * meta["duration"])
    with tempfile.TemporaryFile() as err, subprocess.Popen(
            cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=err) as proc:
        try:
            while proc.poll() is None:
                _check(cancelled)
                if time.monotonic() > deadline:
                    raise RuntimeError("生成代理超时")
                try:
                    proc.wait(timeout=.12)
                except subprocess.TimeoutExpired:
                    continue
            if proc.returncode:
                err.seek(0)
                raise RuntimeError("代理转码失败 " + err.read().decode(errors="replace")[-350:])
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()


def build(clip, cache: Path, cancelled=lambda: False) -> Path:
    """Check the fingerprint, reuse an exact match or atomically publish a new file."""
    _check(cancelled)
    sha = str(clip.get("sha", ""))
    if clip.get("kind") != "video" or not re.fullmatch(r"[0-9a-f]{64}", sha):
        raise ValueError("仅支持已核实指纹的视频原件")
    source = Path(_file(clip.get("path")))
    cache = Path(cache).absolute()
    if cache.is_symlink():
        raise ValueError("剪辑代理目录不能是符号链接")
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    dest = cache/(sha+"-1080.mp4")
    while not _LOCK.acquire(timeout=.15):
        _check(cancelled)
    try:
        _check(cancelled)
        if dest.is_symlink() or dest.exists() and source.samefile(dest):
            raise ValueError("代理路径异常或与原片重合")
        stamp = _stamp(source)
        _verify_source(source, sha, cancelled)
        meta = engine.probe(source)
        if meta["kind"] != "video" or meta["subtitleTrack"]:
            raise ValueError("请先核对素材类型与字幕状态")
        count = max(1, math.floor(meta["duration"]*_FPS+.5))
        bounds = (1080,1920) if meta["width"] <= meta["height"] else (1920,1080)
        # No clip zoom, crop or timing edits are baked into a reusable proxy.
        w,h,filters = _decoder({"props":{}}, meta, bounds, True)
        if _stamp(source) != stamp:
            raise ValueError("核对时原件发生变化")
        _check(cancelled)
        if dest.exists():
            if not dest.is_file() or not _validated(dest, sha, (w,h), count, meta["hasAudio"]):
                raise ValueError("已有代理未通过校验，未覆盖该文件。请先清理无效代理。")
            _check(cancelled)
            return dest
        with tempfile.TemporaryDirectory(prefix=".edit-proxy-",dir=cache) as work:
            for hardware in ([False] if os.environ.get("ATLAS_SOFTWARE")=="1" else [True,False]):
                part = Path(work)/("hardware.mp4" if hardware else "software.mp4")
                _check(cancelled)
                try:
                    _encode(source, part, sha, meta, filters, count, hardware, cancelled)
                    _check(cancelled)
                    if not _validated(part, sha, (w,h), count, meta["hasAudio"]):
                        raise RuntimeError("生成的代理尺寸、时长或音轨错误")
                    break
                except RuntimeError:
                    if not hardware:
                        raise
            if _stamp(source) != stamp:
                raise ValueError("转码时原件发生变化，未写入代理")
            _check(cancelled)
            part.chmod(0o600)
            os.link(part, dest)
        return dest
    finally:
        _LOCK.release()
