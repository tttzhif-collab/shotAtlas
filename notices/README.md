# shotAtlas 1.4.2 · 第三方组件与源码

shotAtlas 的原创代码按 GNU GPL 第 3 版发布。可从 [v1.4.2 源码与构建脚本](https://github.com/tttzhif-collab/shotAtlas/tree/v1.4.2) 获取对应源码，项目许可见 [LICENSE](https://github.com/tttzhif-collab/shotAtlas/blob/v1.4.2/LICENSE)。本页列出的第三方作品保留各自的许可和版权声明。

[LICENSES.txt](LICENSES.txt) 汇集第三方许可和署名。Mac 应用保留了各软件包附带的许可和第三方声明。下文的 `runtime/` 位于 `shotAtlas.app/Contents/Resources/Workspace/`，首次运行时会复制到本机用户目录。请在再分发时保留原始声明。

## 应用内的模型、色表和音效

| 组件 | 来源和处理 | 许可 |
|---|---|---|
| CLIP ViT-B/32 | OpenAI 的 [CLIP](https://github.com/openai/CLIP)，使用 [Xenova 转换的 ONNX 量化视觉编码器](https://huggingface.co/Xenova/clip-vit-base-patch32/tree/6b7c523703ae26e39be4b03774966f8571c7f523/onnx) 和本地分类向量 | MIT |
| Whisper Base Q8_0 | OpenAI 的 [Whisper](https://github.com/openai/whisper)，使用 [whisper.cpp 转换的权重](https://huggingface.co/ggerganov/whisper.cpp/tree/5359861c739e955e79d9a303bcbc70fb988958b1) | MIT |
| Silero VAD 6.2.0 | Silero Team 的 [Silero VAD](https://github.com/snakers4/silero-vad)，使用 [ggml-org 转换的权重](https://huggingface.co/ggml-org/whisper-vad/tree/9ffd54a1e1ee413ddf265af9913beaf518d1639b) | MIT |
| 语音推理 | [whisper.cpp 1.8.5](https://github.com/ggml-org/whisper.cpp/tree/v1.8.5) 与 ggml，由 pywhispercpp 调用 | MIT |
| 春水、薄雾、翡翠 | [Austin Barrett / Striped Purple](https://github.com/stripedpurple/color-grading-luts/tree/9757e8b5147693cab49c3fd674bf23dbe28d6c8e) 的 Spring Water、Philly Fog、Emerald Malaise 三张 16³ 色表，转换为 RGB8 | MIT |
| 界面音效 | Kenney Vleugels 的 [UI SFX Set](https://github.com/Calinou/kenney-ui-audio)，原始说明见 `soundbank/LICENSE.txt` | CC0 1.0 |

Qwen3-VL 和图文向量模型由用户另行下载。下载前请查看模型仓库的许可。第三方服务、外部音色及用户自行导入的素材由各自的提供者授权。

## 视频组件

### OpenCV 使用的 FFmpeg 动态库

macOS arm64 安装包使用 [OpenCV Python headless 5.1.0.95](https://pypi.org/project/opencv-python-headless/5.1.0.95/) 的动态库。其 `runtime/python/cv2/.dylibs/` 内的 FFmpeg 9.0.2 按 LGPL 2.1 或更新版本许可。相关许可见 `runtime/python/cv2/LICENSE-3RD-PARTY.txt` 和本目录的 `LICENSES.txt`。

Mac 安装包的 `notices/ffmpeg-9.0.2.tar.xz` 附有 [FFmpeg 9.0.2 原始源码](https://ffmpeg.org/releases/ffmpeg-9.0.2.tar.xz)。SHA-256 为 `8c3850283eb25fa026482078a04051e0be17347b09ef81a0849bec15a96e002e`。shotAtlas 未修改这部分源码。可参考 [OpenCV Python 的构建脚本](https://github.com/opencv/opencv-python/blob/95/travis_config.sh)、[macOS 构建流程](https://github.com/opencv/opencv-python/blob/95/.github/workflows/build_wheels_macos.yml) 和 [对应的 Homebrew 配方版本](https://github.com/Homebrew/homebrew-core/blob/e1b76dede00f5b34ee6488722499c7de7964daf1/Formula/f/ffmpeg.rb)。OpenCV 的脚本调整了上游配方，去掉 GPL 选项。这个安装包中 `avutil_configuration()` 报告的配置如下。

```sh
./configure --prefix=/opt/homebrew/Cellar/ffmpeg-lgpl/9.0.2_1 --enable-shared --enable-pthreads --cc=clang --host-cflags= --host-ldflags= --disable-ffplay --enable-libdav1d --enable-libvpx --enable-openssl --enable-videotoolbox --enable-audiotoolbox --enable-neon
make
```

用户可依许可修改、调试和替换这些共享库。请保留动态链接方式，确保替换版本的接口及动态库加载路径兼容。可在用户目录中的运行副本进行测试。

### 单独下载的 FFmpeg 命令行工具

应用通过独立进程调用 FFmpeg 和 FFprobe。Mac 安装包不携带这两个命令行程序。首次准备工具时从各自发布站获取，两个构建均声明 GPL 2.0 或更新版本。版本与编译参数见 `runtime/bin/ffmpeg-license.txt` 和 `runtime/bin/ffprobe-license.txt`。另见 [FFmpeg 许可说明](https://ffmpeg.org/legal.html)。

| 工具 | 上游构建 | 原始归档 SHA-256 |
|---|---|---|
| FFmpeg 7.1 | [imageio-ffmpeg 0.6.0 的 macOS arm64 wheel](https://files.pythonhosted.org/packages/40/5c/f3d8a657d362cc93b81aab8feda487317da5b5d31c0e1fdfd5e986e55d17/imageio_ffmpeg-0.6.0-py3-none-macosx_11_0_arm64.whl) | `b1ae3173414b5fc5f538a726c4e48ea97edc0d2cdc11f103afee655c463fa742` |
| FFprobe 7.1 | [Martin Riedl 的 macOS arm64 构建](https://ffmpeg.martin-riedl.de/info/detail/macos/arm64/1737140319_7.1) | `7bad07c2d8c8d2b7dfa95071b9c52ee7907d3a69a3165eb2a659c26248b5b764` |

## Python 与推理运行环境

随 Mac 应用分发的 CPython 3.12.14 许可见 `runtime/py/lib/python3.12/LICENSE.txt`。运行环境由独立 Python 发行版精简而来，移除了测试、训练、开发工具和缓存，并保留推理所需文件。运行环境另含 OpenSSL、Expat、SQLite、libffi、bzip2、liblzma 和 mpdecimal 等组件，相关声明收录于 `LICENSES.txt`。Python 包以各自的 `*.dist-info/` 中的许可、NOTICE 和元数据为准。

完整第三方声明还包括 NumPy 的 `runtime/py/lib/python3.12/site-packages/numpy-2.3.5.dist-info/LICENSE.txt`、Pillow 的 `runtime/py/lib/python3.12/site-packages/pillow-13.0.0.dist-info/licenses/LICENSE`，以及 ONNX Runtime 的 `runtime/clip/onnxruntime/LICENSE` 和 `runtime/clip/onnxruntime/ThirdPartyNotices.txt`。certifi 和 tqdm 中适用 MPL 2.0 的文件以源码形式保留，可通过下表链接获取相应版本的源文件。

| Python 包与对应版本 | 许可 |
|---|---|
| [anyio 4.16.0](https://pypi.org/project/anyio/4.16.0/) | MIT |
| [certifi 2026.11.20](https://pypi.org/project/certifi/2026.11.20/) | MPL-2.0 |
| [charset-normalizer 3.5.3](https://pypi.org/project/charset-normalizer/3.5.3/) | MIT |
| [filelock 4.7.0](https://pypi.org/project/filelock/4.7.0/) | MIT |
| [h11 0.16.0](https://pypi.org/project/h11/0.16.0/) | MIT |
| [httpcore 1.0.9](https://pypi.org/project/httpcore/1.0.9/) | BSD-3-Clause |
| [httpcore2 2.18.1](https://pypi.org/project/httpcore2/2.18.1/) | BSD-3-Clause |
| [httpx 0.29.0](https://pypi.org/project/httpx/0.29.0/) | BSD-3-Clause |
| [httpx2 2.18.1](https://pypi.org/project/httpx2/2.18.1/) | BSD-3-Clause |
| [huggingface_hub 2.8.0](https://pypi.org/project/huggingface_hub/2.8.0/) | Apache-2.0 |
| [idna 3.22](https://pypi.org/project/idna/3.22/) | BSD-3-Clause |
| [Jinja2 3.1.6](https://pypi.org/project/Jinja2/3.1.6/) | BSD-3-Clause |
| [MarkupSafe 3.0.4](https://pypi.org/project/MarkupSafe/3.0.4/) | BSD-3-Clause |
| [mlx 0.33.0](https://pypi.org/project/mlx/0.33.0/) | MIT |
| [mlx-metal 0.33.0](https://pypi.org/project/mlx-metal/0.33.0/) | MIT |
| [mlx-vlm 0.8.5](https://pypi.org/project/mlx-vlm/0.8.5/) | MIT |
| [numpy 2.3.5](https://pypi.org/project/numpy/2.3.5/) | BSD-3-Clause 等 |
| [onnxruntime 1.32.0](https://pypi.org/project/onnxruntime/1.32.0/) | MIT |
| [opencv-python-headless 5.1.0.95](https://pypi.org/project/opencv-python-headless/5.1.0.95/) | MIT（封装） / Apache-2.0（OpenCV）等 |
| [packaging 26.4](https://pypi.org/project/packaging/26.4/) | Apache-2.0 OR BSD-2-Clause |
| [pillow 13.0.0](https://pypi.org/project/pillow/13.0.0/) | MIT-CMU |
| [pywhispercpp 1.5.1](https://pypi.org/project/pywhispercpp/1.5.1/) | MIT |
| [PyYAML 6.0.5](https://pypi.org/project/PyYAML/6.0.5/) | MIT |
| [regex 2026.12.19](https://pypi.org/project/regex/2026.12.19/) | Apache-2.0 AND CNRI-Python |
| [requests 2.34.2](https://pypi.org/project/requests/2.34.2/) | Apache-2.0 |
| [safetensors 0.8.0](https://pypi.org/project/safetensors/0.8.0/) | Apache-2.0 |
| [sentencepiece 0.2.3](https://pypi.org/project/sentencepiece/0.2.3/) | Apache-2.0 |
| [tokenizers 0.23.3](https://pypi.org/project/tokenizers/0.23.3/) | Apache-2.0 |
| [tqdm 4.70.2](https://pypi.org/project/tqdm/4.70.2/) | MPL-2.0 AND MIT |
| [transformers 5.27.1](https://pypi.org/project/transformers/5.27.1/) | Apache-2.0 |
| [truststore 0.10.5](https://pypi.org/project/truststore/0.10.5/) | MIT |
| [typing_extensions 4.16.0](https://pypi.org/project/typing_extensions/4.16.0/) | PSF-2.0 |
| [urllib3 2.8.1](https://pypi.org/project/urllib3/2.8.1/) | MIT |
