# 开发与交付交接

## 当前优先级

1. `v0.1.1` 已公开发布并复核公开下载 SHA-256：初始化修复、浅色界面、151,971 字节的小更新。正式版保持可运行及回退路径。
2. 正式修复在 `main`。C++ 改造在 `develop`，不要把未验收的后端或架构替换混入紧急更新。
3. 用户通过仓库 Releases 下载；聊天中只需通知发布版本和更新方法，不再重复贴下载链接。

## 已确认的要求

- Windows 10/11 x64，本地离线处理，中文/英文原文 SRT，可靠取消、阶段日志和错误诊断。
- 保留官方 Whisper 原始 `.pt`。用户允许评估预导出的 ONNX；更快、更轻且识别可靠后才能更换默认。当前候选未通过长音频验收。
- C++ 主程序与推理后端独立；ASR、翻译接口分开，翻译本阶段只预留接口。
- 程序、运行库和模型分别管理；更新只替换变化文件，保留模型、设置、输出和回退路径。
- 使用用户真实音频验证最终 Windows 程序，不能把编译通过等同于软件问题已解决。GPU 无实机验证须明确标记。
- 仓库已由用户公开。只使用标准免费 GitHub Actions；用户已确认免费额度及禁止付费超额，无需重复索要确认。

## 分支与工作目录

- 主工作树：`/workspace/offline_subtitles`，`main`。
- 改造工作树：`/workspace/offline_subtitles-develop`，`develop`。
- 仓库：`Alaric-F/offline_subtitles`。
- 现有发布版以 Python/Qt 为界面，官方 Whisper/PyTorch 为独立工作进程。C++ 原型在 `native/windows`，完成 Windows 编译、GUI 截图及进程协议测试，尚未替代正式界面。

## 初始化问题与修复

Windows 上，工作进程在后台线程阻塞读取 stdin 后导入 NumPy，可能发生 native DLL 初始化死锁。用户堆栈与 NumPy #24290 一致。`worker._cancel_input_lines()` 使用 PeekNamedPipe 非阻塞轮询，stdin 持续打开时也能初始化。

Windows 回归 run `47535672038` 已验证冻结 EXE 初始化、短样片连续运行、取消和 worker 出站网络隔离。23 项 Windows 源码测试通过。最终 run `47540639852`（5ad3ae8）也已通过。用户完整音频 CPU 两次总耗时 297.078 / 384.375 秒，初始化约 1.3 秒，峰值工作集约 1.55 GiB；取消后 4.890 秒协作退出。具体边界见 `docs/windows-v0.1.1-validation.md`。

旧代码强制 `temperature=0`，关闭了官方遇到重复或低置信度输出时的温度回退。本次已去掉该覆盖，保留官方 `transcribe()` 的解码默认值。短暂测试过的 `condition_on_previous_text=False` 已撤回，不在最终修复中。不得将早期强制 temperature=0 的基准称为官方默认结果。

## 小更新交付

`hotfix-release.yml` 构建 CUDA 运行库兼容的 EXE，对已发布原版和诊断版两个基线生成 Windows MSDelta 差分。`apply_hotfix.cmd` 在旧程序目录替换两个 EXE；不复制或全量哈希运行库/模型。原 EXE 与事务记录保留，可用 `rollback_hotfix.cmd` 回退。

验收包括两个基线的安装、实际转录、手动回退、重新安装，以及人为只读故障后的自动回退。最终用户完整音频的 CPU 两次转录、取消、worker 出站网络阻断，以及两个基线的实际安装/回退均通过。v0.1.1 更新 ZIP 为 151,971 字节；不会复制整个软件目录。

## 私有验证素材

用户音频、字幕及完整日志在忽略的 `artifacts/` 目录中，禁止加入公开源码或公开构建附件。Windows 验证使用 AES-GCM 加密传输，密钥仅存未发布的验证草稿中。公开日志只保留数值指标。本次结果已取回并校验，临时密文分支 `validation-input-20261205` 和私有验证草稿已删除。本地报告与字幕保留在 `artifacts/windows-real-audio-47540639852`。后续私有验证草稿也永远不得公开发布。

## 后续工作

`develop` 首阶段已接通 C++ 浅色主程序、能力协商、自选 `.pt`、无 Qt 的独立 Whisper 后端和组件布局。`f19bb18` 的 Windows 组件 run `47540716058` 通过；`cd23a67` 增加输入区滚动、固定任务操作区和 18 组 DPI 布局检查，其 Windows run `47542913248` 已通过。18 组模拟 DPI/窗口几何检查通过；主程序 ZIP 285,527 字节，CPU 后端 287,099,609 字节，模型 133,215,581 字节。`develop` 已合并本次正式修复及文档，当前提交 `25f4a54`。完整 GUI 任务交互、用户长音频在新界面中的验收，以及 GPU 和干净设备仍需继续。保留 `main` 作为可运行回退。ONNX 评估结论见 `docs/backend-evaluation.md`；不要继续使用有截断风险的固定分片原型作为默认。
