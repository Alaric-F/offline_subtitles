# C++ 主界面开发版

源码采用 Win32/C++17 主界面和独立的官方 Whisper/PyTorch 后端。用户可以选择 CPU 或 CUDA 组件，原有 .pt 模型继续直接加载。后端保持一个冻结入口，构建环境和交付目录均不包含 PySide6/Qt。已发布的 v0.1.1 保留原有 Qt 界面，可继续使用和回退。

这是供开发验证的组件布局，实际 Windows 检查以对应 Actions 运行记录为准。CUDA 组件仍包含所需 PyTorch/CUDA 库，体积和目标显卡兼容性需要分别验证。字幕文件名、日志/缓存和剩余时间等新增行为通过 [PR #2](https://github.com/Alaric-F/offline_subtitles/pull/2) 单独记录成品验收结果；下述基础结果不代替新增行为的验证。

## 已完成的 Windows CPU 验证

`7edafc6` 的[公开 CI](https://github.com/Alaric-F/offline_subtitles/actions/runs/47552416645)全部通过，基础已通过 PR #1 合入 `main`（`a6a3350`）。

- Linux 后端、文件和打包回归 69 项通过、1 项 Windows 专用测试跳过；Windows 源码 30 项通过，真实 FFmpeg 时间轴与 AAC 检查均执行。
- C++ CTest 3/3 通过；冻结后端通过无 Qt、能力查询、资产校验、自定义 `.pt` 推理及双音轨样片检查。
- 真实 Win32 GUI 完成短样片连续两次生成和取消，无遗留子进程，可以继续启动下一任务。
- 同一基础产品另完成 23 分 43 秒材料的真实 GUI CPU 任务，耗时 256.531 秒，取消退出 4.296 秒，输入与模型保持不变。
- 验证器保持 stdin 管道开启到进程退出，stdout/stderr 独立排空。

完整数字、组件大小与验收边界见 [Windows 原生基础验收](docs/windows-native-foundation-validation.md)。基础流程完成不代表识别时间已有人工真值；CUDA 和干净设备仍未实机验收。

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

本次新增输出功能需要配套的新语音组件，原有 `.pt` 模型可以继续使用。只替换界面而沿用旧版语音组件时，界面会提示更新组件。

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

构建会运行 C++ 进程协议回归，验证冻结后端没有 Qt，再运行能力查询、资产深度校验、自定义中文文件名 .pt 的真实 CPU 推理，以及真实双音轨英文样片转录，检查模型和视频保持原样。基础版还通过真实 C++ 界面选择素材、生成两次、取消并截图。自定义模型测试副本在临时目录使用，结束后删除。

上述基础检查已覆盖实际界面任务及完整材料处理。新增 UX 行为、显卡、干净设备和长音频质量分别记录验证结果，不能互相替代。

源码模式可以运行 main_worker.py --capabilities。SUBTITLE_APP_ASSETS 可以指定 assets 目录的绝对路径，未设置时沿用原有资产查找方式。模型通过任务的 model_path 字段独立指定。后端能力由 --capabilities 明确返回。

独立 native-develop.yml 为手动 CPU 开发构建，仅允许 develop 分支和公开仓库标准 Windows runner，产物按 3 天保留。运行前核实免费运行及存储额度和付费限制，此工作流只上传开发产物。

## 最新组件与布局结果

已验收基础产品与 `7edafc6` 源码一致。以下为该 CPU 基础组件的 ZIP 大小，新的 UX 组件需在其 Windows 构建后另行记录。

| 独立下载组件 | ZIP 字节数 |
|---|---:|
| 主程序 app | 286,211（约 286 KB） |
| Whisper CPU 后端 | 287,099,046 |
| 官方 base 模型 | 133,215,581 |
| 三包合计 | 420,600,838（约 421 MB） |

以上为 CPU 开发组件，不能当作 CUDA 包大小。仅更新主界面时可只替换 app 组件，保留后端和模型；完整组件的自动事务更新仍待完成。

公开 CI 的 Windows Python 检查 30 项通过，FFmpeg 已在源码测试阶段加入 PATH。C++ 三项 CTest 均通过，其中 `native-dpi-layout` 执行 18 组模拟 DPI/窗口几何检查，覆盖输入区滚动、Tab 聚焦可见性以及固定任务按钮、状态、进度和日志。它在真实 Windows 控件上模拟布局 DPI，目标窗口尺寸会限制在 runner 可用工作区；不是三套真实系统缩放设备的人工验收。

最终基础组件的无 Qt、能力查询、资产导入、自定义中文文件名 `.pt` 推理、样片转录、文件保持不变及真实 GUI 任务检查均通过。验证进程的 stdin 管道保持打开直到退出。新增文件名/覆盖确认、日志/缓存和 ETA 的 Windows 验收见 PR #2；GPU 与干净设备仍未实机验证，基础长音频处理通过不等同于字幕质量已有人工验收。
