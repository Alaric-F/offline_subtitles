# 开发与交付交接

## 当前优先级

1. `v0.1.1` 已公开发布并复核公开下载 SHA-256：初始化修复、浅色界面、151,971 字节的小更新。正式版保持可运行及回退路径。
2. `main` 源码以 C++/Win32 主界面和独立官方 Whisper 后端推进，已发布的 v0.1.1 Qt 修复版保留回退路径。基础 Windows GUI 实际任务验收仍待完成；功能与 UX 后续通过独立 PR 推进。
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
- 基础集成工作树：`/workspace/offline_subtitles-native-base`，`integrate/native-main`，用于原生主线合入与验收。
- 功能与 UX 工作树：`/workspace/offline_subtitles-develop`，`feature/native-ux`，独立 PR 交付。
- 仓库：`Alaric-F/offline_subtitles`。
- v0.1.1 发布版以 Python/Qt 为界面，官方 Whisper/PyTorch 为独立工作进程。主线源码的 C++/Win32 界面位于 `native/windows`，组件构建与协议见 [NATIVE_DEVELOP.md](NATIVE_DEVELOP.md)；已完成的编译、截图和协议检查不能替代尚未完成的基础 GUI 实际任务验收。

## 初始化问题与修复

Windows 上，工作进程在后台线程阻塞读取 stdin 后导入 NumPy，可能发生 native DLL 初始化死锁。用户堆栈与 NumPy #24290 一致。`worker._cancel_input_lines()` 使用 PeekNamedPipe 非阻塞轮询，stdin 持续打开时也能初始化。

Windows 回归 run `47535672038` 已验证冻结 EXE 初始化、短样片连续运行、取消和 worker 出站网络隔离。23 项 Windows 源码测试通过。最终 run `47540639852`（5ad3ae8）也已通过。用户完整音频 CPU 两次总耗时 297.078 / 384.375 秒，初始化约 1.3 秒，峰值工作集约 1.55 GiB；取消后 4.890 秒协作退出。具体边界见 `docs/windows-v0.1.1-validation.md`。

旧代码强制 `temperature=0`，关闭了官方遇到重复或低置信度输出时的温度回退。本次已去掉该覆盖，保留官方 `transcribe()` 的解码默认值。短暂测试过的 `condition_on_previous_text=False` 已撤回，不在最终修复中。不得将早期强制 temperature=0 的基准称为官方默认结果。

## 小更新交付

`hotfix-release.yml` 构建 CUDA 运行库兼容的 EXE，对已发布原版和诊断版两个基线生成 Windows MSDelta 差分。`apply_hotfix.cmd` 在旧程序目录替换两个 EXE；不复制或全量哈希运行库/模型。原 EXE 与事务记录保留，可用 `rollback_hotfix.cmd` 回退。

验收包括两个基线的安装、实际转录、手动回退、重新安装，以及人为只读故障后的自动回退。最终用户完整音频的 CPU 两次转录、取消、worker 出站网络阻断，以及两个基线的实际安装/回退均通过。v0.1.1 更新 ZIP 为 151,971 字节；不会复制整个软件目录。

## 私有验证素材

真实验证素材、字幕及完整日志保持私有，禁止加入公开源码或公开构建附件。公开记录只保留算法、软件版本、材料总时长和数值指标。v0.1.1 临时验证材料已清理；后续仅临时私有保存并在验收后清理。

## 时间轴排查状态

已用真实 FFmpeg 合成媒体确认旧提取流程会丢失选中音轨相对容器的前导时间差或内部空隙。集成候选使用显式共同播放零点和时间戳补齐，回归覆盖多音轨、非零/负容器起点、AAC 编码延迟及长时重采样；最终 Windows GUI 验收仍待完成。

完整 23 分 43 秒材料的 Linux CPU4 对照：官方 `small` 默认推理 476.5 秒，`base` 加词对齐 242.0 秒。两者仍存在局部时间差，词对齐也有重叠与零时长边界，不能视为人工真值。原 MKV 缺失，尚无人工时间锚点，不能确认用户症状完全解决。软件默认解码未改，未默认切换模型或启用词对齐。算法、数字和限制见 [时间轴验证记录](docs/timeline-validation.md)。

## 后续工作

原生基础已接通 C++ 浅色主程序、能力协商、自选 `.pt`、无 Qt 的独立 Whisper 后端和组件布局。`f19bb18` 的 Windows 组件 run `47540716058` 通过；`cd23a67` 增加输入区滚动、固定任务操作区和 18 组 DPI 布局检查，其 Windows run `47542913248` 已通过。18 组模拟 DPI/窗口几何检查通过；主程序 ZIP 285,527 字节，CPU 后端 287,099,609 字节，模型 133,215,581 字节。基础改造从 `25f4a54` 整理至 `integrate/native-main`，功能与 UX 留在 `feature/native-ux` 独立推进。完整 GUI 任务交互、长音频在新界面中的验收，以及 GPU 和干净设备仍需继续。保留已发布的 v0.1.1 Qt 版本作为可运行回退。ONNX 评估结论见 `docs/backend-evaluation.md`；不要继续使用有截断风险的固定分片原型作为默认。
