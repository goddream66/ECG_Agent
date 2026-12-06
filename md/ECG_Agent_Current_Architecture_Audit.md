# ECG Agent 当前架构复审

复审日期 2026-12-03。目标为 D 盘项目的当前工作树。按[原审计规划](ECG_Agent_Code_Architecture_Audit_and_Refactor_Plan.md)的 A01–A15 逐项核验，并引用对应专项设计。原规划审计的是 24 个文件的旧 ZIP。本次核验实际源码，ZIP 仅用于确认版本差异。

## 结论

重构已建立较明确的模块边界。状态计算已与 Tracker 编排分开，AF 候选、聚合和生命周期分别实现，确定性规则已能生成、去重和撤回内部提议。四项 P0 仍有两项部分完成、两项未完成。当前可以继续做小规模工程回放，正式长程多文件 AF 实验仍依赖基础契约、真实数据边界和模型验证。

D 盘完整运行 pytest，23 项通过。下列最小复现使用临时数据库和合成输入，为现有测试之外的证据。没有在本轮启动真实数据实验，也未改动运行时代码。

## P0 与第一轮验收

| 项 | 状态 | 证据与风险 | 关单条件 |
| --- | --- | --- | --- |
| A01 统一 HR/RR 统计 | 部分完成 | state 与 latest 共享状态构建，trend 复用加权函数但先过滤掉跨起点的窗口。用覆盖 [0,10)、[5,15)、[10,20) 的窗口，分别赋 60、90、120 bpm，同一 [5,20) 的 state 为 90 bpm，trend 为 100 bpm。 | 固定统一的区间剪裁、证据截止与贡献策略。对同一时间范围用 latest/state/trend 做手算对照，覆盖重叠、边界、缺口及迟到更正。 [趋势工具](../agent/tools/state_tools.py#L27) · [状态汇总](../agent/state/state_builder.py#L119) · [Tracker §§16–23](V1_Health_State_Tracker_Design.md) |
| A02 Canonical Event Contract | 未完成 | 普通监测事件与 AF Episode 仍有两套外层结构。State 分开查询，Rule 的事件入口读取 AF 版本。合成断流产生了 stream_gap 和一个旧式 review job，默认规则消费了 0 条输入。 | 保留两组物理表，建立同一外层 Event DTO、版本/时间字段与 Event Query 端口。用普通断流和 AF 事件各验证一条下游读取路径。是否启用断流规则仍由规则 Profile 决定。 [状态构建](../agent/state/state_builder.py#L126) · [规则仓库](../agent/repositories/rule_repository.py) · [事件聚合 §§35、52–63](V1_Event_Aggregator_Design.md) · [规则 §§26.3–26.6](V1_Rule_Engine_Design.md) |
| A03 拆分 Proactive 职责 | 部分完成 | AF 专项处理和持久化已经分层，普通事件的接入、条件判定、状态转换、内部提醒与复核调用仍集中在主动管线。 | 拆出窗口提交服务、普通事件 Detector/Lifecycle、内部复核 Dispatcher。保留原入口兼容层，跑去重、恢复、打断及重复调度测试。 [当前主动管线](../agent/proactive/pipeline.py#L22) · [总体设计 §§8、16](ECG_Agent_General_Longitudinal_Monitoring_V1.0.md) · [生命周期 §§69–76](V1_Event_Lifecycle_Design.md) |
| A04 SQLite Migration Runner | 未完成 | 仓库打开时依次执行多组建表语句。将测试库标记为版本 999 后，当前程序仍能打开。建表幂等没有覆盖已有表升级、未来版本拒绝与失败回滚。 | 加有序迁移记录、支持版本检查和事务化升级。用固定旧库复测升级前后记录、历史快照、Outbox 与检查点；注入迁移失败并验证回滚。 [初始化](../agent/repositories/sqlite_state_repository.py#L73) · [数据库版本与备份 §§34–36](V1_State_Repository_Design.md) |

## P1 与 P2 逐项复审

| 项 | 状态 | 核验结论 |
| --- | --- | --- |
| A05 Patient State 领域 Schema | 未完成 | Snapshot、SignalState、Trend、Coverage 等仍以字典构造，缺独立的完整类型与版本校验；现有发布前数值一致性检查可以保留。 [State Builder](../agent/state/state_builder.py) · [患者状态 §§7–32](V1_Patient_State_Schema_Design.md) |
| A06 State Projector / Tracker 拆分 | 已落实职责 | State Builder 计算状态，HealthStateTracker 协调任务，Repository 提供读取和提交。迟到更正、快照历史、回滚与恢复的测试已通过。 [Tracker](../agent/trackers/health_state_tracker.py) · [Tracker §§35–44](V1_Health_State_Tracker_Design.md) |
| A07 AF Producer Policy | 未完成，已复现 | Score Mode 校验生产者与版本，Label Mode 忽略同样的配置。仅提交未列入配置的 producer/version，仍产生 candidate。需显式 allowlist 和不匹配时的资格状态。 [事件检测](../agent/proactive/event_detector.py#L63) · [检测 §§11–15](V1_Event_Detection_Design.md) |
| A08 AF Replay 增量处理 | 未完成 | 当前按 scope 查询水位前的全部窗口并逐窗评估。结果幂等及版本保留已成立，正常推进与迟到重算尚未用专用 checkpoint 和受影响区间限制。 [事件回放](../agent/proactive/event_pipeline.py#L14) · [Aggregator §§54–58、64–66](V1_Event_Aggregator_Design.md) |
| A09 ECGFounder 路径 | 部分完成 | 原生 QRS、HR、RR 与独立节律输入分开，已测试原生测量失败仍可消费合格的节律结果。ECGFounder 预处理、权重锁定、AF Head 和真实对照尚缺。 [处理层](../agent/processing/pipeline_orchestrator.py) · [信号处理设计](V1_ECG_Processing_Pipeline_Design.md) |
| A10 WFDB 内容 Manifest | 未完成，已复现 | 合成 WFDB 首次提交 2 窗。以同路径、同采样率、同长度改写波形，续跑返回 0 窗且没有报告源内容变化。旧证据引用仍指向该路径。 [回放游标](../agent/streaming/replay_engine.py#L18) · [数据接入 §§11–12](V1_Data_Schema_and_Adapter_Design.md) · [Streaming §§9.5–9.6](V1_Signal_Window_and_Streaming_Design.md) |
| A11 独立 Alert Lifecycle | 未完成 | 本地 alerts 表仍以 event_id 为主键。新规则只生成内部提议，独立 AlertRecord、版本和状态流转仍待实现。 [SQLite schema](../agent/repositories/sqlite_state_repository.py#L55) · [生命周期 §§74–76](V1_Event_Lifecycle_Design.md) |
| A12 Task 目标与生命周期 | 部分完成 | 已拆出查询 Task 与固定工具计划。ActionProposal 尚未幂等转换为含目标、约束、完成标准与执行版本的 AgentTask。 [Task 契约](../agent/core/contracts.py) · [总体设计 §§9–10](ECG_Agent_General_Longitudinal_Monitoring_V1.0.md) |
| A13 工具契约与执行策略 | 部分完成 | 有工具注册与基础输入、结果验证。逐工具参数 Schema、权限、超时与重试策略待补。 [工具注册](../agent/tools/registry.py) · [总体设计 §11](ECG_Agent_General_Longitudinal_Monitoring_V1.0.md) |
| A14 Verifier / Replanner | 部分完成 | 已校验窗口来源、时间、HR/RR 一致性及具体更正 Observation。固定缺证回退仍未覆盖多步骤任务的完成条件与重规划。 [Verifier](../agent/core/verifier.py) · [总体设计 §§12–13](ECG_Agent_General_Longitudinal_Monitoring_V1.0.md) |
| A15 真实参考评估 | 未完成 | 现有测试包含合成 HDF5、真实格式的 WFDB 读写、生命周期及一对一评分算法。尚无真实标注上的 R 峰与 AF 指标。本轮没有重跑此前的 Hong 数据探针。 [数据集验收 §§7、9](V1_Use_Case_and_Dataset_Selection.md) · [实验补充 §§18–23、31–36](V1_IRIDIA_AF_End_to_End_Experiment_Addendum.md) |

## 跨文档的验收门槛

1. **P0 基础闭环。** 用一致统计及正式迁移先保证结果可对比和数据库可升级，再让普通监测与 AF 通过 Unified Event DTO 接入同一只读端口，最后验收普通事件的独立调度和兼容入口。
2. **真实回放与来源。** 先修生产者资格和 WFDB 内容身份。IRIDIA-AF 用真实跨文件记录核实时间、原始样本索引、SourceSpan、连续性审计映射和断点重复运行。窗口可用水位和原始样本位置要能一起追溯。
3. **规则到任务。** 当前规则配置启用了 RE_EVT_001–006，未标定的时间与质量规则仍关闭。下一阶段用真实版本流验证已提交证据 → Evaluate → Proposal → Planner 的任务创建与重试幂等。保留事件、触发和告警各自的状态。 [规则文档 §§14、16–19、22–24](V1_Rule_Engine_Design.md)
4. **正式实验。** 先冻结数据版本、患者级划分、模型与处理版本、独立 Benchmark Mask 和事件匹配规则。是否使用 Temporal Cell 融合及其与当前区间并集的差异需要在实验口径中明示。再报告带参考标注的窗口级、事件级和边界指标。 [实验补充 §§16–23](V1_IRIDIA_AF_End_to_End_Experiment_Addendum.md)

当前工作树的规则实现已超过旧 ZIP 的审计基线，但没有达到原规划 Phase 1/2 的完整验收条件。D 盘原 ZIP 仍是旧 24 文件版本，不能用它核验这份复审结论。
