# shotAtlas 1.4.2 源码安装

适用于 Apple Silicon Mac。源码安装按 macOS 15 及以上版本选择依赖，开发环境为 macOS 26。使用 4B 模型建议配备至少 16 GB 内存。

1. 准备 Xcode 命令行工具和 [Homebrew](https://brew.sh/zh-cn/)。如果尚未安装命令行工具，请在终端运行 `xcode-select --install` 并按提示完成安装。
2. 把完整源码放到可写的固定目录，在该目录打开终端，执行 `bash setup-macos.sh`。首次安装需联网。脚本通过 Homebrew 获取 [Python 3.12](https://formulae.brew.sh/formula/python@3.12) 和 [FFmpeg 7](https://formulae.brew.sh/formula/ffmpeg@7)，在项目内创建虚拟环境，按 SHA-256 校验 PyPI 安装包和 [CLIP 视觉模型](https://huggingface.co/Xenova/clip-vit-base-patch32/tree/6b7c523703ae26e39be4b03774966f8571c7f523/onnx)，再编译文字识别工具和应用。下载中断后可以重跑。
3. 打开终端输出路径中的 `shotAtlas.app`。从「库维护 → 本地模型管理」下载 Qwen3-VL 4B 或 2B，设为默认并点「加载核验」。需要语音转写时下载 Whisper，语音活动检测模型会一同安装。需要图文向量重排时下载 Qwen3-VL Embedding 2B，暂时不用时请关闭重排。
4. 首次启动使用空素材库。导入一段可用于测试的原片，检查预览、识别和导出。原片、已建索引和个人密钥均不随仓库分发。

请保留应用与源码目录的关联。若只改了 Swift 代码，退出应用后运行 `runtime/py/bin/python3 build_app.py`。若需要迁移，请保留原项目与 `data/` 备份，在新目录重新安装。
