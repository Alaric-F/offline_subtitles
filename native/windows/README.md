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

`--layout-smoke REPORT.json` 在 Windows 上检查 100% / 150% / 200% 的控件布局，覆盖较小工作区与高级设置展开/收起。它使用真实控件与窗口矩形，模拟布局 DPI，报告实际系统 DPI，不声称切换了显示器缩放。检查生成、取消、打开目录、阶段和进度始终在客户区内，并检查输入区滚动范围和聚焦自动显露。此检查已接入 CTest。输入区可滚动，任务按钮和状态固定；初始窗口、最小尺寸与跨显示器调整均限制在可用工作区。

输入框内 Enter 在可生成时开始任务；组件路径尚未检查时先检查组件。任务中 Esc 请求取消。下拉列表展开时保留其原生键盘行为，日志和文件路径的多行区域内 Enter 不会启动任务。

进程协议回归测试覆盖 UTF-8 分片输出、stdout/stderr 同时读取、保持 stdin 打开、重复运行、协作取消、5 秒后强制结束、工作进程崩溃后的子进程清理，以及过量日志时保留终止通知。测试使用轻量假后端，不执行语音识别。实际音频、CPU 离线识别、内存和模型正确性必须由打包后的真实后端另行验证。

唯一第三方源码依赖是 nlohmann/json 3.11.3，使用官方仓库固定提交 `9cca280a4d0ccf0c08f47a99aa71d1b0e52f8d03` 的压缩包，并校验 SHA-256 `0dbc5e40a01ff142e7e68c03e85247a4dcede2f592d12d3677dee3664d17975a`。第一次配置需要联网下载构建依赖。程序运行时不下载组件或模型。MSVC 使用静态 CRT。

## 试用与回退

将生成的 `offline-subtitles-native.exe` 放在单独文件夹，运行后选择已安装的 `subtitle-worker.exe`。默认查找原生程序旁的同名推理程序。选择推理程序会尝试找到其 `assets/models/whisper/base.pt`。

启动后异步运行 `--capabilities` 检查所选语音组件。仅当组件成功退出并声明支持协议 v1、Whisper、`.pt` 以及自定义路径时，主程序才会发送 `recognizer: "whisper"` 与绝对 `model_path`，直接读取用户选择的原始权重。不转换、复制或改名模型。`.json`、ONNX 与其他格式当前明确不支持。

旧组件没有能力接口时，自动进入兼容模式，只允许该组件目录 `assets/models/whisper` 内已打包的 `tiny/base/small/medium/large-v3.pt`，提交前检查文件等价性，也不发送旧组件会忽略的扩展字段。能力检查可取消，15 秒超时后请求取消，再等待最多 5 秒结束进程组。即使组件检查失败，仍可在高级设置中更换组件。

默认优先使用主程序旁 `backends/whisper/subtitle-worker.exe`，兼容旧的同级 `subtitle-worker.exe`。模型优先查找主程序旁 `models/whisper/base.pt`，同时保留旧组件的资产布局与用户目录模型的兼容查找。用户可以选择任何已有本地 `.pt` 路径，无需放到程序目录。组件位置放在可折叠的高级设置中。

配置单独保存在 `%LOCALAPPDATA%/OfflineSubtitles/settings.json`，包括推理程序、模型、输出目录、语言、设备和清理标记。不复制模型或大型依赖。配置保存使用临时文件与原子替换；无法解析的设置会尝试备份。每次任务在输出根目录下新建一个小任务目录，只保存 `job.json`、日志和实际输出。取消或失败时保留任务文件。

回退时关闭预览，直接运行旧程序。原生界面不会覆盖旧执行文件、运行依赖、模型或既有字幕。

## 后端协议约定

- 启动 `subtitle-worker.exe --probe FILE`。成功返回一行 UTF-8 JSON `{"type":"probe","data":{"streams":[...],"format":{...}}}`，随后退出 0。音轨仅取 `codec_type == "audio"`，`track` 使用 ffprobe 的绝对流 `index`。
- 启动 `subtitle-worker.exe --capabilities`。当前接收 `{"type":"capabilities","protocol_version":1,"recognizers":["whisper"],"model_formats":["pt"],"supports_model_path":true,"device_requests":["auto","cpu","cuda"]}`。必须等待进程成功退出，并将声明绑定到实际查询的组件路径；失败、取消或切换组件后不会继续使用旧声明。
- 启动 `subtitle-worker.exe --worker JOB_CONFIG.json`。配置采用 UTF-8，字段为 `video, output_dir, track, language, model, device, markers, keep_wav`。`language` 为 `en/zh`，`device` 为 `auto/cpu/cuda`，`markers` 为数组。
- stdout 为逐行 UTF-8 JSON。识别 `progress`（`stage, percent`）、`done`（`output, segments` 和可选 `warnings`）、`error`（`message`）、`cancelled`。stderr 为可读日志。非法或未知文本也显示在日志中。
- `done` 表示字幕已保存，实际任务结束仍等待进程退出。期间保留取消与无输出诊断，避免后端保存完成后卡住而锁死界面。
- 主程序整个任务期间保持 stdin 打开，取消时只发送一次 `cancel\n`。5 秒后仍未退出则终止 Windows Job Object 中整个进程树。窗口关闭采用相同过程。父进程异常退出时，Job Object 的 kill-on-close 负责清理后端子进程。
- 后端以暂停状态启动，在恢复执行前加入 Job Object；只继承 stdin/stdout/stderr 三个管道句柄。两条独立读取线程通过有界邮箱和合并后的 `PostMessage` 通知 UI。60 秒没有新输出会显示阶段诊断，界面仍可取消。后端退出会清理仍然存活、持有管道的子进程。

支持 `supports_output_options: true` 的新组件接收 `output_name`、`work_dir`、`log_dir`、布尔值 `overwrite`。覆盖时还必须声明布尔能力 `supports_overwrite_confirmation: true`；否则界面要求更新组件或选择新文件名，不覆盖既有文件。新版界面总会发送 `overwrite_expected_sha256`：覆盖时为弹出确认对话框前计算的目标字幕 SHA-256（64 位小写十六进制），不覆盖时为 `null`。这个指纹随待启动任务保留，目录授权后重试不能重新计算并重新授权。后端启动时发现指纹不同或文件不存在，必须先报错，不启动媒体处理；字段显式无效时不得降级为旧行为。省略字段的旧调用保留从后端启动时开始核对文件的兼容行为。

指纹仅用于要覆盖的字幕，不扫描运行库、模型或媒体。主程序用系统 BCrypt 流式读取普通文件，读取期间拒绝写入和删除共享，随后释放句柄；后端保存前再比较文件身份、大小、修改时间和 SHA-256。新文件通过独占发布拒绝同名目标；已确认覆盖使用同文件系统的完整临时文件原子替换。最后一次检查到替换之间没有跨进程条件锁，不能保证其他程序恰好在这个极短窗口写入时仍保留其修改；这不是文件系统 compare-and-swap。验收应区分确认后/启动前变更、识别期间变更与这一并发边界。

协商中的设备列表表示允许请求的设备，实际使用的设备仍由任务阶段日志报告。此目录不实现推理、模型转换、量化或翻译。构建和协议通过不代表实际音频识别已完成验证。
