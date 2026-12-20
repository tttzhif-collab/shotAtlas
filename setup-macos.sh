#!/bin/bash
# shotAtlas 1.4.2 · developer setup for a clean checkout
set -euo pipefail
cd -- "$(dirname "$0")"
unset PYTHONPATH PYTHONHOME SHOTATLAS_DATA
export PYTHONNOUSERSITE=1
fail() { printf '安装停止。%s\n' "$*" >&2; exit 1; }
[[ "$(uname -s)" == Darwin && "$(uname -m)" == arm64 ]] || fail '请使用 Apple Silicon Mac 的原生终端。'
macos=$(sw_vers -productVersion)
[[ ${macos%%.*} -ge 15 ]] || fail '当前依赖需要 macOS 15 或更高版本。'
xcrun --find swiftc >/dev/null || fail '请先运行 xcode-select --install 并完成安装。'
command -v brew >/dev/null || fail '未找到 Homebrew。请先按 https://brew.sh/ 的指引安装。'
[[ -f server.py && -f build_app.py && -f vision.swift && -f requirements-macos.txt ]] || fail '请在完整的源码目录中运行。'
for dir in runtime runtime/py runtime/bin runtime/clip; do
    [[ ! -L "$dir" ]] || fail "不支持符号链接目录 $dir"
done
if [[ -e runtime/py && ! -f runtime/py/pyvenv.cfg ]]; then
    fail '检测到已有独立运行环境。请在新克隆的源码目录中安装，保留原目录。'
fi

verify_file() {
    [[ -f "$1" && ! -L "$1" ]] && printf '%s  %s\n' "$2" "$1" | shasum -a 256 -c - >/dev/null
}
verify_file runtime/clip/labels.npz a1c4a76fb68d127e40f97ca9430becc09578bd0795bb5dc2ed34d1b0e7dfe895 \
    || fail 'runtime/clip/labels.npz 缺失或已更改，请核对源码。'

echo '1/4  准备 Python 3.12、FFmpeg 7 和 FFprobe'
mkdir -p runtime/bin
if [[ ! -x "$(brew --prefix python@3.12)/bin/python3.12" ]]; then brew install python@3.12; fi
if [[ ! -x "$(brew --prefix ffmpeg@7)/bin/ffprobe" ]]; then brew install ffmpeg@7; fi
ffdir="$(brew --prefix ffmpeg@7)/bin"
for tool in ffmpeg ffprobe; do
    target="runtime/bin/$tool"
    if [[ -e "$target" || -L "$target" ]]; then
        [[ "$target" -ef "$ffdir/$tool" ]] || fail "为避免覆盖已有工具，请检查 $target"
    else
        ln -s "$ffdir/$tool" "$target"
    fi
    "$target" -version >/dev/null
done
if [[ ! -f runtime/py/pyvenv.cfg ]]; then
    "$(brew --prefix python@3.12)/bin/python3.12" -I -m venv runtime/py
fi
py=runtime/py/bin/python3
"$py" -I -c 'import platform,sys; sys.exit(not (sys.prefix != sys.base_prefix and sys.version_info[:2] == (3,12) and platform.machine() == "arm64"))' \
    || fail '本地虚拟环境必须是 arm64 Python 3.12。'

echo '2/4  安装已锁定版本的 Python 依赖'
"$py" -I -m pip --isolated --disable-pip-version-check install --only-binary=:all: \
    --require-hashes --index-url https://pypi.org/simple -r requirements-macos.txt
"$py" -I -m pip --isolated check

echo '3/4  准备 CLIP 与文字识别工具'
clip=runtime/clip/vision.onnx
hash=583fd1110a514667812fee7d684952aaf82a99b959760c8d7dca7e0ab9839299
url=https://huggingface.co/Xenova/clip-vit-base-patch32/resolve/6b7c523703ae26e39be4b03774966f8571c7f523/onnx/vision_model_quantized.onnx
tmp=$(mktemp -d runtime/bin/.setup.XXXXXX)
trap 'rm -r -- "$tmp"' EXIT
if [[ -e "$clip" || -L "$clip" ]]; then
    verify_file "$clip" "$hash" || fail '原有 CLIP 文件校验失败。请先将它移出 runtime/clip 后再试。'
else
    /usr/bin/curl -q --proto '=https' --proto-redir '=https' --fail --location --retry 3 \
        --connect-timeout 20 --output "$tmp/vision.onnx" "$url"
    verify_file "$tmp/vision.onnx" "$hash" || fail 'CLIP 权重校验失败。请重试。'
    mv "$tmp/vision.onnx" "$clip"
fi
/usr/bin/swiftc -swift-version 5 -target arm64-apple-macosx13.0 -O vision.swift -o "$tmp/atlas-vision"
[[ "$(printf '[]' | "$tmp/atlas-vision")" == '[]' ]] || fail '文字识别工具自检失败。'
mv -f "$tmp/atlas-vision" runtime/bin/atlas-vision

echo '4/4  自检并构建 Mac 应用'
HF_HUB_OFFLINE=1 HF_HUB_DISABLE_TELEMETRY=1 "$py" -B - <<'PY'
import sqlite3
import engine, cv2, _pywhispercpp
from mlx_vlm.encoder_loader import load_encoder_model
from mlx_vlm.models.qwen3_vl.processing_qwen3_vl import Qwen3VLProcessor
sqlite3.connect(':memory:').execute("create virtual table words using fts5(terms, tokenize='trigram')")
engine._clip()
PY
"$py" -B build_app.py
echo '构建完成。请打开上方路径中的 shotAtlas.app，从「库维护 → 本地模型管理」下载所需模型。'
