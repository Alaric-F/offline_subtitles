# C++ 界面与 Qwen3 工作进程

主程序：`native/windows`，C++17/Win32，静态 C 运行库。推理：`main_worker.py`，独立冻结的官方 Qwen3 SDK、PyTorch 和 Transformers，不包含 Qt 或 Whisper 识别后端。

## 构建

在 Windows x64 安装 Python 3.11、CMake 和 Visual Studio C++ Build Tools，并准备 FFmpeg/FFprobe 和对应许可证：

```powershell
./scripts/build_qwen_windows.ps1 -FfmpegDirectory C:\ffmpeg\bin -FfmpegLicense C:\ffmpeg\LICENSE -Backend cpu
```

`-Backend cuda` 构建 CUDA 运行组件；没有 GPU 实机的构建不能算 GPU 推理验收。模型准备是构建时的显式步骤，应用运行时只访问本地目录。

输出目录包含主程序、独立组件 ZIP、模型 ZIP、校验和及公开样片验证报告。模型来源与 SHA-256 见 `assets/qwen3-models.json`。Qwen SDK 固定到官方提交 `7c6daf77a2421100f5fb066495372c00129d39ff`。

## 接口

工作进程支持 `--capabilities`、`--probe FILE`、`--worker JOB.json`、`--self-check [--deep]`。标准输出为逐行 JSON；标准错误为诊断日志。标准输入接受 `cancel`，主程序在等待超时后结束 Windows Job Object 内的全部任务进程。

任务包含 `video`、`track`、`language`、`device`、`model_path`、`output_dir`、`output_name`、`work_dir`、`log_dir`。`aligner_path` 可显式指定，否则从 ASR 目录的同级 `Qwen3-ForcedAligner-0.6B` 加载。`overwrite_expected_sha256` 将确认覆盖时的文件内容与最终发布关联。

ASR 与未来翻译模块各有独立接口；当前只实现 Qwen3 原文字幕。官方 SDK 的长音频分段保留绝对采样偏移，逐词对齐后按标点、停顿和阅读长度整理字幕。SDPA 适配保留官方音频注意力窗口边界，有等价块掩码测试。

`pytest` 检查输出保护和真实 FFmpeg 时间轴。CMake/CTest 检查 C++ 协议、进程取消、布局和存储权限。`scripts/verify_native_ui.py` 操作最终 Windows GUI 做 CPU 转录、重复运行和取消；它的私人样本日志、字幕及截图不得公开上传。
