# 接续开发与环境交接

## 用户要求（优先遵守）

- Windows 便携、自包含 GUI，运行时离线；官方 OpenAI Whisper。
- 拖入视频后选择中英文音轨，只生成原文 SRT。**翻译和双语输出已取消，不要重新加入。**
- 自定义标记清理、成功后保留 WAV 开关、进度、取消、错误日志；不能修改原视频。
- 目标 GPU 为 RTX 3050 Ti Laptop 4 GB，未来可能 RTX 4070 Ti；默认多语言 base。
- 必须区分源码测试、Windows EXE 构建、Windows 运行验证、GPU/断网实测。
- **不得使用 GitHub 任何付费功能，不得启用付费额度。** 未核实免费 Actions 运行/产物存储额度和超额阻断前，不得重跑工作流。不要擅自公开仓库。

## 仓库和环境

- 私有仓库：https://github.com/Alaric-F/offline_subtitles ，main 分支。
- 初始应用提交：15b6116a31f55e3401b69202e53e0506514c3df8。
- 用户新建的 Codex Cloud 配置名：offline_subtitles，关联此仓库 main。
- 在原聊天中最后查到配置为 status=ready、runnable=false；原因未确定。当前聊天没有切换到该配置。
- 已把源码提交到仓库；切换到其他环境时以远端 main 为准，不需要旧环境的 Python 虚拟环境。
- 模型/运行库未提交 Git，需按 README 准备。此前 Linux 测试证据已提交 evidence/。

## 已完成与未完成

- 源码 GUI、核心流程和测试已实现。
- Linux CPU 的 12 项自动化测试、真实英文视频转录、GUI 完整流程通过。
- GitHub Windows runner 已实际启动过一次，但因用户提出免费限制而主动取消。
- 运行地址：https://github.com/Alaric-F/offline_subtitles/actions/runs/47498066081
- 最终状态：cancelled；此 run 没有上传 artifacts。
- **没有验证通过的 Windows EXE，也没有 GPU 或 Windows 断网验收。**
- 账单读取 API 返回 HTTP 403，不能据此推断已消费金额为 0。
- 工作流已移除 push 触发，只能 workflow_dispatch；free_usage_confirmed 默认 false，未确认时不调度构建 job。此参数不能替代 GitHub 账户的实际计费限制。

## 后续步骤

1. 先确认账户有足够免费 Actions 额度、产物存储额度，并禁止超额付费。若无法确保，使用用户的 Windows 本机打包。
2. 确认可完全免费后，使用标准 windows-2022 runner；禁止购买更大 runner 或启用收费。
3. 运行工作流，按实际 Windows 日志修复构建问题。不得因脚本已写好就宣称 Windows 已验证。
4. 工作流会校验固定 FFmpeg 9.1，打包 CUDA 版 PyTorch + base 模型，执行 EXE 自检、真实多音轨英文视频检查，最终生成 ZIP64 与 SHA-256。需另外核对大文件 artifact 存储是否在免费额度内。
5. 用户目标机的 CUDA、显存峰值、断网、中文真实语音、高 DPI 和拖放另行验收。

## 开始新聊天时可粘贴

> 请读取仓库 HANDOFF.md 和 README.md，接续 Windows 离线字幕应用的开发与打包。只需要中英文原文转录，不需要翻译和双语。禁止使用任何 GitHub 付费功能；当前 Windows 构建已取消，核实免费额度及禁止超额付费之前不要重跑。不要将源码测试当成 Windows EXE 已验证。
