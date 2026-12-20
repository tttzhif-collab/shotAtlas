"""Local model catalog, selector, resumable downloader, and memory lifecycle hub.

Never downloads automatically without explicit user action. All repos and file
targets are strictly allowlisted. Works offline for already-installed models.
"""
from pathlib import Path
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request

import storage as db
import model_lifecycle as lifecycle

MODELS_DIR = db.ROOT / 'runtime' / 'models'
VOICE_DIR = db.ROOT / 'runtime' / 'voice'
CLIP_DIR = db.ROOT / 'runtime' / 'clip'

MIRRORS = {
    'official': ('HuggingFace 官方', 'https://huggingface.co'),
    'mirror': ('HF-Mirror 国内镜像', 'https://hf-mirror.com'),
}

CATALOG = [
    {
        'id': 'qwen3-vl-4b',
        'kind': 'vlm',
        'name': 'Qwen3-VL 4B（4-bit）',
        'tag': '默认推荐',
        'repo': 'mlx-community/Qwen3-VL-4B-Instruct-4bit',
        'dest': 'models/qwen3-vl-4b',
        'manifest': 'data/model.json',
        'approxBytes': 2900 * 1024 * 1024,
        'license': 'Apache-2.0',
        'desc': '动作时间线与画面细节识别，精度与速度均衡（推荐 16GB+ 内存）。',
        'exts': ('.json', '.txt', '.jinja', '.md', '.safetensors'),
        'required': ('config.json',),
        'weightExt': '.safetensors',
    },
    {
        'id': 'qwen3-vl-2b',
        'kind': 'vlm',
        'name': 'Qwen3-VL 2B（4-bit）',
        'tag': '轻量快速',
        'repo': 'mlx-community/Qwen3-VL-2B-Instruct-4bit',
        'dest': 'models/qwen3-vl-2b',
        'manifest': '',
        'approxBytes': 1650 * 1024 * 1024,
        'license': 'Apache-2.0',
        'desc': '更小更快的本地视觉模型，适合 8GB/16GB 内存电脑与快速初筛。',
        'exts': ('.json', '.txt', '.jinja', '.md', '.safetensors'),
        'required': ('config.json',),
        'weightExt': '.safetensors',
    },
    {
        'id': 'qwen3-embed-2b',
        'kind': 'embedding',
        'name': 'Qwen3-VL Embedding 2B（4-bit）',
        'tag': '默认推荐',
        'repo': 'mlx-community/Qwen3-VL-Embedding-2B-4bit',
        'dest': 'models/qwen3-embed-2b',
        'manifest': 'data/embedding-model.json',
        'approxBytes': 1790 * 1024 * 1024,
        'license': 'Apache-2.0',
        'desc': '图文语义向量重排与以图搜镜增强；低配设备可在下方关闭重排以节省内存。',
        'exts': ('.json', '.txt', '.jinja', '.md', '.safetensors'),
        'required': ('config.json',),
        'weightExt': '.safetensors',
    },
    {
        'id': 'whisper-tiny-q8',
        'kind': 'whisper',
        'name': 'Whisper Tiny（Q8_0）',
        'tag': '极速轻量',
        'repo': 'ggerganov/whisper.cpp',
        'file': 'ggml-tiny-q8_0.bin',
        'sha256': 'c2085835d3f50733e2ff6e4b41ae8a2b8d8110461e18821b09a15c40c42d1cca',
        'revision': '5359861c739e955e79d9a303bcbc70fb988958b1',
        'dest': 'voice',
        'approxBytes': 43537433,
        'license': 'MIT',
        'desc': '下载最快、占用极小，适合粗略转写与老款设备。',
    },
    {
        'id': 'whisper-base-q8',
        'kind': 'whisper',
        'name': 'Whisper Base（Q8_0）',
        'tag': '默认推荐',
        'repo': 'ggerganov/whisper.cpp',
        'file': 'ggml-base-q8_0.bin',
        'sha256': 'c577b9a86e7e048a0b7eada054f4dd79a56bbfa911fbdacf900ac5b567cbb7d9',
        'revision': '5359861c739e955e79d9a303bcbc70fb988958b1',
        'dest': 'voice',
        'approxBytes': 81768585,
        'license': 'MIT',
        'desc': '口播字幕识别默认配置，速度与中英文准确率均衡。',
    },
    {
        'id': 'whisper-small-q8',
        'kind': 'whisper',
        'name': 'Whisper Small（Q8_0）',
        'tag': '更高精度',
        'repo': 'ggerganov/whisper.cpp',
        'file': 'ggml-small-q8_0.bin',
        'sha256': '49c8fb02b65e6049d5fa6c04f81f53b867b5ec9540406812c643f177317f779f',
        'revision': '5359861c739e955e79d9a303bcbc70fb988958b1',
        'dest': 'voice',
        'approxBytes': 264464607,
        'license': 'MIT',
        'desc': '中英混说、品牌型号与专业词识别更稳，推荐经常剪口播的同事使用。',
    },
    {
        'id': 'whisper-medium-q5',
        'kind': 'whisper',
        'name': 'Whisper Medium（Q5_0）',
        'tag': '高精度',
        'repo': 'ggerganov/whisper.cpp',
        'file': 'ggml-medium-q5_0.bin',
        'sha256': '19fea4b380c3a618ec4723c3eef2eb785ffba0d0538cf43f8f235e7b3b34220f',
        'revision': '5359861c739e955e79d9a303bcbc70fb988958b1',
        'dest': 'voice',
        'approxBytes': 539212467,
        'license': 'MIT',
        'desc': '口播高精度版本，识别稍慢但错字更少。',
    },
    {
        'id': 'clip-vit-b32',
        'kind': 'clip',
        'name': 'CLIP ViT-B/32（ONNX）',
        'tag': '基础必需',
        'repo': 'Xenova/clip-vit-base-patch32',
        'dest': 'clip',
        'manifest': 'runtime/clip/manifest.json',
        'approxBytes': 85 * 1024 * 1024,
        'license': 'MIT',
        'desc': '画面初筛、场景标签与参考图外观相似度检索（离线运行）。',
        'fixedFile': 'vision.onnx',
    },
]

BY_ID = {m['id']: m for m in CATALOG}
_JOBS = {}
_JOBS_LOCK = threading.Lock()
_LOAD_STATE = {'busy': False, 'model': '', 'message': '', 'error': ''}
_LOAD_LOCK = threading.Lock()


def _dest_dir(entry):
    return db.ROOT / 'runtime' / entry['dest']


def _mirror_key():
    v = db.settings('hf_mirror', 'official')
    return v if v in MIRRORS else 'official'


def _selected_vlm():
    v = db.settings('vlm_model', 'qwen3-vl-4b')
    entry = BY_ID.get(v)
    if entry and entry['kind'] == 'vlm':
        return v
    return 'qwen3-vl-4b'


def _selected_whisper():
    v = db.settings('whisper_model', 'whisper-base-q8')
    entry = BY_ID.get(v)
    if entry and entry['kind'] == 'whisper':
        return v
    return 'whisper-base-q8'


def _dir_size(path):
    total = 0
    if not path.exists():
        return 0
    for p in path.rglob('*'):
        if p.is_file() and not p.is_symlink() and not p.name.endswith('.part'):
            try:
                total += p.stat().st_size
            except OSError:
                pass
    return total


def _is_installed(entry):
    d = _dest_dir(entry)
    if entry['kind'] == 'whisper':
        f = d / entry['file']
        return f.is_file() and not f.is_symlink() and f.stat().st_size > 10_000_000, (f.stat().st_size if f.is_file() else 0)
    if entry['kind'] == 'clip':
        f = d / entry['fixedFile']
        ok = f.is_file() and not f.is_symlink() and (d / 'labels.npz').is_file()
        return ok, (f.stat().st_size if f.is_file() else 0)
    # MLX folder models
    if not d.is_dir():
        return False, 0
    has_cfg = all((d / name).is_file() for name in entry.get('required', ()))
    has_wt = any(p.is_file() and p.suffix == entry.get('weightExt', '.safetensors') and p.stat().st_size > 1_000_000 for p in d.iterdir())
    return (has_cfg and has_wt), _dir_size(d)


def active_vlm_path():
    entry = BY_ID.get(_selected_vlm(), BY_ID['qwen3-vl-4b'])
    ok, _ = _is_installed(entry)
    if ok:
        return _dest_dir(entry)
    fallback = MODELS_DIR / 'qwen3-vl-4b'
    return fallback


def active_whisper_path():
    entry = BY_ID.get(_selected_whisper(), BY_ID['whisper-base-q8'])
    ok, _ = _is_installed(entry)
    if ok:
        return _dest_dir(entry) / entry['file']
    return VOICE_DIR / 'ggml-base-q8_0.bin'


def _vad_installed():
    f = VOICE_DIR / 'ggml-silero-v6.2.0.bin'
    return f.is_file() and f.stat().st_size > 100_000


def _job_snapshot(mid):
    with _JOBS_LOCK:
        j = _JOBS.get(mid)
        if not j:
            return None
        return {k: v for k, v in j.items() if k != 'proc' and k != 'cancel'}


def catalog():
    vlm_sel = _selected_vlm()
    wh_sel = _selected_whisper()
    vec_on = db.settings('vectors', '1') == '1'
    live = lifecycle.status()
    mirror = _mirror_key()
    items = []
    for m in CATALOG:
        ok, sz = _is_installed(m)
        sel = (
            m['id'] == vlm_sel if m['kind'] == 'vlm'
            else m['id'] == wh_sel if m['kind'] == 'whisper'
            else vec_on if m['kind'] == 'embedding'
            else True
        )
        is_loaded = (
            lifecycle.ACTION in live['loaded'] if m['kind'] == 'vlm' and sel
            else lifecycle.SEARCH in live['loaded'] if m['kind'] == 'embedding'
            else False
        )
        items.append({
            'id': m['id'],
            'kind': m['kind'],
            'name': m['name'],
            'tag': m['tag'],
            'repo': m['repo'],
            'license': m['license'],
            'desc': m['desc'],
            'installed': ok,
            'sizeBytes': sz if ok else 0,
            'approxBytes': m['approxBytes'],
            'selected': sel,
            'loaded': is_loaded,
            'downloadable': m['kind'] in ('vlm', 'embedding', 'whisper'),
            'job': _job_snapshot(m['id']),
        })
    with _LOAD_LOCK:
        load_state = dict(_LOAD_STATE)
    return {
        'models': items,
        'mirror': mirror,
        'mirrors': [{'id': k, 'label': v[0], 'url': v[1]} for k, v in MIRRORS.items()],
        'vectorsEnabled': vec_on,
        'vadInstalled': _vad_installed(),
        'live': live,
        'loading': load_state,
        'modelsDir': str(MODELS_DIR),
    }


def set_mirror(mirror):
    if mirror not in MIRRORS:
        raise ValueError('不支持的下载源')
    db.pref('hf_mirror', mirror)
    return catalog()


def select_model(model_id, enable_vectors=None):
    if enable_vectors is not None:
        db.pref('vectors', '1' if enable_vectors else '0')
        if not enable_vectors:
            import vectors
            vectors.close(wait=False)
        return catalog()
    entry = BY_ID.get(str(model_id or ''))
    if not entry:
        raise ValueError('未知的模型编号')
    ok, _ = _is_installed(entry)
    if not ok:
        raise ValueError('该模型尚未下载，请先点击下载')
    if entry['kind'] == 'vlm':
        db.pref('vlm_model', entry['id'])
        import action_worker
        action_worker.close(wait=False)
    elif entry['kind'] == 'whisper':
        db.pref('whisper_model', entry['id'])
    elif entry['kind'] == 'embedding':
        db.pref('vectors', '1')
    return catalog()


def _verify_safetensors(path):
    with path.open('rb') as inp:
        size = int.from_bytes(inp.read(8), 'little')
        if not (2 < size < 20_000_000):
            raise ValueError('safetensors 文件头异常')
        header = json.loads(inp.read(size))
    max_end = max((v['data_offsets'][1] for k, v in header.items() if k != '__metadata__'), default=0)
    if 8 + size + max_end != path.stat().st_size:
        raise ValueError('safetensors 文件长度校验不符')


def _curl_download(url, target, job, base_bytes, total_bytes, label):
    tmp = target.with_name(target.name + '.part')
    cmd = [
        '/usr/bin/curl', '-fLsS', '--connect-timeout', '30',
        '--speed-time', '60', '--speed-limit', '1024', '--retry', '3',
        '-C', '-', '-o', str(tmp), url,
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    with _JOBS_LOCK:
        job['proc'] = proc
        job['currentFile'] = label
    try:
        while proc.poll() is None:
            with _JOBS_LOCK:
                if job.get('cancel') or db.STOP.is_set():
                    proc.terminate()
                    raise InterruptedError('已取消下载')
                got = base_bytes + (tmp.stat().st_size if tmp.exists() else 0)
                job['downloadedBytes'] = got
                if total_bytes > 0:
                    job['percent'] = min(99, round(got * 100 / total_bytes, 1))
                elapsed = max(0.2, time.time() - job['startedAt'])
                job['speedBps'] = int(got / elapsed)
            time.sleep(0.35)
        _, err = proc.communicate(timeout=5)
        if proc.returncode != 0:
            raise RuntimeError((err or '').strip()[:240] or f'下载失败（curl 退出码 {proc.returncode}）')
        return tmp
    finally:
        with _JOBS_LOCK:
            job['proc'] = None


def _fetch_manifest(repo, host, fallback_path=''):
    if fallback_path:
        p = db.ROOT / fallback_path
        if p.is_file():
            return json.loads(p.read_text(encoding='utf-8'))
    req = urllib.request.Request(
        f'{host}/api/models/{repo}',
        headers={'User-Agent': 'shotAtlas/1.4'},
    )
    with urllib.request.urlopen(req, timeout=25) as r:
        return json.loads(r.read().decode('utf-8'))


def _ensure_vad(host, job):
    vad_target = VOICE_DIR / 'ggml-silero-v6.2.0.bin'
    if vad_target.is_file() and vad_target.stat().st_size > 100_000:
        return
    VOICE_DIR.mkdir(parents=True, exist_ok=True)
    url = f'{host}/ggml-org/whisper-vad/resolve/9ffd54a1e1ee413ddf265af9913beaf518d1639b/ggml-silero-v6.2.0.bin'
    tmp = _curl_download(url, vad_target, job, 0, 885098, 'ggml-silero-v6.2.0.bin')
    tmp.replace(vad_target)


def start_download(model_id, mirror=None):
    entry = BY_ID.get(str(model_id or ''))
    if not entry or entry['kind'] not in ('vlm', 'embedding', 'whisper'):
        raise ValueError('该模型不支持在此下载')
    if mirror is not None:
        if mirror not in MIRRORS:
            raise ValueError('不支持的下载源')
        db.pref('hf_mirror', mirror)
    host = MIRRORS[_mirror_key()][1]
    with _JOBS_LOCK:
        cur = _JOBS.get(entry['id'])
        if cur and cur['status'] == 'running':
            return _job_snapshot(entry['id'])
        job = {
            'id': entry['id'],
            'status': 'running',
            'phase': '获取文件清单…',
            'currentFile': '',
            'downloadedBytes': 0,
            'totalBytes': entry['approxBytes'],
            'percent': 0.0,
            'speedBps': 0,
            'startedAt': time.time(),
            'error': '',
            'cancel': False,
            'proc': None,
        }
        _JOBS[entry['id']] = job

    def worker():
        try:
            dest = _dest_dir(entry)
            dest.mkdir(parents=True, exist_ok=True)
            if entry['kind'] == 'whisper':
                _ensure_vad(host, job)
                target = dest / entry['file']
                if target.is_file() and target.stat().st_size > 10_000_000:
                    with _JOBS_LOCK:
                        job.update(status='done', phase='已安装', percent=100.0, downloadedBytes=target.stat().st_size, totalBytes=target.stat().st_size)
                    return
                with _JOBS_LOCK:
                    job.update(phase='下载 Whisper 模型…', totalBytes=entry['approxBytes'])
                url = f"{host}/{entry['repo']}/resolve/{entry['revision']}/{entry['file']}"
                tmp = _curl_download(url, target, job, 0, entry['approxBytes'], entry['file'])
                with _JOBS_LOCK:
                    job.update(phase='校验文件…')
                # Verify the complete SHA-256 from the pinned LFS manifest
                want = entry.get('sha256', '')
                if want:
                    got_h = hashlib.sha256(tmp.read_bytes()).hexdigest()
                    if got_h != want:
                        tmp.unlink(missing_ok=True)
                        raise ValueError('下载文件 SHA256 校验未通过，请重试')
                tmp.replace(target)
                with _JOBS_LOCK:
                    job.update(status='done', phase='下载完成', percent=100.0, currentFile='', downloadedBytes=target.stat().st_size, totalBytes=target.stat().st_size)
                return

            meta = _fetch_manifest(entry['repo'], host, entry.get('manifest', ''))
            rev = meta.get('sha') or 'main'
            exts = entry['exts']
            files = [
                s for s in meta.get('siblings', [])
                if not s['rfilename'].startswith('.')
                and Path(s['rfilename']).name == s['rfilename']
                and s['rfilename'].endswith(exts)
            ]
            # Sort small metadata files first, weights last
            files.sort(key=lambda s: s['rfilename'].endswith('.safetensors'))
            total = sum(int(s.get('size') or s.get('lfs', {}).get('size') or 0) for s in files) or entry['approxBytes']
            with _JOBS_LOCK:
                job.update(phase='下载模型文件…', totalBytes=total)
            done_bytes = 0
            for s in files:
                fname = s['rfilename']
                target = dest / fname
                expected_sz = int(s.get('size') or s.get('lfs', {}).get('size') or 0)
                if target.is_file():
                    done_bytes += target.stat().st_size
                    continue
                url = f"{host}/{entry['repo']}/resolve/{rev}/{fname}"
                tmp = _curl_download(url, target, job, done_bytes, total, fname)
                if fname.endswith('.json'):
                    json.loads(tmp.read_text(encoding='utf-8'))
                if fname.endswith('.safetensors'):
                    _verify_safetensors(tmp)
                if expected_sz and tmp.stat().st_size != expected_sz:
                    tmp.unlink(missing_ok=True)
                    raise ValueError(f'{fname} 大小不符，请重试')
                tmp.replace(target)
                done_bytes += target.stat().st_size
            with _JOBS_LOCK:
                job.update(status='done', phase='下载完成', percent=100.0, currentFile='', downloadedBytes=done_bytes, totalBytes=max(done_bytes, total))
        except InterruptedError as exc:
            with _JOBS_LOCK:
                job.update(status='cancelled', phase='已取消', error=str(exc), currentFile='')
        except Exception as exc:
            with _JOBS_LOCK:
                job.update(status='failed', phase='下载失败', error=str(exc)[:300], currentFile='')

    threading.Thread(target=worker, daemon=True, name=f'dl-{entry["id"]}').start()
    return _job_snapshot(entry['id'])


def cancel_download(model_id):
    with _JOBS_LOCK:
        job = _JOBS.get(str(model_id or ''))
        if job and job['status'] == 'running':
            job['cancel'] = True
            proc = job.get('proc')
            if proc is not None and proc.poll() is None:
                try:
                    proc.terminate()
                except OSError:
                    pass
    return {'ok': True}


def load_model(model_id):
    entry = BY_ID.get(str(model_id or ''))
    if not entry:
        raise ValueError('未知的模型编号')
    ok, _ = _is_installed(entry)
    if not ok:
        raise ValueError('请先下载该模型')
    with _LOAD_LOCK:
        if _LOAD_STATE['busy']:
            raise ValueError('已有模型正在预热加载，请稍候')
        _LOAD_STATE.update(busy=True, model=entry['id'], message=f'正在加载并核验 {entry["name"]}…', error='')

    def worker():
        try:
            if entry['kind'] == 'embedding':
                import vectors
                db.pref('vectors', '1')
                vectors.request(['shotAtlas 模型预热测试'])
            elif entry['kind'] == 'vlm':
                db.pref('vlm_model', entry['id'])
                import action_worker
                action_worker.close(wait=True)
                # Lightweight import & weights presence check (keeps RAM sane; auto-unloads after idle)
                code = (
                    "import semantic, json; "
                    "semantic.init(); "
                    "print('OK')"
                )
                r = subprocess.run(
                    [sys.executable, '-B', '-c', code],
                    cwd=db.ROOT, capture_output=True, text=True, timeout=180,
                )
                if r.returncode != 0:
                    raise RuntimeError((r.stderr or r.stdout)[-300:].strip() or 'VLM 加载失败')
            elif entry['kind'] == 'whisper':
                db.pref('whisper_model', entry['id'])
                import engine, _pywhispercpp as whisper
                p = _dest_dir(entry) / entry['file']
                cfg = whisper.whisper_context_default_params()
                cfg.use_gpu = False
                ctx = whisper.whisper_init_from_file_with_params(str(p), cfg)
                if not ctx:
                    raise RuntimeError('Whisper 权重初始化失败')
                whisper.whisper_free(ctx)
            elif entry['kind'] == 'clip':
                import engine
                with engine._clip_session():
                    engine._clip()
            with _LOAD_LOCK:
                _LOAD_STATE.update(busy=False, model='', message=f'{entry["name"]} 加载核验通过', error='')
        except Exception as exc:
            with _LOAD_LOCK:
                _LOAD_STATE.update(busy=False, model='', message='', error=str(exc)[:300])

    threading.Thread(target=worker, daemon=True, name=f'load-{entry["id"]}').start()
    return catalog()
