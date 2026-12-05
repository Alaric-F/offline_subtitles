# 离线字幕工坊

面向 Windows 10/11 x64 的便携字幕 GUI，使用 **官方 OpenAI Whisper**。
最终范围：中文音轨生成中文 SRT，英文音轨生成英文 SRT；不包含翻译模型、互译或双语输出。

**v0.1.1 已修复初始化卡住，提供浅色界面和约 152 KB 的更新包。** 已在最终 Windows 程序上用 23 分 43 秒真实音频完成 CPU 两次转录、取消和工作进程断网验证，并通过原版/诊断版的更新与回退检查。详见 [Windows 验证记录](docs/windows-v0.1.1-validation.md)。GPU 尚无实机验证，字幕仍需校对。

`main` 源码采用 C++/Win32 主界面与独立官方 Whisper 后端，主程序、后端和模型分别管理；组件构建与协议见 [NATIVE_DEVELOP.md](NATIVE_DEVELOP.md)。已发布的 v0.1.1 仍使用 Qt 界面，可作为回退版本。基础 Windows GUI 的样片、完整材料和取消验收已通过，见 [基础验收记录](docs/windows-native-foundation-validation.md)。文件名、覆盖确认、日志和 ETA 等新行为通过 [PR #2](https://github.com/Alaric-F/offline_subtitles/pull/2) 单独记录验收。

## v0.1.1 初始化修复与浅色界面

本次修复 Windows 工作进程在初始化 NumPy/PyTorch 时与取消监听线程发生的管道死锁。长音频继续由官方 Whisper `transcribe()` 处理，恢复官方默认的重复检测与温度回退，没有增加自定义切片拼接。界面改为浅色。

已有 v0.1.0 完整包或初始化诊断版的用户，只需下载约 **152 KB**（151,971 字节）的 `OfflineSubtitles-windows-x64-hotfix.zip`，见 [Releases](https://github.com/Alaric-F/offline_subtitles/releases)。

1. 关闭程序及正在运行的字幕任务，解压 hotfix ZIP。
2. 双击 `apply_hotfix.cmd`，按提示拖入含有 `OfflineSubtitles.exe` 的现有软件文件夹并回车。
3. 提示完成后，仍从原文件夹运行 `OfflineSubtitles.exe`。

更新只核验并替换两个 EXE，不复制或全量校验运行库和模型，也不新建完整软件目录。原 EXE 保存在程序目录中的 `.offline-subtitles-hotfix-*` 回退目录；需要撤销时运行同一更新包内的 `rollback_hotfix.cmd`，选择同一个程序文件夹。模型、设置和输出保留原位。

旧的约 141 MB 初始化诊断更新只增加阶段日志，未解决死锁，已由本修复替代。首次使用仍需先解压下方完整包，再安装本修复。

## 首次安装完整包

GPU 紧凑包合计约 **2.25 GB**，相比此前约 3.62 GB 的 ZIP 包减少约 **38%**。Release 提供免登录的分卷下载入口，包含完整 CUDA 运行库、FFmpeg 和多语言 `base` 模型。[打开 Release 下载页面](https://github.com/Alaric-F/offline_subtitles/releases/tag/v0.1.0)

下载全部 3 个分段，可同时下载。

- [第 1 段，约 1.07 GB](https://github.com/Alaric-F/offline_subtitles/releases/download/v0.1.0/OfflineSubtitles-windows-x64.7z.001)
- [第 2 段，约 1.07 GB](https://github.com/Alaric-F/offline_subtitles/releases/download/v0.1.0/OfflineSubtitles-windows-x64.7z.002)
- [第 3 段，约 101 MB](https://github.com/Alaric-F/offline_subtitles/releases/download/v0.1.0/OfflineSubtitles-windows-x64.7z.003)

将全部分段放在同一文件夹，保留文件名和 `.001`、`.002`、`.003` 扩展名，用 7-Zip 打开第 1 段解压。保留完整的 `OfflineSubtitles` 目录，按上方说明安装 v0.1.1 修复后，双击 `OfflineSubtitles.exe` 启动。[7-Zip 官方网站](https://www.7-zip.org/)

Release 链接支持兼容下载器断点续传和多线程下载，实际速度取决于线路。分卷由已验证的 7z 包直接分割而成，重新拼接的 SHA-256 已核对一致。每段文件的 SHA-256 可用于下载后校验。[下载校验清单](https://github.com/Alaric-F/offline_subtitles/releases/download/v0.1.0/SHA256SUMS)

## 界面预览

![离线字幕工坊 v0.1.1 的浅色界面](evidence/gui-windows-v0.1.1.png)

截图来自最终打包的 Windows v0.1.1 程序，展示启动后的浅色界面。

## v0.1.1 使用流程

以下对应已发布的 Qt 版本。C++ 主线组件的输出与日志规则见 [原生版说明](NATIVE_DEVELOP.md)。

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

## 配置与模型选择建议

| 项目 | 建议 |
|---|---|
| 系统与 CPU | Windows 10/11 x64，建议使用现代多核 x64 处理器。CPU 模式适合没有独立显卡的设备 |
| 内存 | 建议从 8 GB RAM 和 `base` 模型起步。更大的模型或较长素材需要预留更多内存，并用实际素材测试 |
| 磁盘 | 为 GB 级便携目录、额外模型、音频缓存和字幕输出预留空间，保留 WAV 时还需考虑素材总时长。源码构建建议至少 20 GB 可用空间 |
| 可选 GPU | 使用兼容所带 CUDA 运行库的 NVIDIA 显卡和驱动，自动设备会在 CUDA 可用时使用 CUDA |
| 模型选择 | 默认使用多语言 `base`，可按内存、显存和素材尝试 `tiny`、`small`、`medium` 或 `large-v3`，并提前准备对应模型 |
| 显存不足 | 选择较小模型、关闭占用显存的其他程序，或选择 CPU |

模型必须是多语言版，不能使用仅支持英文的 `.en` 模型满足中文需求。
Whisper 的准确率、断句和静音误识别与素材有关；清理标记不等于消除所有幻觉。含专业术语或长时间背景音乐的结果需要人工复核。
处理速度、内存和显存占用随模型、硬件及素材变化，请用自己的素材评估。

字幕整体或局部提前的排查、集成候选中的 PTS 修复，以及完整 `small` / 词对齐实测，见 [时间轴验证记录](docs/timeline-validation.md)。目前缺少原 MKV 和人工时间真值，尚未确认症状完全解决；软件默认模型调用与解码参数保持不变。

Qwen3-ASR、SenseVoice、Paraformer、Parakeet 等候选的官方能力、时间戳路径与部署成本核对，见 [模型选型调查](docs/asr-selection.md)。目前未切换默认后端；候选模型尚需本项目实际音频与最终 Windows 程序验收。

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

生成 ZIP 及 SHA-256 文件。需要更小的 GPU 下载包时，可安装 7-Zip，使用 `--format 7z` 选择更强的 LZMA2 压缩。

```powershell
.\.venv-win\Scripts\python.exe scripts\package_release.py dist\OfflineSubtitles --format 7z
```

生成 `.7z` 和对应的 `.sha256` 文件，保留完整的 CUDA 运行库和模型。压缩自动使用可用 CPU 线程，通常更耗时，实际大小以构建产物为准。Windows 10 可用 7-Zip 解压，Windows 11 需要支持 7z 的解压工具或系统版本。压缩脚本保留已有的同名归档和校验文件。

## 云端 Windows 构建

仓库包含 `.github/workflows/windows-build.yml`，使用 `windows-2022` runner。已关闭推送触发，只允许在 Actions 页面手动运行。运行前必须确认剩余免费运行/存储额度，并确保超额付费已禁用，然后勾选 free_usage_confirmed。该勾选项不是账单限额的技术保证。
FFmpeg 9.1 Windows 静态发行版的下载地址和 SHA-256 已固定，且已与发行方公布的校验值核对；无需手工填写输入。工作流会再次验证下载的文件。
默认创建含 CUDA 运行库的 7z 包，可通过 `archive_format` 选择 ZIP。普通 runner 上只能做 CPU 验证。构建产物与验证记录分别作为 artifacts 保存。工作流使用 pip 下载缓存复用依赖，依赖安装后的测试和打包仍会执行。

项目要求不使用任何付费功能；运行前应核实可用免费额度及付费限制。首次构建曾主动取消，2026-12-05 的后续构建已通过 Windows EXE 自动检查。实际结果请查看 GitHub Actions 的运行状态和 `windows-build-evidence` artifact。工作流会对打包后的程序运行真实多音轨英文样片，最后输出所选格式的便携包和 SHA-256，并检查归档完整性。Codex Cloud 源码开发环境为 Linux，Windows 构建由 GitHub runner 完成。

## Windows 目标机验收

将整个便携目录复制到目标机的一个中文且含空格的路径。使用没有 Python/FFmpeg/CUDA Toolkit 的干净 Windows 用户环境，并关闭网络后运行：

- 直接双击 GUI，检查无缺失 DLL、界面能显示、视频拖放可用；验证 100% / 150% DPI。
- 用实际中文和英文素材分别生成原文 SRT，检查语言、时间轴和中文显示。
- 用至少两条音轨的文件核对选择确实生效，而非始终转录第一条音轨。
- 在支持 CUDA 的 NVIDIA 显卡上运行，记录显卡型号、驱动、显存峰值、处理时长，并验证 CPU 模式。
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
