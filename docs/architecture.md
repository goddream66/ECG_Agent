# ECG Agent V1 架构对照

设计来源是项目的 md 目录。13 份文档已与此前提供的对应版本逐一核对。总体设计第 16 节规定顶层职责，各专项设计细化输入、输出和存储边界。实现沿用 agent 包名、SQLite 存储和原有 CLI。

## 运行链路

1. 数据 Adapter 只读加载源文件与清单。流处理层按固定网格切窗，管理文件连续性、水位和提交游标。
2. ECG 处理层分别输出原始质量、原生测量和节律证据。Repository 同一事务保存窗口、证据及采集检查点。
3. 窗口检测生成评估与候选。Aggregator 构建候选归属及时间支持，Lifecycle 单独判断状态，Repository 追加事件版本与生命周期 Outbox。
4. Tracker 从已提交证据投影患者状态，原子保存快照、投影检查点和状态 Outbox。Rule Engine 读取 Outbox 与提交版本，生成内部提议。
5. Reactive 调用共享 Core、工具注册表和证据验证器。离线评价单独读取参考标注。

## 13 份设计的落点与验收边界

| 设计 | 本版代码落点 | 待补齐或验收 |
| --- | --- | --- |
| [总体长期监测](../md/ECG_Agent_General_Longitudinal_Monitoring_V1.0.md) §16、§27–28 | agent/core、reactive、proactive、tools 分工。查询和内部审阅按版本化 Task Profile 执行，保存目标、所需证据和完成原因。 | Planner 当前采用确定性任务到工具的映射。规则提议已接入确定性 Planner、工具执行和内部人工复核。LLM 客户端、交互式计划修订和账户身份认证仍待接入。 |
| [使用场景与数据集](../md/V1_Use_Case_and_Dataset_Selection.md) §4、§7、§9 | IRIDIA-AF 为主回放路径，WFDB 用于辅助验证，参考标注留在评价层。 | 已做 IRIDIA-AF 文件边界审计与患者级划分。AFDB 已验收两条记录的原生 R 峰、RR 和 HR。Noise Holter 已进行分级对照。NSRDB 阴性对照已有冻结模型评价入口。真实队列 GPU 评价、辅助节律验证和分级质量标定仍待完成。 |
| [统一数据模型与接入](../md/V1_Data_Schema_and_Adapter_Design.md) §4–9、§12 | data/adapters 和 schema 管理左闭右开的样本区间、文件哈希、来源区段、身份与时间语义。 | IRIDIA-AF、WFDB 已注册 SourceAsset。原生测量和逐窗 ECGFounder 证据带 Processing Run。原始分块接入保留双导联或多导联原样本及块来源。分块归档与派生资产管理仍待补齐。 |
| [窗口和流](../md/V1_Signal_Window_and_Streaming_Design.md) §4–9 | streaming/window_processor 和 replay_engine 使用 10 秒窗、5 秒步长。已验证文件偏移可用哈希绑定的审计清单提交。 | 已在真实记录核验跨文件映射和断点恢复。默认短文件边界保留未知间隔。追加日志入口支持原始波形分块、乱序暂存、水位释放、缺口查询、采集入库超时、显式结束和重启恢复。真实设备接入与时钟验收仍待完成。 |
| [ECG 处理](../md/V1_ECG_Processing_Pipeline_Design.md) §6、§24–27、§39 | processing 分开原始质量、原生测量和上游节律契约。原生 R 峰不足时仍可消费质量合格的独立节律结果。 | 已在 IRIDIA-AF 训练线性 AF 头并做 GPU 回放。已做小样本 Guard 对照、AFDB 逐搏评价及 Noise Holter 拒判诊断。独立质量阈值和 Guard 配置仍需标定。 |
| [端到端实验补充](../md/V1_IRIDIA_AF_End_to_End_Experiment_Addendum.md) §9–23 | 重叠切窗、节律证据右侧样本水位、5 秒 Temporal Cell、独立 Mask 的一对一 IoU 评价。 | 已对 20 条完整记录冻结协议并执行验证与留出测试。全部记录和真实节奏的检测延迟仍待验收。 |
| [患者状态](../md/V1_Patient_State_Schema_Design.md) §7–9、§24–32 | state/state_builder 分开最新信号与最近有效生理状态，输出覆盖、基线、趋势和事件引用。 | 支持按 AF Profile 投影负担、覆盖率和告警，并按患者查询显式选定的监测上下文。真实长期基线和完整状态子模型仍待补齐。 |
| [健康状态跟踪](../md/V1_Health_State_Tracker_Design.md) §16、§36–44 | trackers/health_state_tracker 只通过 Repository 投影。重叠 HR 按时长加权、RR 按 R 峰对去重。晚到的测量更正触发新状态版本和受影响趋势区间重算。 | 真实数据上的基线和滚动口径仍需标定。 |
| [状态 Repository](../md/V1_State_Repository_Design.md) §13–25 | repositories 集中 SQL。证据、快照、事件版本、两类检查点和 Outbox 保留事务边界，支持记录和重建两种 As-of。 | 已验证真实记录的断点恢复与数据库版本升级。原生测量更正记录来源、旧证据 ID 和可用时间。持续多日写入、并发以及长期性能还需验收。 |
| [事件检测](../md/V1_Event_Detection_Design.md) §7–13、§17–21 | proactive/event_detector 按窗口评估，区分候选、阴性、歧义、无法评价和失败。HR/RR 不能独立触发 AF。 | 真实数据已有窗口级和事件级评价。独立分级质量标签的覆盖率与拒判能力仍待评价。 |
| [事件聚合](../md/V1_Event_Aggregator_Design.md) §13–21、§37–52 | proactive/event_aggregator 管理候选关联、缺口、支持区间、稳定 ID、Merge/Split。 | 已实现可选的短时阴性和不确定桥接、缺测片段关联及最短阳性支持时长。桥接配置已在原验证组比较，仍需独立留出评价。 |
| [事件生命周期](../md/V1_Event_Lifecycle_Design.md) §7–9、§24、§58–65 | proactive/event_lifecycle 按证据判断状态，Repository 原子提交版本、转换记录和生命周期 Outbox。 | 支持独立逐窗 Worker、节律输入乱序暂存和事务恢复。离线回放按逻辑样本顺序。分块接入按源水位发布窗口。批量 AF 回放的完成时间不能作为实时检测延迟。 |
| [规则引擎](../md/V1_Rule_Engine_Design.md) §5、§8–14、§16–19 | proactive/rule_engine 和 rules 实现版本化默认生命周期规则、受限 AST、三值逻辑、证据绑定、触发去重及待处理提议取消。 | 支持内部 AlertRequest、审阅提议执行以及可选的采集超时复核。复发、重复低质量和趋势规则默认关闭。定时触发与复杂时间操作符待补。 |

## 关键契约与入口

- 原有 replay-iridia、af-replay、query、project、backup 命令继续可用，旧模块入口保留兼容导入。
- query latest、query state 和 query trend 共用重叠时长加权与 RR 去重规则，并支持 --available-by。原始窗口测量保留，状态里的更正结果核对具体 Observation 版本。
- 已审计地确认文件连续或有缺口时，可用 replay-iridia --continuity-audit FILE.json。JSON 包含 dataset_version、record_id、audit_reference、parts。每个 parts 项包含 source_file_index、source_sha256，以及非负整数 stream_sample_start。映射参与清单哈希，映射变更使用新流 ID。
- 节律 JSONL 可添加 required_input_end_sample。它是模型输入的右开终点。回放水位到达该终点后才发布对应证据。
- af-replay 提交事件和状态投影后消费默认规则。rule-replay --patient ID --stream STREAM 可恢复已提交的规则输入。可用 --rule-profile 指定版本化 JSON。
- 离线评价入口为 python -m agent.evaluation.event_metrics MANIFEST.json --iou-threshold VALUE。单上下文输入包含 predictions、references、benchmark_mask。每个事件包含 id 和秒级 intervals，可显式标记 censored。正式实验只使用验证集冻结的阈值和独立 Mask。
- 生命周期、规则触发与临床告警的状态独立。旧的断流与低质量提醒作为内部运行记录保留，V1 规则输出内部提议。

- SQLite 版本 13 在文件清单事务里注册不可变源资产。每个监测上下文保存本地位置和登记时间。查询用 `source-assets --patient ID --stream ID --record ID`。已有 IRIDIA/WFDB 数据库续跑时按原内容校验和登记资产，原窗口及检查点保留。
- 窗口与逐窗节律输出在提交时分别追加已有结果对应的 `processing_run`。其中记录输入样本范围、相关资产、工具和配置版本、处理时间、成功或拒判状态及证据 ID。按批离线采集仍通过实验清单追溯。

## 审计重构

- 窗口接入走 ingestion/service。普通监测事件的阈值判断和状态更新分别走 events/detection 与 events/lifecycle。事务提交后的内部审阅由 reviews/dispatcher 消费。
- query episodes 返回普通监测事件和 AF Episode 的统一契约，包括事件版本、证据引用、窗口引用和边界语义。状态快照通过 episode_refs 引用同一版本。AF 专项字段继续保留在 payload。
- 普通监测事件版本与 Outbox 在同一事务提交。自定义规则可选择 operational_event 输入。默认 IRIDIA-AF 规则继续使用原有输入配置。
- SQLite 按编号迁移，旧库的普通监测事件历史升级为单调版本并补齐 Outbox。迁移失败回滚，未知的未来版本会明确拒绝打开。
- WFDB 续跑对头文件和信号文件做内容校验。旧检查点首次升级时，先逐窗核对数据库中已有的样本指纹，再绑定文件清单。
- AF 标签模式可用 producer 与 producer_version 固定单一来源，或用 allowed_producers 固定多个生产者和版本配对。旧的未限定来源 Profile 仍可重放。多个合格来源产生冲突标签时保留歧义状态。
- PatientStateSnapshot、EvidenceEnvelope 和 IRIDIA 文件样本映射 SourceSpan 在生成处使用版本化类型。覆盖率和生理状态由 state/state_projector 计算，Tracker 负责调度与提交。
- 状态投影按事件时间、可用时间和投影序号筛选证据。AF 版本还必须满足自身的决策水位，早于水位的查询不会把该版本计入证据水位。
- AF 窗口评估从数据库检查点恢复，只重新评估新窗口、新增或修订的节律证据，以及刚达到右侧样本水位的证据。同水位且评估无变化时复用事件结果。事件聚合另外索引已验证的分界和事件头。证据变动后从前一个分界重算，走到仍成立的后继分界即停止。水位推进继续处理尾部。合并跨过旧分界时扩大范围，结束监测时检查最终事件的删失状态。首次回放及旧库首次升级需建立索引。连续且尚无可重用分界的片段整体重算。
- AlertRecord 单独保存版本。query alerts 可按事件时间和可用时间查询，alert-update 使用预期版本和操作人推进确认、解决、忽略或撤回。显式启用的事件规则可生成内部 AlertRequest，由 Alert Lifecycle 在事务中消费。当前只保存内部告警记录。
- Agent Core 有独立的计划、执行、证据汇总、验证和补充查询模块。run-proposals 可消费支持的内部审阅提议，固定触发时的事件、状态版本和知识截点。任务、状态历史、工具记录及提议回执在同一事务保存。需要人工处理的提议继续留在待办队列。

## Agent Core 工具执行契约

`python -m agent.cli tool-specs --intent trend` 返回可用工具及其输入、输出、权限和执行策略。省略 --intent 可列出全部注册工具。查询和内部审阅共用同一注册表。

- 每次运行固定一个证据可用时间。工具按任务意图检查调用权限和参数，再核对结果结构与来源。SQLite 工具执行阶段只允许读取。重建状态通过验证后，由编排器在原事务保存结果和审计记录。
- 每个工具默认最多 5 秒，整个执行器默认最多 15 秒。SQLite 长查询由进度回调中断，Python 聚合按批检查预算。该预算从执行器开始计时。数据库连接和外层事务的等待沿用仓库配置。
- 只读幂等工具遇到临时 SQLite 锁且仍有剩余预算时，默认短暂等待后重试一次。同一个工具的尝试共用其时间预算。运行记录保留每次尝试和耗时，区分成功、部分结果、证据不可用、输入错误、失败和超时。

## Agent Core 任务配置与完成条件

- Task Profile 根据查询或内部提议解析目标、触发来源、允许的工具、所需证据、主输出工具、时间和步骤上限。执行器和最终验证器共同使用这份定义。已有查询意图与输出保持兼容。
- 内部事件审阅需要原提议指定的事件版本及来源窗口。提议包含状态快照时，还必须验证对应快照及其来源。任务定义与运行结果、提议接收记录和生命周期转换在同一事务提交。未提交的中断可从原提议恢复。
- 趋势查询在缺少有效证据时可以补查一次最近窗口。补查只提供背景，原趋势仍须满足自己的证据要求。运行记录列出逐项要求、补查次数、停止原因和内部人工审阅标志。

## 内部人工复核

run-proposals 可生成房颤事件、撤回事件以及采集问题的内部复核任务。review-tasks 列出待复核任务，添加 --task-id 可查看该任务的原始运行、证据和反馈历史。

~~~text
python -m agent.cli --db runtime/state.sqlite3 review-tasks --patient P001 --stream S001
python -m agent.cli --db runtime/state.sqlite3 review-tasks --patient P001 --stream S001 --task-id TASK_ID
python -m agent.cli --db runtime/state.sqlite3 review-submit --patient P001 --stream S001 --task-id TASK_ID --expected-revision 0 --reviewer reviewer-1 --reviewer-role researcher --decision inconclusive --notes "需要复查来源条带" --follow-up-required
~~~

- 首次提交的预期复核版本为 0。后续提交使用当前版本。同一版本的相同重试返回已保存记录，过期版本的不同反馈会明确报错。
- SQLite v17 在同一事务追加反馈版本和任务状态。反馈保存复核人的标识与角色、结论、操作记录、随访标记、原始运行及其事件或采集中断证据。
- 随访任务可用 review-tasks --status follow_up_required 查看。后续反馈可记录已处理的事项并结束该任务。运行、临床事件和告警各自保留历史。复核人标识由本地操作者提供。

## 告警处理与反馈关联

内部告警使用独立版本。标准流程依次为 open、acknowledged、under_review、action_recorded、resolved 和 closed。原有确认、解决、忽略与撤回命令继续可用。患者状态将待处理、已确认、审核中及已记录处理的告警计为活动告警。

~~~text
python -m agent.cli --db runtime/state.sqlite3 alert-history --patient P001 --stream S001 --alert-id ALERT_ID
python -m agent.cli --db runtime/state.sqlite3 alert-update --patient P001 --stream S001 --alert-id ALERT_ID --expected-version 3 --actor reviewer-1 --reason "核对告警来源" --review-task-id TASK_ID --review-revision 1 action_recorded
~~~

- action_recorded 需从已保存的人工复核取得处理内容，或由操作者通过 --action-taken 填写已执行事项。关联复核时，系统核对患者、监测上下文和告警引用的事件版本。
- 已记录的动作和复核引用会保留到后续告警版本。alert-history 支持 --available-by，可回看当时可见的告警历史。相同操作可安全重试，过期版本的不同操作会报错。
- 告警状态和原事件各自演化。关闭告警保留原始证据。告警可保留在内部记录，或选择本地模拟投递。支持显式配置的工作流优先级升级。

### 告警工作流优先级升级

告警可从默认的 informational 提升到 P3、P2、P1 或 P0。人工可通过 alert-escalate 指定预期版本、目标优先级、操作者和理由。该优先级用于安排内部复核，临床紧急程度记录为 not_assessed。

自定义规则可在 raise_internal_alert 中设置初始 alert_priority。另一条规则可在匹配新证据时设置更高的 alert_priority，并用 target_alert_rule_id 指向同一规则集中的初始告警规则。初始告警与升级规则使用同类事件来源。

- 升级使用同一个告警 ID，追加告警版本并沿用原投递模式和当前复核状态。有效证据版本、原优先级及触发来源可追溯。
- 待执行请求的事件版本过时、目标告警已结束、或目标优先级已经达到时，处理结果留在请求记录中。新版证据匹配时可替换上一条未执行请求。
- 升级后的优先级从新证据的事件时间和可用时间开始供查询使用。默认规则沿用原配置，临床升级条件和准确率仍需独立验证。

## 本地告警模拟投递

自定义规则中的 raise_internal_alert 可以声明 delivery_mode 为 simulated。该模式使用本地 SQLite 接收器。原有规则配置继续使用 internal_only。

~~~text
python -m agent.cli --db runtime/state.sqlite3 deliver-alerts --patient P001 --stream S001
python -m agent.cli --db runtime/state.sqlite3 alert-deliveries --patient P001 --stream S001 --alert-id ALERT_ID
~~~

- SQLite v18 在保存告警版本的同一事务加入模拟投递队列。升级旧库时会补登记已有的 simulated 版本。每个告警 ID 与版本都有稳定的投递 ID。
- 模拟接收回执和发送端确认分别提交。接收成功后若进程中断，重跑会复用原回执并补写确认。失败原因保存在尝试历史中，后续运行从待处理版本继续。
- 模拟消息仅含告警状态、版本、时间和监测上下文等必要字段。告警详情与投递审计各自查询。

## 历史 ECG 测量更正

measurement-history 按患者、监测流和窗口列出原始测量与修订版本。可用 --available-by 还原旧知识截点。measurement-revise 使用当前 Observation ID 提交更正。首条可用测量可显式使用 --expect-no-observation。

~~~text
python -m agent.cli --db runtime/state.sqlite3 measurement-history --patient P001 --stream S001 --window-id WINDOW_ID
python -m agent.cli --db runtime/state.sqlite3 measurement-revise --patient P001 --stream S001 --window-id WINDOW_ID --revision-id REVISION_ID --expected-observation-id OBSERVATION_ID --actor reviewer-1 --reason "复核来源 R 峰" --r-peak 100 --r-peak 260 --r-peak 420
~~~

- R 峰参数使用记录的逻辑样本索引。工具派生 RR 和中位 RR 对应的 HR。用 --withhold 可撤下该窗口的 HR/RR 测量。更正保留原始波形质量和节律结果。
- 每个版本记录提交人、原因、来源窗口、可用时间和被替换的 Observation ID。可用 --review-task-id 与 --review-revision 绑定包含该来源窗口的人工反馈。
- 更正和状态更新任务同一事务提交。相同修订可安全重试，过期前序会报错。查询 latest、trend 和 state 根据知识截点读取生效测量，原始窗口和旧状态快照可继续追溯。

## ECGFounder 节律回放

- 在具备 PyTorch 的环境使用模型可选依赖。对已有 `replay-iridia` 命令增加 `--rhythm-model-manifest`，必要时用 `--rhythm-device cuda`。Lead I 和波形单位须明确。原生测量先提交，模型逐窗保存分数、降级原因或失败状态。
- 模型 JSON 声明 `format` 为 `torchscript`，`architecture_commit` 为 `04edac702b61c91face519774ddcc0cd712fef23`。`artifact` 是已训练 AF 头的本地文件，`training_manifest` 是本地训练清单。两者都要提供对应的 `artifact_sha256` 与 `training_manifest_sha256`。`backbone_sha256` 记录训练使用的预训练权重内容标识。
- `preprocessing` 固定 `left_guard_samples` 和 `right_guard_samples`，单位是 200 Hz 的源样本。先用 5:2 多相重采样，再按锁定的 ECGFounder 单导联滤波链处理，裁出 5000 点后做窗口内 Z-score。保护区跨入校准段、断流或记录之外时记录不可用。右侧保护区尚未释放时保留模型游标等待后续回放。
- `output_semantics` 支持 `binary_logit`、`class_logits`、`af_probability`。单输出时 `class_mapping` 为 `["AF"]`。双类输出按模型约定顺序包含 `AF` 与 `non_AF`，AF 分数为两者 logit 之差。正式 AF Profile 使用回放返回的 `producer`、`producer_version` 和 `score_semantics`，阈值由已冻结的验证实验给出。原始证据分别保留模型、保护区、源文件和样本范围。
- 原始样本释放水位与完整窗口水位分别保存。AF 可在右保护区释放后推进到该时间，状态仍标明最近一次完整窗口的时间。固定提交的 [单导联示例](https://github.com/PKUDigitalHealth/ECGFounder/blob/04edac702b61c91face519774ddcc0cd712fef23/dataset.py)、[滤波实现](https://github.com/PKUDigitalHealth/ECGFounder/blob/04edac702b61c91face519774ddcc0cd712fef23/util.py) 和 [微调入口](https://github.com/PKUDigitalHealth/ECGFounder/blob/04edac702b61c91face519774ddcc0cd712fef23/finetune_model.py) 记录在实验来源里。


- `python -m agent.evaluation.guard_audit` 仅抽取指定验证记录中的同一组固定网格窗口，对比完整有效连续区间滤波和不同长度的有界 Guard，报告窗口及首尾各 1 秒的误差。传入 `--frozen` 时还比较固定模型的分数和判定变化。对照结果为离线研究证据，现有 Guard 配置由原模型清单明确绑定。

- Hong 使用提交 9716ef1 在两条验证记录各抽 64 个窗口，与完整连续区间滤波对照。每侧 0、0.5、2、4 秒的窗口两端各 1 秒 RMSE 的窗口间 P95 分别为 0.7644、0.1656、0.0173、0.00074，单位为窗口归一化幅值。冻结房颤阈值下各配置均为 0/128 判定变化。GPU 对照使用 5 个输入一批，既有推理为 64 个输入一批。同一 0.5 秒保护区的跨批量分数最大差 0.00571，128 个判定一致。结果位于 /data/1shared/gaojiajun/ECG_Agent/experiments/v1-ecg-guard-audit-9716ef1-xHhNQe/guard-report.json。此结果为小样本工程对照，尚未确定允许误差或重选生产保护区。

## IRIDIA-AF 真实数据工程验收

- Hong 使用实验提交 75916e9，在 record_001 文件分界附近读取真实 HDF5。对照每个窗口的 SourceSpan 与原始文件样本。模拟事务内进程退出后恢复 4 个窗口，共保存 6 个窗口。重放同一范围新增 0 窗，SQLite 完整性检查通过。
- 当前数据目录共 167 条记录。122 个非末段均为 17,279,800 点，较名义 24 小时少 200 点。真实回放对该分界保留未知间隔。连续性依据单独审定后，可输入带文件哈希的偏移清单。
- 388 条真实 ECG 标注的索引均落在文件内。时长差异仍需冻结评价口径。离线标注适配器保存原始字段、索引基数、规范化区间、可观察秒数、源时长、换算时长、差值和文件哈希。容差由实验配置显式提供。
- Event Metrics 同时输出一对一事件配对与时长并集指标。传入独立 benchmark_mask 和 system_analysis_eligible 后，负担、覆盖率和每小时误报共用固定评价分母。删失事件的可观察支持纳入时长指标，完整事件配对另行排除并报告。

- Hong 使用提交 549ecd7 回放 IRIDIA-AF 的 record_001 前 60 秒，登记 2 个原始 HDF5，保存 5 个窗口和 4 条节律处理记录，其中 3 个窗口得到 GPU 分数。核对证据引用均能追溯到登记文件。重跑相同水位新增 0 个窗口和 0 条节律记录。结果位于 /data/1shared/gaojiajun/ECG_Agent/experiments/v1-source-provenance-549ecd7-D6jI6f/。

## 原生 ECG 测量评价

- `python -m agent.evaluation.native_measurements` 用独立 WFDB 逐搏标注评价运行时原生测量。显式声明导联、标注类型、拍点符号和匹配容差，输出 R 峰灵敏度、精确率、时间误差、相邻匹配 RR 误差、窗口中位 RR/HR 误差和拒判率。重叠窗口的中心步长区间互不重叠，每个参考拍点只计算一次。拒判窗口的参考拍点保留在分母中。
- AFDB 人工修正标注与 IRIDIA 的间期及房颤边界标注有各自的时间基准和评价用途。逐搏验收的数据来源为 [PhysioNet AFDB 1.0.0](https://physionet.org/content/afdb/1.0.0/)。

- Hong 使用 1c26405 评价 AFDB 05091 和 07859 的完整 ECG1 波形。以人工修正的 .qrsc 为逐搏参考，容差为 100 ms。05091 的 R 峰灵敏度为 99.35%、精确率为 93.87%、相邻 RR MAE 为 2.56 ms、窗口心率 MAE 为 1.56 bpm。07859 的对应指标为 99.46%、99.73%、1.68 ms 和 0.47 bpm。这是两条记录的辅助验证，不能替代 IRIDIA-AF 或独立信号质量评价。两份可追溯报告位于 /data/1shared/gaojiajun/ECG_Agent/experiments/v1-native-measurements-1c26405-x7Glof/。

- `python -m agent.evaluation.noise_holter` 按官方 RECORDS 清单和 WFDB 头文件的专家条带标签，比较 Clean、N1、N2 各组的原始质量门控和原生测量拒判率。双导联各自输入同一单导联处理路径，保留原有导联名称和条带编号前缀。编号前缀未验证与受试者一一对应。10 秒是主窗口，5 秒作为独立短条带评价。处理结果为可用或拒判，评价按专家三档分层。提供官方校验清单时，清单外且本地缺失的条带单独列出；已发布但未下载的文件会阻止评价。数据来源为 [Noise Holter 1.0.0](https://physionet.org/content/noise-holter-database/1.0.0/)。

- Hong 核对官方包的 24,524 个文件哈希。RECORDS 有 6,255 条，波形和校验清单均缺 125 条。对其余条带按 10 秒窗得到 32,971 个导联窗口，N2 中原始质量门控拒绝 4/6,266（0.064%），原生测量拒绝 328/6,266（5.23%）。5 秒检查的 N2 原生测量拒绝率为 25.45%，5 秒与 10 秒纳入的条带范围不同。当前门控对明显的波形异常有保护，N2 噪声识别能力仍需改进。报告位于 /data/1shared/gaojiajun/ECG_Agent/experiments/v1-noise-holter-5960776-zhot0Y/。其中旧 JSON 的 patients 字段统计的是条带编号前缀。

- 原生测量保留独立的原始质量评估和拒判原因。频谱诊断包含低频基线漂移、高频成分及采样率允许时的 50/60 Hz 功率比例，极值平台作为削顶线索。定义版本在证据中保留，综合质量分数未标定。逐窗 ECGFounder 回放另存张量质量证据，核对形状、类型和有限值。原始质量和模型输入质量分别保存。Noise Holter 报告按标注等级提供诊断特征的中位数和 P95。

- Hong 在 6e1033e 复算 Noise Holter 的 32,971 个 10 秒导联窗口。原有拒判计数一致。Clean、N1、N2 的高频功率比例 P95 分别为 0.63%、8.00%、43.50%，对应中位数为 0.121%、0.070%、0.013%。高频噪声只覆盖 N2 的部分表现。诊断仍用于分析分布，拒判阈值待独立验证。报告位于 /data/1shared/gaojiajun/ECG_Agent/experiments/v1-quality-evidence-6e1033e-JSW3TW/noise-10-seconds.json。

## NSRDB 阴性对照

- `python -m agent.evaluation.nsrdb_control --help` 读取发布方 WFDB 数据目录及 RECORDS 清单，只读已冻结的 IRIDIA-AF 模型与事件配置。每次固定选择 ECG1 或 ECG2，保持发布方的通道名称。原生 128 Hz 波形经有界保护区重采样至 500 Hz，采用与 IRIDIA 路径相同的滤波和归一化，GPU 输出 AF logits。NSRDB 作为独立队列参与评价。
- WFDB 头文件中 ADC 增益为零或缺失时，运行需要显式选择 `--allow-wfdb-default-gain`。报告分别保存声明增益和实际使用的增益。按 WFDB 约定使用 200 ADC 单位每物理单位仍属于未校准幅度。数据和头文件规范见 [PhysioNet NSRDB 1.0.0](https://physionet.org/content/nsrdb/1.0.0/) 和 [WFDB 头文件规范](https://physionet.org/physiotools/wag/header-5.htm)。
- 每小时误触发以数字波形可观察时长为固定分母。单独报告缺测、可观察但拒判的时长、窗口拒判原因和达到阈值的窗口数。已达到激活条件的 AF Episode 按独立支持区间计数，包含边界删失事件。该指标度量 AF 事件激活，内部告警投递仍需端到端验证。
- 本地覆盖测试包括缺样、保护区不足、平坦波形、删失计数及模型校验。真实 NSRDB 录制的 Hong GPU 评价待完成。

## AF Temporal Cell

- IRIDIA-AF 的 AF Profile 增加可选 `temporal_cells`。空对象启用投票，`fusion` 设为 `calibrated_probability` 时还需明确 `calibration_id` 和 `probability_threshold`。后者使用固定生产者的 `af_probability`。仅建议将已经在验证集完成校准的分数用于该模式。
- 在 10 秒窗、5 秒步长下，每个合格窗口只给完整覆盖的两个 5 秒 Cell 提供证据。平票记为不确定。迟到证据只改写所影响的 Cell 版本，Episode 聚合从已记录分界局部重算。已有窗口模式的 Profile 保持可重放。
- 启用 Cell 时，原 `activation_windows` 和 `termination_windows` 参数以确认 Cell 数解释，秒数参数继续约束时长。默认任何间隔都不桥接。`max_bridge_known_negative_seconds` 可明确放开已知阴性桥接。`max_bridge_indeterminate_seconds` 可单独放开两侧均有阳性证据的短不确定间隔。桥接按类型保留区间和证据版本，均不计入阳性支持时长。不可观测和跨段间隔始终切断。`minimum_episode_duration_seconds` 按阳性支持并集验收，开启桥接时还须满足 `activation_coverage`。
- `af-cells` 按患者、监测流、Profile ID/版本、事件水位和可用时间查询具体决策。Episode 记录阳性 Cell 版本与对应窗口，终止和桥接记录也保留来源。边界语义为 `temporal_cell_support`。

- 离线入口 python -m agent.evaluation.patient_split 根据官方元数据和 ECG 标注生成版本化 split_manifest.csv。比例和种子由实验明确传入。按患者分组，按事件数顺序平衡分配，并记录患者数、多记录患者数、事件数和输入哈希。运行时接入和回放不读取该清单。


- 房颤 Temporal Cell 路径分别记录不确定票和不可观测缺口。因不可观测中断时保存触发区间及证据。若同一记录的两段房颤之间只有不可观测时间，后段可记录 `possible_continuation_of` 与缺口区间。两段保留独立事件 ID，缺口不计入房颤支持时长。迟到证据改变缺口状态后，关系通过新事件版本更新。
- 数据库版本 12 为已有 Temporal Cell 上下文安排一次重建。已订阅的 Worker 可以恢复这次重建，并保留旧版事件供历史查询。

## RR 节律筛查与检峰对照

- `python -m agent.cli rr-screen --patient ID --stream ID` 从已提交窗口读取原生测量，写入独立、版本化的 RhythmObservation。输出 producer 和 producer_version 可组成 label 模式的 AF Profile。相同窗口和测量重复提交保持幂等。`--measurement-source effective` 可读取人工修订后的测量，并保留上一条节律证据。RR 只有足够有效间期才尝试判断，HR 可计算和节律可判断各自记录。
- 默认配置复现 VitalAgent 的 200–2500 ms 间期筛选、总体 CV、16 箱归一化差分熵及严格局部极值 TPR。`--rr-profile` 可提供配置。将 method 设为 gap_aware 的版本保留有效掩码，不跨无效间期计算差分和转折点。熵可达上限不足时，不规则记录可以明确拒判。两组的 RR 统计为窗内间期波动。参数仅用于研究。
- `query ecg-window-analysis --window-id ID` 读取该窗口在信号截止时刻和证据可用截止时刻的已提交来源、质量、测量、RR 特征及所有可查询的节律版本。报告区分未计算、拒判、失败和不确定。波形或测量修订生效后、RR 尚未重算时可识别仍引用旧测量的节律证据。
- `python -m agent.evaluation.af_latency --screening ecgfounder|rr|fusion` 支持 RR、ECGFounder 和 OR 融合三种试验模式，复用 IRIDIA-AF 患者划分、冻结的事件条件、掩码与时钟。RR 使用原始 ECG 的原生检峰。OR 融合读取两条已提交的分支证据，使用冻结的模型阈值，保留分支时间和冲突。仅在显式回放评价下发出内部告警。报告包含窗口识别、拒判、事件碎片、删失、确认时间和误报。`python -m agent.evaluation.nsrdb_control --screening rr` 可在同一独立阴性队列评价 RR。真实队列尚未完成这轮对照。
- `agent.evaluation.native_measurements` 和 `agent.evaluation.noise_holter` 支持 `--detector native|neurokit2|fallback|agreement` 对照，使用可选依赖 `signal-evaluation`。各方案在同一窗口边界、匹配规则和中位 RR 心率定义下运行。原生测量新增有效间期和峰间波动诊断。候选对照记录检峰版本、原波形的峰极性方向、匹配率、选中方法及拒判原因。双路一致策略需显式指定最小峰位匹配率。默认运行时仍使用原生检峰。替代策略是否有收益需用真实标注数据判定。

## ECGFounder AF 下游训练

- `python -m agent.training.train_af_head` 从冻结的 Train / Validation 记录抽取 Lead I 特征。官方单导联主干保持冻结，训练集拟合带 L2 的类别平衡二分类头。验证集按窗口 F1 选择 logit 阈值，保存选择准则、混淆统计和阈值。工程窗口指标仅对应本次抽样与标签策略。
- 标签来自离线标注。窗口必须完整落在经时长审计的 AF 支持区间内，或完整落在所有标注区间及其边界排除区之外。标签边界余量、时长容差、每条记录每类抽样上限、波形单位和保护区必须显式给出。跨未知文件间隔的参考标注从训练阳性中排除，同时保护其区间免被采为阴性。
- 训练命令输出 `af_head.pt`、`model_manifest.json`、`training_manifest.json` 和 `training_examples.jsonl`。回放使用该模型清单，波形单位与训练清单对应。训练清单保留官方代码、权重、划分、抽样、环境与模型配置的追溯信息。测试组波形与标签不会被训练命令打开。
- 官方主干固定为 Git 提交 `04edac702b61c91face519774ddcc0cd712fef23` 与 Hugging Face 权重修订 `2f7e9737c1612fc36ecd7198a1f74fc34e0c1514`。来源文件哈希和单导联预训练权重 SHA256 由加载器核验。窗口阈值可以输入 AF Profile。Temporal Cell 和事件级参数仍须独立在验证组冻结后进行测试组评价。


## IRIDIA-AF 预处理后回放

- `python -m agent.evaluation.prepare_iridia` 从原始 Lead I 波形生成固定网格的 ECGFounder 输入，无需读取标注。每条记录保存独立 HDF5，包含样本范围、拒判原因、输入张量和处理版本。已完成记录可复用。
- 评价入口 `capture_af --preprocessed DIR --device cuda` 和流式入口 `replay-iridia --rhythm-preprocessed DIR --rhythm-device cuda` 从指定缓存读取房颤模型输入。原始数据仍用于独立评价掩码、常规心率测量及来源校验。模型只能在所需右侧样本释放后使用缓存输入。
- `af_latency --preprocessed DIR` 使用已冻结的预处理协议。它测量输入读取、推理和聚合链路的可用时间，记录报告字段 `preprocessing_in_timed_path=false`。

## AF 事件级留出验证

- `python -m agent.evaluation.capture_af` 批量提取冻结模型分数，并通过完整性回执锁定捕获文件。评价掩码由源 Lead I 的可读有限样本、文件分界和校准区决定。模型拒绝和保护区不可用另外计入覆盖率。可设统一的 `--since-seconds` 和 `--visible-seconds` 做同一记录相对时间范围的工程验收，省略则处理完整记录。
- 采集以记录为单位保存 SQLite 检查点。使用同一输出路径和协议重跑时，会核对源文件、记录顺序和已保存结果的校验和，只补采未完成的记录。可配置并行记录数，CUDA 推理每个进程占用一张可见 GPU。原始信号预处理和 SQLite I/O 由主机执行。完整结果按固定顺序发布，评分逐条读取记录并核对回执。
- `python -m agent.evaluation.af_benchmark freeze` 只读验证组捕获，比较预先给定的 Temporal Cell 配置，并按事件 F1、每小时误报顺序选择。冻结文件包含模型、患者划分、捕获策略、IoU 规则和选定配置的哈希。
- 测试捕获要求已冻结的配置。`af_benchmark test` 核对测试采集与该冻结文件绑定且患者未重叠。评分按记录独立做一对一配对，之后按患者汇总并做 Bootstrap。对独立计时验收前，批量捕获不提供实时延迟。
- 匹配事件仅在边界点同时可观察时报告支持边界误差。AF Cell 的首末支持位置用于计算粗粒度误差，终止点只在检测到有效结束证据时提供。报告同时保留多重重叠计数、删失数量和拒判时长。
- 测试报告区分没有标注重叠、只重叠删失参考、重叠未达 IoU、达到 IoU 但竞争失败的未匹配预测。窗口级诊断使用冻结分数阈值，窗口必须完全位于独立掩码内，且完全落在未删失 AF 支持区间内或完全位于所有参考 AF 区间外。跨标注边界与模型拒判分别计数。诊断复用原冻结协议，事件匹配口径保持一致。

- `python -m agent.evaluation.af_latency` 按冻结协议回放指定记录，每次只读取已释放的窗口和保护区，执行真实信号处理、事件聚合和 SQLite 提交。输出保留每条节律证据的右侧样本到达时间、处理完成时间和提交后的可用时间。使用独立掩码匹配完整事件并分别报告首次检测、Episode 确认延迟和窗口处理耗时。可使用仿真到达或 `--paced` 实时节奏，两者在报告中明确标记。回放数据为历史记录的原始 Lead I 样本，处理随样本释放进行。

- Hong 已用实验提交 eed80f6 完成真实数据固定区间验收。使用验证标注定位一个工程区间之后，两组均按相同的记录相对时间 [7450, 8500) 秒采集。先在 28 条验证记录上冻结参数，再采集 23 条测试记录。
- 在 6 个预设配置中，冻结的工程配置为 logit 阈值 3.38877010345459、阳性和结束确认均 3 个 Cell，已知阴性桥接 0 秒，配对 IoU 为 0.5。冻结哈希为 f788bf4a98427a46dacd5d7bdc86382b02911c44a6b31f99a544f181bdec1ff1。
- 测试区间共 24,150 秒，系统覆盖率 99.05%。有 5 个删失参考事件，严格事件配对没有完整参考，事件灵敏度不可估计。报告记 25 个未匹配预测，约 3.73 个每小时。结果目录为 /data/1shared/gaojiajun/ECG_Agent/experiments/v1-af-benchmark-eed80f6-OCqbpz。这是固定区间的工程验收，正式评价应覆盖含完整事件的更广记录范围。


- Hong 的 20 条整记录 GPU 实验采用 10 条验证和 10 条留出测试。测试覆盖 446.4 小时，11 个匹配、17 个漏检、1,527 个未匹配预测，事件级 F1 为 0.014。诊断提交 8965d78 复用原冻结协议和已保存分数。未匹配预测中，819 个只与删失参考重叠，650 个与纳入评分的参考重叠但低于 IoU 阈值，58 个与参考无重叠。另有 22 个参考事件与多个预测重叠。排除 33,646 个跨标注边界或受删失影响的窗口后，窗口级 F1 为 0.971。完整诊断见 /data/1shared/gaojiajun/ECG_Agent/experiments/v1-af-20records-cuda-u62s5x/held_out_diagnostics-8965d78.json。


- Hong 使用提交 7e30aea 和同一批 10 条验证记录的 GPU 分数比较 3 组聚合参数，沿用 IoU 0.5。零桥接基准事件 F1 为 0.087，10 秒不确定桥接为 0.135，20 秒不确定桥接和至少 30 秒阳性支持为 0.230。后两组的阳性覆盖门槛均为 0.8。选中配置的灵敏度为 80%，每小时未匹配预测由 1.087 降至 0.339。这轮仅评估原验证组。候选和冻结结果保存于 /data/1shared/gaojiajun/ECG_Agent/experiments/v1-af-bridge-validation-7e30aea-xk3wQO/。

## AF 识别、告警与证据报告评价

第一阶段的主要问题是疑似 AF 在可观察的发作期间能否被识别、确认并触发及时的内部告警，以及能否为该告警生成可核验的证据报告。Episode 区间 IoU 继续用于分析事件碎片和边界，独立于告警命中判定。

- `python -m agent.evaluation.af_latency --monitoring-workflow` 使用冻结的模型与聚合配置进行顺序回放。第一道指标是窗口阳性证据可用，第二道是事件确认，第三道是内部 AlertRecord 已创建。三层均按决定的可用时点在独立可观察参考 AF 区间内判断覆盖；同一参考发作每层只计一次。告警在已知非 AF 时段触发时计入每小时未匹配告警，缺测及不确定标注时段另计。
- 首次确认由当前已提交的 AF 事件及状态快照支持。告警和审阅任务使用同一事件版本，按事件 ID 去重。短暂无数据造成中断后，首次恢复到确认状态仍可触发。证据报告记录运行 ID、事件版本、来源和验证状态，并导出到 `evidence-reports.jsonl`。评价同时统计告警后报告可用率、参考发作报告覆盖率及告警到报告完成的耗时。
- 告警定位使用回放时钟下的可用时间，不从预测边界倒推。仅对参考起点可观察的发作计算起点到各阶段的延迟。参考标签只在回放后评分时读取。当前评价使用内部告警，不计设备端或人员实际收到通知的时间。正式 IRIDIA 评价使用 CUDA 和固定模型环境，可用 `--paced` 按采样节奏回放。
- `python -m agent.evaluation.af_monitoring --record-report ... --output ...` 读取一组单记录报告。要求冻结协议、回放速度、时钟类型及工作流一致，拒绝重复记录。按汇总时长和事件总数计算各项比例，不平均每条记录的比例。
- 初次对照可使用此前已冻结的聚合配置。若按新的告警目标调参，应在验证组预先确定误报约束及阈值选择规则，再冻结后运行独立留出组。此前的 20 条整记录 IoU 结果维持原评价口径。

## 纵向 AF 支持负担

- 在启用 Temporal Cell 的 AF Profile 中添加 `af_burden`，并声明 `period_seconds`。`included_statuses` 默认只纳入已确认关闭的 Episode。可明确纳入已确认的活动、中断或删失 Episode，`minimum_coverage_ratio` 支持达到指定覆盖率后才出值。
- `denominator_definition` 默认使用 `configured_eligible_duration`，按可明确判断节律的 Cell 并集计算。也可选 `elapsed_monitoring_duration` 或 `valid_monitoring_duration`。已知有效波形内存在未分类节律时，后一口径保留分母并返回空值。历时口径有缺失证据时显式标注下界。
- 分子取符合状态规则的已提交 Episode 与阳性 Cell 的交集，在目标时段内去重。未知区间、未确认的阳性时长和精确事件版本随结果返回。多套 AF Profile 在 `long_term_state.af_burden_metrics` 分别列出。
- AF 回放提交覆盖水位后即触发投影，即使没有阳性事件。Snapshot 固定覆盖证据、Episode 版本及其可用时间。告警摘要也从已提交 AlertRecord 版本生成，包含活动告警数量、当前处理状态和来源事件。

- 查询患者范围使用 python -m agent.cli patient-summary --patient ID --context A --context B。返回所选上下文实际提交的状态和版本，可指定事件截点及可用时间。不同上下文的 AF 负担和事件时间轴各自保留。

- Hong 用实验提交 d179552 从既有真实 IRIDIA-AF 回放库复制出实验库。副本由 SQLite Schema 8 升到 9，13 个源窗口全部保留。实际分类证据得到 65 秒可判断节律、0 秒已确认 AF 支持，覆盖率 92.20%，状态为 partial。监测上下文查询和患者级查询返回同一负担记录。结果见 /data/1shared/gaojiajun/ECG_Agent/experiments/v1-state-burden-d179552-2VuGcq。


## AF 逐窗 Worker

- `af-subscribe --patient ID --stream ID --profile FILE` 注册一个版本化 AF Profile，可用 `--rule-profile` 固定其规则。随后提交的 ECG 窗口、节律证据和原始样本水位通过 SQLite 输入队列触发工作。已有数据库注册时也会触发现有窗口的处理。
- `af-worker --patient ID --stream ID` 执行已订阅的工作，默认每轮聚合推进一个完整窗口。可用 `--window-limit` 批量推进，用 `--follow` 在独立进程中持续消费。通过 `af-jobs` 查看事件时间范围、输入序号、重试失败与处理阶段。
- `rhythm-submit --patient ID --stream ID FILE.jsonl` 把上游 RhythmObservation 暂存到数据库。窗口或修订前序尚未提交时保留待处理，依赖到齐后按版本链应用。重复投递幂等，冲突保留原因，依赖成环会报告错误。
- 聚合及其检查点、Episode 版本与下游交接在同一事务保存。状态投影、规则和内部告警从已提交结果恢复，并以交接代数核对处理完成，避免并行消费者误确认新工作。离线 `af-replay` 仍可用于显式水位回放和最终删失。

- Hong 用实验提交 efd92ce 验证真实 IRIDIA-AF 回放库副本。第一个 Worker 进程执行一次聚合后退出，保留待处理交接。第二个进程完成余下 12 个聚合步骤和 13 次交接。再次运行新增 0 版本，最终 AF 支持负担与同证据的批量回放一致。结果位于 /data/1shared/gaojiajun/ECG_Agent/experiments/v1-af-worker-efd92ce-BeAEtV。


## 原始 ECG 分块接入

用追加 JSONL 接收采集端的原始波形。示例命令绑定采样起点、200 Hz、导联顺序 I 和 II，选择 Lead I 做单导联原生测量。移除 --follow 可一次性处理当前文件。

~~~text
python -m agent.cli --db runtime/state.sqlite3 monitor-chunks incoming.jsonl --patient P001 --stream S001 --record R001 --start 2025-01-01T00:00:00Z --fs 200 --lead-name I --lead-name II --lead I --unit mV --follow
python -m agent.cli --db runtime/state.sqlite3 waveform-status --patient P001 --stream S001 --record R001
~~~

- 每条 chunk 记录包含 type=chunk、stream_sample_start、source_sample_start、source_asset_id、source_file_name 和 samples。样本按时间优先排列，一行数据包含已注册的所有导联。单导联可用一维数组。可同时给出 stream_sample_end、source_sample_end 和 checksum。样本区间为左闭右开。校验值使用采样优先、连续小端 float64 字节的 SHA-256。
- 每条 release 记录使用形如 {"type":"release","sample_end":12000} 的显式释放信号。只生成水位以内、且全部样本连续可读的固定网格窗口。仅追加 chunk 会暂存数据。发送端以自身的到达和排序策略决定水位何时推进。
- SQLite v14 保存分块、已释放片段和冲突。字节游标与分块或释放记录一同提交。分析窗口与分析游标在单独的窗口事务中提交。重启先补做已释放但尚未提交的窗口，再读日志新增行。
- waveform-status 输出已释放样本区间、缺口、受影响的不完整窗口网格和近期冲突。完全重投不重复存波形。重叠内容冲突和补入已封存缺口的迟到块记录原因并继续消费。超出输入契约的 JSONL 行停在原字节位置。采集过程须保持日志只追加，文件轮转使用新记录。
- 窗口携带块 ID、源样本区间和块级校验值。此入口已接原生质量、HR/RR、状态及运行事件。可另用 rhythm-submit 输入外部节律证据。设备协议、设备时钟校准及历史原始波形的人工修订仍待实现。


### 分块回放的 ECGFounder 节律推理

对 200 Hz、Lead I、10 秒窗口和 5 秒步长，使用独立进程处理当前已释放波形。默认设备为 CUDA。可移除 --follow 一次性消费当前水位前的可用窗口。

~~~text
python -m agent.cli --db runtime/state.sqlite3 waveform-rhythm --patient P001 --stream S001 --record R001 --model-manifest af-model.json --device cuda --follow
~~~

- 工作进程从 SQLite 读取原始样本和已提交窗口。右保护区尚未完整释放时保留游标。水位确认保护区跨越缺口时保存不可分析证据，时间门槛为第一个已封存缺失样本的右边界。
- 成功结果记录核心证据窗口、完整模型输入范围、精确分块来源、模型身份、质量和处理时间。结果、AF Worker 唤醒记录和模型检查点一同提交。重启跳过已提交结果。
- AF Profile 的 producer、producer_version、score_semantics 应与命令输出匹配。分块入口的生产者使用 :waveform-journal 后缀。现有 AF Worker 根据订阅消费新增证据。
- 时间语义为 bounded_lookahead。模型在右保护区到达后才可用。因果滤波、真实设备验证和独立实时模型评价仍待完成。

- Hong 使用提交 52e43b3、RTX 4090 和实际 record_001 波形验证这条链路。水位 9000 时没有模型分数，保护区推进至 9100 后得到 1 条分数。输入范围为 [6900, 9100)，由 3 个块提供。分块回放和 IRIDIA 原始文件回放均得到 AF logit -5.5054521560668945。AF Worker 完成两次聚合与交接，重复运行新增 0 条节律证据。SQLite 完整性检查通过。报告为 /data/1shared/gaojiajun/ECG_Agent/experiments/v1-waveform-rhythm-52e43b3-daOX8t/acceptance.json。本次验收比较固定模型的同窗输出。


### 结束分块监测与右删失

- 最后一个波形日志可追加 {"type":"end","sample_end":12000}。该记录关闭整个监测上下文，并封存到右开样本边界。结束前须释放已暂存的样本，前序记录的完整窗口也应处理完成。继续采集时使用新的 stream ID。
- SQLite v15 保存声明结束、完整窗口处理完毕、节律处理完毕三个阶段。字节游标与结束声明原子提交。monitor-chunks --follow 在完成后返回。waveform-status 报告结束时间、已释放缺口和不足一个窗口的尾部样本。
- waveform-rhythm 按记录排空。右侧保护区越过结束边界时提交拒判证据，保留原因和实际截止样本。绑定该节律生产者的 AF Profile 会等所需记录全部完成后再做最终聚合。
- AF Worker 用声明的结束时间判断右删失，并保留最后的阳性支持范围。只有有效阴性证据达到终止标准时才能记录终止边界。原始波形的释放时间仍按实际可读样本记账。人工或上游送达的修订可继续在最终水位内处理。


### 采集入库超时与恢复

实时采集可给 monitor-chunks 增加 --idle-timeout-seconds N。N 为每条记录的入库超时秒数，按实际采集节奏配置。该设置使用 acquisition 时间基准，并随记录持久化。已绑定的记录恢复运行时可以省略这个选项。

监测进程在等待日志新行时检查超时。可在独立进程运行同一个检查器，以覆盖日志消费者停止工作的情况。

~~~text
python -m agent.cli --db runtime/state.sqlite3 waveform-watch --patient P001 --stream S001 --record R001 --follow
~~~

- 计时从注册监测开始或最近一次新波形分块被接受时开始。重复包、冲突包和仅推进样本水位的记录保留各自的处理语义。
- SQLite v16 持久化超时期限、实际检测时间、恢复时间和恢复分块。正在跟随同一个日志的监测进程与独立检查器共用记录，同段沉默只创建一次中断。显式结束会关闭正在等待恢复的中断，并保存结束原因。
- waveform-status 返回当前入库状态和中断历史。患者状态可按证据可用时间查询最近 ECG 窗口对应记录的入库状态。超时已到、监测进程尚未记录结果时，状态显示 timeout_not_evaluated。
- 采集入库超时使用本地接收时钟。实际样本缺口由来源水位确认，AF 评估继续读取其原来的节律和样本证据。


### 采集超时的内部数据质量复核

显式选择采集复核规则后，独立监测进程会检查当前记录的入库中断，并把符合条件的记录写成内部复核提议。

~~~text
python -m agent.cli --db runtime/state.sqlite3 waveform-watch --patient P001 --stream S001 --record R001 --rule-profile agent/proactive/rules/waveform_delivery_review_v1.json --follow
python -m agent.cli --db runtime/state.sqlite3 run-proposals --patient P001 --stream S001
~~~

- 示例规则只匹配评估时仍在中断的采集记录。同一规则版本和中断 ID 会复用已处理记录。手工 rule-replay 可使用同一 Profile 检查整个监测上下文。
- run-proposals 验证提议绑定的监测上下文、记录 ID、采集中断 ID 和知识截点。在第一个 ECG 窗口到达前，也可形成可审计的复核任务。
- 复核证据使用入库可用时间。任务保留触发时的状态。后续恢复记在中断历史中。默认 IRIDIA-AF 规则组沿用原配置。
