# C++ 主界面开发版

源码采用 Win32/C++17 主界面和独立的官方 Whisper/PyTorch 后端。用户可以选择 CPU 或 CUDA 组件，原有 .pt 模型继续直接加载。后端保持一个冻结入口，构建环境和交付目录均不包含 PySide6/Qt。已发布的 v0.1.1 保留原有 Qt 界面，可继续使用和回退。

这是供开发验证的组件布局，实际 Windows 检查以对应 Actions 运行记录为准。CUDA 组件仍包含所需 PyTorch/CUDA 库，体积和目标显卡兼容性需要分别验证。

## 已完成的 Windows CPU 验证

develop 提交 f19bb18 的[组件构建](https://github.com/Alaric-F/offline_subtitles/actions/runs/47540716058)已成功完成。

- C++ 进程协议与后端能力测试共 2 项通过。
- Python 检查共 17 项通过、5 项跳过。跳过的 5 项依赖真实 FFmpeg，执行时该目录尚未加入测试搜索路径，后续冻结后端的真实样片检查已执行。
- 冻结后端通过能力查询、无 Qt 检查、资产 SHA-256 深度校验，以及中文自定义文件名 .pt 的真实 CPU 推理。
- 双音轨英文短样片成功生成字幕，选取流索引 2，输入视频和模型哈希保持一致，临时 WAV 已清理。
- 验证器保持 stdin 管道开启到进程退出，stdout/stderr 独立排空，相关管道回归和超时日志检查通过。
- C++ 界面成功启动并生成 BMP 截图。界面中的完整交互流程、CUDA、干净设备断网和用户长素材仍待验收。

[CPU 开发组件合集](https://github.com/Alaric-F/offline_subtitles/actions/runs/47540716058/artifacts/15941194055)为 420,593,146 字节，约 420.6 MB，包含独立 app、CPU 后端、模型 ZIP 和校验清单。各组件精确大小及 SHA-256 见合集内 native-dev-components.json。此数值对应 CPU 开发版，CUDA 组件大小需要单独构建测量。构建产物按 3 天保留。

## 目录布局

    OfflineSubtitlesNative/
      offline-subtitles-native.exe
      LICENSE
      licenses/
      backends/whisper/
        subtitle-worker.exe
        _internal/
        assets/bin/ffmpeg.exe
        assets/bin/ffprobe.exe
        assets/manifest.json
        assets/licenses/ffmpeg/
        licenses/
        build-environment.txt
      models/whisper/base.pt

主程序、后端和模型分别生成 ZIP，解压到同一目录即可组成以上布局。主程序更新可以单独下载 app 包，模型与后端仅在需要更新时下载。CPU/CUDA 包使用同一个默认安装位置，一次选择一个。需要并存时，可以将两个后端分别保存在独立目录，并在界面选择所需的 subtitle-worker.exe。

界面设置保存在 %LOCALAPPDATA%/OfflineSubtitles/settings.json。字幕默认直接保存在视频所在目录，文件名为“视频文件名.srt”。“输出位置”和“字幕文件名”可分别修改。构建组件不打包设置、日志、缓存、输出或验证音频。

同名字幕存在时先询问是否覆盖，默认选择“否”。界面在询问前记录原字幕的 SHA-256；后端启动时重新核对，确认后发生的修改或删除（包括等待目录授权期间）会要求重新确认。选择“是”后，任务成功才原子替换完整字幕；失败或取消保留旧字幕。保存前还会检查任务期间的文件变化。默认清理 `>>`、`[LAUGH]`、`[LAUGHTER]`、`[MUSIC]`、`[APPLAUSE]`，界面不再显示标记编辑项。

日志在实际主程序目录的 `logs/<任务ID>/` 下，通过“打开日志”查看。开始和结束任务时清理超过 3 天的已结束日志；总量超过 50 MiB 时优先删除最旧的已结束任务日志。当前任务不会被清理，单份 run.log 在 5 MiB 轮转，并保留一份备份。临时音频在程序目录 `cache/<任务ID>/` 下，成功后清理；失败、取消的缓存最多保留 7 天或 1 GiB。用户模型、字幕输出和未知文件不参与清理。

程序目录无写入权限时，界面提供系统授权入口。独立助手只给当前用户授予 `logs` 和 `cache` 两个目录的写入权限，界面和推理进程继续使用普通用户权限。拒绝授权会停止启动任务；设置仍保存在用户目录。真实 UAC 提示的人工验收与自动 ACL 范围检查分别记录。

任务显示已用时间；转录积累足够真实进度后显示预计剩余时间。解码重试或进度停留时显示“剩余时间待更新”，不会继续倒数到零并假装完成。保存字幕和取消分别显示收尾与取消状态。

现有用户可以在界面直接选择自己保存的官方 Whisper .pt 文件。文件名可自定义，原始文件按只读方式加载。此阶段支持 whisper 识别后端和中文、英语原文转录。

## Windows 构建

需要 Windows x64、Python 3.11、Visual Studio 2022 C++ 桌面工具、CMake 3.24+，以及 Windows 版 FFmpeg/FFprobe 和对应许可证。CPU/CUDA 后端分别使用 .venv-native-backend-cpu 和 .venv-native-backend-cuda。

    $build = @{
      FfmpegDirectory = 'C:\tools\ffmpeg\bin'
      FfmpegLicense = 'C:\tools\ffmpeg\LICENSE'
      Backend = 'cpu'
      ModelPath = 'D:\模型\base.pt'
      OutputDirectory = 'dist\native-develop-test'
    }
    .\scripts\build_native_windows.ps1 @build

不指定 ModelPath 时，构建阶段使用现有资产准备脚本下载并校验官方多语言 base。用户已保存的模型可以通过 ModelPath 复用。使用 Backend cuda 构建 CUDA 12.8 后端，GPU 检查仍需目标显卡环境。

成功输出目录包含 OfflineSubtitlesNative、packages 和 verification。输出目录需要使用新名称，以保留先前可运行的开发版。

packages 目录提供 app、所选后端和模型的独立 ZIP、SHA-256 及 native-dev-components.json。当前脚本负责构建和组件打包，组件替换由用户在关闭程序后进行。模型和设置独立保存。

## 自动检查

构建会运行 C++ 进程协议回归，验证冻结后端没有 Qt，再运行能力查询、资产深度校验、自定义中文文件名 .pt 的真实 CPU 推理，以及真实双音轨英文样片转录，检查模型和视频保持原样。最后启动 C++ 界面生成 BMP 截图。自定义模型测试副本在临时目录使用，结束后删除。

上述检查覆盖界面启动和后端真实任务。实际 C++ 界面交互、显卡、干净设备断网和长音频质量仍需分别验收。验证报告记录各项实际结果。

源码模式可以运行 main_worker.py --capabilities。SUBTITLE_APP_ASSETS 可以指定 assets 目录的绝对路径，未设置时沿用原有资产查找方式。模型通过任务的 model_path 字段独立指定。后端能力由 --capabilities 明确返回。

独立 native-develop.yml 为手动 CPU 开发构建，仅允许 develop 分支和公开仓库标准 Windows runner，产物按 3 天保留。运行前核实免费运行及存储额度和付费限制，此工作流只上传开发产物。

## 最新组件与布局结果

[run 47542913248](https://github.com/Alaric-F/offline_subtitles/actions/runs/47542913248) 对 `cd23a67` 的 Windows MSVC 构建和冻结组件验证通过。主程序 EXE 为 568,832 字节，独立 worker EXE 为 37,262,884 字节。

| 独立下载组件 | ZIP 字节数 |
|---|---:|
| 主程序 app | 285,527（约 286 KB） |
| Whisper CPU 后端 | 287,099,609 |
| 官方 base 模型 | 133,215,581 |
| 三包合计 | 420,600,717（约 421 MB） |

以上为 CPU 开发组件，不能当作 CUDA 包大小。仅更新主界面时可只替换 app 组件，保留后端和模型；完整组件的自动事务更新仍待完成。

本次 Python 检查 17 项通过、5 项因测试阶段未找到 FFmpeg 跳过；随后最终组件的真实双音轨样片转录通过。C++ 三项 CTest 均通过，其中 `native-dpi-layout` 执行 18 组模拟 DPI/窗口几何检查，覆盖输入区滚动、Tab 聚焦可见性以及固定任务按钮、状态、进度和日志。它在真实 Windows 控件上模拟布局 DPI，目标窗口尺寸会限制在 runner 可用工作区；不是三套真实系统缩放设备的人工验收。

最终组件的无 Qt、能力查询、资产导入、自定义中文文件名 `.pt` 推理、样片转录、文件保持不变及 GUI 启动截图检查均通过。验证进程的 stdin 管道保持打开直到退出。新的 C++ 界面完整操作流程、用户长音频、GPU 与干净设备仍需继续验收。
