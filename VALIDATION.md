# 早期 Linux 源码验证记录

这是早期源码测试的归档。当前发布版结果见 [v0.1.1 Windows 验证](docs/windows-v0.1.1-validation.md)。

日期：2026-12-05（用户时区 Asia/Shanghai）。最终功能范围为中文/英文原文转录，不含翻译或双语输出。

## 当次验证范围

- **源码实现：已有可运行版本。**
- **Linux CPU 验证：下列项目通过。**
- **当次未执行 Windows EXE 构建。**
- **Windows 干净环境 / 断网 / NVIDIA GPU 验收：未执行。**

Windows 构建脚本和 CI 配置的存在，不代表构建或验收已经成功。

## 已完成的验证

环境：Linux x86_64，Python 3.12.14，PyTorch 2.7.1+cpu，官方 openai-whisper 20250625，PySide6 6.8.3。
本环境没有可用的 CUDA GPU，也没有 Windows 执行器。

| 检查 | 结果 | 证据与边界 |
|---|---|---|
| 自动化测试 | 12 项通过 | `evidence/pytest-final.txt`；覆盖纯函数、真实 FFmpeg 流程与 Qt 状态 |
| 音轨选择 | 通过 | 测试视频含 440 Hz / 880 Hz 两条音轨，实际验证第二音轨的提取频率 |
| 中文路径和空格 | 通过 | 流程测试及真实样片路径包含中文、空格 |
| 标记清理、SRT 时间与编码 | 通过 | 字面匹配、大小写、空字幕跳过、时间进位、UTF-8 BOM、拒绝覆盖 |
| WAV 保留 / 删除 | 通过 | 单元流程两种设置均验证；真实 GUI 运行保留，真实直接流程删除 |
| 取消 / 错误 | 通过 | Linux Qt 工作进程强制取消、损坏视频、非法音轨、无可用文本、不完整成功协议 |
| 真实官方 Whisper 推理 | 通过 | `base` CPU，英文 JFK 样片，生成两条英文 SRT |
| 完整 GUI 流程 | 通过 | 源码 GUI 读取音轨 → 运行模型 → 成功输出；截图 `evidence/gui-source-completed.png` |
| 本地资产完整性 | 通过 | SHA-256 清单验证，`evidence/source-selfcheck.json` |
| 推理阶段 Python 网络连接禁止 | 通过 | 用 socket.connect 阻断检查跑真实样片；不是操作系统断网验收 |
| 原视频保持不变 | 通过 | 真实运行前后 SHA-256 一致，见 `evidence/source-report.json` |
| Python 语法编译 | 通过 | main.py、subtitle_app 和 scripts 可编译 |

英文样片来源：[OpenAI Whisper 官方测试样片 jfk.flac](https://github.com/openai/whisper/blob/main/tests/jfk.flac)。
使用 FFmpeg 封装成带视频画面的 MP4 后转录。样片只覆盖约 11 秒语音，不能推断长视频稳定性或所有口音的准确率。

## 待完成的验证

1. 在 Windows x64 上实际运行 `scripts/build_windows.ps1`，修复任何平台特定构建问题。
2. 检查产物中 Python、Qt 插件、PyTorch/CUDA DLL、FFmpeg、Whisper 权重与许可证是否齐全；保留生成的 Windows 报告。
3. 没有开发工具的干净 Windows 环境直接启动，断开网络后转录真实中文及英文素材。
4. 兼容 NVIDIA 显卡上的 CUDA 可用性、显存峰值、速度及显存不足恢复提示。
5. Windows 文件拖放、高 DPI、任务取消后的进程树清理、只读目录及实际缺失 DLL 行为。
6. 真实中文语音识别质量、长视频、复杂噪声和多音轨内容的人工作品级检查。

## 证据分类

`evidence/` 中保存的是 **Linux 源码运行证据**。报告包含 `SOURCE_ONLY` / `windows_packaging: NOT_RUN`。

Windows 构建以后会在 `dist/OfflineSubtitles/verification/` 产生新的 EXE 运行证据；该目录当前不存在。
`verify_windows.py` 会拒绝在 Linux 上冒充 Windows 验证。
