# shotAtlas · Mac 版 1.4.2

[**下载 Mac 安装包**](https://github.com/tttzhif-collab/shotAtlas/releases/tag/v1.4.2)　·　[**使用指南**](使用说明.md)　·　[**从源码安装**](INSTALL.md)　·　[**GPL-3.0**](LICENSE)

shotAtlas 把 Mac 上的原片整理成可搜索的镜头库。用动作、参考图或口播文案找镜头，比较连拍、裁剪区间，按顺序交付素材。也可以继续配音、逐句配镜、编辑多轨时间线、校字幕，再导出成片。

## 安装与首次使用

1. 在 Apple 芯片 Mac 上使用 macOS 26 或更新版本，建议预留 10 GB 空间。在发布页的 Assets 中下载 `shotAtlas-1.4.2-Mac-arm64.zip`，核对 SHA-256 后解压。将 `shotAtlas.app` 拖到「应用程序」。安装包使用本机临时签名，未经 Apple 公证。若系统拦截，请核实文件来源和校验值。
2. 首次启动会在用户的资源库内建立工作目录。程序会检查本机 FFmpeg 和 FFprobe，缺少时提示从上游下载约 49 MB 并校验。安装包已包含 CLIP 和 Whisper Base。
3. 从右上角齿轮进入「库维护 → 本地模型管理」，下载 Qwen3-VL。内存达到 16 GB 可选 4B，否则可先用 2B。设为默认后点「加载核验」。图文语义重排所需的 Embedding 2B 可以稍后安装。
4. 进入「原片管理」，选一小段原片试用。分析后在镜头库搜索、预览，选一个片段加入选片篮，再导出到文件夹。剪辑台的「键位」提供 shotAtlas、Premiere Pro、DaVinci Resolve、Final Cut Pro 四套预设。

## 用本机 Agent 安装

复制下面这段话给能操作本机的 Agent。

```text
请在我的 Mac 上部署 shotAtlas 1.4.2。先检查 Apple 芯片、macOS 26 或更高版本和可用空间，保留现有应用、原片和素材库。
从 https://github.com/tttzhif-collab/shotAtlas/releases/tag/v1.4.2 获取 shotAtlas-1.4.2-Mac-arm64.zip 和校验值。优先复用下载目录中的同名文件。校验 SHA-256 通过后再解压，安装到「应用程序」并启动。若系统拦截，请停止并报告，不修改系统安全设置。
按首启提示准备 FFmpeg 与 FFprobe。进入「库维护 → 本地模型管理」，内存达到 16 GB 选 Qwen3-VL 4B，否则选 2B，下载后设为默认，点击「加载核验」。不要上传素材或密钥。请报告应用路径、版本、模型核验结果和未完成的步骤。
```

## 数据与反馈

每台 Mac 单独建库。仓库和安装包均不附带使用者的原片、索引、工程或 API 密钥。联网下载模型、调用云端配音服务或外部 Agent 前请核对发送内容。点击「反馈」可通过飞书或邮件联系作者 TzhiF，发送报告前请检查个人信息及路径。

## 开发与打包

- 按照 [安装说明](INSTALL.md) 在全新目录执行 `bash setup-macos.sh`。源码构建与发布包的系统要求不同。
- `Launcher.swift` 启动原生窗口和本机服务，`server.py` 只监听本机回环地址，`web/` 提供界面。
- 安装依赖后运行 `node --test studio_timeline_test.cjs studio_tests/*_test.cjs` 检查时间线和音频逻辑。
- 分发构建需要独立的 CPython 3.12 运行环境。用 `package_runtime.py` 提取运行时，以 `build_app.py` 编译应用，再执行 `package_app.py`。请按 [第三方声明](notices/README.md) 获取并核对 OpenCV 所用 FFmpeg 的对应源码包，放到 `notices/ffmpeg-9.0.2.tar.xz`。该文件随安装包提供。

## 许可

shotAtlas 自有代码按 [GNU GPL 第 3 版](LICENSE)（`GPL-3.0-only`）发布，不提供担保。第三方库、模型及音效适用各自许可，见 [第三方声明](notices/README.md) 和 [音效说明](soundbank/LICENSE.txt)。示例中的品牌及商标归相应权利人所有。
