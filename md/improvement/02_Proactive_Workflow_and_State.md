# 02 主动监测、状态与可恢复工作流

## 1. 现状与目标

ECG_Agent 的核心优势是持续接入、版本和恢复。现有 `monitor-chunks` 接收 append-only 波形分块及显式 release；`waveform-rhythm` 消费已释放的输入和所需保护区；`af-subscribe` 与 `af-worker` 负责持久化分析与下游交接；规则、告警、人工复核支持独立更新。改进重点是加清晰的阶段契约、跨阶段时延与失败原因，并把自然语言和 Judge 设置为已提交结果的消费者。 [工作流入口](../../agent/cli.py) · [架构与实际回放记录](../../docs/architecture.md)

VitalAgent 的 `process_window()`、患者上下文和通知去重展示了单会话内如何维护 HR、节律、历史和风险输出。LangGraph 的检查点和人工中断为不同生命周期提供架构参考。ECG_Agent 已有 SQLite 与事件状态，最适合借鉴**显式边界和可恢复任务**，保持当前数据库能够独立重放。 [VitalAgent](https://github.com/dksezd/VitalAgent) · [LangGraph 持久化](https://docs.langchain.com/oss/python/langgraph/persistence) · [LangGraph 人工中断](https://docs.langchain.com/oss/python/langgraph/interrupts)

## 2. 阶段与持久化责任

| 阶段 | 提交内容 | 失败、恢复或重复输入 |
| --- | --- | --- |
| 采集分块 | source asset、分块区间、校验值、日记字节位置；release 后形成确定可见的波形范围 | 相同有效内容重投幂等，内容不同保留冲突。release 确认后，缺口成为不可观测。收流阶段允许未完成尾段进入覆盖统计。 [分块入口](../../agent/streaming/waveform_ingress.py) |
| 窗口与质量/测量 | 样本区间、导联、采样率、时间域、质量结果、测量观察版本 | 同事务推进窗口游标。质量失败仍有窗口和原因。历史更正通过现有修订链。 [接入服务](../../agent/ingestion/service.py) · [测量修订](../../agent/reviews/measurement_revision.py) |
| 节律观察 | `producer`、版本、标签/分值语义、输入右端样本、可用时间、原始引用 | 右保护区未到达时保持待处理。旧版本被取代时追加记录。未提交前序的观察等待依赖，记录冲突或限制。 [模型窗口](../../agent/streaming/waveform_rhythm.py) · [节律入库](../../agent/repositories/rhythm_ingress_repository.py) |
| AF 聚合与交接 | Profile、水位、Assessment/Cell/Episode 版本及下游交接任务 | 在同一提交内更新游标和交接。Worker 恢复时跳过已提交输入；下游完成需要匹配交接代数。 [AF Worker](../../agent/proactive/af_worker.py) · [Worker 存储](../../agent/repositories/af_worker_repository.py) |
| 状态、规则、告警 | 快照、规则评估、内部告警、出箱记录和证据版本 | 规则用确定的上下文及显式未知值。告警去重与升级沿用已有版本。派发失败、人工确认及事件撤回分别记录。 [投影仓库](../../agent/repositories/projection_repository.py) · [规则](../../agent/proactive/rule_engine.py) · [告警](../../agent/alerts/lifecycle.py) |
| 补充报告、Judge 与人工反馈 | 原任务/运行/事件版本，报告哈希，Judge 结果，人工复核版本 | 从已经提交的状态摘取。模型超时或缺材料时保留原始模板和复核状态。后续报告保持独立版本。 [康复报告](../../agent/reviews/rehab.py) · [复核反馈](../../agent/reviews/feedback.py) |

## 3. 两种时间轴和恢复边界

`until` 约束事件时间，`available_by` 表示作出判断时已知的证据。采样偏移、记录事件时间、提交墙钟和分析时钟分别保存。已提交窗口的末端只是波形事件时间，使用模型右侧保护区时应等待对应输入实际可用。按这个约定可回答「最早看到的异常」和「最早能够确认并发出提示」两个问题。

| 时间或标识 | 含义 | 建议校验 |
| --- | --- | --- |
| `time_domain_id`、`stream_segment_id`、源样本区间 | 信号坐标和连续范围 | 显示时间可按时区转换，比较仍用同域的标准时间和源坐标。患者跨流汇总保持各流区别 |
| 信号 release 水位 | 可读取或已知不可读取的输入终点 | 读到水位后的输入只能用于更晚的证据。输入右端范围写进 observation |
| `available_at` | 单份证据、结论或告警可用的时刻 | 值覆盖输入到达和提交，查询只用截止时间前的有效版本 |
| AF 事件水位与交接代数 | 当前聚合确认到何处、要处理哪个下游版本 | 回看与重算分别绑定版本。Worker 完成时比对交接身份，迟到更新交由下一轮 |
| 处方和复核上下文截止时间 | 哪些运动会话事实当时可用 | ECG 初始证据固定。迟到 BP、用药或病史作为后续报告增量 |

建议在可观察性小结上直接复用 `ProjectionRepository`、`AFWorkerRepository.jobs()`、各阶段入库记录与既有时间字段。用合成序列验收 “signal gap”“上游未提交”“质量不可分析”“模型失败”各自的后续处理。分析覆盖和设备接入覆盖单独记录。 [分块状态](../../agent/streaming/waveform_ingress.py) · [状态构建](../../agent/state/state_builder.py) · [AF 负担](../../agent/state/af_burden.py)

## 4. 故障和人工复核怎样串起来

1. **检测与记录异常。** 使用已发布的规则集和版本化 `RuleDefinition` 接收事件、状态或采集异常。若资料不足，登记采集或证据问题；新规则先用独立 Profile 做实验，并在现有工作流记录触发原因。
2. **从事件派生已有复核任务。** `run-proposals` 锁定原水位、事件版本和可找到的快照，提交任务和证据。复核人可用同一事件重新打开历史轨迹。原告警和任务版本仍可回看。 [工作流](../../agent/core/proposal_workflow.py) · [任务仓库](../../agent/repositories/task_repository.py)
3. **康复报告与 Judge 分步运行。** 在任务已提交后生成报告，从报告中选代表窗与可见康复证据，再按门控发出影子请求。初版保留显式 CLI。若后续需要后台处理，在报告生成后追加独立请求，携带 `task_id`、`run_id`、报告 ID、模型配置、语料和门控版本。模型调用在事务外，结果入库时校验请求身份及是否被取代。 [Judge 设计](04_Guideline_RAG_and_LLM_Judge.md)
4. **人工处理与回写。** 用现有复核表单记录问题、已用证据、复核决定、最新版本与后续事项。测量更正走已支持的修订路径。告警的确认、升级、关闭走已有动作和权限。将可重复恢复的数据库状态与通知接收回执分开统计。现有通知投递验证使用本地模拟适配器。 [通知实现](../../agent/alerts/notifications.py)

后台模型处理的目标是幂等提交结果。如果请求已发送、进程随后失败，重试可能重发模型请求。提交时按报告和配置身份去重，审计记录保留请求尝试。若未来服务提供幂等请求 ID，再在端点适配层使用。人工复核有明确的待处理和完成记录，适合参考 LangGraph 的持久化暂停/恢复，而一次暂停跨越的副作用需要可重复执行。 [LangGraph 中断机制](https://docs.langchain.com/oss/python/langgraph/interrupts)

## 5. 监测接口与验收

### 5.1 研究控制台要能够回答的问题

- 输入是否还在到达？最近 release 覆盖到哪个样本，缺口属于哪段，是否已确定收流？
- 最近窗口有 ECG 测量吗？原因是拒判、观察晚到、模型失败，还是从未分析？
- AF Worker 当前在做聚合还是下游交接？失败是否会重试，是否已提交 Episode？
- 哪次候选变成了 Episode，哪次 Episode 被用于告警和复核？发生测量更正后，旧报告和新证据分别是什么？

已有 `waveform-status`、`af-jobs`、`af-cells`、`review-tasks`、`alert-history` 可提供第一版证据。拟增加同一事件的简明关联查询，返回来源和阶段状态，沿用 Registry 和 Verifier。监测页面如需建设，可借鉴 VitalAgent 在同一会话展示节律和问答的交互，将实际投影结果作为读取来源。 [现有 CLI](../../agent/cli.py) · [VitalAgent 演示仓库](https://github.com/dksezd/VitalAgent)

### 5.2 故障矩阵

| 注入点 | 恢复验收 |
| --- | --- |
| 写波形块后、推进窗口游标前退出 | 恢复后窗口和时间范围与一次顺序跑一致 |
| Episode 已提交、下游规则未执行时退出 | 恢复后规则/告警/复核产生对应记录，重复恢复可对账 |
| 同 ID 重投及不同内容冲突 | 相同内容只产生一次有效状态变化，冲突可查询 |
| 关闭后迟到或撤回 | 历史查询保持旧视图，后续支撑区间、状态版本和复核记录可对账 |
| 模型不可用、输入已不可观测 | 原始投影、确定性告警和人工复核各按阶段完成，可解释模型未提供意见 |
| 收流、片段中断和未满窗 | 时间覆盖按独立可观察区间计算，删失与拒判计数完整 |

优先复用 [数据流集成测试](../../tests/integration/test_waveform_ingress.py)、[状态投影测试](../../tests/integration/test_state_projection.py) 和 [AF 集成测试](../../tests/integration/test_af_events.py)。通过真实记录的小批量重放再检查 SQLite 完整性、阶段时延、覆盖率与通知重复率。 [Hong 评测与产物](05_Evaluation_and_Hong_Experiments.md)
