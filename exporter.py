"""Write local manifests and frame-accurate, normalized preview timelines."""
from __future__ import annotations

import csv
import json
import math
from pathlib import Path
import subprocess
import tempfile
import threading

import engine
import storage

FPS = 30
RATE = 48000
SIZES = {"9:16": (1080, 1920), "16:9": (1920, 1080), "1:1": (1080, 1080)}
MOVIE_LOCK = threading.Lock()
CSV_FIELDS = (
    "index", "file", "path", "sha", "start", "end", "seconds", "line", "action",
    "sku", "place", "shot", "movement", "angle", "lighting", "quality", "date",
    "tags", "description", "reason", "transcript", "unmatched", "source", "reviewNeeded",
)


def _number(x):
    n = float(x)
    if not math.isfinite(n):
        raise ValueError("无效的入出点")
    return n


def _entry(item):
    start, end = _number(item["start"]), _number(item["end"])
    if start < 0 or end <= start:
        raise ValueError("入出点必须在原片内，出点应晚于入点")
    path = Path(item["path"])
    if not path.is_absolute() or not path.is_file():
        raise ValueError("原片不可用，请先重新关联")
    # Keep exact original durations separate from the length of a selected range.
    data = {k: v for k, v in item.items() if k not in {
        "vec", "vector", "vectors", "embedding", "embeddings", "features", "hist",
    }}
    data.update(path=str(path), file=path.name, start=start, end=end, seconds=round(end-start, 6))
    return data


def _cell(value):
    if isinstance(value, (list, tuple, dict)):
        value = storage.dump(value)
    if isinstance(value, str) and (value.startswith(("\t", "\r", "\n")) or
                                   value.lstrip().startswith(("=", "+", "-", "@"))):
        return "'" + value
    return value


def _csv(path, clips, missing):
    with path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=CSV_FIELDS)
        writer.writeheader()
        for i, clip in enumerate(clips, 1):
            row = {key: _cell(clip.get(key, "")) for key in CSV_FIELDS}
            row["index"] = i
            writer.writerow(row)
        for line in missing:
            writer.writerow({"unmatched": _cell(line)})


def _ffmpeg(args, seconds):
    command = [engine.FFMPEG, "-nostdin", "-hide_banner", "-v", "error", "-y",
               "-filter_threads", "2", "-filter_complex_threads", "2", *args]
    try:
        proc = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True,
                              timeout=max(120, seconds * 30))
    except subprocess.TimeoutExpired as err:
        raise ValueError("本机转码超时，请尝试较短的区间") from err
    if proc.returncode:
        raise ValueError("无法生成预剪，" + proc.stderr.decode(errors="replace")[-500:])


def _sound_filter(samples):
    # Preserve the original offset between speech and picture. Inputs are precisely
    # seeked by the decoder, with presentation timestamps rebased at the in-point.
    return (f"aresample={RATE}:async=1:first_pts=0,aformat=channel_layouts=stereo,"
            f"apad=whole_len={samples},atrim=end_sample={samples},asetpts=N/SR/TB")


def _segment(target, clip, meta, count, size, original_sound):
    """Encode one clip at a time to bound peak decoder memory on 4K source shoots."""
    start, end = clip["start"], clip["end"]
    duration = end - start
    image = meta["kind"] == "image"
    if not image and end > meta["duration"] + .001:
        raise ValueError(f"{clip['file']} 的出点超过原片时长")
    w, h = size
    decode = [*engine._GUARD, "-threads", "4"]
    if not image:
        decode += ["-noautorotate", "-display_rotation", "0", "-ss", f"{start:.9f}",
                   "-t", f"{duration:.9f}"]
    decode += ["-i", clip["path"]]
    encode = ["-map", f"0:{meta['index']}"]
    if original_sound:
        if not meta["hasAudio"] or image:
            decode += ["-f", "lavfi", "-i", f"anullsrc=r={RATE}:cl=stereo"]
            encode += ["-map", "1:a:0"]
        else:
            encode += ["-map", "0:a:0"]
        # PCM avoids adding one AAC encoder priming delay at each edit.
        encode += ["-af", _sound_filter(count*(RATE//FPS)), "-c:a", "pcm_s16le", "-ar", str(RATE)]
    else:
        encode += ["-an"]
    # Do not sample footage past the out-point even when the frame rate is low.
    filters = ["trim=end_frame=1" if image else f"trim=end={end-start:.9f}", "setpts=PTS-STARTPTS"]
    if image:
        filters += [f"tpad=stop_mode=clone:stop_duration={count/FPS+1:.9f}"]
    filters += [f"fps={FPS}:start_time=0:round=near:eof_action=pass"]
    filters += [f.replace("flags=fast_bilinear", "flags=lanczos") for f in engine._convert(meta, max(size))]
    filters += [f"scale={w}:{h}:force_original_aspect_ratio=decrease:force_divisible_by=2:flags=lanczos",
                f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:black", "setsar=1",
                f"tpad=stop_mode=clone:stop={count}", f"trim=end_frame={count}",
                f"setpts=N/({FPS}*TB)", "format=yuv420p"]
    encode += ["-vf", ",".join(filters), "-map_metadata", "-1", "-map_chapters", "-1",
               "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "17", "-preset", "veryfast",
               "-threads:v", "3", "-x264-params", "colorprim=bt709:transfer=bt709:colormatrix=bt709",
               "-colorspace", "bt709", "-color_trc", "bt709",
               "-color_primaries", "bt709", "-video_track_timescale", "90000",
               "-movie_timescale", str(RATE), "-t", f"{count/FPS:.9f}", str(target)]
    _ffmpeg([*decode, *encode], count/FPS)


def _movie(target, clips, aspect, mute, audio):
    if aspect not in SIZES:
        raise ValueError("请选择 9:16、16:9 或 1:1 画幅")
    if not clips:
        raise ValueError("预剪至少需要一个可用区间")
    if audio and not Path(audio).is_file():
        raise ValueError("配音已失联，请重新选择配音")
    if audio and mute:
        raise ValueError("静音与配音不能同时启用")
    seen, manifest = {}, ["ffconcat version 1.0"]
    frames, elapsed = 0, 0.
    for index, clip in enumerate(clips):
        src = clip["path"]
        if src not in seen:
            seen[src] = engine.probe(src)
        # Cumulative rounding keeps the complete cut within half a frame.
        elapsed += clip["end"] - clip["start"]
        count = round(elapsed * FPS) - frames
        if count < 1:
            raise ValueError("片段不足一帧，请延长入出点区间")
        frames += count
        part = target.parent / f"part-{index:06d}.mov"
        _segment(part, clip, seen[src], count, SIZES[aspect], not audio and not mute)
        manifest += [f"file {part.name}", f"duration {count/FPS:.9f}"]
    manifest_path = target.parent / "parts.ffconcat"
    manifest_path.write_text("\n".join(manifest)+"\n", encoding="ascii")
    # The concat demuxer sees only our own numeric relative names, never a supplied path.
    args = ["-protocol_whitelist", "file", "-f", "concat", "-safe", "1", "-i", str(manifest_path)]
    if audio:
        args += [*engine._GUARD, "-i", str(Path(audio).resolve())]
    args += ["-map", "0:v:0", "-c:v", "copy"]
    if mute:
        args += ["-an"]
    else:
        args += ["-map", "1:a:0" if audio else "0:a:0",
                 "-af", _sound_filter(frames*(RATE//FPS)), "-ar", str(RATE), "-ac", "2",
                 "-c:a", "aac", "-b:a", "192k"]
    args += ["-map_metadata", "-1", "-map_chapters", "-1", "-metadata", "comment=ShotAtlas finished export",
             "-t", f"{frames/FPS:.9f}", "-movflags", "+faststart", str(target)]
    _ffmpeg(args, frames/FPS)
    meta = engine.probe(target)
    if ((meta["width"], meta["height"]) != SIZES[aspect] or
            abs(meta["duration"]-frames/FPS) > 1/FPS or meta["hasAudio"] != (not mute)):
        raise ValueError("预剪画幅、时长或音轨校验未通过，请检查所选原片")
    # The CSV writer adds a trailing field for some colour side-data streams.
    info = json.loads(engine._run([engine.FFPROBE, *engine._GUARD, "-select_streams", "v:0", "-show_entries",
                          "stream=nb_frames", "-of", "json", "-i", str(target)], 30))
    actual = str(info["streams"][0].get("nb_frames", ""))
    if not actual.isdigit() or int(actual) != frames:
        raise ValueError("预剪实际帧数与选片时间线不一致，请核对源片")


def export(items, format="json", name="", project="", unmatched=None, aspect="9:16",
           mute=False, audio="", validate=None, **kwargs):
    """Commit a validated file. The caller records usage only after this succeeds."""
    if format not in ("json", "csv", "mp4"):
        raise ValueError("导出格式仅支持 JSON、CSV 或 MP4")
    clips = [_entry(item) for item in items]
    missing = list(unmatched or [])
    if not clips and not missing:
        raise ValueError("选片清单为空")
    root = storage.OUT
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    label = storage.safe(name or project)
    filename = f"{label}-{storage.now().replace(':', '').replace('T', '-')}-{storage.uid()[:8]}.{format}"
    final = root / filename
    with tempfile.TemporaryDirectory(prefix=".render-", dir=root) as scratch:
        target = Path(scratch) / ("preview." + format)
        if format == "json":
            payload = dict(schema="shotatlas.selection.v1", timeUnit="seconds", project=project,
                           name=name, created=storage.now(), clips=clips, unmatched=missing)
            target.write_text(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False),
                              encoding="utf-8")
        elif format == "csv":
            _csv(target, clips, missing)
        else:
            with MOVIE_LOCK:
                _movie(target, clips, aspect, mute, audio)
        target.chmod(0o600)
        if validate and validate(items) is False:
            raise ValueError("原片或区间状态已改变，请重新选片")
        target.replace(final)
    return {"path": str(final)}
