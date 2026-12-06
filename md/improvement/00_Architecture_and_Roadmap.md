# ECG_Agent 改进总设计与实施路线

2026-12-03 · 设计提案

## 1. 目标和代码基线

把 ECG_Agent 推进成一条可评价的长程 ECG 工作流。原始信号、测量、节律和事件可以追溯到当时的证据。用户能问「当时为什么告警」，复核人员能按版本查看影响结论的材料，研究者能用同一批记录拆开比较检峰、节律检测、事件聚合、模型问答和 Judge 的贡献。

本系列以本地 ECG_Agent 工作树为基线，HEAD 为 `f5de8b0`，包含尚未提交的重构及指南、康复复核和 Judge 代码。VitalAgent 代码参考本地提交 `f2206e7`。引用仓库中历史 Hong 结果时沿用原实验协议、数据范围和版本。所有新接口、样例阈值、任务预算和实施阶段属于提案，模型能力和性能需要按后续协议验证。 [现有架构](../../docs/architecture.md) · [VitalAgent 论文](https://arxiv.org/abs/2605.29483) · [VitalAgent 仓库](https://github.com/dksezd/VitalAgent)

| 文档 | 改进内容 | 首个可验收交付 |
| --- | --- | --- |
| [01 信号证据与 AF 事件](01_Signal_Evidence_and_AF_Episodes.md) | 检峰、RR 特征、检测与事件聚合的独立对照 | 固定同一份窗口证据，比较连续确认和现有 Temporal Cell |
| [02 主动监测与可恢复工作流](02_Proactive_Workflow_and_State.md) | 分块接入、水位、Worker、状态、告警和人工复核 | 同一输入在中断、重复投递、恢复后得到相同已提交结果 |
| [03 自然语言问答与工具编排](03_Reactive_Agent_and_Tool_Execution.md) | 意图路由、受限补证据、引用输出 | 先跑通历史告警解释、两时点对照、指定窗测量解释 |
| [04 指南检索与 LLM Judge](04_Guideline_RAG_and_LLM_Judge.md) | 代表性窗口、多版本复核、结构化输出和模型对照 | 用同一组锁定报告校验模板与 Hong/API 的复核问题 |
| [05 评测与 Hong 实验协议](05_Evaluation_and_Hong_Experiments.md) | 冻结样本、轨迹、消融、失败归因和产物 | 提供可运行的首轮实验说明及统一结果契约 |

### 两个仓库的工程能力对照

| 能力 | 本地代码对照 | 有价值的下一步 |
| --- | --- | --- |
| 历史状态与证据 | ECG_Agent 的 SQLite 投影保存版本和 `available_by`，可以查当时已知的患者状态。VitalAgent 的主动流水线围绕单次可回放的窗口序列维护上下文。 [患者投影](../../agent/state/patient_projection.py) · [SQLite 投影](../../agent/repositories/projection_repository.py) · [VitalAgent 主动流水线](https://github.com/dksezd/VitalAgent/blob/f2206e7dd74572fc4df15ec99cac07f01abfcc1f/agent/proactive/pipeline.py) | 让后续补证据和人工复核也固定事件版本与知识截止时间，支持逐条追问为何结论改变。 |
| 融合与事件 | ECG_Agent 的 Cell 处理重叠窗、缺口与版本变更。VitalAgent 的固定实验有清晰的 RR、模型、融合和 Judge 对照。 [ECG_Agent Cell](../../agent/proactive/temporal_cells.py) · [VitalAgent AF 实验](https://github.com/dksezd/VitalAgent/blob/f2206e7dd74572fc4df15ec99cac07f01abfcc1f/agent/evaluation/proactive/af_comparison.py) | 复用 VitalAgent 的实验拆解，在同一批观测上加上断点恢复、拒判、左/右删失和更正重放的对照。事件性能看实际留出结果。 |
| 问答入口 | VitalAgent 已有 LLM Planner、结果校验和必要时再规划。ECG_Agent 已有患者范围、版本校验和工具服务，结构化 Task 是稳定起点。 [ECG_Agent Task](../../agent/core/contracts.py) · [VitalAgent Planner](https://github.com/dksezd/VitalAgent/blob/f2206e7dd74572fc4df15ec99cac07f01abfcc1f/agent/reactive/planner.py) · [VitalAgent Validation Gate](https://github.com/dksezd/VitalAgent/blob/f2206e7dd74572fc4df15ec99cac07f01abfcc1f/agent/reactive/validation.py) | 从历史告警解释、两时点比较、指定窗测量三个任务接入自然语言，先测固定模板再测有限追加查询。 |
| 指南与 Judge | VitalAgent 的 Judge 可按需读指南并参与主动决策。ECG_Agent 已有锁定报告、定向门控和影子意见，便于固定输入重跑端点。 [ECG_Agent 工作流](../../agent/reviews/judge_workflow.py) · [VitalAgent Judge](https://github.com/dksezd/VitalAgent/blob/f2206e7dd74572fc4df15ec99cac07f01abfcc1f/agent/proactive/llm_judge.py) | 用代表性事件窗与可核验的条款适用性作增量，记录模板、本地模型、外部 API 与人工判断在相同证据下的差异。 |

## 2. 采用哪些通用 Agent 架构

研究参考按通用性、原始论文或源码可核对程度、以及与项目当前缺口的对应关系选择。论文成绩以原任务和对手为单位。例如 ReAct 作者在 ALFWorld、WebShop 的论文设置中分别报告相对所列模仿学习/强化学习基线的绝对成功率提升 34 和 10 个百分点。这个结果支持研究「工具反馈是否改善下一步行动」，ECG 任务的收益由本项目对照测量。 [ReAct 论文](https://arxiv.org/abs/2210.03629) · [作者代码](https://github.com/ysymyth/ReAct)

| 通用参考 | 可借鉴的设计 | 如何放进本项目 |
| --- | --- | --- |
| **ReAct**，Yao 等，ICLR 2023 | 交替使用工具和环境反馈，按新信息补证据 | 将反馈收敛为类型化工具状态。LLM 提议下一步只读查询，执行器判断是否允许并验证实际结果。保存工具动作和停止原因即可。 [论文与代码索引](https://react-lm.github.io/) |
| **LangGraph**，通用流程编排框架 | 带状态的节点和条件边，分别管理运行检查点与长期存储，支持人工中断和恢复 | 参考节点边界、恢复点和幂等副作用。现有 SQLite 继续负责患者证据、Worker 水位和任务状态。以后若采用 LangGraph，先只接只读应用层。 [官方仓库](https://github.com/langchain-ai/langgraph) · [持久化](https://docs.langchain.com/oss/python/langgraph/persistence) · [人工中断](https://docs.langchain.com/oss/python/langgraph/interrupts) |
| **Google Agent Development Kit（ADK）**，通用 Agent SDK | 用例可以同时评价工具调用轨迹和最终输出 | 工具轨迹和答复证据各有独立指标。用现有 `run_task` 报告和 CLI 作为主要运行入口。 [官方仓库](https://github.com/google/adk-python) · [评测文档](https://adk.dev/evaluate/) |
| **AutoGen**，Wu 等，通用多 Agent 研究框架 | 用消息契约隔开执行者、评估者和人工参与者 | 参考角色和结果契约。首轮由一个可插拔模型负责受限任务；复核和执行本身保留独立记录。官方仓库当前说明 AutoGen 处于维护模式，作为历史架构案例使用。 [论文](https://arxiv.org/abs/2308.08155) · [官方仓库](https://github.com/microsoft/autogen) |
| **Anthropic《Building effective agents》** | 对能固定的流程使用确定性编排，在需要判断的节点加入模型路由、评估与补查 | Task Profile、监测规则、截止时间与证据权限由程序持有。生成、解释和影子 Judge 使用明确入口和预算。 [工程文章](https://www.anthropic.com/research/building-effective-agents) |
| **经典 RAG 与 τ-bench** | 外部可定位资料用于生成。评测同时看最终状态、规则遵守和重复运行可靠性 | 分开保存指南语料、引用和患者证据。用固定报告比较模型，并在问答/复核运行前后检查事实表。 [Lewis 等，NeurIPS 2020](https://papers.nips.cc/paper/2020/hash/6b493230205f780e1bc26945df7481e5-Abstract.html) · [τ-bench 论文](https://arxiv.org/abs/2406.12045) · [评测代码](https://github.com/sierra-research/tau-bench) |

VitalAgent 作为领域参考，负责提供 ECG/PPG 窗口分析、反应式规划与校验、持续确认和指南 Judge 的具体对照。通用框架用于判断如何组织工具、状态、模型和评测。实施阶段先用现有模块完成修改，依赖引入以可测的维护成本或能力收益为依据。

## 3. 目标架构

```mermaid
flowchart TD
    W[波形分块与样本释放] --> M[质量与 ECG 测量]
    M --> S[独立节律观察]
    S --> E[AF Assessment 与 Episode]
    E --> P[SQLite 证据与状态投影]
    P --> R[确定性规则与复核任务]
    U[用户问题与确定范围] --> T[Task Profile 与工具执行]
    P --> T
    T --> V[验证患者范围、版本和截止时间]
    V --> A[证据模板或带引用的回答]
    R --> H[固定版本康复报告]
    P --> H
    G[版本化指南条款] --> H
    H --> J[定向影子 Judge]
    J --> I[人工复核]
    H --> I
```

| 边界 | 已有代码 | 扩展原则 |
| --- | --- | --- |
| 患者与监测流 | `Task.scope`、SQLite 记录和 `patient_summary` | 每次任务先定范围。跨流查询明确列出上下文，保留各流时间域及覆盖率。 [Task](../../agent/core/contracts.py) · [患者投影](../../agent/state/patient_projection.py) |
| 生理事件与证据时间 | `until`、`available_by`、版本化观察和 Episode | 补查和重试固定原截点，后续更正生成新的复核视图，并可回看原报告。 [窗口查询](../../agent/tools/ecg_window.py) · [证据投影](../../agent/repositories/projection_repository.py) |
| 模型调用 | `JudgeEndpoint` 和 `execute_rehab_judge` | 通过明确入口运行，数据库写事务之外调用。记录端点、模型、提示和输入哈希。 [端点](../../agent/reviews/judge_endpoint.py) · [Judge 工作流](../../agent/reviews/judge_workflow.py) |
| 规则与人工动作 | `drain_rules`、`AlertLifecycle`、`TaskReviewService` | 规则提议、确认、反馈与通知各保存关联的证据版本。对外动作仍经过既有工作流。 [规则](../../agent/proactive/rule_engine.py) · [告警生命周期](../../agent/alerts/lifecycle.py) · [人工复核](../../agent/reviews/feedback.py) |

## 4. 先实施什么

1. **固定评测输入和基线。** 盘点可用分数与参考标签，统一 AF 事件、告警和覆盖率的统计口径。完成两种聚合方式的同窗对照，并建立问答的无模型模板基线。
2. **补齐事件证据链。** 改善断续证据下的发作碎片分析，核对重启重放一致性。在现有 AF 复核中加入少量经过验证的代表性窗口，记录上下文缺失范围。
3. **并行推进受限问答和 Judge 对照。** 问答先路由到已有工具，Judge 先与模板盲评，再分别比较 Hong Qwen 8B 和外部兼容 API。每项独立调参和验收。
4. **按观测瓶颈扩展。** 检峰改变窗级质量指标后再判断是否扩展替代候选。确认数据源、独立标注和临床场景后，再增加室性节律、房室传导特征、ST/QT 或 PPG 能力。

## 5. 完成标准

交付的改动要有正常入口、旧报告兼容、可解释的缺失/失败状态及可重复样例。技术测试检查范围、截止时间、版本和幂等性；真实记录评测分别报告检测、事件、告警、问答、复核的结果。Hong 运行遵循本地编写和测试、实验时推送 GitHub、服务器拉取指定提交的流程。代码在 `/home/gaojiajun/ECG_Agent`，数据、数据库、日志和实验产物在 `/data/1shared/gaojiajun/ECG_Agent/`。 [仓库工作流](../../README.md) · [详细实验协议](05_Evaluation_and_Hong_Experiments.md)
