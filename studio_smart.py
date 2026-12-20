"""Read-only editing suggestions for ShotAtlas.

The caller validates the input media, converts suggestions into a *preview*
and asks for confirmation. Only intent() parses commands. Labels, transcripts,
filenames, caption text and drawing directions never enter the command parser.
Times are seconds on the source or the timeline, always half-open intervals.
"""
from __future__ import annotations

from collections import Counter
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path
import json
import math
import re
import unicodedata

import director
import retrieval as rt
import storage as db
import timeline
import engine
import studio_words
import numpy as np

# The templates specify pictures, never product claims or scripted customer speech.
_TEMPLATES = {
    "痛点开场型": (2.2, "户外 屏幕反光|手指印痕|展示产品包装|贴膜|取框|撕膜|双机反光对比|手持展示包装"),
    "产品测评型": (3.0, "包装展示|开盒|产品细节特写|套上安装框|贴膜|排气|滴水|屏幕刮擦|双机反光对比|手持包装"),
    "前后对比型": (2.5, "双机屏幕对比|户外反光|黑屏指印|贴膜|撕膜|手指滑动屏幕|双机反光对比|产品包装"),
    "暴力测试型": (1.7, "手机跌落|手持手机|屏幕特写|用钥匙刮擦屏幕|屏幕刮擦|滴水|亮屏滑动|产品包装"),
    "产品种草型": (2.7, "户外手持手机|产品包装|开箱|产品细节特写|车内手持手机|展开支架|户外滑动屏幕|产品包装"),
    "口播带货型": (2.8, "户外反光|双机对比|包装展示|贴膜|取框|撕膜|滴水|手持手机转动|产品包装"),
    "纯音乐快剪型": (1.2, "包装展示|开盒|取框|撕膜|滴水|滑动屏幕|翻转手机|户外手持|车内手持|双机对比|包装展示"),
}
AUDIO = engine.AUDIO
MODES = {"similar", "scene", "action", "sku", "shot", "angle", "layout", "week", "unused"}
PACE = {"fast": .72, "normal": 1., "slow": 1.35, "快": .72, "中": 1., "慢": 1.35}
MAX_ROWS = 350
EPS = 1e-6


def templates():
    return [dict(name=k, shots=shots.split("|"), avg=avg) for k, (avg, shots) in _TEMPLATES.items()]


def _number(value, low=0., high=86400.):
    if isinstance(value, bool):
        raise ValueError("时间或剪辑参数需要数字")
    try:
        n = float(value)
    except (ValueError, TypeError, OverflowError):
        raise ValueError("时间或剪辑参数需要数字") from None
    if not math.isfinite(n) or not low <= n <= high:
        raise ValueError(f"时间或剪辑参数需在 {low:g} 到 {high:g} 之间")
    return n


def _range(start, end):
    start, end = _number(start), _number(end)
    if end - start < .001 - EPS:
        raise ValueError("时间段过短或起止顺序错误")
    return dict(start=round(start, 6), duration=round(end-start, 6))


def _count(rows):
    if not rows:
        raise ValueError("没有可用于剪辑的分句")
    if len(rows) > MAX_ROWS:
        raise ValueError(f"一次最多 {MAX_ROWS} 句，请按章节分开处理")
    return rows


_TIMESTAMP = r"(\d{1,2}):([0-5]\d):([0-5]\d)[,.](\d{1,3})"
_SRT_LINE = re.compile(r"^\s*" + _TIMESTAMP + r"\s*-->\s*" + _TIMESTAMP + r"(?:[ \t]+.*)?$")


def parse_srt(text):
    """Read bilingual SRT. Reject malformed blocks instead of dropping cues."""
    def at(t):
        h, m, s, ms = t
        return int(h)*3600 + int(m)*60 + int(s) + int(ms.ljust(3, "0"))/1000

    rows = []
    for i, block in enumerate(re.split(r"\n[ \t]*\n+", text.replace("\r\n", "\n").replace("\r", "\n").strip("\ufeff \t\n")), 1):
        parts = block.strip().splitlines()
        if parts and parts[0].strip().isdigit():
            parts.pop(0)
        m = _SRT_LINE.match(parts[0]) if parts else None
        body = "\n".join(parts[1:]).strip()
        if not m or not body or "-->" in body:
            raise ValueError(f"第 {i} 个 SRT 时间段格式异常，请检查时间码、字幕和空行")
        words = re.sub(r"</?(?:i|b|u|font)(?:\s[^>]*)?>", "", body, flags=re.I).strip()
        if not words:
            raise ValueError(f"第 {i} 个 SRT 字幕为空")
        t = m.groups()
        query = next((s for s in words.splitlines() if re.search("[一-龥]", s)), words)
        rows.append(dict(**_range(at(t[:4]), at(t[4:])), text=words, line=words,
                         query=query, measured=True, timing="srt"))
    return sorted(_count(rows), key=lambda x: x["start"])


_DIRECTION = re.compile(r"(?:画面要求|镜头要求|画面|配镜|分镜|镜头|(?<![a-z])(?:visuals?|b[- ]?roll|shot))\s*[:：]\s*", re.I)
_END = re.compile(r"""(?:[。！？!?；;]+|[.]+(?=["'”’」』）)\s\u3400-\u9fff]|$))["'”’」』）)]*""")
_ABBREV = re.compile(r"(?<![a-z])(?:mr|mrs|ms|dr|prof|e\.g|i\.e|vs|etc|(?:[a-z]\.)+[a-z])\.$", re.I)


def _sentences(block):
    """Keep punctuation, decimals and mixed-script text in the original language."""
    start = 0
    for match in _END.finditer(block):
        end = match.end()
        if match[0] == "." and _ABBREV.search(block[max(start, end-12):end]):
            continue
        part = block[start:end].strip()
        if part:
            yield part
        start = end
    if block[start:].strip():
        yield block[start:].strip()


def _script(text):
    result = []
    for block in text.splitlines():
        # A direction on its own line can accompany the preceding narration.
        for part in _sentences(block):
            part = re.sub(r"^(?:\d{1,3}(?:\.(?!\d)|[、)])\s*|(?:口播|旁白|文案|台词|voice[- ]?over|vo|narration)\s*[:：])", "", part, flags=re.I).strip()
            if not part:
                continue
            direction = _DIRECTION.search(part)
            if direction:
                voice = part[:direction.start()].rstrip(" ，,、（(【[")
                query = part[direction.end():].rstrip(" 。！？!?；;】]）)")
                if not query:
                    raise ValueError("请在画面要求后填写镜头描述")
                if not voice and result and not result[-1]["directed"]:
                    result[-1].update(query=query, directed=True, line=result[-1]["line"] + " " + part)
                    continue
            else:
                voice = part
                query = voice.strip(" 。！？!?；;")
            if query:
                result.append(dict(line=part, text=voice, query=query, directed=bool(direction)))
    return _count(result)


def _talktime(row):
    s = row.get("text") or row.get("query") or ""
    return max(.8, len(re.findall("[\u3400-\u9fff]", s))/4.6 + len(re.findall(r"[a-zA-Z0-9]+", s))/2.7)


def _speechpath(path):
    src = Path(path).expanduser().resolve(strict=True)
    if not src.is_file() or src.suffix.lower() not in AUDIO | db.VIDEO | {".srt"}:
        raise ValueError("仅支持本地音频、口播视频和 SRT 文件")
    return src


@lru_cache(maxsize=3)
def _whisper(path, stamp, language="auto", vocabulary=""):
    # In-memory only. Do not write user narration to the catalogue.
    spans = engine.transcribe(path, language=language)
    if db.ident(path) != stamp:
        raise ValueError("转写期间配音文件发生变化，请重新选择")
    return spans


def _duration(path):
    raw = engine._run([engine.FFPROBE, *engine._GUARD, "-select_streams", "a:0",
                       "-show_entries", "format=duration:stream=duration,index",
                       "-of", "json", "-i", str(path)], 30)
    obj = json.loads(raw)
    if not obj.get("streams"):
        raise ValueError("文件没有可用音轨")
    return _number(engine._positive(obj["streams"][0].get("duration"), obj.get("format", {}).get("duration")), .01)


def _speech_rows(path, language="auto"):
    length = _duration(path)
    out = []
    for span in _whisper(path, db.ident(path), language, studio_words.version()):
        text = str(span["text"]).strip()
        a, b = max(0., span["start"]), min(length, span["end"])
        if not text or b <= a + .001:
            continue
        # ASR is data. Do not interpret spoken prefixes or numbered text as
        # editing directions. Preserve gaps and never cross measured boundaries.
        parts = list(_sentences(text))
        if len(parts) <= 1 or (b-a) < .08*len(parts):
            out.append(dict(**_range(a, b), line=text, text=text, query=text, measured=True, timing="whisper"))
            continue
        segments = [dict(line=s, text=s, query=s) for s in parts]
        _distribute(segments, a, b, list(map(_talktime, segments)))
        for segment in segments:
            segment["timing"] = "interpolated"
        out.extend(segments)
    if not out:
        raise ValueError("Whisper 未检测到清晰人声，请确认音轨，或导入 SRT")
    return _count(out), length


def _normalized(text):
    return re.sub(r"[^a-z0-9\u3400-\u9fff]", "", unicodedata.normalize("NFKC", text).casefold())


def _distribute(rows, start, end, weights):
    if not rows:
        return
    weight = sum(weights)
    if end-start < len(rows)*.05 or weight <= 0:
        raise ValueError("音轨中没有足够的时间插入未对齐句子，请提供对应录音或 SRT")
    a = start
    for r, w in zip(rows, weights):
        b = a + (end-start)*w/weight
        r.update(**_range(a, b), measured=False, timing="estimated")
        a = b


def _align(rows, speech, duration, warnings):
    """Lock trustworthy speech anchors, interpolate unmatched runs only between anchors.

    Whisper gives measured segment boundaries. Within those segments, character
    positions are interpolated. Never label a low-coverage text line as measured.
    """
    heard, times = [], []
    for seg in speech:
        word = _normalized(seg["text"])
        for j, ch in enumerate(word):
            heard.append(ch)
            times.append((seg["start"]+seg["duration"]*j/len(word),
                          seg["start"]+seg["duration"]*(j+1)/len(word),
                          j == 0 and seg.get("measured", True),
                          j+1 == len(word) and seg.get("measured", True)))
    words = [_normalized(x["text"]) for x in rows]
    if not heard or not any(words):
        raise ValueError("请提供可与录音对齐的口播原文，或只用音轨自动转写")
    if max(sum(map(len, words)), len(heard)) > 12000:
        raise ValueError("本次对齐超过 12000 字，请按章节分段")
    matching = SequenceMatcher(None, "".join(words), "".join(heard), autojunk=False)
    pairs = {a+i: times[b+i] for a, b, n in matching.get_matching_blocks() for i in range(n)}
    idx = cursor = 0
    position = 0.
    for i, (row, word) in enumerate(zip(rows, words)):
        pts = [pairs[k] for k in range(idx, idx+len(word)) if k in pairs]
        idx += len(word)
        if not pts or len(pts) < len(word)*.5:
            continue
        a, b = max(position, pts[0][0]), min(duration, pts[-1][1])
        if b-a < .05:
            continue
        if cursor < i:
            _distribute(rows[cursor:i], position, a, list(map(_talktime, rows[cursor:i])))
        measured = pts[0][2] and pts[-1][3]
        row.update(**_range(a, b), measured=measured, timing="aligned" if measured else "interpolated",
                   coverage=round(len(pts)/len(word), 3))
        cursor, position = i+1, b
    if cursor == 0:
        raise ValueError("口播原文与本地转写无法可靠对齐，请选择对应音轨、SRT 或清空文案后自动识别")
    _distribute(rows[cursor:], position, duration, list(map(_talktime, rows[cursor:])))
    warnings.append("按 Whisper 语音区间对齐，区间内的字位和句界为插值，请听音核对")
    if any(x["timing"] == "estimated" for x in rows):
        warnings.append("部分分句未能对齐，已在相邻语音之间估时")


def _storyboard(name, duration, average, beats):
    shots = _TEMPLATES[name][1].split("|")
    n = max(1, round(duration/average))
    if n > MAX_ROWS:
        raise ValueError("镜头数量过多，请增加平均时长")
    edges = [0.]
    for i in range(1, n):
        target = duration*i/n
        nearest = min(beats, key=lambda v: abs(v-target)) if beats else target
        if abs(nearest-target) > .42*duration/n:
            nearest = target
        edges.append(nearest)
    edges.append(duration)
    rows = []
    for i in range(n):
        shot = shots[round(i*(len(shots)-1)/max(1, n-1))] if n <= len(shots) else (
            shots[-1] if i == n-1 else shots[i % (len(shots)-1)])
        rows.append(dict(**_range(edges[i], edges[i+1]), line=shot, query=shot, text="",
                         measured=False, timing="beats" if beats else "template"))
    return rows


def _prepare(p, warnings):
    language = p.get("language", "auto")
    if language not in ("auto", "zh", "en", "mixed"):
        raise ValueError("口播识别语言请选择自动、中文、英文或中英混合")
    name = str(p.get("template") or "")
    if name and name not in _TEMPLATES:
        raise ValueError("未知剪辑模板")
    pace = str(p.get("pace") or "normal")
    if pace not in PACE:
        raise ValueError("节奏请使用 fast、normal 或 slow")
    mean = _number(p.get("avg") or (_TEMPLATES[name][0] if name else 2.5), .25, 120)
    average = mean * PACE[pace]
    duration = _number(p.get("duration") or 0)
    if p.get("rows"):
        result = []
        for r in p["rows"]:
            start = _number(r["start"])
            result.append(dict(**_range(start, start+_number(r["duration"], .001)),
                               line=str(r.get("line") or r.get("text") or r.get("query") or ""),
                               text=str(r.get("text") or ""),
                               query=str(r.get("query") or r.get("line") or r.get("text") or ""),
                               measured=bool(r.get("measured")), timing=r.get("timing", "manual"),
                               locked=bool(r.get("locked")), manual=bool(r.get("manual")),
                               selected=r.get("selected")))
        return _count(result), 0.
    path = _speechpath(p["path"]) if p.get("path") else None
    text = str(p.get("script") or "").strip()
    srt = str(p.get("srt") or "")
    if path and path.suffix.lower() == ".srt":
        if path.stat().st_size > 2*1024*1024:
            raise ValueError("SRT 文件过大")
        buffer = path.read_bytes()
        try:
            srt = buffer.decode("utf-16" if buffer.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig")
        except UnicodeDecodeError:
            srt = buffer.decode("gb18030")
        path = None
    if not srt and "-->" in text:
        srt, text = text, ""
    if max(len(text), len(srt)) > 200000:
        raise ValueError("请将脚本或字幕分段处理")
    audio_length = 0.
    if srt:
        rows = parse_srt(srt)
        if path:
            audio_length = _duration(path)
            if abs(rows[-1]["start"]+rows[-1]["duration"]-audio_length) > .5:
                warnings.append("字幕结束时间与音轨长度相差超过 0.5 秒，保留 SRT 时间码")
        if text:
            guide = _script(text)
            if len(guide) != len(rows):
                raise ValueError("分镜条数和 SRT 字幕条数不同，无法逐句对应")
            for row, cue in zip(rows, guide):
                row.update(query=cue["query"], line=cue["line"])
    elif path and name != "纯音乐快剪型":
        speech, audio_length = _speech_rows(path, language)
        if text:
            rows = _script(text)
            _align(rows, speech, audio_length, warnings)
        else:
            rows = speech
            if any(row["timing"] == "interpolated" for row in rows):
                warnings.append("同一语音段内有多句话，段内句界按中英文长度估算，保留整段起止时间，请听音核对")
    elif text:
        rows = _script(text)
        weights = list(map(_talktime, rows))
        span = duration or (len(rows)*average if p.get("avg") else sum(weights)*PACE[pace])
        _distribute(rows, 0., span, weights)
        warnings.append("没有实测时间码，口播时长由文案估算")
    elif name:
        if path:
            audio_length = _duration(path)
        length = duration or audio_length or 30.
        beat_input = p.get("beats")
        if path and name == "纯音乐快剪型" and not beat_input:
            from studio_render import analyze_audio
            beat_input = analyze_audio(path)["beats"]
        beats = sorted(set(_number(b) for b in (beat_input or [])))
        rows = _storyboard(name, length, average, beats)
        if name == "纯音乐快剪型" and not beats:
            warnings.append("没有节拍时点，按平均镜头时长安排快剪")
        return rows, audio_length
    else:
        raise ValueError("请输入口播、SRT、配音，或选择剪辑模板")
    if duration and (srt or audio_length) and abs(duration-max(audio_length, rows[-1]["start"]+rows[-1]["duration"])) > .05:
        warnings.append("口播或字幕时长与预设不同，保留实测时间，不拉伸音轨")
    if name:
        # Explicit visual directions and action evidence always supersede the template.
        stages = _TEMPLATES[name][1].split("|")
        for i, row in enumerate(rows):
            q = _query(row["query"])
            if not row.get("directed") and not director._event(q) and not any(rt.parse(q, [])):
                row["query"] = stages[round(i*(len(stages)-1)/max(1, len(rows)-1))]
                row["templateHint"] = True
    return rows, audio_length

# Eligibility is deliberately a separate step from semantic scoring. The same
# gate as final export handles clean status, excluded spans and live file identity.
@lru_cache(maxsize=192)
def _digest(path, stamp):
    value = db.sha256(path)
    if db.ident(path) != stamp:
        raise ValueError("原片内容已变化")
    return value


def _eligible(x):
    return bool(x and x.get("kind", "视频") == "视频" and not x.get("exclude")
                and x.get("status", "clean") == "clean"
                and not {"weak", "conflict"}.intersection(x.get("_queues", ()))
                and not x.get("_conflict") and x.get("quality", 0) >= 55
                and x["end"]-x["start"] >= .49
                and x.get("action") and not re.search("待确认|待复核|未知|^无动作", x["action"])
                and any(x["start"] <= f["t"] < x["end"] for f in x.get("frames", [])))


def _verified(gate, card):
    try:
        src = gate.source(card["id"])
        return src["sha"] == card["sha"] == _digest(src["path"], db.ident(src["path"]))
    except (OSError, KeyError, ValueError):
        return False


def _fit(original, found, length, query, score, why=None):
    """Crop only within the indexed observation, and only with visible support."""
    left, right = original["start"], original["end"]
    a, b = found["start"], found["end"]
    full = rt.full_action(query)
    if not full:
        a, b = timeline.focus(found, query, length)
        center = next((f["t"] for f in found.get("frames", []) if f.get("url") == found.get("_peak")), (a+b)/2)
        if b-a < length:
            # director can return a narrow motion peak; use adjacent handles
            # inside the *same* approved observation, without slowing playback.
            a, b = left, right
        if b-a > length+EPS:
            a, b = rt.crop_with_evidence(original, a, b, length, center)
            a = min(max(left, a), right-length)
            b = a+length
    short = max(0., length-(b-a))
    too_long = max(0., b-a-length) if full else 0.
    if a < left-EPS or b > right+EPS or b <= a:
        return None
    review = found.get("reviewNeeded", False) or not found.get("_manual")
    clip = rt.selection(original, dict(reviewNeeded=review), round(a, 6), round(b, 6))
    frames = [f for f in clip["frames"] if a <= f["t"] < b]
    if not frames or (original.get("sku") and not clip.get("sku")):
        return None
    reason = why or found.get("reason") or found.get("action", "")
    if clip["reviewNeeded"]:
        reason += " · 待人工核对"
    if short > EPS:
        reason += f" · 还缺 {short:.3f} 秒，未变速"
    if too_long > EPS:
        reason += f" · 完整动作超出 {too_long:.3f} 秒，未截断"
    clip.update(thumb=min(frames, key=lambda f: abs(f["t"]-(a+b)/2))["url"], frames=frames,
                score=round(float(score), 4), reason=reason, indexStart=left, indexEnd=right,
                shortBy=round(short, 6), longBy=round(too_long, 6))
    return clip


def _filters(p):
    opts = {k: p[k] for k in ("sku", "place", "shot", "angle", "date", "dateFrom", "dateTo",
            "aspect", "favorite", "unused") if p.get(k)}
    opts["avoidDays"] = int(_number(p.get("avoidDays") or 0, 0, 36500))
    return opts


# Product-category and claim cues can require actual visible evidence. They
# never certify a series, an installed product, or a numeric performance claim.
_CUES = (
    (r"钢化膜|手机膜|屏幕膜", r"钢化膜|保护膜|手机膜|贴膜|屏幕膜|安装器|取框|揭膜|撕膜|透明膜|薄膜|玻璃膜|无界"),
    (r"镜头保护膜|镜头膜", r"镜头膜|镜头保护膜|镜头贴|摄像头保护膜|三孔安装卡"),
    (r"支架壳|支点壳", r"支架壳|支点壳|手机壳.{0,12}支架|支架.{0,12}手机壳|ostand"),
    (r"暴力测试|抗冲击", r"掉落|跌落|摔|砸|撞击|划痕测试|刮擦|钻头.{0,10}(?:戳|钻|敲|抵)"),
    (r"防指纹|指纹测试|指印", r"指印|指纹|指痕|手印|印痕|指尖印"),
    (r"防反光|反光对比|抗反射|防眩光", r"反光|反射|强光|倒影|眩光|光斑|倒映"),
    (r"防刮|耐刮|刮擦测试", r"划痕|刮擦|剐蹭|刮划|(?:工具|刀片|钥匙|硬币).{0,10}(?:划|刮|磨)"),
    (r"水滴测试|滴水", r"水滴|水珠|滴管|液滴|滴液|液珠|滴水|喷洒"),
    (r"特写|微距", r"特写|微距"),
)
_FRAME = r"(?:the |this |your )?(?:(?:alignment|installation|applicator|guide) )?(?:frame|tray|applicator)"
_ENGLISH = tuple((re.compile(r"\b(?:" + pattern + r")\b", re.I | re.ASCII), label)
                 for pattern, label in (
    (r"screen protectors?|tempered glass(?! (?:camera|lens))", "钢化膜"),
    (r"(?:lens|camera) protectors?", "镜头膜"),
    (r"(?:iphone|phone) cases?|case cover", "手机壳"),
    (r"(?:kick ?stand|stand|ostand) (?:phone )?cases?|case with (?:a )?(?:kick ?stand|stand)", "支架壳"),
    (r"(?:open|unfold|extend|flip up)(?:ing)? (?:the |your )?(?:kick ?stand|stand)", "展开支架"),
    (r"(?:close|closing|fold|folding|retract) (?:the |your )?(?:kick ?stand|stand)", "收起支架"),
    (r"(?:remove|removing|lift(?:ing)?(?: off)?|take off|taking off) " + _FRAME, "取框"),
    (r"(?:align|install|fit|place|position) " + _FRAME, "套上安装框"),
    (r"pull(?:ing)? (?:out )?(?:the |this )?(?:pull )?tab", "抽拉"),
    (r"peel(?:ing|ed)?(?: (?:it )?off)?|remov(?:e|ing) (?:the )?(?:protective )?(?:film|backing|layer)", "撕膜"),
    (r"(?:apply(?:ing)?|install(?:ing)?) (?:the |this |your |a )?(?:screen protector|protector|tempered glass|film)", "贴膜"),
    (r"(?:push|squeeze|smooth|remove|get rid of|press)(?: out)? (?:the |any |all )?(?:air )?bubbles?", "排气"),
    (r"(?<!water )(?:drop|fall) tests?|drop(?:ping)? (?:the |a |your )?(?:phone|iphone)", "跌落测试"),
    (r"scratch(?:es|ing|ed|proof)?", "防刮"), (r"finger ?prints?", "防指纹"),
    (r"water drop(?:let)?s?|drops? of water", "水滴"), (r"water drop tests?|drop water", "滴水"),
    (r"packag(?:ing|e)", "包装"), (r"unbox(?:ing)?|open (?:the )?(?:package|box)", "开箱"),
    (r"wip(?:e|ing) (?:the |your )?screen", "擦拭屏幕"), (r"swip(?:e|ing)", "滑动屏幕"),
    (r"outdoors?|outside", "户外"), (r"in (?:the |a )?car", "车内"),
    (r"anti ?(?:glare|reflective|reflection)", "防反光"), (r"glare|reflections?", "反光"),
    (r"compar(?:e|ing|ison)|side by side|before and after", "对比"), (r"close ?ups?|macro", "特写"),
))
_NEGATIVE = re.compile(r"\b(?:do not|don['’]t|never|avoid|exclude)\b[^,，。;；!?！？]*", re.I | re.ASCII)


def _query(s):
    # Only the search query is expanded. ASCII word boundaries also work
    # when an English product or action touches a Chinese character.
    normalized = re.sub(r"[\s\-‐‑–—]+", " ", unicodedata.normalize("NFKC", s))
    positive = _NEGATIVE.sub("", director._positive(normalized))
    negative = " ".join(_NEGATIVE.findall(normalized))
    terms = [label for pattern, label in _ENGLISH if pattern.search(positive)]
    excluded = [label for pattern, label in _ENGLISH if pattern.search(negative)]
    additions = " ".join(terms) + ("，不要" + " ".join(excluded) if excluded else "")
    return (s.strip() + ("，" + additions if additions else ""))[:400]


def _cues(query, card):
    pos = director._positive(query)
    body = director._body(card) + " " + card.get("sku", "").lower()
    return all(not re.search(a, pos) or re.search(b, body) for a, b in _CUES)


def _intersects(a, b, x, y):
    return min(b, y)-max(a, x) > EPS


def _overlap(r, c):
    return _intersects(r["start"], r["start"]+r["duration"], c["start"], c["start"]+c["duration"])


def _distinct(items):
    seen, later = set(), []
    for item in items:
        if item["sha"] in seen:
            later.append(item)
        else:
            seen.add(item["sha"])
            yield item
    yield from later


def _options(index, q, context, previous, find):
    intent = director._intent(q, tuple(context))
    _, neg, need, ban = rt.parse(q, index.products)
    # Case colour or a family badge cannot prove a requested device revision.
    device = re.search(r"(?:iphone|苹果|安卓|三星|galaxy|华为|小米)\s*\d{1,3}(?:\s*(?:pro|plus|max|ultra|air)){0,2}", q, re.I)
    if device and not any(_normalized(device[0]) in _normalized(model) for model in need):
        return []
    if re.search(r"sun\s*view[\s_-]*ar", q, re.I) and not any("sunview" in n.lower().replace(" ", "") for n in need):
        return []
    probes = director.queries(q, context)
    if neg or need or ban or intent.strict:
        probes = probes[:1]
    else:
        if re.search("暴力测试|抗冲击", q):
            probes += ["跌落", "刮擦"]
        if re.search("防反光|防眩光", q):
            probes += ["反光"]
    candidates = []
    for order, phrase in enumerate(dict.fromkeys(probes)):
        for card in find(phrase):
            if not _eligible(card) or not _cues(q, card):
                continue
            if neg & rt.terms(card) or card["sku"] in ban or (need and card["sku"] not in need):
                continue
            # Probes cannot replace explicit terms, filters, or exclusions.
            candidates.append(dict(card, _query=phrase, _order=order))
    return director.rank(q, candidates, previous, context)


def _ranked(pool, occupied, length, repeat_left, skipped):
    out = []
    seen = Counter(x["sha"] for x in occupied)
    for x in pool:
        if x["id"] in skipped:
            continue
        repeated = any((x["id"] == c["id"] or x.get("near") and x["near"] == c.get("near")
                        or x["sha"] == c["sha"] and _intersects(x["start"], x["end"], c["start"], c["end"]))
                       for c in occupied)
        if repeated and repeat_left <= 0:
            continue
        score = float(x.get("_rank", 0))
        score += .025*x["quality"] + 1.25*bool(x.get("sku")) + 4.*bool(x.get("_manual"))
        score -= min(5., math.log1p(x["useCount"])*1.4) + min(5, seen[x["sha"]])*1.6 + 10*bool(repeated)
        score -= min(4., abs(x["end"]-x["start"]-length)*.6)
        out.append(dict(x, _scoreSmart=score, _repeated=bool(repeated)))
    return sorted(out, key=lambda x: -x["_scoreSmart"])


def _keep(row, i, only, project, force):
    if only is not None and i not in only:
        return "保留未指定的句子"
    if row.get("locked") or row.get("manual") and not force:
        return "保留已确认或手调的分句"
    if any(t.get("id") == "v1" and t.get("locked") for t in project.get("tracks", [])):
        return "保留已锁定主轨"
    for c in project.get("clips", []):
        if c.get("track") == "v1" and _overlap(c, row):
            if c.get("locked") or c.get("manual") and not force:
                return "保留已确认或手调的区间"
    return ""


def rough(params, project):
    """Propose editorial rows only. Never move a confirmed or edited interval."""
    from studio import Gate
    warnings = []
    rows, speech_end = _prepare(params, warnings)
    offset = _number(params.get("offset") or 0)
    repeat = _number(params.get("repeat") or 0, 0, 1)
    repeat_left = int(repeat*len(rows)+EPS)
    opts = _filters(params)
    gate = Gate()
    index = gate.index
    only = params.get("only")
    if isinstance(only, int):
        only = [only]
    if only is not None and (not isinstance(only, list) or any(type(i) != int or not 0 <= i < len(rows) for i in only)):
        raise ValueError("重配序号越界")
    force = bool(params.get("force"))
    previous, gaps, occupied, kept = None, [], [], []
    for i, row in enumerate(rows):
        row.update(index=i, start=round(row["start"]+offset, 6))
        if row["start"]+row["duration"] > 86400:
            raise ValueError("剪辑工程时间过长")
        why = _keep(row, i, only, project, force)
        row.update(keep=bool(why), reason=why, candidates=[], reviewNeeded=True)
        if why:
            kept.append(row)
    for c in project.get("clips", []):
        if c.get("track") != "v1":
            continue
        card = index.by.get(c.get("asset"))
        if card and (any(_overlap(c, r) for r in kept) or not any(_overlap(c, r) for r in rows)):
            occupied.append(dict(card, start=c["in"], end=c["out"]))

    @lru_cache(maxsize=36)
    def find(phrase):
        return index.find(q=phrase, _speech=True, **opts)[0][:160]

    for i, row in enumerate(rows):
        if row["keep"]:
            # Never trust a selected ID echoed back from a client. Only the
            # validated project owns existing clips, including locks.
            kept_clip = next((c for c in project.get("clips", []) if c["track"] == "v1" and _overlap(row, c)), None)
            row["selected"] = kept_clip.get("asset") if kept_clip else None
            previous = index.by.get(row["selected"])
            continue
        q = _query(row["query"])
        length = row["duration"]
        if len(row["query"]) > 400:
            raise ValueError(f"第 {i+1} 句画面要求超过 400 字，请拆分后重试")
        context = [_query(r["query"]) for r in rows[max(0, i-2):i]]
        pool = _options(index, q, context, previous, find) if q else []
        blocked = set(params.get("excludeIds") or [])
        if only is not None and row.get("selected"):
            blocked.add(row["selected"])
        ranked = _ranked(pool, occupied, length, repeat_left, blocked)
        fitting, too_short = [], []
        for x in ranked:
            c = _fit(index.by[x["id"]], x, length, q, x["_scoreSmart"])
            if not c:
                continue
            c["repeated"] = x["_repeated"]
            (too_short if c["shortBy"] or c["longBy"] else fitting).append(c)
        for c in [*_distinct(fitting), *_distinct(too_short)]:
            if _verified(gate, c):
                row["candidates"].append(c)
                if len(row["candidates"]) >= 5:
                    break
        pick = next((c for c in row["candidates"] if not c["shortBy"] and not c["longBy"]), None)
        row["selected"] = pick["id"] if pick else None
        row["intent"] = dict(action=director._intent(q, tuple(context)).event,
                             terms=sorted(rt.parse(q, index.products)[0]),
                             models=sorted(rt.parse(q, index.products)[2]))
        if pick:
            previous = pick
            occupied.append(pick)
            repeat_left -= int(pick["repeated"])
            row.update(reason=pick["reason"], reviewNeeded=bool(pick["reviewNeeded"] or
                       row.get("templateHint") or row.get("timing") in ("estimated", "interpolated")))
        else:
            previous = None
            why = "候选时长不合，未改变剪辑节奏" if row["candidates"] else (
                "已避开重复或排除的区间" if pool and not ranked else "未找到有足够画面证据的合规区间")
            row.update(reason=why, reviewNeeded=True)
            gaps.append(dict(start=row["start"], duration=length, line=row["query"] or row["line"],
                             reason=why, index=i, suggestion=f"补拍「{row['query']}」，可用时长至少 {length:.2f} 秒"))
    if any(_overlap(a, b) for a, b in zip(rows, rows[1:])):
        warnings.append("存在重叠的语音或字幕区间，请核对主轨剪点")
    if any(r["reviewNeeded"] for r in rows if not r["keep"]):
        warnings.append("精细动作与口播配镜尚未达到验收标准，请逐句核对内容、型号和剪点")
    if gaps:
        warnings.append(f"保留 {len(gaps)} 个缺镜区间，未用其他画面填充")
    return dict(rows=rows, duration=round(max(offset+speech_end, max(r["start"]+r["duration"] for r in rows)), 6),
                gaps=gaps, warnings=warnings)

# Normalize visual classes, so a difference like 俯拍 vs 固定俯视 is never
# advertised as a new camera position.
_VISUAL_CLASSES = {
    "angle": {"俯拍": r"俯|顶拍", "仰拍": r"仰|低角度", "侧拍": r"侧", "平视": r"平视|平拍|正拍|正面"},
    "shot": {"特写": r"特写|微距", "近景": r"近景|近拍", "中景": r"中景", "远景": r"远景", "全景": r"全景"},
    "place": {"车内": r"车内|汽车内部", "户外": r"户外|室外|骑行", "桌面": r"桌面|桌搭", "棚拍": r"棚拍|纯色"},
}


def _category(card, key):
    label = str(card.get(key) or "").strip()
    if not label or re.search("待定|未知|待确认|待复核", label):
        return ""
    if key == "action":
        return director._event(label) or label
    classes = _VISUAL_CLASSES.get(key)
    if classes:
        return next((k for k, pattern in classes.items() if re.search(pattern, label)),
                    label if key == "place" else "")
    return label


def _constraint(source, x, mode):
    def same(k):
        v = _category(source, k)
        return bool(v and v == _category(x, k))

    def changed(k):
        v, w = _category(source, k), _category(x, k)
        return bool(v and w and v != w)

    if x["id"] == source["id"] or (x["sha"] == source["sha"] and
            _intersects(source["start"], source["end"], x["start"], x["end"])):
        return False
    if mode == "scene":
        return same("action") and changed("place")
    if mode == "action":
        return same("place") and changed("action")
    if mode in ("shot", "angle"):
        return changed(mode)
    if mode == "sku":
        return bool(x.get("sku") and source.get("sku") != x["sku"])
    return True


def _reference(card, a, b):
    """Read only an indexed evidence frame in the actual edited interval."""
    import reference_rank as rr
    frames = sorted((f for f in card["frames"] if a <= f["t"] < b), key=lambda f: abs(f["t"]-(a+b)/2))
    for f in frames:
        name = Path(f["url"]).name
        if not re.fullmatch(r"f[0-9]+\.jpg", name):
            continue
        p = db.local(card["sha"])/name
        try:
            if p.is_symlink():
                continue
            stat = p.stat()
            v = rr._read(p, stat.st_mtime_ns, stat.st_size)
            if v is not None:
                return v
        except (OSError, ValueError, rr.cv.error):
            continue
    return None


def _vector(card):
    try:
        table, _ = rt.get_features(card["sha"])
        vec = table[card["_idx"]].mean(axis=0)
        if np.linalg.norm(vec) > .01:
            return rt.unit(vec)
    except (OSError, ValueError, IndexError, KeyError):
        pass
    return None


def _likeness(source, card, mode, ref, embedding):
    x, s = card, source
    image = _reference(x, x["start"], x["end"]) if ref else None
    if mode == "layout" and (not image or not ref):
        return None
    score = 0.
    if image and ref:
        # Spatial gradient contours, foreground hue and central colour histogram.
        layout, hue, center = [max(0., float(v@w)) for v, w in zip(image, ref)]
        score += 74*layout+5*hue if mode == "layout" else 14*layout+8*hue+8*center
    if embedding is not None:
        other = _vector(x)
        if other is not None:
            score += (8 if mode == "layout" else 26)*float(embedding@other)
    for key, weight in (("action", 13), ("place", 6), ("angle", 4), ("shot", 4), ("sku", 7)):
        if _category(x, key) and _category(s, key) == _category(x, key):
            score += weight * (.18 if mode == "layout" else 1.)
    score += .055*x["quality"] + 2*x["favorite"] + 1.5*x["corrected"]
    score -= min(5, math.log1p(x["useCount"]))
    return score


def replace(params, clip, project):
    """Find candidate trims at the original speed. No edits or time stretching."""
    from studio import Gate, locked
    mode = str(params.get("mode") or "similar")
    if mode not in MODES:
        raise ValueError("未知镜头替换方式")
    if clip.get("kind") != "video":
        raise ValueError("请选择一个视频片段")
    if locked(project, clip):
        raise ValueError("请先解除镜头或轨道锁定")
    gate = Gate()
    index = gate.index
    source = index.by.get(clip.get("asset"))
    if not source or clip.get("sha") != source["sha"] or not _verified(gate, source):
        raise ValueError("当前镜头已失效、待审核或指纹发生变化")
    freeze = clip.get("props", {}).get("freeze")
    speed = _number(clip.get("props", {}).get("speed", 1), .01, 100)
    length = .05 if freeze else _number(clip["duration"], .001)*speed
    opts = _filters(params)
    if mode == "week":
        opts["avoidDays"] = max(7, opts["avoidDays"])
    if mode == "unused":
        opts["unused"] = True
    q = _query(str(params.get("q") or ""))
    if q:
        pool = _options(index, q, [], None, lambda s: index.find(q=s, _speech=True, **opts)[0][:160])
    else:
        pool = index.find(**opts)[0]
    ref = _reference(source, clip["in"], clip["out"])
    if mode == "layout" and ref is None:
        raise ValueError("当前剪点内缺少构图证据帧，可用播放头截帧以图搜镜")
    embedding = _vector(source)
    reasons = {"similar": "按主体与构图排序", "scene": "同动作，不同场景", "action": "同场景，不同动作",
               "sku": "有其他型号证据", "shot": "不同景别", "angle": "不同拍摄机位", "layout": "按画面轮廓与构图排序",
               "week": "近七天无重叠使用记录", "unused": "本库无重叠使用记录"}
    fitting, shorts = [], []
    for x in pool:
        if not _eligible(x) or not _constraint(source, x, mode):
            continue
        score = _likeness(source, x, mode, ref, embedding)
        if score is None:
            continue
        if q:
            score += .6*x["_rank"]
        c = _fit(index.by[x["id"]], x, length, "", score, reasons[mode])
        if c:
            (shorts if c["shortBy"] else fitting).append(c)
    limit = int(_number(params.get("limit") or 10, 1, 60))
    results = []
    for group in (fitting, shorts):
        for card in _distinct(sorted(group, key=lambda c: -c["score"])):
            if not _verified(gate, card):
                continue
            results.append(card)
            if len(results) >= limit:
                return results
    return results


_NUM = r"(?:[0-9]+(?:\.[0-9]+)?|[零〇一二两三四五六七八九十百]+)"
_CN = dict(zip("零一二三四五六七八九", range(10)), 两=2, 〇=0)


def _seconds(raw):
    if re.fullmatch(r"[\d.]+", raw):
        return _number(raw, .001)
    value = 0
    n = None
    last = 1000
    for ch in raw:
        if ch in _CN:
            if n:
                raise ValueError("中文数字格式错误，请改用阿拉伯数字")
            n = _CN[ch]
        else:
            unit = {"十": 10, "百": 100}[ch]
            if unit >= last:
                raise ValueError("中文数字格式错误，请改用阿拉伯数字")
            value += (n or 1)*unit
            last, n = unit, None
    return _number(value+(n or 0), .001)


def intent(prompt, project):
    """Parse a small Chinese editing grammar. Fail closed on unknown clauses.

    This function has no media access or side effects. It is only called with
    explicit user command text, never with OCR, filenames, transcripts or tags.
    """
    if not isinstance(prompt, str) or not 1 <= len(prompt.strip()) <= 1500:
        raise ValueError("请填写 1 到 1500 字的剪辑指令")
    text = unicodedata.normalize("NFKC", prompt).strip(" \t\r\n「」“”\"。!")
    clauses = [s.strip() for s in re.split(r"[,;。!\n]+", text) if s.strip()]
    if not 1 <= len(clauses) <= 30:
        raise ValueError("一次请填写 1 到 30 条清晰剪辑指令")
    current = max((c["start"]+c["duration"] for c in project.get("clips", [])+project.get("gaps", [])), default=0.)
    plan, pending, limit = [], [], None
    for raw in clauses:
        clause = re.sub(r"^(?:请|然后|再|并且|并|把|将|帮我|给我|让)+", "", raw).strip()
        cap = re.fullmatch(r"(?:整条视频|整条|整片|全片|总时长|总长|视频长度|视频|片长|整段|时长)?"
                           r"(?:的?时长)?(?:控制在|限制在|缩短到|剪到|压到|控制为|最多|不得超过|不超过|保持在|为|到)?\s*("
                           + _NUM + r")\s*秒(?:以?内|以内|以下)?", clause)
        if cap:
            if limit is not None:
                raise ValueError("请只指定一次全片时长")
            limit = _seconds(cap[1])
        else:
            pending.append(clause)
    total = min(limit, current) if limit and current else limit or current
    for s in pending:
        m = re.fullmatch(r"(.*?)(替换为|替换成|换成|换为|改为|改成|换上|换掉|增加|加入|添加|插入|加上|补上|保留|保持|删除|移除|删掉|去掉)(.*)", s)
        if not m:
            raise ValueError("无法解析剪辑要求，请指定时间、操作和画面，例如“前 3 秒换成撕膜”")
        when, verb, what = [v.strip() for v in m.groups()]
        if verb in ("删除", "移除", "删掉", "去掉"):
            op = "delete"
        elif verb in ("增加", "加入", "添加", "插入", "加上", "补上"):
            op = "insert"
        elif verb in ("保留", "保持"):
            op = "keep"
        else:
            op = "replace"
        if not when and op in ("delete", "keep"):
            when, what = what, ""
        when = re.sub(r"(?:的?(?:镜头|画面|片段))$", "", when).strip()
        how_many = re.match(r"^(" + _NUM + r")\s*(?:个|段|条|组)", what)
        count = 1
        if how_many:
            count = _seconds(how_many[1])
            if int(count) != count or count > 20:
                raise ValueError("镜头数必须是 1 到 20 的整数")
            count = int(count)
            what = what[how_many.end():]
        what = re.sub(r"(?:的?(?:镜头|画面|片段))$", "", what.strip()).strip()
        each = 2.
        timing = re.search(r"(?:每(?:段|个镜头|个|条))\s*(" + _NUM + r")\s*秒$", what)
        if timing:
            each = _seconds(timing[1])
            what = what[:timing.start()].strip()
        duration = min(total, count*each) if total else count*each
        span = re.fullmatch(r"第?\s*(" + _NUM + r")\s*秒?\s*(?:到|至|~|—|-)\s*第?\s*(" + _NUM + r")\s*秒", when)
        edge = re.fullmatch(r"(开头|开场|前面|前|后|最后|结尾|末尾|片头|片尾)\s*(" + _NUM + r")\s*秒", when)
        point = re.fullmatch(r"(?:在)?第?\s*(" + _NUM + r")\s*秒(?:处)?", when)
        if span:
            start = 0. if span[1] in ("0", "零") else _seconds(span[1])
            duration = _seconds(span[2])-start
        elif edge:
            duration = _seconds(edge[2])
            start = max(0., total-duration) if edge[1] in ("后", "最后", "结尾", "末尾", "片尾") else 0.
        elif point:
            start = _seconds(point[1])
        elif when in ("开头", "片头", "开场", "开篇", "前面"):
            start = 0.
        elif when in ("中间", "中段", "中部", "在中间", "中间部分"):
            start = max(0., (total-duration)/2)
        elif when in ("末尾", "结尾", "片尾", "最后", "尾部"):
            start = max(0., total-duration)
        else:
            raise ValueError("请指定要编辑的区间，例如前 3 秒、第 5 到 8 秒、中间、结尾")
        if duration < count*.05 or op in ("replace", "insert") and not what:
            raise ValueError("镜头时长不足或未指定画面要求")
        if op == "delete" and what:
            raise ValueError("只支持按明确的时间范围删除，不能按名称删除")
        if limit and start+duration > limit+EPS:
            raise ValueError("指定编辑区间超过全片目标时长")
        plan.append(dict(op=op, **_range(start, start+duration), query=what, count=count))
    if limit:
        plan.append(dict(op="limit", start=0., duration=limit, query="", count=1))
    return sorted(plan, key=lambda op: op["op"] != "keep")
