# Windows 原生界面预览

这是独立的 Win32 / C++17 主程序原型。现有 Python 界面、推理运行库和模型保持独立，安装此预览不替换旧程序。尚未完成 Windows 实机端到端验证，不应作为已修复的正式版本交付。

## 构建与检查

使用 Windows 10/11、Visual Studio 2022 的 Desktop development with C++ 工具和 CMake 3.24+。

```powershell
cmake -S native/windows -B build/native -A x64 -DNATIVE_BUILD_TESTS=ON
cmake --build build/native --config Release
ctest --test-dir build/native -C Release --output-on-failure
New-Item -ItemType Directory -Force artifacts/native-verification
& build/native/Release/offline-subtitles-native.exe --gui-smoke artifacts/native-verification/gui-smoke.bmp
```

`--gui-smoke` 打开真实界面，经过布局和绘制后用 GDI 保存一次 BMP 并退出。应同时确认退出码为 0、图片可读、中文和控件布局正常。它只检查界面启动与绘制，不验证模型推理。

进程协议回归测试覆盖 UTF-8 分片输出、stdout/stderr 同时读取、保持 stdin 打开、重复运行、协作取消、5 秒后强制结束、工作进程崩溃后的子进程清理，以及过量日志时保留终止通知。测试使用轻量假后端，不执行语音识别。实际音频、CPU 离线识别、内存和模型正确性必须由打包后的真实后端另行验证。

唯一第三方源码依赖是 nlohmann/json 3.11.3，使用官方仓库固定提交 `9cca280a4d0ccf0c08f47a99aa71d1b0e52f8d03` 的压缩包，并校验 SHA-256 `0dbc5e40a01ff142e7e68c03e85247a4dcede2f592d12d3677dee3664d17975a`。第一次配置需要联网下载构建依赖。程序运行时不下载组件或模型。MSVC 使用静态 CRT。

## 试用与回退

将生成的 `offline-subtitles-native.exe` 放在单独文件夹，运行后选择已安装的 `subtitle-worker.exe`。默认查找原生程序旁的同名推理程序。选择推理程序会尝试找到其 `assets/models/whisper/base.pt`。

当前兼容旧后端的 `--probe` 与 `--worker` 协议。由于旧后端会忽略额外模型路径，预览只允许选择该后端目录 `assets/models/whisper` 内已打包的 `tiny/base/small/medium/large-v3.pt`，提交前检查文件等价性。其他 `.pt` 与 `.json` 选择会明确报错，保持原始文件不变。完成后端能力协商和自定义模型适配后，才可启用这些选择。当前不发送可能被旧后端静默忽略的 `model_path` / `recognizer` 字段。

配置单独保存在 `%LOCALAPPDATA%/OfflineSubtitles/settings.json`，包括推理程序、模型、输出目录、语言、设备和清理标记。不复制模型或大型依赖。配置保存使用临时文件与原子替换；无法解析的设置会尝试备份。每次任务在输出根目录下新建一个小任务目录，只保存 `job.json`、日志和实际输出。取消或失败时保留任务文件。

回退时关闭预览，直接运行旧程序。原生界面不会覆盖旧执行文件、运行依赖、模型或既有字幕。

## 后端协议约定

- 启动 `subtitle-worker.exe --probe FILE`。成功返回一行 UTF-8 JSON `{"type":"probe","data":{"streams":[...],"format":{...}}}`，随后退出 0。音轨仅取 `codec_type == "audio"`，`track` 使用 ffprobe 的绝对流 `index`。
- 启动 `subtitle-worker.exe --worker JOB_CONFIG.json`。配置采用 UTF-8，字段为 `video, output_dir, track, language, model, device, markers, keep_wav`。`language` 为 `en/zh`，`device` 为 `auto/cpu/cuda`，`markers` 为数组。
- stdout 为逐行 UTF-8 JSON。识别 `progress`（`stage, percent`）、`done`（`output, segments` 和可选 `warnings`）、`error`（`message`）、`cancelled`。stderr 为可读日志。非法或未知文本也显示在日志中。
- `done` 表示字幕已保存，实际任务结束仍等待进程退出。期间保留取消与无输出诊断，避免后端保存完成后卡住而锁死界面。
- 主程序整个任务期间保持 stdin 打开，取消时只发送一次 `cancel\n`。5 秒后仍未退出则终止 Windows Job Object 中整个进程树。窗口关闭采用相同过程。父进程异常退出时，Job Object 的 kill-on-close 负责清理后端子进程。
- 后端以暂停状态启动，在恢复执行前加入 Job Object；只继承 stdin/stdout/stderr 三个管道句柄。两条独立读取线程通过有界邮箱和合并后的 `PostMessage` 通知 UI。60 秒没有新输出会显示阶段诊断，界面仍可取消。后端退出会清理仍然存活、持有管道的子进程。

未来协商接口应明确报告支持的配置版本、`model_path` 与 `recognizer` 能力、可用设备和实际使用设备。主程序应在得到支持声明后才提交自定义模型。此目录不实现推理、模型转换、量化或翻译。
