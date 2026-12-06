# 当前模型选择

2026-12-06：按用户决定切换到官方 Qwen3-ASR 与 Qwen3-ForcedAligner。主线将移除 Whisper 识别实现，历史 Release 保留。

采用 C++/Win32 主界面与独立 Transformers/PyTorch 进程。先验证 0.6B ASR 与 0.6B 对齐器，兼容用户自行添加官方 ASR 模型目录；原始 safetensors 不转换、不量化。模型顺序加载，避免同时驻留。

对齐器根据识别文字定位发音，无法保证识别文字本身正确。验收分别检查时间戳、文本、完整性、取消、离线使用和资源开销。厂商榜单不替代用户音频测试，CPU 验收不替代 GPU 实机验收。

0.6B ASR 权重为 1,876,091,704 字节，对齐权重为 1,835,544,544 字节，均由官方仓库下载并校验 SHA-256。代码和模型采用 Apache-2.0。当前工程验证进行中，尚未发布 Qwen 正式版本。

来源：[官方 SDK](https://github.com/QwenLM/Qwen3-ASR/tree/7c6daf77a2421100f5fb066495372c00129d39ff)、[ASR 权重](https://huggingface.co/Qwen/Qwen3-ASR-0.6B)、[对齐权重](https://huggingface.co/Qwen/Qwen3-ForcedAligner-0.6B)。
