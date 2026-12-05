# C++ 主界面开发版

develop 分支正在将桌面界面迁移到 Win32/C++17。此阶段使用一个独立的官方 Whisper/PyTorch 后端，用户可以选择 CPU 或 CUDA 组件，原有 .pt 模型继续直接加载。后端保持一个冻结入口，构建环境和交付目录均不包含 PySide6/Qt。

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

界面设置保存在 %LOCALAPPDATA%/OfflineSubtitles/settings.json。字幕输出目录由用户选择，每个任务使用独立子目录保存 job.json、日志和字幕。构建组件不打包 settings、outputs 或验证音频。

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
