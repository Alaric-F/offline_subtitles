# 离线字幕模型选型补充调查

核对日期：2026-12-06。目标是 Windows 中英文长音频字幕：识别文字、字幕时间轴、可取消的离线任务、CPU 可用与可选 GPU，以及下载和更新成本。下列是官方资料及移植项目源码调查，**不是本项目对这些候选模型的性能实测**。

## 当前决定

保留已通过 Windows 运行验收的官方 Whisper 后端和已发布版本作为基线。C++ 界面、任务进程隔离、音频时间轴和字幕保存继续复用。其他模型通过独立适配模块接入；模块必须同时说明文字、时间戳、长音频处理和模型文件的来源，不能仅因能返回文字就宣布字幕后端完成。

优先调查两类候选：Qwen3-ASR 加对齐模型，用于改善中英文识别与定位；SenseVoice/ONNX，用于降低 CPU 部署依赖。纯英文另保留 Parakeet v2 对照。尚无实测依据选定新的默认后端，也不默认要求用户量化、转换或重新下载原有 Whisper `.pt`。

## 会改变选型的核对结果

| 候选 | 已核对的能力 | 当前缺口或成本 |
|---|---|---|
| Qwen3-ASR 0.6B / 1.7B | 30 种语言加 22 种中文方言；支持中英文。官方离线时间戳路径另加载 Qwen3-ForcedAligner-0.6B；对齐器支持 11 种语言。官方报告声明模型 Apache-2.0，代码亦为 Apache-2.0 | 官方路径使用 Python/PyTorch/Transformers 或 vLLM。未取得可核实的本项目 Windows 包体、CPU 耗时或 4 GB 显存实测。需把 ASR、对齐器及运行库一起计算成本 |
| SenseVoiceSmall | 已发布 checkpoint 支持普通话、粤语、英语、日语、韩语；可输出情绪和音频事件。sherpa-onnx 有 C++/Windows 实现及 token 时间戳 | 英文动画、音乐与长音频准确性待实测。段落/字幕组织仍由应用负责。仓库代码 MIT，模型权重遵循独立模型许可，不能把代码 MIT 套给权重 |
| Paraformer | 官方模型列表分别列出 `paraformer-zh`、`paraformer-zh-streaming`、`paraformer-en`。zh 路径支持中英；离线与流式 checkpoint 不同 | 不能把系列中的多语种或流式能力当成每个模型都具备。VAD、标点、说话人模型是可组合组件，不是本阶段字幕软件都必须安装的依赖 |
| Fun-ASR-Nano / MLT-Nano | Nano 为中英日及中文方言/口音；MLT-Nano 为独立的 31 语言 checkpoint。当前官方项目有 Windows/C++ GGUF 运行时 | 时间戳与 checkpoint、下载来源和执行路径有关。当前官方说明指出一份 ModelScope Nano 权重带 CTC 时间戳头，特定旧 HF 权重不带。不能仅凭模型名称判断时间戳可用 |
| Parakeet TDT 0.6B v2 / v3 | v2 英文；v3 为 25 种欧洲语言，不含中文。NVIDIA 支持时间戳，sherpa 移植提供 token 时间和时长 | 两个 checkpoint 为离线模型，VAD 加离线识别的麦克风示例属于模拟流式。sherpa 导出文档提示长音频的内存、截断风险，不能直接替换已验收的长音频流程 |
| Moonshine | 官方已有 Windows/C++ 库，具体模型区分非流式与新 streaming 系列。英语与新 streaming 权重 MIT；部分旧非英语权重为非商业许可 | 官方词时间戳需要相应 attention decoder；sherpa 当前相关识别结果未填时间戳。极小模型包不等于完整、可靠的字幕管线 |
| Whisper turbo | 官方 809M 参数、多语言、原始 `.pt`，能复用现有后端。官方长音频流程及字幕时间戳可继续使用 | 权重比 base 大。官方“约 8 倍速度”是 A100 上相对 large 的比较，不能解释为比 base 快 8 倍；不以它承担翻译任务 |

## Qwen 数字的具体含义

LibriSpeech clean/other 的 1.63 / 3.38 WER 属于厂商的 **1.7B** 测试；同表 0.6B 是 2.11 / 4.55。它们不能直接推断本项目英文动画材料的准确率，也不能移作 Windows CPU 速度或消费级 GPU 显存结论。

官方 SDK 当前在需要时间戳时按 180 秒处理长输入，再恢复各段时间偏移；不需要时间戳时按 1200 秒处理。对齐模型论文的最大输入长度为 300 秒，与 SDK 实际选择不同。流式路径明确不提供时间戳。生成 token 上限也需要验证，不能只看分块长度就认定全文完整。

Qwen3-ForcedAligner 根据已有文字定位音频，不能纠正所有识别文字错误。时间轴、文字准确性和字幕断句必须分别验收。第三方 sherpa-onnx 已有 Qwen3-ASR C++/ONNX 文字识别实现，但所核对版本未提供等同于官方 Qwen3-ForcedAligner 的完整字幕输出。

## 下载体积必须标明具体产物

以下是维护方 GitHub Release 元数据中的压缩文件大小，非本项目重新打包或安装实测。不同精度与打包内容不可直接混为“模型大小”。

| 产物 | 下载字节数 |
|---|---:|
| sherpa-onnx Windows x64 MT Release no-TTS 运行库包 | 30,850,705 |
| SenseVoice 五语种 INT8 模型包 | 163,002,883 |
| SenseVoice 五语种另一完整模型归档 | 1,047,870,769 |
| Parakeet v2 INT8 模型包 | 482,440,461 |
| Parakeet v3 INT8 模型包 | 487,211,443 |
| 旧英语 Moonshine Tiny quantized 模型包 | 29,858,559 |

模型包另有许可证、tokenizer、VAD 或对齐器等需求；运行库还需与模型和 CPU/GPU 版本匹配。INT8/quantized 必须明确标注，并由用户选择。Qwen 的完整下载和内存尚未测量，不能以参数量或“消费级友好”替代安装预算。

## 接入前的验收

1. 固定 checkpoint、精度、运行库和许可证来源；原有模型与可运行程序保留。
2. 同一音频、相同硬件和线程条件，分别测量初始化、转录、对齐、峰值内存及完整下载大小。GPU 无实机测试时标为未测。
3. 检查整段转录是否完整，尤其是背景音乐、无对白区间、片段衔接和约 13 分钟附近；使用人工时间锚点和参考文字区分识别错误与时间轴错误。没有参考文字不能报告 WER/CER。
4. 在最终 Windows 组件中检查离线加载、重复任务、取消、崩溃隔离、现有文件保护和组件回退。源码演示成功不能替代成品验收。

## 固定来源与访问限制

- [Qwen3-ASR 官方仓库与评测](https://github.com/QwenLM/Qwen3-ASR/blob/7c6daf77a2421100f5fb066495372c00129d39ff/README.md)、[技术报告](https://github.com/QwenLM/Qwen3-ASR/blob/7c6daf77a2421100f5fb066495372c00129d39ff/assets/Qwen3_ASR.pdf)、[长音频实现](https://github.com/QwenLM/Qwen3-ASR/blob/7c6daf77a2421100f5fb066495372c00129d39ff/qwen_asr/inference/utils.py)。
- [SenseVoice checkpoint 范围及许可](https://github.com/QwenAudio/SenseVoice/blob/ed858cb6e211271244ad5765f03f36c1c638fc2d/README.md)、[FunASR 模型列表](https://github.com/modelscope/FunASR/blob/163089c479739dea28fdf2fb44e41684448cbe9c/model_zoo/readme.md)、[Fun-ASR checkpoint 时间戳边界](https://github.com/QwenAudio/Fun-ASR/blob/d172cafee849f7995327014162454b1fa02f27f3/README.md#capability-boundaries)。
- [NVIDIA 长音频与流式说明](https://github.com/NVIDIA-NeMo/Speech/blob/e0d1eac9c72e5b36b4cd3e5ca2c807dbd01762b0/docs/source/asr/inference.rst)、[Parakeet v2 移植限制](https://github.com/k2-fsa/sherpa-onnx/blob/f9313978dfe31778941f8b14d64903dfb03b8cd0/scripts/nemo/parakeet-tdt-0.6b-v2/README.md)、[v3](https://github.com/k2-fsa/sherpa-onnx/blob/f9313978dfe31778941f8b14d64903dfb03b8cd0/scripts/nemo/parakeet-tdt-0.6b-v3/README.md)。
- [Moonshine 模型与许可](https://github.com/moonshine-ai/moonshine/blob/d8d8fa29d05ca67441a7719e70099f9f48917a93/docs/models/available-models.md)、[时间戳选项](https://github.com/moonshine-ai/moonshine/blob/d8d8fa29d05ca67441a7719e70099f9f48917a93/docs/api/options.md)、[Whisper 官方模型表](https://github.com/openai/whisper/blob/86098128c0b4f24f0e2aa2994de830614b474227/README.md)。
- [sherpa 模型发布](https://github.com/k2-fsa/sherpa-onnx/releases/tag/asr-models)、[Windows 运行库发布](https://github.com/k2-fsa/sherpa-onnx/releases/tag/v2.0.3)。Parakeet CC-BY-4.0 目前核对至导出方说明，尚未直接复核 NVIDIA 原始 checkpoint 许可文件。

本轮 Hugging Face 模型卡访问被网络策略以 403 拒绝，未使用镜像绕过。尚未下载或执行上述新增模型，也未向模型服务上传任何用户音频。未列入优先候选的其他模型暂未逐项核验，不以这份调查宣称任何模型“最好”。
