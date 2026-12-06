# 离线字幕工坊

Windows 10/11 x64 的离线字幕工具：C++ 浅色界面，官方 **Qwen3-ASR + Qwen3-ForcedAligner**，生成中文或英文原文 SRT。

**Qwen 当前处于测试阶段，部分字幕的时间戳仍可能提前，根因正在排查。** 可用版本及已知问题以 [Releases](https://github.com/Alaric-F/offline_subtitles/releases) 为准；历史版本保留，构建成功不代表字幕质量已通过验收。

![Qwen 开发版的 Windows 原生浅色界面](docs/images/qwen3-windows.png)

## 使用方式

1. 安装主程序、一个 CPU 或 CUDA 语音组件，以及识别和对齐模型。
2. 选择视频或音频、音轨、原音语言和模型目录。
3. 字幕默认保存到视频同目录，默认使用视频文件名；可以修改文件名和输出目录。覆盖已有字幕前会询问。

当前组件使用不带 `-hf` 后缀的官方模型；`-hf` 是另一套 Transformers 原生接口适配，暂不能直接替换。模型直接读取 safetensors 原文件，无需转换或量化。默认模型是 Qwen3-ASR-0.6B；也可自行选择兼容的官方 Qwen3-ASR 模型目录。目录布局：

```text
OfflineSubtitlesNative/
  offline-subtitles-native.exe
  backends/qwen3/                 # CPU 或 CUDA 组件
  models/qwen3/
    Qwen3-ASR-0.6B/               # 完整官方目录
    Qwen3-ForcedAligner-0.6B/     # 与所选 ASR 目录同级
```

0.6B 识别权重约 1.88 GB，对齐权重约 1.84 GB。模型只需下载一次，更新主程序时保留模型。运行时不联网下载；缺少组件会明确提示。

识别任务使用独立进程，取消超时后结束整个任务进程组。模型按识别、对齐顺序加载，以减少同时占用的内存。GPU 显存需求和速度仍需实机验证。

## 文件与更新

- 程序、CPU/CUDA 运行库和两套模型分别打包。普通更新包只含程序文件；解压后运行 `update_program.cmd`，选择原程序目录。更新只校验并备份变化的程序文件，不扫描或复制模型。回退可运行 `update_program.cmd -Rollback`。
- 较大的 CUDA 组件按文件分成多个 `runtime-partXX.zip`，全部解压到同一程序目录即可，不需要先合并分卷；这些运行库只在首次安装或依赖升级时下载。
- 设置保存在 `%LOCALAPPDATA%\OfflineSubtitles\settings-qwen3.json`。
- 日志位于程序目录 `logs`，保留 3 天、总量最多 50 MiB；正在运行的任务不参与清理。
- 临时音频位于 `cache`，成功后默认删除；失败或取消时保留用于诊断。
- 开发版使用独立程序名和设置文件，保留历史 Release 作为回退路径。

## 开发

Windows 构建使用 `scripts/build_qwen_windows.ps1`；最小依赖及模型校验清单已固定。详情见 [NATIVE_DEVELOP.md](NATIVE_DEVELOP.md)。

CI 覆盖输出保护、时间轴、取消、C++ 协议与最终 Windows 程序的 CPU 样片测试。完整私人音频的验收结果单独检查，通过后才发布；用户音频和字幕不上传公开构建产物。

Qwen 代码和模型遵循 Apache-2.0；本项目采用 MIT。分发包包含依赖许可证。
