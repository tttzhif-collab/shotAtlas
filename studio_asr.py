"""Local mixed Chinese/English speech recognition. Local term hints, never translate."""
import math
import re

RATE = 16_000
LANGUAGES = ('auto', 'zh', 'en', 'mixed')


def asr_language(value):
    if not isinstance(value, str) or value not in LANGUAGES:
        raise ValueError('识别语言请选择自动、中文、英文或中英混说')
    return value


def windows(samples):
    """Split at sustained low energy. Silero still validates speech inside each
    window via whisper_full. The shipped binding lacks a standalone VAD type.
    """
    import numpy as np
    step = RATE // 50
    x = np.pad(samples, (0, -len(samples) % step)).reshape(-1, step)
    level = np.sqrt(np.mean(x * x, axis=1))
    floor, peak = np.percentile(level, [12, 95])
    threshold = max(.001, min(peak * .10, max(peak * .035, floor * 2.)))
    active = np.flatnonzero(level >= threshold)
    if not len(active):
        return []
    parts = np.split(active, np.flatnonzero(np.diff(active) > 18) + 1)
    spans = []
    for part in parts:
        if len(part) < 5:
            continue
        a = max(0, (int(part[0])-8)*step)
        b = min(len(samples), (int(part[-1])+9)*step)
        spans.append((a,b))
    return spans


def _decode(w, context, params, samples, offset, score):
    if w.whisper_full(context, params, samples, len(samples)) != 0:
        raise RuntimeError('Whisper 无法分析音轨')
    rows, probabilities = [], []
    duration = len(samples) / RATE
    eot = w.whisper_token_eot(context) if score else 0
    for i in range(w.whisper_full_n_segments(context)):
        text = w.whisper_full_get_segment_text(context, i)
        if isinstance(text, bytes):
            text = text.decode(errors='replace')
        text = ' '.join(text.split())
        t0 = max(0., w.whisper_full_get_segment_t0(context, i) * .01)
        t1 = min(duration, w.whisper_full_get_segment_t1(context, i) * .01)
        if t1 <= t0 or not text or re.fullmatch(r'\[.*?\]|\(.*?\)|[\W_]+', text):
            continue
        start, end = round(offset + t0, 3), round(offset + t1, 3)
        if score and rows:
            start = max(start, rows[-1]['end'])
        if end <= start:
            continue
        rows.append({'start': start, 'end': end, 'text': text})
        if score:
            for j in range(w.whisper_full_n_tokens(context, i)):
                if w.whisper_full_get_token_id(context, i, j) < eot:
                    p = w.whisper_full_get_token_p(context, i, j)
                    probabilities.append(math.log(max(.0001, min(p, 1.))))
    if not score or not rows:
        return rows, -math.inf
    # Compare lexical tokens only. An existing bilingual transcription is a
    # useful tie-breaker, never append the two hypotheses or translate either.
    text = ' '.join(x['text'] for x in rows)
    mixed = re.search(r'[\u3400-\u9fff]', text) and re.search('[A-Za-z]{2,}', text)
    confidence = sum(probabilities)/len(probabilities) if probabilities else -10.
    confidence += .1 if mixed else 0
    if '\ufffd' in text or re.search(r'(.{3,80})\1\1', text):
        confidence -= .8
    return rows, confidence


_HAN = re.compile(r'[\u3400-\u9fff]')
_WORD = re.compile(r"[a-z]+(?:['’][a-z]+)?|[\u3400-\u9fff]",re.I)


def _compact_hint(hint):
    # Long bilingual prompts can swallow clauses in an English take. Keep
    # the first Latin cue. Every configured alias still gets post-processing.
    first = next((v for v in hint.rstrip('.').split(', ') if v.isascii()), '')
    return first + '.' if first else ''


def _plausible(rows, score, seconds):
    """An empty VAD result gets a second chance, not a free pass for music."""
    if not math.isfinite(score) or score < -.38:
        return False
    text = ' '.join(row['text'] for row in rows).casefold()
    if re.search(r'https?://|www\.|字幕组|字幕組|请订阅|請訂閱|thanks? for watching', text):
        return False
    tokens = _WORD.findall(text)
    return (len(set(tokens)) >= 5 and len(tokens) >= max(7, seconds*.75)
            and len(set(tokens)) >= min(16, len(tokens)*.4)
            and sum(row['end'] - row['start'] for row in rows) >= 1.5)


def _miss(w, context, params, samples, offset, language):
    """Try loud background mixes without a dictionary or speech detector.
    A short prompt can otherwise turn an instrumental section into a brand.
    """
    import numpy as np
    seconds = len(samples) / RATE
    if seconds < 2 or not getattr(params,'vad',False):
        return []
    blocks = np.asarray(samples[:len(samples)//800*800], dtype=np.float32).reshape(-1,800)
    rms = np.sqrt(np.mean(blocks * blocks, axis=1))
    if np.count_nonzero(rms > .008) < 25 or np.std(rms) < .002:
        return []
    params.language = 'auto' if language == 'mixed' else language
    params.initial_prompt = ''
    params.vad = False
    try:
        rows, score = _decode(w, context, params, samples, offset, True)
        return rows if _plausible(rows,score,seconds) else []
    finally:
        params.vad = True


def _winner(zh, en):
    """Compare two competing transcripts for the *same* speech window."""
    def counts(rows):
        text = ' '.join(row['text'] for row in rows)
        han = len(_HAN.findall(text))
        return han, len(_WORD.findall(text)) - han*.5
    za, zn = counts(zh[0])
    ea, en_n = counts(en[0])
    # A confident single word should not replace a whole clause.
    if max(zn,en_n) >= 7 and min(zn,en_n) < .35*max(zn,en_n):
        longer = zh if zn > en_n else en
        if longer[1] > -.55:
            return longer[0]
    if min(za,ea) >= 5 and zh[1] + .12 >= en[1]:
        return zh[0]
    if max(za,ea) == 0 and en[1] + .08 >= zh[1]:
        return en[0]
    return max(zh,en,key=lambda x:x[1])[0]


def _text(rows):
    return ' '.join(row['text'] for row in rows)


def _keeps_speech(original, candidate):
    """Never trade an entire phrase or the opening/ending for a better name."""
    if not original or not candidate:
        return False
    before = len(_WORD.findall(_text(original)))
    after = len(_WORD.findall(_text(candidate)))
    # Chinese phonetic spellings of a Latin brand can be several characters
    # longer. Allow this only where new Latin words carry the same digits.
    src, dst = _text(original), _text(candidate)
    han = len(_HAN.findall(src))
    gain = len(re.findall('[A-Za-z]+',dst)) - len(re.findall('[A-Za-z]+',src))
    credit = 0
    if han >= 4:
        nums = re.findall(r'\d+',src)
        if nums and nums != re.findall(r'\d+',dst):
            return False
        if gain > 0:
            credit = min(4, 2*gain, .25*han)
        if len(_HAN.findall(dst)) + credit < .8 * han:
            return False
    if after + credit < .89 * before or after > before * 1.20 + 2:
        return False
    if (candidate[0]['start'] - original[0]['start'] > 1.0 or
            original[-1]['end'] - candidate[-1]['end'] > 1.0):
        return False
    # Check every original phrase midpoint, including the middle of long
    # recordings. One long block that jumps over captions is rejected.
    j = 0
    for row in original:
        midpoint = (row['start'] + row['end']) / 2
        while j < len(candidate) and candidate[j]['end'] < midpoint - .5:
            j += 1
        if j == len(candidate) or candidate[j]['start'] > midpoint + .5:
            return False
    return True


def _cue_supported(text, compact):
    if not compact:
        return False
    cue = compact.rstrip('.').casefold()
    text = text.casefold()
    if cue in text:
        return True
    # Use product context for the built-in cue. Outside this domain, keep
    # other brands and numbers in the unprompted transcript untouched.
    if cue == 'torras' and re.search(
            r'\b(?:toras|taurus|torres|torus|dorras|torris|sorras|ostand|magsafe|'
            r'(?:screen|lens) protector|phone case)\b', text):
        return True
    return False


def _anchored(w, context, params, samples, offset, mode, hint, compact, score):
    """Decode without a hint first. A cue may only refine well-covered speech."""
    params.initial_prompt = ''
    params.language = mode
    raw = _decode(w, context, params, samples, offset, score)
    if not hint or not raw[0]:
        return raw
    text = _text(raw[0])
    is_zh = mode in ('auto','zh') and len(_HAN.findall(text)) >= 4
    if not is_zh and not _cue_supported(text, compact):
        return raw
    params.initial_prompt = hint if is_zh else compact
    refined = _decode(w, context, params, samples, offset, score)
    if not _keeps_speech(raw[0], refined[0]):
        return raw
    return refined


def recognize(w, context, params, samples, offset, language):
    """Reuse one model context. Mixed candidates never share decoder history."""
    params.translate = False
    hint = getattr(params,'initial_prompt','') or ''
    initial_language = getattr(params, 'language', 'auto')
    compact = _compact_hint(hint)
    out = []
    try:
        if language != 'mixed':
            out, _ = _anchored(w, context, params, samples, offset, language,
                               hint, compact, False)
        else:
            for a,b in windows(samples):
                segment = samples[a:b]
                params.language = 'zh'
                params.initial_prompt = hint
                zh = _decode(w, context, params, segment, offset + a / RATE, True)
                en = _anchored(w, context, params, segment, offset + a / RATE,
                               'en', hint, compact, True)
                out.extend(_winner(zh, en))
        return out or _miss(w,context,params,samples,offset,language)
    finally:
        params.initial_prompt = hint
        params.language = initial_language
