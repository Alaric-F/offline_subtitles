# 离线字幕工坊

面向 Windows 10/11 x64 的便携字幕 GUI，使用 **官方 OpenAI Whisper**。
最终范围：中文音轨生成中文 SRT，英文音轨生成英文 SRT；不包含翻译模型、互译或双语输出。

**交付状态：源码已实现并在 Linux CPU 环境完成部分验证；尚未生成或验证 Windows 可执行文件。**
具体证据及未完成项目见 [VALIDATION.md](VALIDATION.md)。本目录不是已验收的 Windows 便携程序。

## 使用流程

1. 拖入一个本地视频，或点击“选择视频”。
2. 选择音轨。界面显示 FFprobe 流索引、语言标签、编码、声道和标题；标签缺失时需要手动核对语言。
3. 选择原音语言（中文 / 英语）、Whisper 模型和运行设备。
4. 清理标记用英文分号分隔，例如 `>>; [LAUGH]; [MUSIC]`。按字面、不区分大小写删除；清空表示不清理。
5. 选择输出目录，以及成功后是否保留 WAV。
6. 点击“生成字幕”。结束后可打开输出目录查看 SRT 和日志。

每次生成一个独立目录，例如 `subtitles-20261205-153000-xxxxxxxx/`：

```text
subtitles.en.srt  # 或 subtitles.zh.srt；UTF-8 BOM，便于 Windows 播放器识别
job.json          # 任务参数
run.log           # 处理记录、错误堆栈
ffmpeg.log        # 音轨提取错误
audio.wav         # 16 kHz / 单声道 / PCM；是否保留由开关控制
```

原视频只读。不会烧录字幕，不会覆盖已有任务目录。失败或取消时保留已产生的 WAV 和日志；提取阶段取消的 WAV 可能不完整。
成功且未勾选保留时删除 WAV。若删除失败，保留成功生成的字幕并记录清理警告。

进度由提取和 Whisper 音频帧处理进度组成，**不是剩余时间预测**。模型加载和单段解码期间可能短暂停留。
取消先发送中止请求，5 秒后仍未退出则终止工作进程树，包括 FFmpeg。

## RTX 3050 Ti Laptop 4 GB 建议

| 选项 | 建议 |
|---|---|
| 默认 | 多语言 `base` + 自动设备（CUDA 可用时使用 CUDA） |
| 更高识别质量 | 尝试多语言 `small`；需在目标机测试显存峰值和速度 |
| 显存不足 | 改用 `base`、关闭占用显存的其他程序，或选择 CPU |
| RTX 4070 Ti | 可重新评估 `small` / `medium` / `large-v3`；先准备对应模型并实测 |

模型必须是多语言版，不能使用仅支持英文的 `.en` 模型满足中文需求。
Whisper 的准确率、断句和静音误识别与素材有关；清理标记不等于消除所有幻觉。含专业术语或长时间背景音乐的结果需要人工复核。
当前未实测目标显卡，不承诺特定速度或显存峰值。

## 真正的便携包

采用 PyInstaller **onedir 文件夹分发**：

```text
OfflineSubtitles/
  OfflineSubtitles.exe       # GUI
  subtitle-worker.exe        # 独立计算进程
  _internal/                # Python、Qt、PyTorch、CUDA 用户态库等
  assets/
    bin/ffmpeg.exe
    bin/ffprobe.exe
    models/whisper/base.pt
    manifest.json           # 资产来源和 SHA-256
    licenses/ffmpeg/
  licenses/                 # Python 依赖的许可证
  verification/             # Windows 构建后实际运行的验证记录
```

必须复制整个文件夹。目标机无需安装 Python、FFmpeg 或 CUDA Toolkit；使用 GPU 仍需操作系统已安装兼容的 NVIDIA 驱动。
准备/构建阶段需要网络，交付后的应用只加载本地模型路径，缺失时明确报错，不自动下载。
CUDA 运行库体积较大，便携包预计是 GB 级；这不是一个几十 MB 的单文件程序。
当前工作区 `assets/bin` 中的是 Linux 测试组件，**不能用作 Windows 交付**。Windows 构建脚本会从指定目录加入 Windows EXE。

## 在 Windows 上构建

需要 Windows x64、Python 3.11 x64、联网和充足磁盘空间（建议至少 20 GB 可用）。
准备可信来源的 **Windows x64 静态 FFmpeg** 发行版，确认包含 `ffmpeg.exe`、`ffprobe.exe` 和许可证。
可从 [FFmpeg 官方下载页](https://ffmpeg.org/download.html#build-windows) 进入发行版网站，保留其来源和校验信息。

在项目目录的 PowerShell 中执行（路径替换为实际位置）：

```powershell
.\scripts\build_windows.ps1 `
  -FfmpegDirectory 'C:\tools\ffmpeg\bin' `
  -FfmpegLicense 'C:\tools\ffmpeg\LICENSE'
```

脚本将：

1. 建立 `.venv-win`，安装固定版本官方 Whisper、Qt 和 PyTorch 2.7.1 CUDA 12.8 运行库。
2. 下载并校验 `base` 模型，复制 Windows FFmpeg 和许可证，生成资产清单。
3. 运行测试，再用 PyInstaller 生成 GUI 和工作进程。
4. 启动**打包后的 EXE**，校验资产、执行 CPU 模型推理并启动 GUI 截图。
5. 保存 `dist/OfflineSubtitles/verification/report.json` 及各项日志。

以上任一步失败即退出。成功只代表构建机上的自动检查通过，仍需后面的目标机验收。

可选参数：

```powershell
# 额外包含 small；准备阶段会联网下载
.\scripts\build_windows.ps1 -FfmpegDirectory 'C:\tools\ffmpeg\bin' `
  -FfmpegLicense 'C:\tools\ffmpeg\LICENSE' -WhisperModels base,small

# 已提前准备模型时不再下载模型（pip 依赖安装仍可能联网）
# 在上述构建命令后加 -SkipDownload

# 仅需 CPU 的构建可加 -CpuOnly；此包不能用于 CUDA 验收
```

构建成功后，可使用 ZIP64 打包，避免普通 ZIP 工具的大文件限制：

```powershell
.\.venv-win\Scripts\python.exe scripts\package_release.py dist\OfflineSubtitles
```

生成 ZIP 及 SHA-256 文件。压缩脚本不覆盖同名 ZIP。

## 云端 Windows 构建

仓库包含 `.github/workflows/windows-build.yml`，使用 `windows-2022` runner。已关闭推送触发，只允许在 Actions 页面手动运行。运行前必须确认剩余免费运行/存储额度，并确保超额付费已禁用，然后勾选 free_usage_confirmed。该勾选项不是账单限额的技术保证。
FFmpeg 9.1 Windows 静态发行版的下载地址和 SHA-256 已固定，且已与发行方公布的校验值核对；无需手工填写输入。工作流会再次验证下载的文件。
默认创建含 CUDA 运行库的包，但普通 runner 上只能做 CPU 验证。构建产物与验证记录分别作为 artifacts 保存。

用户要求不使用任何付费功能。首次构建已主动取消，尚未验证 Windows EXE；在确认免费额度及禁止超额付费前不要重跑。实际构建结果请查看 GitHub Actions 的运行状态和 `windows-build-evidence` artifact。工作流还会对打包后的程序运行真实多音轨英文样片，最后输出 ZIP64 便携包和 SHA-256。当前 Codex Cloud 开发环境仍为 Linux，Windows 构建由 GitHub runner 完成。

## Windows 目标机验收

将整个便携目录复制到目标机的一个中文且含空格的路径。使用没有 Python/FFmpeg/CUDA Toolkit 的干净 Windows 用户环境，并关闭网络后运行：

- 直接双击 GUI，检查无缺失 DLL、界面能显示、视频拖放可用；验证 100% / 150% DPI。
- 用实际中文和英文素材分别生成原文 SRT，检查语言、时间轴和中文显示。
- 用至少两条音轨的文件核对选择确实生效，而非始终转录第一条音轨。
- 在目标 RTX 3050 Ti 上选择 CUDA 运行，记录驱动、显存峰值、处理时长；同时验证 CPU 模式。
- 分别勾选/取消保留 WAV；对比原视频 SHA-256，确认未被修改。
- 在提取和转录阶段分别取消，确认进程结束、无遗留 FFmpeg、无“成功”误报。
- 检查无音轨/损坏文件、只读输出目录、缺失模型、显存不足时的反馈和日志。

有 Python 的 Windows 验证机也可补跑真实素材自动检查：

```powershell
python scripts\verify_windows.py --bundle dist\OfflineSubtitles `
  --sample-video 'D:\素材\中文 视频.mkv' --language zh --track 2 --device cuda
```

`--track` 是 FFprobe 的绝对流索引（与 GUI 显示的 `#索引` 一致），不是第几条音轨。
报告中的 `manual_acceptance: NOT_RUN` 表示人工目标机项目没有被自动脚本冒充完成。

## 开发与测试

```bash
python -m venv .venv
# 根据系统选择 CPU 或 CUDA PyTorch；示例为 CPU
.venv/bin/python -m pip install torch==2.7.1 --index-url https://download.pytorch.org/whl/cpu
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q
```

从源码启动需要提前准备本机的 FFmpeg 和模型：

```bash
.venv/bin/python scripts/prepare_assets.py --ffmpeg-dir /usr/bin --ffmpeg-license /usr/share/doc/ffmpeg/copyright
.venv/bin/python main.py
```

Windows 源码开发使用 `.venv-win\Scripts\python.exe` 和 Windows 版 FFmpeg。
`tests/test_pipeline.py` 用真实 FFmpeg + 替身识别器验证流程；它不证明识别质量。
`verify_source.py` 使用真实模型，并在 Python 推理进程中禁止 socket 连接，但不等同于 Windows 断网验收。

## 第三方组件

官方 [OpenAI Whisper](https://github.com/openai/whisper)、[PyTorch](https://pytorch.org/)、[Qt for Python](https://doc.qt.io/qtforpython-6/)、[FFmpeg](https://ffmpeg.org/)。
Whisper 使用 MIT 许可；Qt/PySide 和 FFmpeg 的分发要求由所选构建的许可证决定。
构建保留依赖许可证、FFmpeg 发行版许可证及模型来源清单；对外分发时同时保留相应许可文件和适用的源码获取信息。
