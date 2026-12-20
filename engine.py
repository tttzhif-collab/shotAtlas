"""Offline media analysis. Source files are never opened for writing."""
from __future__ import annotations

import contextlib
from fractions import Fraction
from functools import lru_cache
import model_lifecycle as _models
from studio_asr import asr_language, recognize as _recognize_speech
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parent
RUNTIME = ROOT / "runtime"
FFMPEG = str(RUNTIME / "bin/ffmpeg")
FFPROBE = str(RUNTIME / "bin/ffprobe")
IMAGES = {".png", ".jpg", ".jpeg", ".heic", ".heif", ".webp", ".avif", ".bmp", ".gif", ".tiff", ".tif"}
AUDIO = {".mp3", ".wav", ".aif", ".aiff", ".m4a", ".flac", ".aac", ".caf", ".ogg",
         ".opus", ".wma", ".m4b", ".mp2", ".oga", ".weba"}
# File extensions are for discovery only. Probe and decode both enforce this
# local-only demuxer list, even if a playlist is renamed to a media extension.
_FORMATS = ("mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,asf,mxf,mpeg,mpegts,flv,ogg,"
            "image2,jpeg_pipe,png_pipe,webp_pipe,gif,bmp_pipe,tiff_pipe,heif,avif,"
            "wav,mp3,flac,aiff,aac,caf,opus")
_GUARD = ["-v", "error", "-protocol_whitelist", "file", "-format_whitelist", _FORMATS,
          "-max_pixels", "100000000"]
for _pkg in ("python", "clip", "voice"):
    sys.path.insert(0, str(RUNTIME / _pkg))
os.environ.setdefault("ORT_DISABLE_TELEMETRY", "1")


def _run(command, timeout):
    result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)
    if result.returncode:
        message = result.stderr.decode(errors="replace").strip()
        raise RuntimeError(f"{Path(command[0]).name} 处理失败 {message[-350:]}")
    return result.stdout


def _positive(*values):
    for value in values:
        with contextlib.suppress(ValueError, TypeError, ZeroDivisionError, OverflowError):
            v = float(Fraction(str(value)))
            if math.isfinite(v) and v > 0:
                return v
    return 0.0


def probe(path):
    source = Path(path).resolve(strict=True)
    if not source.is_file():
        raise ValueError("请输入本地文件")
    image = source.suffix.lower() in IMAGES
    fields = ("format=duration,format_name:format_tags=major_brand,creation_time,com.apple.quicktime.creationdate:"
              "stream=codec_name,codec_type,width,height,duration,index,avg_frame_rate,r_frame_rate,"
              "pix_fmt,color_transfer,color_primaries,color_space:stream_tags=rotate,creation_time:"
              "stream_disposition=attached_pic:stream_side_data=rotation")
    scan = ["-read_intervals", "%+#1"] if image else []
    doc = json.loads(_run([FFPROBE, *_GUARD, *scan, "-show_entries",
                           fields + (":frame_side_data=rotation" if image else ""),
                           "-of", "json", "-i", str(source)], 35))
    streams = doc.get("streams", [])
    stream = next((s for s in streams if s["codec_type"] == "video"
                   and not s.get("disposition", {}).get("attached_pic")), None)
    if not stream:
        raise ValueError("文件没有视频画面")
    w, h = int(stream["width"]), int(stream["height"])
    if min(w, h) < 1 or w * h > 100_000_000:
        raise ValueError("画面尺寸不支持")
    side_data = [x for frame in doc.get("frames", []) for x in frame.get("side_data_list", [])]
    side_data += stream.get("side_data_list", [])
    angle = next((s["rotation"] for s in side_data if "rotation" in s),
                 stream.get("tags", {}).get("rotate", 0))
    rotation = round(float(angle) / 90) * 90 % 360
    if rotation in (90, 270):
        w, h = h, w
    fmt = doc.get("format", {})
    duration = 3.0 if image else _positive(stream.get("duration"), fmt.get("duration"))
    if not duration:
        raise ValueError("未知视频时长")
    kinds = {s["codec_type"] for s in streams}
    ftags = fmt.get("tags", {}) or {}
    stags = stream.get("tags", {}) or {}
    creation_time = str(ftags.get("com.apple.quicktime.creationdate") or ftags.get("creation_time") or stags.get("creation_time") or "").strip()
    return dict(width=w, height=h, duration=round(duration, 6), rotation=rotation,
                fps=0 if image else round(_positive(stream.get("avg_frame_rate"), stream.get("r_frame_rate")), 6),
                hasAudio="audio" in kinds, subtitleTrack="subtitle" in kinds,
                kind="image" if image else "video", index=stream["index"],
                codec=stream.get("codec_name", ""), pixFmt=stream.get("pix_fmt", ""),
                container=fmt.get("format_name", ""),
                transfer=stream.get("color_transfer", ""), matrix=stream.get("color_space", ""),
                primaries=stream.get("color_primaries", ""), brand=ftags.get("major_brand", "").strip(),
                creationTime=creation_time)


def parse_creation_date(raw):
    """Parse QuickTime/MP4 creation_time into local YYYY-MM-DD, ignoring bogus epoch dates."""
    import datetime as _dt
    text = str(raw or "").strip()
    if not text:
        return ""
    norm = text.replace("Z", "+00:00")
    if re.search(r"[+-]\d{4}$", norm):
        norm = norm[:-2] + ":" + norm[-2:]
    if " " in norm and "T" not in norm:
        norm = norm.replace(" ", "T", 1)
    with contextlib.suppress(ValueError, OverflowError):
        parsed = _dt.datetime.fromisoformat(norm)
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone()
        if 2000 <= parsed.year <= 2100:
            return parsed.date().isoformat()
    m = re.match(r"^(20\d\d)[._:/-](0[1-9]|1[0-2])[._:/-](0[1-9]|[12]\d|3[01])", text)
    if m:
        with contextlib.suppress(ValueError):
            return _dt.date(int(m[1]), int(m[2]), int(m[3])).isoformat()
    return ""


def media_creation_date(path):
    """Lightweight ffprobe lookup for video creation_time tag only."""
    try:
        source = Path(path).resolve(strict=True)
        if not source.is_file() or source.suffix.lower() in IMAGES:
            return ""
        raw = _run([FFPROBE, *_GUARD,
                    "-show_entries", "format_tags=creation_time,com.apple.quicktime.creationdate:stream_tags=creation_time",
                    "-of", "json", "-i", str(source)], 12)
        doc = json.loads(raw)
        ftags = (doc.get("format", {}) or {}).get("tags", {}) or {}
        candidates = [ftags.get("com.apple.quicktime.creationdate"), ftags.get("creation_time")]
        for st in doc.get("streams", []) or []:
            candidates.append((st.get("tags", {}) or {}).get("creation_time"))
        for val in candidates:
            d = parse_creation_date(val)
            if d:
                return d
    except Exception:
        pass
    return ""


def _convert(meta, edge=640):
    """Scale the encoded raster before rotation. Tone-map HDR in linear light."""
    scale = min(1, edge/max(meta["width"], meta["height"]))
    w, h = (max(2, round(meta[k] * scale / 2) * 2) for k in ("width", "height"))
    angle = 0 if meta["kind"] == "image" else meta["rotation"]
    if angle in (90, 270):
        w, h = h, w
    filters = [f"scale={w}:{h}:flags=fast_bilinear"]
    if meta["transfer"] in {"smpte2084", "arib-std-b67"}:
        matrix = meta["matrix"] if meta["matrix"] in ("bt709", "bt2020nc") else "bt2020nc"
        prim = meta["primaries"] if meta["primaries"] in ("bt709", "bt2020") else "bt2020"
        filters.extend([f"zscale=pin={prim}:min={matrix}:t=linear:npl=100", "format=gbrpf32le",
                        "zscale=p=bt709", "tonemap=mobius:desat=1.2",
                        "zscale=t=bt709:m=bt709:r=limited"])
    filters += ["format=yuv420p", "setsar=1"]
    if angle:
        filters.append({270:"transpose=clock", 90:"transpose=cclock", 180:"vflip,hflip"}[angle])
    return filters


def _review_hardware(decode, vf, meta, fps):
    """Use the same presentation timestamps and cadence as the software proxy."""
    args = [*decode, "-xerror"]
    filters = vf.copy()
    pixel = "yuv420p"
    scale = re.fullmatch(r"scale=(\d+):(\d+):flags=fast_bilinear", filters[1])
    if (scale and filters[2] == "format=yuv420p" and "-hwaccel" in decode and meta["pixFmt"] == "yuv420p"
            and meta["transfer"] == meta["matrix"] == meta["primaries"] == "bt709"):
        # Download only the small NV12 frames. Preserve the CPU path for
        # HDR tone mapping, non-709 or unlabelled content and 10-bit sources.
        width, height = scale.groups()
        args += ["-hwaccel_output_format", "videotoolbox_vld"]
        filters[1:3] = [f"scale_vt=w={width}:h={height}", "hwdownload", "format=nv12"]
        pixel = "nv12"
    return args, filters, ["-c:v", "h264_videotoolbox", "-allow_sw", "0", "-b:v",
                           "1200k" if fps >= 10 else "750k", "-bf", "0", "-pix_fmt", pixel]


def proxy(path, out, fast=False, hardware=False):
    """Atomically create an H.264/AAC review movie. Hardware is optional for imports."""
    path, out = Path(path).resolve(strict=True), Path(out).absolute()
    if out.is_symlink() or out.resolve() == path or (out.exists() and path.samefile(out)):
        raise ValueError("代理位置与原片相同")
    source = path.stat()
    out.parent.mkdir(parents=True, exist_ok=True)
    meta = probe(path)
    image = meta["kind"] == "image"
    sony = meta["brand"] == "XAVC" and meta["codec"] == "h264"
    sparse = fast and sony and meta["duration"] > 1
    fps = 2 if sparse else 6 if fast else 10 if meta["duration"] > 120 else 12
    decode = [FFMPEG, "-nostdin", "-y", *_GUARD, "-threads", "4", "-filter_threads", "2"]
    if not image:
        decode += ["-noautorotate", "-display_rotation", "0"]
    if sparse:
        decode += ["-discard:v", "nokey", "-skip_frame", "nokey"]
    elif sony and meta["fps"] >= 48:
        # 59.94 fps XAVC Long GOP keeps ~20 reference frames/s with their real PTS.
        decode += ["-skip_frame", "noref", "-skip_loop_filter", "all"]
    elif (sys.platform == "darwin" and not image and meta["codec"] in {"hevc", "h264"}
          and meta["pixFmt"] in {"yuv420p", "yuv420p10le"}
          and max(meta["width"], meta["height"]) >= 1080
          and os.environ.get("ATLAS_SOFTWARE") != "1"):
        # FFmpeg falls back to software when a headless session cannot start VT.
        decode += ["-hwaccel", "videotoolbox"]
    vf = _convert(meta, 480 if fast else 640)
    if image:
        vf += ["trim=end_frame=1", "tpad=stop_mode=clone:stop_duration=3", "fps=6"]
    else:
        vf = [f"fps={fps}:start_time=0:round=near", *vf,
              "tpad=stop_mode=clone:stop_duration=" + ("2.5" if sparse else "0.15")]
    software = ["-c:v", "libx264", "-threads:v", "2", "-crf", "19",
                "-preset", "veryfast", "-pix_fmt", "yuv420p"]
    plans = []
    if hardware and sys.platform == "darwin" and not image and os.environ.get("ATLAS_SOFTWARE") != "1":
        plans.append(_review_hardware(decode, vf, meta, fps))
    plans.append((decode, vf, software))
    if "-hwaccel" in decode:
        plans.append((decode[:-2], vf, software))
    hdr = meta["transfer"] in {"smpte2084", "arib-std-b67"}
    bt709 = hdr or meta["transfer"] == meta["matrix"] == meta["primaries"] == "bt709"
    target_frames = max(1, math.ceil(meta["duration"] * fps - 1e-5))
    with tempfile.TemporaryDirectory(dir=out.parent) as work:
        for i, (inputs, filters, encoder) in enumerate(plans):
            tmp = Path(work) / ("clip%d.mp4" % i)
            length = str(meta["duration"])
            audio_trim = []
            if encoder is not software:
                # A partial final frame is still visible in the software proxy.
                # VT may round it away, so trim video and audio independently.
                filters = [*filters, f"trim=end_frame={target_frames}"]
                if meta["hasAudio"]:
                    audio_trim = ["-af", "atrim=duration="+length]
                length = f"{target_frames/fps:.9f}"
            command = [*inputs, "-i", str(path), "-map", f"0:{meta['index']}", "-map", "0:a:0?",
                       "-vf", ",".join(filters), *audio_trim, "-t", length, "-map_metadata", "-1",
                       "-map_chapters", "-1", *encoder, "-g", str(fps),
                       "-c:a", "aac", "-ac", "2", "-b:a", "96k", "-movflags", "+faststart"]
            if hdr:
                command += ["-colorspace", "bt709", "-color_trc", "bt709", "-color_primaries", "bt709"]
            try:
                _run([*command, str(tmp)], max(90, meta["duration"] * 24))
                preview = probe(tmp)
                if abs(preview["duration"] - meta["duration"]) > max(0.15, 1 / fps):
                    raise ValueError("代理未覆盖原片完整时长")
                if encoder is not software:
                    edge = 480 if fast else 640
                    scale = min(1, edge / max(meta["width"], meta["height"]))
                    if (preview["codec"] != "h264" or preview["pixFmt"] != "yuv420p"
                            or abs(preview["fps"] - fps) > .001 or preview["rotation"]
                            or abs(preview["duration"] - target_frames/fps) > .001
                            or preview["hasAudio"] != meta["hasAudio"]
                            or any(preview[k] != max(2, round(meta[k]*scale/2)*2) for k in ("width", "height"))
                            or (bt709 and any(preview[k] != "bt709" for k in ("transfer", "matrix", "primaries")))):
                        raise ValueError("硬件代理的画面或音轨不符合要求")
                break
            except (ValueError, RuntimeError, subprocess.TimeoutExpired):
                if i + 1 < len(plans):
                    continue
                if sparse:
                    return proxy(path, out, fast=False, hardware=hardware)
                raise
        final = path.stat()
        if (source.st_size, source.st_mtime_ns, source.st_ino, source.st_dev, source.st_ctime_ns) != (
                final.st_size, final.st_mtime_ns, final.st_ino, final.st_dev, final.st_ctime_ns):
            raise ValueError("原片在生成代理时已更改")
        os.replace(tmp, out)
    return str(out)


# The row order belongs to the packaged ViT-B/32 text embeddings, not a vocabulary
# inferred from the file path. The empty string is the model's rejection class.
_GROUPS = {
    "place": "白底 黑底 纯色棚拍 桌面 居家 办公室 车内 城市街道 自然户外 海边 商场 工厂 虚拟背景 户外骑行".split(),
    "shot": "大特写 特写 近景 中景 全景 远景".split(),
    "subject": ["手机", "手机壳", "镜头膜", "双机", "摄像头", "钢化膜", "充电", "包装", "人物", "骑行", ""],
    "action": ["手持展示", "手部操作", "口播出镜", "开箱", "水滴", ""],
    "angle": ["俯拍", "仰拍", ""],
}
_clip_lock = threading.Lock()
_clip_users = 0
_voice_lock = threading.Lock()


@lru_cache(maxsize=1)
def _clip():
    import numpy as np
    import onnxruntime as ort
    ort.disable_telemetry_events()
    cfg = ort.SessionOptions()
    cfg.intra_op_num_threads = min(4, max(1, int(os.environ.get("ATLAS_THREADS","3"))))
    cfg.inter_op_num_threads = 1
    cfg.add_session_config_entry("session.intra_op.allow_spinning", "0")
    cfg.log_severity_level = 3
    model = ort.InferenceSession(str(RUNTIME / "clip/vision.onnx"), cfg,
                                 providers=["CPUExecutionProvider"])
    with np.load(RUNTIME / "clip/labels.npz", allow_pickle=False) as f:
        labels = f["vectors"].astype("float32")
        if labels.shape != (sum(map(len, _GROUPS.values())), 512):
            raise ValueError("本地 CLIP 分类词汇不匹配")
    return model, labels


@contextlib.contextmanager
def _clip_session():
    """Share one ONNX session across all frames, including overlapping requests."""
    global _clip_users
    with _models.activity(_models.IMAGE):
        with _clip_lock:
            _clip_users += 1
        try:
            yield
        finally:
            with _clip_lock:
                _clip_users -= 1
                if not _clip_users:
                    _clip.cache_clear()


def _encode(bgr):
    import cv2
    import numpy as np
    rgb = cv2.resize(bgr, (224, 224), interpolation=cv2.INTER_CUBIC)[:, :, ::-1]
    pixels = rgb.astype(np.float32) / 255
    pixels -= np.array([0.48145466, 0.4578275, 0.40821073], dtype=np.float32)
    pixels /= np.array([0.26862954, 0.26130258, 0.27577711], dtype=np.float32)
    with _clip_lock:
        model, _ = _clip()
        vec = model.run(["image_embeds"], {"pixel_values": pixels.transpose(2, 0, 1)[None]})[0].reshape(-1)
    norm = np.linalg.norm(vec)
    if norm < 1e-8 or not np.isfinite(norm):
        raise ValueError("无法计算图像特征")
    return [round(float(v), 6) for v in vec/norm]


def _read_image(path):
    import cv2
    import numpy as np
    source = Path(path).resolve(strict=True)
    img = cv2.imread(str(source), cv2.IMREAD_COLOR)
    if img is None:
        if sys.platform == "darwin" and source.suffix.lower() in {".heic", ".heif", ".avif"}:
            with tempfile.TemporaryDirectory() as work:
                target = Path(work) / "shot.jpg"
                _run(["/usr/bin/sips", "-s", "format", "jpeg", str(source), "--out", str(target)], 30)
                img = cv2.imread(str(target))
        else:
            payload = _run([FFMPEG, "-nostdin", *_GUARD, "-i", str(source), "-frames:v", "1",
                            "-f", "image2pipe", "-c:v", "mjpeg", "pipe:1"], 30)
            img = cv2.imdecode(np.frombuffer(payload, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError("无法解码图片")
    return img


def embed(image_path):
    """Return the same normalized 512-dimensional descriptor used by analyze()."""
    frame = _read_image(image_path)
    with _clip_session():
        return _encode(frame)


def _classify(vectors):
    """Aggregate per-frame scores. Relative CLIP weights are not probabilities."""
    import numpy as np
    if not vectors:
        return {}
    with _clip_lock:
        targets = _clip()[1].T
    similarity = np.asarray(vectors, dtype=np.float32) @ targets
    labels = {}
    offset = 0
    for group, names in _GROUPS.items():
        scores = similarity[:, offset:offset + len(names)]
        offset += len(names)
        weights = np.exp((scores - scores.max(axis=1, keepdims=True))*90)
        support = (weights / weights.sum(axis=1, keepdims=True)).mean(axis=0)
        choice = int(support.argmax())
        threshold = {"place": .29, "shot": .24, "subject": .43, "action": .52, "angle": .69}[group]
        if support[choice] >= threshold and names[choice]:
            labels[group] = names[choice]
    return labels


def _voice_segments(source, language="auto"):
    """Silero first, then multilingual Whisper on speech-bearing blocks only."""
    import _pywhispercpp as whisper
    import numpy as np
    root = RUNTIME / "voice"
    try:
        import model_hub
        weights = model_hub.active_whisper_path()
    except Exception:
        weights = root / "ggml-base-q8_0.bin"
    vad = root / "ggml-silero-v6.2.0.bin"
    if not (weights.is_file() and vad.is_file()):
        raise FileNotFoundError("缺少 Whisper 或人声检测模型")
    rate = 16000
    params = whisper.whisper_full_default_params(whisper.whisper_sampling_strategy.WHISPER_SAMPLING_GREEDY)
    whisper.whisper_log_set(lambda *_: None)
    from studio_words import vocabulary
    hint, correct = vocabulary()
    if hint: params.initial_prompt = hint
    params.language = "zh" if language == "mixed" else language
    params.translate = False
    params.n_threads = min(4, max(1, int(os.environ.get("ATLAS_THREADS","3"))))
    params.temperature_inc = 0.
    params.no_context = True
    params.suppress_nst = True
    params.print_progress = params.print_realtime = params.print_timestamps = False
    params.vad = True
    params.vad_model_path = str(vad)
    params.token_timestamps = True
    params.max_len = 48
    params.split_on_word = True
    args = [FFMPEG, "-nostdin", *_GUARD, "-i", str(source), "-map", "0:a:0",
            "-ac", "1", "-ar", str(rate), "-f", "s16le", "pipe:1"]
    start_index = 0
    context = None
    try:
        with subprocess.Popen(args, stdout=subprocess.PIPE, stdin=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL) as decoder:
            try:
                while chunk := decoder.stdout.read(rate*2*180):
                    samples = np.frombuffer(chunk, dtype="<i2").astype(np.float32)/32768
                    offset = start_index/rate
                    start_index += len(samples)
                    if len(samples) < rate/4 or np.max(np.abs(samples)) < .001:
                        continue
                    if context is None:
                        config = whisper.whisper_context_default_params()
                        config.use_gpu = False
                        context = whisper.whisper_init_from_file_with_params(str(weights), config)
                    rows = _recognize_speech(whisper, context, params, samples, offset, language)
                    for i, row in enumerate(rows):
                        # A short name sometimes gets a caption of its own.
                        # Supply local product context without moving subtitle boundaries.
                        nearby = ""
                        if len(row["text"].split()) <= 3:
                            if i and row["start"] - rows[i-1]["end"] < 2.5:
                                nearby = rows[i-1]["text"]
                            if i+1 < len(rows) and rows[i+1]["start"] - row["end"] < 2.5:
                                nearby += " " + rows[i+1]["text"]
                        yield dict(row, text=correct(row["text"], nearby))
                if decoder.wait(timeout=12):
                    raise RuntimeError("无法提取人声音轨")
            finally:
                if decoder.poll() is None:
                    decoder.kill()
    finally:
        if context is not None:
            whisper.whisper_free(context)
        whisper.whisper_log_set(None)


def transcribe(path, language="auto"):
    """Original speech on the source timeline, with auto, zh, en or mixed decoding."""
    language = asr_language(language)
    src = Path(path).resolve(strict=True)
    streams = _run([FFPROBE, *_GUARD, "-select_streams", "a:0", "-show_entries",
                    "stream=index", "-of", "csv=p=0", "-i", str(src)], 30)
    if not streams.strip():
        return []
    with _voice_lock, _models.activity(_models.SPEECH):
        lines = list(_voice_segments(src, language))
    # Keep short model suffixes with the name if Whisper wrapped at max_len.
    merged = []
    for row in lines:
        if (merged and re.fullmatch(r'(?:Pro(?: Max)?|Max|Plus|mini|Air|Q[0-9])[.。!?]?',row['text'],re.I)
            and re.search(r'(?:iPhone\s*\d+(?: Pro)?|Ostand)$', merged[-1]['text'],re.I)
            and -.01 <= row['start'] - merged[-1]['end'] <= .12
            and row['end']-merged[-1]['start'] <= 6):
            merged[-1].update(end=row['end'],text=merged[-1]['text']+' '+row['text'])
        else:merged.append(row)
    return merged


# Motion is measured cheaply at playback cadence. CLIP, OCR and JPEG generation
# are reserved for the adaptively selected evidence frames on a second pass.
def _stream(movie, image=False, selected=None, fast=False):
    import cv2
    if image:
        frame = _read_image(movie)
        s = 960/max(frame.shape[:2])
        yield 0, 0., cv2.resize(frame, None, fx=s, fy=s, interpolation=cv2.INTER_AREA) if s < 1 else frame
        return
    cap = cv2.VideoCapture(str(movie), cv2.CAP_FFMPEG, [cv2.CAP_PROP_N_THREADS, 1])
    try:
        fps = cap.get(cv2.CAP_PROP_FPS)
        if not cap.isOpened() or not 0 < fps <= 120:
            raise RuntimeError("无法读取预览")
        step = max(1,round(fps/4)) if fast else 1
        source_index = -1
        while cap.grab():
            source_index += 1
            if source_index%step:
                continue
            index = source_index//step
            if selected is not None and index not in selected:
                continue
            ok, frame = cap.retrieve()
            if not ok:
                break
            yield index, source_index/fps, frame
    finally:
        cap.release()


def _camera(a, b):
    """Fit motion only to consistent border features to resist a moving subject."""
    import cv2
    import numpy as np
    h, w = a.shape
    edge = np.full_like(a, 255)
    edge[int(h*.22):int(h*.78), int(w*.20):int(w*.80)] = 0
    pts = cv2.goodFeaturesToTrack(a, maxCorners=80, qualityLevel=.013, minDistance=5, mask=edge)
    if pts is None or len(pts) < 7:
        return ""
    moved, ok, err = cv2.calcOpticalFlowPyrLK(a, b, pts, None, winSize=(13, 13), maxLevel=2)
    valid = (ok.ravel()==1) & (err.ravel() < 19)
    if valid.sum() < 6:
        return ""
    p, q = pts[valid, 0], moved[valid, 0]
    transform, mask = cv2.estimateAffinePartial2D(p, q, ransacReprojThreshold=1.25, maxIters=100)
    if transform is None or mask.mean() < .54:
        return ""
    support = p[mask.ravel().astype(bool)]
    if np.ptp(support[:, 0]) < w*.25 and np.ptp(support[:, 1]) < h*.25:
        return ""
    scale = math.hypot(transform[0, 0], transform[0, 1])
    theta = math.atan2(transform[1, 0], transform[0, 0])
    x, y = transform @ [w/2, h/2, 1] - [w/2, h/2]
    if abs(theta) > .025:
        return "旋转"
    if abs(scale-1) > .023:
        return "推近" if scale > 1 else "拉远"
    if math.hypot(x, y) < .008 * max(w, h):
        return "固定镜头"
    return "横移" if abs(x) >= abs(y) else "纵移"


def _scan(movie, image, duration, fast=False, cache=None):
    import cv2
    import numpy as np
    prev = hist = base = None
    base_t = 0
    trace = []
    for index, t, frame in _stream(movie, image, fast=fast):
        if t >= duration:
            break
        if not index:
            h, w = frame.shape[:2]
            size = (max(20, round(w*180/max(w,h))), max(20, round(h*180/max(w,h))))
            # Cap the short-clip cache regardless of source dimensions.
            if frame.nbytes*(math.ceil(duration*5)+1) > 84*1024*1024:
                cache = None
        if cache is not None:
            cache.append((index,t,frame))
        sample = cv2.resize(frame, size, interpolation=cv2.INTER_AREA)
        gray = cv2.cvtColor(sample, cv2.COLOR_BGR2GRAY)
        bins = cv2.calcHist([sample], [0,1,2], None, [6,6,6], [0,256]*3)
        delta, cut, pan = 0., False, ""
        if index:
            diff = cv2.absdiff(gray, prev)
            mean = float(diff.mean())
            # Emphasise a localised moving object against a stable background.
            blocks = cv2.resize(diff, (10,10), interpolation=cv2.INTER_AREA)
            delta = .42*mean + .58*float(np.partition(blocks.ravel(), -6)[-6])
            if mean > 21:
                distance = cv2.compareHist(bins, hist, cv2.HISTCMP_BHATTACHARYYA)
                cut = (distance > .39 and mean > 32) or mean > 92
            if not cut and t-base_t >= .24:
                pan = _camera(base, gray)
        if index == 0 or cut or t-base_t >= .24:
            base, base_t = gray, t
        prev, hist = gray, bins
        trace.append((round(t, 5), round(delta, 3), cut, pan))
    if not trace or (not image and trace[-1][0] < duration - .68):
        raise RuntimeError("代理缺少尾帧，请重新生成")
    return trace


def _intervals(trace, duration):
    """Partition into contiguous motion events and pauses, preserving quiet shots."""
    import numpy as np
    times = np.asarray([v[0] for v in trace])
    power = np.asarray([v[1] for v in trace])
    boundaries = [0] + [i for i,v in enumerate(trace) if i and v[2]] + [len(trace)]
    out = []
    for left, right in zip(boundaries, boundaries[1:]):
        start = float(times[left])
        end = duration if right == len(trace) else float(times[right])
        indices = [left]
        if right-left >= 4 and end-start > 1.7:
            raw = power[left:right].copy()
            raw[0] = 0
            smoothed = np.convolve(raw, [.2,.6,.2], mode="same")
            threshold = max(3.3, min(15., np.percentile(smoothed, 25)*1.8+.9))
            active = np.flatnonzero(smoothed >= threshold) + left
            if len(active):
                split = np.flatnonzero(np.diff(times[active]) > .56)+1
                for event in np.split(active, split):
                    first, last = int(event[0]), int(event[-1])
                    if first == last and power[first] < threshold*1.8:
                        continue
                    before = max(left, int(times.searchsorted(times[first]-.27)))
                    after = min(right, int(times.searchsorted(times[last]+.32)))
                    if times[before]-times[indices[-1]] >= 1.1:
                        indices.append(before)
                    if after < right and times[after]-times[indices[-1]] >= .65 and end-times[after] >= .85:
                        indices.append(after)
        indices.append(right)
        for a, b in zip(indices, indices[1:]):
            # Split long sustained motion at valleys, with a finite context even
            # when the camera never comes to rest. No source time is discarded.
            stop = duration if b == len(times) else float(times[b])
            while stop-times[a] > 7.5:
                lo = int(times.searchsorted(times[a]+3.5))
                hi = int(times.searchsorted(times[a]+6.6))
                if hi <= lo or lo <= a:
                    break
                i = lo + int(np.argmin(power[lo:hi]))
                if stop-times[i] < .8:
                    break
                out.append((a,i))
                a = i
            out.append((a,b))
    return out


def _samples(trace, intervals, duration, fast):
    """Uniform coverage plus the motion peak and both sides of each local event."""
    chosen = set()
    for a,b in intervals:
        start = trace[a][0]
        end = trace[b][0] if b < len(trace) else duration
        count = 1 if b-a == 1 else max(1 if fast else 3, math.ceil((end-start) * (1 if fast else 1.4)))
        step = (b-a)/count
        for j in range(count):
            ix = min(b-1, a + int((j+.5)*step))
            chosen.add(ix)
        peak = max(range(a,b), key=lambda i: trace[i][1])
        if not fast and trace[peak][1] > 4 and not trace[peak][2] and all(abs(trace[k][0]-trace[peak][0]) > .18
                                                             for k in range(max(a,peak-3), min(b,peak+4)) if k in chosen):
            chosen.add(peak)
    if fast and duration < 4:
        chosen.update(min(len(trace)-1, int((i+.5)*len(trace)/4)) for i in range(4))
    return chosen


def _features(frame):
    import cv2
    import numpy as np
    thumb = cv2.resize(frame, (144,144), interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(thumb, cv2.COLOR_BGR2GRAY)
    mean, spread = float(gray.mean()), float(gray.std())
    sharp = float(cv2.Laplacian(gray, cv2.CV_32F).var())
    issues = []
    if mean < 27 and float(np.percentile(gray, 90)) < 62:
        issues.append("偏暗")
    if mean > 233 and np.percentile(gray,10) > 185:
        issues.append("偏亮")
    if spread < 12:
        issues.append("低对比度")
    if sharp < 26:
        issues.append("疑似失焦")
    score = round(50 + min(30, 6*math.log1p(sharp/4)) + min(17,spread*.39)
                  - len(issues)*19 - max(0, abs(mean-125)-65)*.25)
    # 64-bit perceptual fingerprint; omit DC so exposure shifts don't dominate.
    dct = cv2.dct(cv2.resize(gray, (32,32), interpolation=cv2.INTER_AREA).astype(np.float32))
    detail = dct[:8,:8].ravel()
    phash = np.packbits(detail > np.median(detail[1:])).tobytes().hex()
    hsv = cv2.cvtColor(thumb, cv2.COLOR_BGR2HSV)
    sat = (hsv[:,:,1] > 68) & (hsv[:,:,2] > 48)
    if sat.mean() > .15:
        hue = int(np.bincount(((hsv[:,:,0][sat].astype(int)+8)//16)%11).argmax())
        color = ("红色","橙色","黄色","绿色","绿色","青色","青色","蓝色","蓝色","紫色","粉色")[hue]
    else:
        color = "黑色" if mean < 75 else "白色" if mean > 182 else "灰色"
    light = ("暗调" if mean < 85 else "亮调" if mean > 168 else "中间调")
    light += "高反差" if spread > 70 else "柔和" if spread < 37 else "均衡"
    density = cv2.Canny(gray,50,120).astype(np.float32)/255
    zones = {"上方":(slice(0,32),slice(None)), "下方":(slice(-32,None),slice(None)),
             "左侧":(slice(None),slice(0,32)), "右侧":(slice(None),slice(-32,None))}
    empty = [name for name, area in zones.items() if density[area].mean() < .034 and gray[area].std() < 35]
    blank = "、".join(empty[:2])+"有留白" if empty else "无明显留白"
    # Conservative centre crop suggestion. Both sides must have little detail and
    # nearly all edges must remain in the central 9:16 region.
    ratio = frame.shape[1]/frame.shape[0] / (9/16)
    keep = min(ratio,1/ratio)
    span = max(1, round(72*keep))
    roi = density[:,72-span:72+span] if ratio > 1 else density[72-span:72+span,:]
    safe = keep > .994 or (keep > .45 and density.sum() > 5 and roi.sum() >= .94*density.sum())
    return dict(hash=phash, quality=max(0,min(100,score)), issues=issues, color=color,
                lighting=light, blank=blank, safeCrop=bool(safe))


def _summary(trace, frames, intervals, duration, image):
    from collections import Counter
    def dominant(items, fallback):
        counts = Counter(x for x in items if x)
        return counts.most_common(1)[0][0] if counts else fallback
    shots = []
    cursor = 0
    for a,b in intervals:
        start = trace[a][0]
        end = trace[b][0] if b < len(trace) else duration
        first = cursor
        while cursor < len(frames) and frames[cursor]["t"] < end:
            cursor += 1
        subset = frames[first:cursor]
        if not subset:
            continue
        ids = [row["t"] for row in subset]
        best = max(subset,key=lambda row: row["quality"]-14*abs(row["t"]-(start+end)/2)/max(.05,end-start))
        hints = _classify([row["vector"] for row in subset if row["vector"]])
        motion = trace[a:b]
        camera = dominant((r[3] for r in motion), "机位待定")
        strength = max((r[1] for r in motion if not r[2]), default=0)
        tags = [hints[k] for k in ("subject","action") if k in hints]
        if camera == "固定镜头" and strength > 6:
            tags.append("画内运动")
        if image:
            camera = "静态图片"
        issues = Counter(v for f in subset for v in f["issues"])
        warnings = [k for k,n in issues.items() if n >= len(subset)*.5]
        if end-start < .48:
            warnings.append("短镜头")
        shot = {k: dominant((row[k] for row in subset),"") for k in ("color", "lighting", "blank")}
        shot.update(start=start, end=end, place=hints.get("place","场景待定"),
                    shot=hints.get("shot","景别待定"), movement=camera, angle=hints.get("angle","角度待定"),
                    tags=tags, quality=round(sum(row["quality"] for row in subset)/len(subset)),
                    issues=warnings, safeCrop=all(row["safeCrop"] for row in subset),
                    hash=best["hash"], hashes=[row["hash"] for row in subset],
                    peak=max(subset, key=lambda row:row["motion"])["t"],
                    evidence=[ids[0], best["t"], ids[-1]], motionScore=round(strength,2))
        shots.append(shot)
    return shots


_vision_lock = threading.Lock()


def _vision_tool():
    exe = RUNTIME/"bin/atlas-vision"
    src = ROOT/"vision.swift"
    with _vision_lock:
        if exe.is_file() and (not src.exists() or exe.stat().st_mtime >= src.stat().st_mtime):
            return exe
        with tempfile.TemporaryDirectory(dir=exe.parent) as cache:
            tmp = Path(cache)/"vision"
            _run(["/usr/bin/swiftc", "-module-cache-path", str(Path(cache)/"modules"),
                  "-O", str(src), "-o", str(tmp)], 900)
            os.replace(tmp, exe)
    return exe


@_models.activity(_models.OCR)
def _recognize(outdir, frames):
    """Run Vision in bounded batches. A partial failure never certifies a video."""
    lines, errors, inspected = [], [], 0
    try:
        tool = _vision_tool()
        for pos in range(0,len(frames),90):
            batch = frames[pos:pos+90]
            payload = json.dumps([str(outdir/row["file"]) for row in batch]).encode()
            result = subprocess.run([str(tool)], input=payload, capture_output=True,
                                    timeout=max(40, len(batch)*8))
            if result.returncode != 0:
                raise RuntimeError("本地文字检测服务不可用")
            data = json.loads(result.stdout)
            if len(data) != len(batch):
                raise RuntimeError("文字检测回传帧数不符")
            for frame, page in zip(batch,data):
                if page.get("error"):
                    errors.append(page["error"])
                    continue
                inspected += 1
                for item in page["words"]:
                    lines.append(dict(t=frame["t"], text=item["text"], box=[round(p,5) for p in item["box"]],
                                      tilt=round(item["tilt"],4), confidence=round(item["confidence"],3)))
    except Exception as error:
        errors.append(str(error))
    return lines, inspected, errors


def _source_rule(path, meta):
    import unicodedata
    name = unicodedata.normalize("NFKC", str(path.with_suffix(""))).lower()
    if re.search(r"成片|成品视频|剪辑成品|交付版|发布版|最终稿|最终版|完片|终稿|已发布|"
                 r"(?:^|[/ ._-])(?:exports?|published|renders?|final(?:[ _-]?cut)?|deliverables?|finished)(?:$|[/ ._\d-])", name):
        return "finished", "文件名或所在目录标明为成片"
    if meta["subtitleTrack"]:
        return "subtitle", "含内嵌字幕轨"
    cleaned = re.sub(r"(?:去掉|去除|不带|没有|未加|无|不含)字幕(?:版)?","",name)
    if re.search(r"(?:双语|带|有|含|硬|加|内嵌)字幕|字幕版|加字版|"
                 r"(?:^|[/ ._-])(?:hardsub(?:bed)?|subtitled|captioned|with[ _-]?(?:subtitles?|captions?))(?:$|[/ ._-])", cleaned):
        return "subtitle", "文件名或所在目录标明带字幕"
    return None


def _caption_check(lines):
    """Distinguish stationary editorial text from tilted/moving labels or dense UI."""
    from collections import Counter
    density = Counter(row["t"] for row in lines)
    candidates = []
    for row in lines:
        x,y,w,h = row["box"]
        text = row["text"].lower()
        chars = re.sub(r"[^a-z\u3400-\u9fff0-9]", "", text)
        han = len(re.findall(r"[\u3400-\u9fff]", text))
        words = len(re.findall("[a-z]+", text))
        if (chars in {"torras", "ttorras", "torra5", "torrass", "screenprotector", "iphone", "apple"}
            or len(chars) < 2 or chars.isnumeric() or abs(row["tilt"]) > .26 or row["confidence"] < .28
            or not .012 < h < .163 or w < .12 or abs(x+w/2-.5) > .235 or y < .012 or y+h > .99):
            continue
        if density[row["t"]] >= 7 and w < .48:
            continue
        zone = y+h/2 > .62 or y+h/2 < .34
        centered = abs(x+w/2-.5) < .105
        phrase = han >= 4 or words >= 3 or (words>=2 and len(chars) >= 9) or len(chars) >= 14
        possible = han >= 2 or words >= 2 or len(chars) >= 7
        strong = phrase and w >= (.225 if zone else .33) and (centered or w >= .42)
        if not (strong or (possible and centered and w >= .145)):
            continue
        row["captionCandidate"] = True
        row["captionStrength"] = "strong" if strong else "weak"
        for past in reversed(candidates):
            if row["t"]-past["t"] > 3.5:
                break
            if row["t"]-past["t"] < .14:
                continue
            xx,yy,ww,hh = past["box"]
            same_band = abs(y+h/2-yy-hh/2) <= max(.009, .34*h)
            same_alignment = abs(x+w/2-xx-ww/2) <= .054 and abs(h-hh)<max(h*.45,.011)
            if not (same_band and same_alignment):
                continue
            changing = text != past["text"].lower() and abs(w-ww) > .04
            if (changing and (strong or past["captionStrength"]=="strong" or (zone and w>.21))
                or (strong and past["captionStrength"]=="strong" and abs(y-yy) <= .007
                    and abs(x-xx) <= .026 and row["t"]-past["t"] > .4)):
                return "subtitle", f"{past['t']:.2f}–{row['t']:.2f} 秒多帧出现同位置字幕"
        candidates.append(row)
    suspicious = next((r for r in candidates if r["captionStrength"]=="strong"),None)
    if suspicious:
        return "uncertain", f"{suspicious['t']:.2f} 秒可能有画面字幕，需核对文字框"
    return None


def _save_frame(outdir, name, bgr):
    import cv2
    ok, payload = cv2.imencode(".jpg", bgr, [cv2.IMWRITE_JPEG_QUALITY,92])
    if not ok:
        raise RuntimeError("证据帧编码失败")
    with tempfile.NamedTemporaryFile(dir=outdir, prefix=".frame-", delete=False) as f:
        f.write(payload.tobytes())
    os.replace(f.name, outdir/name)


def analyze(path, outdir, fast=False, *, defer_voice=False, adaptive=False):
    """Return source metadata, eligibility, timed evidence and local shot candidates.

    OCR text and speech are returned on their own timelines and are never used as
    visual action labels. The caller must enforce status == 'clean' for selection.
    """
    import cv2
    cv2.setNumThreads(1)
    began = time.monotonic()
    source = Path(path).resolve(strict=True)
    target = Path(outdir).resolve()
    target.mkdir(parents=True, exist_ok=True)
    seed = source.stat()
    image = source.suffix.lower() in IMAGES
    if image and source.suffix.lower() in {".heic", ".heif", ".avif"} and sys.platform == "darwin":
        converted = target/"still.jpg"
        _run(["/usr/bin/sips", "-s", "format", "jpeg", str(source), "--out", str(converted)], 45)
        movie = converted
    else:
        movie = source
    meta = probe(movie)
    warnings = []
    duration = meta["duration"]
    if image:
        # A three-second still proxy keeps preview and visual indexing identical
        # for photos and videos. Analysis itself uses the higher resolution photo.
        preview_file = target/"proxy.mp4"
        proxy(movie,preview_file,fast=False)
        meta.update(proxy=preview_file.name, proxyFps=6)
    else:
        movie = target/"proxy.mp4"
        create = not movie.is_file()
        if not create:
            try:
                preview = probe(movie)
                create = (abs(preview["duration"]-duration) > max(.15,1/max(1,preview["fps"]))
                          or (not fast and preview["fps"] < 9))
            except Exception:
                create = True
        if create and os.environ.get("ATLAS_EXISTING_PROXY_ONLY")=="1":
            raise ValueError("缺少覆盖原片的代理")
        if create:
            proxy(source,movie,fast=fast)
        meta.update(proxy="proxy.mp4", proxyFps=probe(movie)["fps"])
    cache = [] if fast else None
    trace = _scan(movie,image,duration,fast,cache)
    intervals = _intervals(trace,duration)
    selected = _samples(trace,intervals,duration,fast)
    anchors = selected
    if fast and not image:
        # Only genuine embeddings are indexed. Additional context thumbnails
        # deliberately carry an empty vector rather than one from a nearby frame.
        candidates = sorted(selected)
        n = min(len(candidates),4 if duration <= 18 else 5 if duration <= 30 else 6)
        anchors = {candidates[int((i+.5)*len(candidates)/n)] for i in range(n)}
    scanned = time.monotonic()
    frames = []
    sequence = cache or _stream(movie,image,selected,fast=fast)
    # Preserve the complete evidence and OCR sample set. Reuse CLIP vectors only
    # for byte-identical still frames, never approximate nearby movement.
    last_pixels = last_vector = None
    reused = 0
    with _clip_session():
        for index,t,frame in sequence:
            if index not in selected:
                continue
            name = "f%09d.jpg" % round(t*1000)
            if (target/name).resolve() == source:
                raise ValueError("缓存路径与原图重合")
            _save_frame(target,name,frame)
            vec = []
            if index in anchors:
                if adaptive and last_pixels is not None and cv2.norm(frame,last_pixels,cv2.NORM_INF)==0:
                    vec=last_vector
                    reused+=1
                else:
                    vec=_encode(frame)
                    if adaptive:last_pixels,last_vector=frame.copy(),vec
            frames.append(dict(t=trace[index][0], file=name, motion=trace[index][1],
                               vector=vec, **_features(frame)))
        if cache:
            cache.clear()
        if len(frames) != len(selected):
            raise RuntimeError("证据帧未全部解码")
        shots = _summary(trace,frames,intervals,duration,image)
    embedded = time.monotonic()
    ocr,checked,errors = _recognize(target,[f for f in frames if f["vector"]])
    read = time.monotonic()
    if errors:
        warnings.append("文字识别不完整 " + str(errors[0])[:150])
    policy = _source_rule(source,meta) or _caption_check(ocr)
    if policy is None and (errors or not checked):
        policy = ("uncertain","无法完整检查画面文字，请人工复核")
    if policy is None and fast and meta.get("proxyFps",12) < 4:
        policy = ("uncertain","当前仅抽查稀疏关键帧，请完成连续分析或人工复核")
    if policy is None:
        policy = ("clean",f"已检查 {checked} 帧，未发现成片标识或字幕")
    transcript = []
    voice_status, voice_reason = "no_audio", "没有音轨"
    if meta["hasAudio"] and policy[0] in {"subtitle","finished"}:
        voice_status, voice_reason = "excluded", "已隔离，未转写"
    elif meta["hasAudio"] and (fast or defer_voice):
        voice_status, voice_reason = "deferred", "快速分析未转写，深度分析可补充语音时间轴"
    elif meta["hasAudio"]:
        try:
            transcript = transcribe(movie)
            voice_status, voice_reason = ("ready", "已完成本机转写") if transcript else ("silent", "未检出清晰语音")
        except Exception as error:
            voice_status, voice_reason = "failed", "本机转写失败"
            warnings.append("音轨转写失败 " + str(error)[:150])
    final = source.stat()
    if (seed.st_size,seed.st_mtime_ns,seed.st_ino) != (final.st_size,final.st_mtime_ns,final.st_ino):
        raise RuntimeError("分析时原素材已变更，请重新入库")
    return dict(**meta,status=policy[0],reason=policy[1],ocr=ocr,ocrFrames=checked,reusedFrames=reused,
                transcript=transcript,frames=frames,shots=shots,warnings=warnings,
                voiceStatus=voice_status, voiceReason=voice_reason,
                timings=dict(scan=round(scanned-began,2),clip=round(embedded-scanned,2),
                             ocr=round(read-embedded,2),voice=round(time.monotonic()-read,2)),
                scanFrames=len(trace),fast=bool(fast),version="atlas-1.0",
                cuts=[r[0] for r in trace if r[2]])
