# ECG Agent 改进方案：借鉴 VitalAgent 的 ECG/PPG 处理与 RR 节律筛查

2026-12-03 · 设计提案 · 基于 ECG Agent 当前工作树（HEAD `f5de8b0`，含未提交重构）和 VitalAgent `f2206e7` 的源码对照。

## 1. 决策摘要

**第一步复用 ECG Agent 已保存的 R 峰和 RR，做一条可解释的 RR 房颤筛查基线。随后检验质量指标与替代检峰器是否能改善误报、覆盖和延迟。** 首轮使用离线回放和独立 AF Profile。同一批波形可直接比较现有 ECGFounder 与 RR 候选，各自通过现有 AF 事件聚合。问答工具从已提交的证据解释结果，与主动监测共用同一测量来源。

| VitalAgent 做法 | ECG Agent 现状 | 建议 |
| --- | --- | --- |
| 主动监测与 ECG 工具共用处理路径，检峰有后备分支 | 已在原始采样率用 5–20 Hz 带通、绝对值和自适应峰阈值测量，保存源样本索引和中位 RR 心率 | 借鉴共用路径。先把 NeuroKit2 作为对照候选，保持相同的 HR 定义、窗口和匹配规则，再判断是否有必要做后备 |
| 波形质量与检峰结果一起返回 | 已有原始波形质量、模型输入质量、拒判原因和处理证据。原始质量的频谱和削顶指标主要用于诊断 | 补测量质量证据，记录检峰失败、可用 RR、峰间一致性等。先量化这些信号对误峰和漏峰的影响 |
| ECG 窗口工具输出 RR 特征、节律标签和解释 | 已有 `RhythmObservation`、AF Profile、Temporal Cell 和事件证据。当前原生测量输出 HR/RR | 增加独立的 RR 节律证据生产者，并通过现有只读工具层查询指定窗口 |
| PPG 单独处理脉搏峰、重搏波和活动干扰 | 当前波形入口和工具主要服务于 ECG | 如开展 PPG 接入，再新增独立处理器，复用证据、查询与时间对齐契约 |

ECG Agent 现状见 [原生测量](../agent/processing/measurements.py)、[原始与模型输入质量](../agent/processing/quality.py)、[状态工具](../agent/tools/state_tools.py)及[架构与实验记录](../docs/architecture.md)。

## 2. P0：将 RR 筛查接成独立的节律证据

### 2.1 特征与拒判

建议新增 `agent/processing/rr_rhythm.py`，输入为已提交窗口对应的有效测量、原始采样率及 R 峰索引。首轮以原生测量为固定基线，并记录来源；如果后续支持人工修订，按 `available_by` 选取当时可用的测量版本，以新的节律观察保留更正关系。单窗筛查只用本窗已可用样本。

| 特征 | 首轮定义 |
| --- | --- |
| RR 变异系数 | 原型对照用总体标准差除以均值，`ddof=0`。报告有效 RR 数和失效 RR 数 |
| ΔRR 熵 | 对相邻有效 RR 的差值取直方图 Shannon 熵。复现组沿用 VitalAgent 的 16 个等宽分箱及 `log2(16)` 归一化 |
| 转折点比例 TPR | 严格局部极大或极小值占有效内部点的比例，辅助识别短长间期交替等模式 |
| 补充读数 | 可发布 `rr_sd_ms`、`rr_rmssd_ms`、相邻差分计数和有效覆盖。短窗原始 RR 波动在证据里标为 RR 统计，只有明确构造 NN 序列后才发布 NN-HRV |

先独立复现 VitalAgent 的三条件门控，再在 ECG Agent 验证集比较改良版。复现组使用源代码中的区间过滤、CV、熵与 TPR 门槛，记录其配置和版本。改良版保留每个 RR 的拍点位置和有效掩码，跳过缺口或无效间期两侧的差分及转折点。准备候选最少间期数时，检查熵的可达上限。例如只有 5 个有效 RR 时，最多有 4 个差值，16 箱归一化熵最大为 0.5，无法通过原版的严格 `> 0.5` 条件。短窗证据量不足时应能明确拒判，阈值和最低样本数由本项目验证集确定。

### 2.2 输出和接入

| 情况 | 建议映射到 ECG Agent |
| --- | --- |
| 有效证据满足冻结的 RR 阳性条件 | `AF_suspected` |
| 有效且支持规则节律 | `non_AF_or_other`，同时记录 `regular_rr` 解释码 |
| 有效但高度不规则或条件冲突 | `indeterminate`，记录未通过的条件 |
| 缺样、测量不可用、有效 RR 不足 | `analysis_unavailable`，记录具体原因。运行异常沿用 `status=failed` |

- **证据内容**。使用 `RhythmObservation`，生产者可命名为 `rr-heuristic`，算法及参数有版本。provenance 记录窗口和测量来源、源样本区间、检峰版本、RR 计数、特征值、通过的门槛和拒判原因。布尔规则结果保持标签语义。输出身份绑定输入证据与生产者版本，以相同输入重跑应幂等。
- **离线汇入**。对已提交窗口生成观察，经 `rhythm-submit` 或 `af-replay` 进入现有证据链。用单生产者的 label 模式 AF Profile 跑 RR 独立组，复用 Temporal Cell、Episode 状态和删失处理。10 秒窗、5 秒步长按现有 Cell 和支持时间并集计时。原始测量补记后，节律证据的可用时间须晚于或等于其输入可用时间。
- **融合对照**。先跑既有 ECGFounder 与 RR 独立组。若增加 OR 融合，先把模型分数按冻结阈值解释成分支标签，再按窗口生成单独的融合生产者。可用分支有阳性则候选阳性，有明确阴性且其余分支不可用时可发布阴性，存在未解决的模糊证据时保留不确定，两边均不可用时拒判。记录各分支的支持证据、可用时间及冲突。现有 `allowed_producers` 会把阳性与阴性冲突判为 `indeterminate`，直接并列注册两个生产者对应的是冲突保留实验。OR 先在影子回放评估误报和延迟，再决定是否接入主动告警。

落点见 [节律观察契约](../agent/processing/observations.py)、[AF Profile 与判别](../agent/proactive/event_detector.py)、[Temporal Cell](../agent/proactive/temporal_cells.py)及[节律证据入库](../agent/repositories/rhythm_ingress_repository.py)。

## 3. P1：优化检峰与质量分层

1. **做同窗对照。** 当前 `qrs-bandpass-1` 作为基线，另跑 NeuroKit2 的清洗与检峰候选，记录库版本、导联、采样率和极性检查方法。候选 R 峰仍转换为源样本索引，用现有 `peak_measurements()` 计算中位 RR 和 HR。现有绝对值 QRS 检峰已兼容正负峰，优先检查实际误峰类型再决定是否增加极性校正。
2. **补足质量证据。** 原始波形资格、测量可信度与 ECGFounder 输入质量各有用途。先增加检峰后诊断，如有效间期比例、峰间一致性、备用检测器的峰位匹配率与拒判原因。VitalAgent 的平均 QRS 相似度可做候选特征，要分开看正常、异常节律和噪声条带，防止把真实形态差异作为统一拒判依据。质量诊断可有特征值和分层原因，评分及门控需要按验证结果独立冻结。
3. **测试主备策略。** 若候选在主检峰失败或质量存疑的窗口上有增益，比较“后备补测”和“双路分歧则拒判”两种配置。每窗记录选中的方法、峰数和拒判理由。单独验收“HR 仍可计算但 RR 不足以筛查”的场景，避免下游把测量可用直接等同于节律可判。
4. **保持恢复可重现。** 若更改默认检峰器、参数或证据含义，从新的分析版本和实验流启用。当前接入服务把分析器版本写入流绑定和处理证据。影子结果与历史基线分开保存，复核后的峰值继续走现有测量修订路径。

落点见 [测量入口](../agent/processing/pipeline_orchestrator.py)、[质量模块](../agent/processing/quality.py)、[接入与版本](../agent/ingestion/service.py)及[测量修订](../agent/reviews/measurement_revision.py)。

## 4. P1：让工具解释一个窗口的筛查结果

建议先实现一个只读工具 `get_ecg_window_analysis`，用 `ecg-window-analysis` 意图接入现有 Task Profile。它支持“这段为什么被标为疑似 AF？”和“这一窗能否计算 HR 与 RR 波动？”两类问题。输入建议为 `patient`、`stream`、`window_id`、`until`、`available_by`。当前 `Task` 没有 `window_id`，需要增加定向查询字段及输入校验。工具应一次返回同一窗口下截至指定时间已提交的下列证据。

| 返回 | 用户可核验的内容 |
| --- | --- |
| 波形来源与质量 | 时间范围、导联、采样率、原始质量、测量质量、拒判原因 |
| 测量依据 | HR、中位 RR、有效间期数、测量观察 ID、检峰方法和版本 |
| 筛查依据 | RR 特征、模型或规则的标签、生产者版本、观察 ID 和分支分歧 |
| 可用性 | 尚未计算、质量拒判、阈值未满足和分析失败分别表述。字段缺失用空值与原因 |

工具共享接入时写入的测量与节律证据，查询路径直接读取已有结果。Registry 负责入参、权限和输出结构；Verifier 校验窗口、患者、监测流、版本、信号时间和证据可用时间。窗口存在但筛查尚未运行时仍可返回该窗质量和测量，真正无匹配窗口时沿用空结果约定。历史库没有新增字段时以部分可用展示。验收用例包括越域窗口、超出时间水位、只有 HR、两路冲突、修订前后分别查询和只读约束。

落点见 [Task 与 ToolResult](../agent/core/contracts.py)、[工具注册](../agent/tools/registry.py)、[任务配置](../agent/core/profiles.py)、[证据验证](../agent/core/verifier.py)及[现有工具端到端用例](../tests/integration/test_tool_execution.py)。

## 5. P2：有 PPG 数据源时再接入

PPG 可借鉴 VitalAgent 的带通清洗、脉搏峰检测、重搏波重复检峰抑制，以及同窗加速度诊断。独立输出脉率、PP 间期、PRV、运动伪影和可用性。按各传感器原采样率与时间范围对齐，保留缺失原因。用静息、活动及运动干扰样本验证重搏波抑制是否误删真实短间期。同步 ECG 可用于评估脉率误差和筛查一致性，PPG 不规则作为独立来源证据进入后续融合实验。

## 6. 实施顺序与验收

| 顺序 | 数据和对照 | 验收口径 |
| --- | --- | --- |
| 1. 固定基线 | 现有 AFDB 逐搏评价、Noise Holter 质量分层、IRIDIA-AF 冻结模型和 AF Profile | 保留采样率、导联、窗口、掩码、阈值、算法版本、患者划分和输入哈希。可复跑同一基线 |
| 2. RR 独立回放 | IRIDIA-AF 按患者划分的验证和留出组，补充 NSRDB 阴性对照。若有逐搏标签，单列早搏、短长交替和噪声 | 报告窗口覆盖、拒判、灵敏度与精确率，同时报告事件灵敏度、每小时未匹配预测、事件碎片、删失和首次确认延迟。参考可观测时间口径固定，模型或规则拒判另计 |
| 3. 评估检峰与质量 | 同窗比较既有检峰、候选检峰及主备配置。Noise Holter 分开报告 Clean、N1、N2 | 报告 R 峰灵敏度和 PPV、峰位误差、RR/HR 误差、拒判和覆盖。采用前评估干净窗的误拒判及有效窗覆盖。阈值与允许退化幅度先在验证组确定，再冻结 |
| 4. 测试融合和工具 | 同一留出协议比较 ECGFounder、RR 和融合。再对同一批已提交证据运行工具 | 有完整参考事件才估计相应事件灵敏度。融合应满足预先约定的误报、覆盖和延迟门槛，工具须对每条结论给出原始窗口或版本化观察引用 |

现有 `agent.evaluation.native_measurements` 和 `agent.evaluation.noise_holter` 可用于复现原生测量基线，随后给评价入口加候选注入。现有 `af_benchmark` 输入绑定单模型 `af_logit`，RR 与融合组需要增加 label 观察输入或独立回放适配器，复用事件计分、掩码、水位和速度定义。延迟记录用证据实际可用时间，沿用 `af_latency` 的阶段时钟。参考标注在评分侧使用。

项目既有 20 条整记录研究实验在留出组记录了 11 个匹配事件、17 个漏检和 1,527 个未匹配预测，与该次窗口子集的 F1 形成明显差距。这说明本方案的主要验收应落在**完整长记录上的事件确认、告警误报和报告证据**。新候选的收益待复跑验证。见[现有离线事件结果与告警评价](../docs/architecture.md#AF-事件级留出验证)。

## 源码对照索引

VitalAgent 的路径相对本地 `D:/VitalAgent`，对应提交 `f2206e7`。

| 主题 | VitalAgent 源码 |
| --- | --- |
| ECG 共用清洗、检峰、回退和质量 | `agent/encoder/ecg_signal_processor.py`、`agent/tools/ecg/utils.py` |
| RR 三特征与窗口分析 | `agent/proactive/rhythm_classifier.py`、`agent/tools/ecg/window_analysis.py` |
| PPG 检峰、PRV、运动质量 | `agent/encoder/ppg_signal_processor.py`、`agent/tools/ppg/tools.py` |
| AF 分支融合、持续确认 | `agent/proactive/af_detection.py`、`agent/proactive/pipeline.py` |

