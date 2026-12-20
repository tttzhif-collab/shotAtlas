"""Extract the inference-only macOS runtime from an existing standalone build.

Run from ShotAtlas: runtime/py/bin/python3 -B package_runtime.py OUTPUT_FOLDER
Writes OUTPUT_FOLDER/runtime once. Requires the standalone CPython tree (not
a virtualenv), Apple Silicon, and the already downloaded model files below.
No network, developer environment, personal library or Qwen weights are copied.
"""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

LIB = Path('py/lib/python3.12')
SITE = LIB / 'site-packages'
# The visual workers run inference with the same NumPy, Pillow and headless
# OpenCV as the main process. Keep training and dataset tooling out of the app.
VLM = """
anyio certifi charset_normalizer filelock h11 httpcore httpcore2 httpx httpx2
huggingface_hub idna jinja2 markupsafe mlx mlx_vlm packaging regex requests
safetensors sentencepiece tokenizers tqdm transformers truststore urllib3 yaml
typing_extensions.py _yaml
""".split()
MODELS = [
    ('clip/manifest.json', 'onnx/vision_model_quantized.onnx', 'clip/vision.onnx'),
    ('voice/manifest.json', 'ggml-base-q8_0.bin', 'voice/ggml-base-q8_0.bin'),
    ('voice/vad-manifest.json', 'ggml-silero-v6.2.0.bin', 'voice/ggml-silero-v6.2.0.bin'),
]
SKIP = {
    '__pycache__', 'tests', 'test', 'testing_utils.py', 'conftest.py',
    'direct_url.json', 'sitecustomize.py', 'usercustomize.py', 'RECORD',
    'INSTALLER', 'REQUESTED', 'examples', 'ensurepip', 'idlelib', 'turtledemo',
    'tkinter', 'include', 'cmake', 'config-3.12-darwin',
}
SECRET = re.compile(rb'-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----|ghp_[A-Za-z0-9]{36}|hf_[A-Za-z0-9]{34,}|sk-[A-Za-z0-9_-]{40,}')


def check(path):
    body = path.read_bytes()
    if os.fsencode(Path.home()) in body or SECRET.search(body):
        raise ValueError(f'Possible personal path or credential in {path.name}')
    return sha256(body).hexdigest()


def build(src, dest):
    def copy(rel):
        origin = src / rel
        if origin.is_symlink() or not origin.resolve().is_relative_to(src):
            raise ValueError(f'Expected a standalone runtime at {rel}')
        if origin.is_dir():
            for item in origin.iterdir():
                if (item.name in SKIP or item.name.startswith('_tkinter.')
                        or (item.name.startswith('.') and item.name != '.dylibs')
                        or item.suffix in {'.pyc', '.pyo', '.log', '.sqlite', '.db', '.key', '.pth'}
                        or item == src / SITE):
                    continue
                copy(item.relative_to(src))
        else:
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            with origin.open('rb') as reader, target.open('xb') as writer:
                shutil.copyfileobj(reader, writer, 1024 * 1024)
            target.chmod(0o755 if origin.stat().st_mode & 0o111 else 0o644)
            check(target)

    def packages(base, names, metadata):
        for name in names:
            copy(Path(base) / name)
        for name in sorted(set(metadata)):
            match, = (src / base).glob(name + '-*.dist-info')
            copy(match.relative_to(src))

    # Copy python3 as a regular file so even a ZIP extractor which drops
    # symlinks preserves the launch path. Only ship a standalone interpreter.
    for part in ('bin/atlas-vision', 'clip/labels.npz', 'py/bin/python3.12', LIB):
        copy(part)
    (dest / 'py/bin/python3.12').rename(dest / 'py/bin/python3')
    packages(SITE, ['numpy', 'PIL', 'packaging'], ['numpy', 'pillow', 'packaging'])
    packages('python', ['cv2'], ['opencv_python_headless'])
    (dest / SITE / 'shotatlas.pth').write_text('../../../../python\n')
    packages('clip', ['onnxruntime'], ['onnxruntime'])
    packages('voice', ['_pywhispercpp.cpython-312-darwin.so', 'pywhispercpp'], ['pywhispercpp'])
    packages('vlm', VLM, (set(VLM) - {'_yaml', 'yaml', 'typing_extensions.py'})
             | {'mlx_metal', 'pyyaml', 'typing_extensions'})

    sources = []
    for manifest, filename, path in MODELS:
        copy(manifest)
        copy(path)
        doc = json.loads((dest / manifest).read_text())
        expected = next(x['lfs']['sha256'] for x in doc['siblings'] if x['rfilename'] == filename)
        if check(dest / path) != expected:
            raise ValueError(f'Wrong model checksum: {path}')
        sources.append(f"{path}  https://huggingface.co/{doc['id']}/resolve/{doc['sha']}/{filename}")

    mit = next((dest / 'voice').glob('pywhispercpp-*.dist-info/licenses/LICENSE*')).read_text()
    (dest / 'THIRD_PARTY.txt').write_text(
        'shotAtlas | Apple Silicon | macOS 26\n'
        '第三方组件沿用各自许可。Python 见 py/lib/python3.12/LICENSE.txt。\n'
        '依赖的许可和版本见各 *.dist-info 目录以及 clip/onnxruntime/ 的声明。\n'
        '为本机推理精简了开发工具、训练依赖、测试和缓存。\n\n'
        'FFmpeg and ffprobe are installed separately. See notices/README.md.\n\n'
        + '\n'.join(sources) +
        '\n\nMIT License\n\nCLIP and Whisper — OpenAI\n'
        'Silero VAD — Silero Team\nwhisper.cpp — Georgi Gerganov and contributors\n\n'
        + mit[mit.index('Permission is hereby granted'):])


def verify(dest):
    env = dict(os.environ, HF_HOME=str(dest.parent / 'hf'), HF_HUB_OFFLINE='1',
               TRANSFORMERS_OFFLINE='1', HF_HUB_DISABLE_TELEMETRY='1',
               TOKENIZERS_PARALLELISM='false', XDG_CACHE_HOME=str(dest.parent / 'cache'))
    code = """
from pathlib import Path
import sys, ssl, sqlite3
root = Path.cwd()
assert Path(sys.prefix) == root / 'py' and ssl.create_default_context().get_ca_certs()
sys.path[:0] = [str(root / p) for p in ['voice', 'clip', 'python']]
import numpy as np, cv2, onnxruntime as ort, _pywhispercpp as whisper
from PIL import Image
assert cv2.cvtColor(np.zeros((2, 2, 3), dtype=np.uint8), cv2.COLOR_BGR2GRAY).shape == (2,2)
cfg = ort.SessionOptions()
cfg.intra_op_num_threads = 2
cfg.log_severity_level = 3
model = ort.InferenceSession('clip/vision.onnx', cfg, providers=['CPUExecutionProvider'])
inp = np.zeros((1, 3, 224, 224), np.float32)
out = model.run(None, {model.get_inputs()[0].name: inp})
assert any(x.shape == (1, 512) for x in out)
with np.load('clip/labels.npz', allow_pickle=False) as labels:
    assert labels['vectors'].shape[1] == 512
whisper.whisper_log_set(lambda *_: None)
args = whisper.whisper_context_default_params()
args.use_gpu = False
ctx = whisper.whisper_init_from_file_with_params('voice/ggml-base-q8_0.bin', args)
assert ctx is not None
whisper.whisper_free(ctx)
whisper.whisper_log_set(None)
print('Offline media checks passed', sys.version.split()[0], cv2.__version__, ort.__version__, np.__version__)
"""
    # Production runs MLX workers in their own processes.
    inference = """
from pathlib import Path
import sys
root = Path.cwd()
sys.path.insert(0, str(root / 'vlm'))
import cv2

import mlx.core as mx
from mlx_vlm import load, generate
from mlx_vlm.prompt_utils import apply_chat_template
from mlx_vlm.encoder_loader import load_encoder_model
from mlx_vlm.models.qwen3_vl.processing_qwen3_vl import Qwen3VLProcessor
assert (mx.array([1]) + 1).item() == 2
print('MLX worker checks passed')
"""
    for script in (code, inference):
        subprocess.run([dest / 'py/bin/python3', '-BI', '-c', script], cwd=dest, env=env, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path, help='parent of the new runtime directory')
    parser.add_argument('--source', type=Path, default=Path('runtime'))
    args = parser.parse_args()
    src, out = args.source.resolve(), args.output.resolve()
    if (out / 'runtime').exists() or out.is_relative_to(src):
        parser.error('Choose a separate output folder without an existing runtime')
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.pack-', dir=out) as tmp:
        dest = Path(tmp) / 'runtime'
        build(src, dest)
        verify(dest)
        dest.rename(out / 'runtime')
    print(out / 'runtime')


if __name__ == '__main__':
    main()
