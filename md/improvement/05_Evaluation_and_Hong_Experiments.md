# 05 评测基准、消融和 Hong 实验协议

## 1. 评测目标

把下面四种问题分开回答，既能比较 ECG_Agent 自身改动，也能对照 VitalAgent。评测参考 VitalBench 用结构化状态与证据生成 QA、公开运行条件和拆解消融。通用 Agent 侧借鉴 Google ADK 将轨迹与最终答复分开评价，借鉴 τ-bench 检查执行后的真实状态并测多次运行可靠性。机器可核对的事实优先做确定性评分，人工复核 Judge 问题的价值。 [VitalBench 论文](https://arxiv.org/abs/2605.29483) · [Google ADK 评测](https://adk.dev/evaluate/) · [τ-bench 原论文](https://arxiv.org/html/2406.12045v1) · [Anthropic Agent 评估](https://www.anthropic.com/research/demystifying-evals-for-ai-agents)

| 评测轨 | 核心问题 | 主指标 |
| --- | --- | --- |
| 检测和事件 | 相同信号下，某个分支或事件聚合是否改善 AF 识别？ | R 峰 PPV/灵敏度、RR/HR 偏差、窗级性能、事件 F1、时长覆盖、碎片和每小时未匹配预测 |
| 主动监测与恢复 | 系统何时确认、记录告警并生成报告，失败后能否继续？ | 发作覆盖/首次确认、已知时段未匹配告警、告警到报告延迟、可观察期和可重复恢复 |
| 问答与工具 | 在给定范围和截点能否完成任务并给出证据？ | 正确答案、完成所需证据、无效/越域调用、工具次数、运行延迟和重复可靠性 |
| 指南及 Judge | 适用条款是否找对，模型是否补充了有价值且可核对的复核问题？ | 场景错配、引用有效性、问题覆盖、无依据问题率、延迟、调用覆盖与失败率 |

## 2. 数据、时间和冻结

1. **训练/验证/留出按患者分组。** 同患者不同记录、同底层时段及相同样例的改写归同组。保留患者划分、方案版本、来源/文件哈希、分割规则及生成种子。验证组确定阈值、桥接、IoU 和质量要求，留出组一次按冻结方案评分。
2. **参考标注只供评分。** ECG 文件可读性、校准排除、时间域、分段和采样水位确定可观察评测区间。拒判、无模型结果和无正证据另计。长程队列、阴性对照、人工合成复核分别统计。
3. **保留证据所有时间。** 事件范围、样本释放、观察提交、运行记录和告警记录明确区分。实时门限核验时用实际可用时间或明确声明的回放时钟。对提前告警和原发作起点不可见的情况给出独立统计。
4. **不同设置在冻结清单中分开。** 同设备与配置比较计算成本。特别区分使用原始信号、已经准备模型输入，以及纯捕获文件重评分。模板、模型、公开基准分别报告样本构成和失败来源。

可从 [患者划分](../../agent/evaluation/patient_split.py)、[捕获检查点](../../agent/evaluation/capture_checkpoint.py)、[AF 基准](../../agent/evaluation/af_benchmark.py) 和 [现有数据设计](../V1_Use_Case_and_Dataset_Selection.md) 复用。

## 3. 实验 E1：信号与事件聚合

| 条件 | 固定 | 改变量 | 如何解释 |
| --- | --- | --- | --- |
| P0/P1 | 同逐搏标记、波形源、导联、窗口及匹配容差 | 原生、NeuroKit2、候选策略 | 检峰质量、HR/RR 误差和拒判覆盖。记录每个策略真正选中的方法 |
| D0/D1/D2 | 同患者、采样和固定事件聚合 | RR、ECGFounder、OR | 判断检测器和融合的信息增益。另标 `gap_aware` 组时冻结 RR 的其他设置 |
| A0/A1 | 同一份冻结窗口证据和知识时间 | 持续确认与 Temporal Cell | 测事件碎片、去重、配对和延迟。把时间并集用于重叠窗确认 |
| A2/A3 | 同 Cell 网格、窗口证据和独立参考 | 验证阶段冻结的桥接或覆盖候选 | 看误报和漏报、较短发作、事件边界改善。分开统计未知和已知阴性 |

源代码已有 `af_latency --screening ecgfounder|rr|fusion`，`af_benchmark freeze/test` 可用于现有批量分数冻结及留出。跨仓库直接复现时，VitalAgent 四组和 ECG_Agent 的数据集、步长、质量门控和事件口径要分别登记。复现 VitalAgent 固定协议和同输入消融应产生两个结果表。 [顺序回放](../../agent/evaluation/af_latency.py) · [批量基准](../../agent/evaluation/af_benchmark.py) · [VitalAgent 仓库](https://github.com/dksezd/VitalAgent)

**主动监测按告警比较。** `af_latency --monitoring-workflow` 输出 `primary_alert_metrics`，使用 VitalAgent 表 8 的五个统计公式及不重叠 10 秒评分窗。发作内确认覆盖要求连续三个确认阳性窗。短参考发作计入分母。已知标签窗缺预测计为分类错误，未知标签窗单列。告警来自实际创建的内部告警记录，按触发该处理步骤的样本水位归属，同一窗至多计一次。每小时未匹配告警使用全部已知标签监测小时为分母。现有实际可用时间的延迟统计继续报告。 [主指标实现](../../agent/evaluation/af_alert_metrics.py) · [VitalAgent 表 8](https://arxiv.org/html/2605.29483v3#S6.SS2)

**评分单位与模型运行条件。** ECG_Agent 的内部输入仍为 10 秒窗、5 秒步长。评分取同一记录网格上不重叠的 10 秒窗，非网格边界的实际告警归入其发布水位所属的左开右闭评分桶。根据独立原始可观测区间和 IRIDIA 已审核 AF 标注赋值。评分窗不可完整观测、触及不确定标注或 AF 与非 AF 时长打平时标为 Unknown。使用冻结模型或 RR 的有效阳性作为确认输入，另报实际 Episode 确认覆盖率，以区分表 8 的条件覆盖与运行时确认。完整跨框架比较还需要运行相同队列，统一参考标签来源与通知投递层。

要比较两种生产聚合策略，在同一份冻结协议和记录上分别运行 `af_latency --monitoring-workflow --aggregation window_support` 和 `af_latency --monitoring-workflow --aggregation temporal_cell`。可用 `--replay-start-seconds` 和 `--replay-seconds` 预设两组试跑的相同片段。随后用 `python -m agent.evaluation.af_monitoring --window-support-report ... --temporal-cell-report ... --output ...` 汇总。重复传入同组参数可合并多条记录。汇总校验两组的记录、区间、参考网格、生产者与回放协议。完整事件的一对一 IoU、F1 和碎片统计用于发作边界诊断。 [汇总入口](../../agent/evaluation/af_monitoring.py) · [事件评分](../../agent/evaluation/event_metrics.py)

## 4. 实验 E2：持久化与主动监测

用同一波形/观察序列跑顺序、强制中断后恢复、重复输入、迟到更正四条轨迹。断点至少覆盖分块游标、聚合交接和告警出箱。比较有效窗口、RhythmObservation 版本、AF Episode 生命周期、状态投影、告警去重键及任务关联。运行时间和尝试次数各有自己的历史，可比较用于当前状态的领域结果。

单次事件的过程报告建议包含原始事件时间、最新可用窗口、窗口预测可用、事件确认、告警生成、报告可用及人工处理各时间。旁路 Judge 超时不能堵住采集和规则提交。评价真实拍节奏用 `--paced`，仿真到达与处理耗时分开保存。已有规则/通知以内部或模拟输出作为验收范围。 [主动工作流](02_Proactive_Workflow_and_State.md) · [顺序回放时钟](../../agent/evaluation/af_latency.py) · [故障相关测试](../../tests/integration/test_waveform_ingress.py)

## 5. 实验 E3：纵向问答和工具 Agent

### 5.1 数据生成

仿照 VitalBench 从固定状态生成 QA。先用合成数据库构建范围、版本、质量和时间相关的金标，再从可合法用于本实验的留出 ECG 记录派生频次可控的样例。JSONL 是拟议产物，字段至少包含 `case_id`、任务模板、问题、患者/流的匿名代号、源快照或事件版本、两个时间截点、参考结果、必须引用的证据、允许的工具、允许的披露范围与错误级别。文字改写与原始模板分配同一划分。

测试内容包含冻结事件解释、有测量但质量不足、历史更正、状态快照 vs 重建、跨段窗、缺流、似是而非的时间、同名记录、越权补查、空值和截止时间后才收到证据。对工具序列允许必要的等价路径。 [问答设计](03_Reactive_Agent_and_Tool_Execution.md)

### 5.2 消融与评分

| 条件 | 主要对照 |
| --- | --- |
| Q0 现有固定意图＋模板 | 测确定性基线产出与可靠性 |
| Q1 LLM 路由＋固定任务 | 测初始意图和参数覆盖是否提升，预算与工具保持一致 |
| Q2 LLM 路由＋一次受控补查 | 固定模型与题目，测有界反馈对复合问题证据覆盖的影响 |
| Q3 同模型无工具或仅同一摘要 | 用合成或允许的固定样本衡量新的证据来自何处。状态和权限在工具外仍由验证层检查 |

按预设容差判断数值和时段，按证据 ID 校验时间、版本、来源和与问题的相关性。查看最终事实表是否有写入副作用。记录任务通过率、每类失败、工具需求覆盖率、轨迹超时、p50/p95 延迟和成本。评估重复可靠性时对同一病例做同样次数的独立运行，报告每题 k 次全部通过的比例或按 τ-bench 的 pass^k 定义估计。固定 k、采样条件和是否共享上下文，并关闭结果缓存。 [τ-bench 评测定义](https://arxiv.org/html/2406.12045v1)

## 6. 实验 E4：指南、模板与 Judge

在固定证据包上先测检索，再测生成。检索测试核对场景、对象、日期、必要前提和来源版本，报告 Recall@k、引用可追溯率和场景错配率。构造训练前/训练中、居家/监督、试验/康复、首次观测/确认新发、缺失 BP/晚到 BP、来源冲突、短暂缺测等成组样例。主评分由确定性检查和独立人工复核共同形成。

- 比较模板、Hong Qwen 8B、外部兼容 API，并额外比较单窗与代表窗。一次只改模型、组包方法或门控中的一项。主分析使用相同报告、固定 `manual` 条件，另跑 `targeted` 比较调用覆盖及错过的问题。缓存试验独立报告。
- 机器检查 JSON 格式、证据/指南越界、模型失败及缓存键。人工评分用编号盲评，记录见解是否由源支持、是否指出关键缺失证据、是否只是重复模板、是否提出可执行的复核问题。模型分数只作为辅助，不作为唯一金标。
- 计算「接受了格式却缺乏证据支持」的比例，与 API、JSON、范围拒绝分开。延迟用同样端点环境报告，区分零调用、缓存复用、请求尝试和人工审核时间。外部端点初期使用合成样例。 [Judge 代码](../../agent/reviews/judge_workflow.py) · [评测架构](04_Guideline_RAG_and_LLM_Judge.md)

## 7. Hong 复现实验作业

本地编写和验证，实验时将所需代码提交至项目 GitHub，再在 Hong 拉取明确的提交，执行前记录依赖、GPU 环境、端点实际模型和权重版本、数据清单和参数。代码检出在 `/home/gaojiajun/ECG_Agent`，数据、运行库、检查点、日志、缓存及输出归 `/data/1shared/gaojiajun/ECG_Agent/`。GitHub 版本号用于复现，实验文件的绝对路径只写到各自的实验清单。 [本地仓库工作流](../../README.md) · [GitHub 项目](https://github.com/goddream66/ECG_Agent)

当前可用入口核对命令：

```bash
cd /home/gaojiajun/ECG_Agent
git rev-parse HEAD
python -m agent.evaluation.af_latency --help
python -m agent.evaluation.af_benchmark freeze --help
python -m agent.evaluation.af_monitoring --help
python -m agent.cli rehab-judge-run --help
```

实验目录建议按试验、提交和数据版本命名。每次完成发布以下产物。

| 产物 | 保留信息 |
| --- | --- |
| `manifest.json` | 运行 ID、代码提交、协议和模型指纹、数据来源、固定时段、患者划分、预设门槛、随机种子、时钟方式 |
| `metrics.json` | 各阶段分子分母、分层指标、预测/参考事件匹配和置信区间 |
| `traces.jsonl` | 逐窗/事件/问答/复核所需的版本、可用性与失败类型 |
| `failures.jsonl` | 未配对事件、拒判、空覆盖、越域/引用问题和其复查 ID |
| `summary.md` | 结果、未完成项、适用范围和可重跑命令 |

真实条带与完整会话保留在授权数据目录，统计文件共享前核对内容。首轮可完成合成验证和小批读写 smoke。正式留出只有确定及冻结候选后才运行，在当次结果中报告模型服务、数据或标注的实际限制。

### 7.1 已接入的对照入口

| 入口 | 输入与结果 |
| --- | --- |
| `python -m agent.evaluation.af_benchmark compare-aggregation --help` | 同一份绑定冻结协议的测试捕获。共用窗级分数和时间阈值，比较窗口时间并集与 Temporal Cell，输出各自窗级、事件级指标和覆盖。 |
| `python -m agent.evaluation.af_latency --screening fusion --compare-screening ...` | 一次回放后的原始已提交窗口证据。按同一测试范围对 RR、ECGFounder 和 OR 评分，同时保存三个生产者版本、原始观察 ID 及保护区水位。 |
| `python -m agent.evaluation.agent_questions --help` | E3 冻结的独立 SQLite 备份和 JSON 协议。输入快照只读，通过 `--scratch-dir` 指向允许写入的临时工作目录。输出事实、引用和工具轨迹的评分，支持模板、模型路由和 `--mode no-tools` 对照。分别报告事实通过率和包含证据、工具要求的全通过率。 |
| `python -m agent.evaluation.generate_question_cases --help` | 从 SQLite 备份中的原始已提交窗按患者和固定种子抽取问答，自动生成截止时间前后的正负对照，并绑定快照校验值。 |
| `python -m agent.evaluation.rehab_reviews --help` | E4 已封存的 V1/V2 报告与人工标注的条款适用范围。输出检索召回、场景错配及盲审样例。给盲审人员提供候选文件和对应报告，条件对照键独立保存。 |

E3 协议版本为 `ecg-agent-qa-1`，顶层字段为 `schema_version`、`snapshot_sha256`、`cases`。每个病例需声明 `case_id`、`question_group`、`split`、`patient`、`stream`、`question`、`intent`、`status`、`parameters`、`facts`、`allowed_tools`。参数中必须提供 `until` 和 `available_by`。事实检查用 JSON Pointer 和期望值，可指定数值的 `absolute_tolerance`。建议同时提供 `required_tools` 和 `required_evidence`。 [评分实现](../../agent/evaluation/agent_questions.py) · [测试病例](../../tests/integration/test_af_events.py)

E4 协议版本为 `hf-rehab-evaluation-1`，每个病例传入 `case_id`、相对协议文件的 `report` 路径、`report_id`、`top_k`、`expected_lookup_status`、`expected_applicable_clause_ids`、`allowed_applicable_clause_ids`。无端点时运行检索和模板条件。提供 `--endpoint qwen /path/qwen.json` 或多个端点可加入模型条件。同组条件读取同一报告。 [实施代码](../../agent/evaluation/rehab_reviews.py)

### 7.2 Hong 首轮结果

2026-12-03，实验根目录为 `/data/1shared/gaojiajun/ECG_Agent/experiments/pretrain_df9641e/`。留出集的模型分数和协议固定，以下结果用于识别聚合及模型行为差异，作为后训练前基线。

| 条件 | 样本 | 观测 |
| --- | --- | --- |
| 同窗时间聚合 | 10 条 IRIDIA-AF 长记录，28 个可评分参考事件 | 窗口并集 TP/FP/FN 为 7/442/21，事件 F1 0.02935，每小时未匹配预测 0.99。Temporal Cell 为 11/1527/17，事件 F1 0.01405，每小时未匹配预测 3.42。两个条件都应继续分析误报及发作碎片。 |
| 三分支同窗评分 | IRIDIA-AF `record_055`，14,274 个已提交窗口 | ECGFounder、RR、OR 的窗级 F1 分别为 0.880、0.848、0.806，可评分窗覆盖分别为 99.99%、85.71%、88.77%。三个条件对两个可评分参考事件都没有得到事件匹配。 |
| 固定快照问答 | 同一真实记录派生的 20 道窗口和截止时间问题 | 模板、Qwen 路由、有界补查各 40 次均通过。Qwen 两个模型条件的轨迹均显示实际模型路由。题目覆盖限定在测量读取和截止时间。 |
| 指南检索与 Judge | 一个合成的监督康复会话报告 | 检索命中两条预先标注的适用条款。Qwen 针对同一 V2 报告返回了 JSON，仍能出现缺少患者证据引用的建议。验证将这类输出退回到模板，留待后续独立复核。 |
