# 03 自然语言问答、通用 Agent 编排与工具执行

## 1. 当前能力与业务缺口

现有 `query` 先靠固定 intent 构造 `Task`。`TaskProfile` 规定主工具、补充工具、权限、所需证据和预算。`Executor` 执行只读步骤，由 `Verifier` 核对范围、证据版本及完成条件。趋势查询缺证据时可补查最近窗口一次。当前主结果来自计划首步，`context_only` 保留引用但刻意丢弃返回正文。这意味着自然语言入口应作为外层，复杂组合问题需要显式输出契约。 [反应式入口](../../agent/reactive/pipeline.py) · [Task Profile](../../agent/core/profiles.py) · [执行器](../../agent/core/executor.py) · [已有补查](../../agent/core/replanner.py)

VitalAgent 的完整路径是用户问题 → LLM Planner → 工具 → Validation Gate → LLM 回答，必要时重规划。它有前一窗口比较和 ECG/PPG 专项工具。ECG_Agent 建议先复用能回答纵向问题的既有工具做确定性模板，再在现有边界上增加受控的模型路由和 ReAct 式补证据。 [VitalAgent 源码](https://github.com/dksezd/VitalAgent) · [ReAct 论文](https://arxiv.org/abs/2210.03629) · [LangGraph 流程与 Agent 官方文档](https://docs.langchain.com/oss/python/langgraph/workflows-agents)

## 2. 三阶段能力

| 阶段 | 入口与职责 | 第一个可验收结果 |
| --- | --- | --- |
| R0 模板问答 | 服务端把已知问题映射到现有 Task；保留现有 CLI 作为兼容入口 | 用户问历史 AF、指定窗 HR/RR、两段趋势时，返回带时间和来源的事实 |
| R1 受限意图路由 | 模型在有限操作集中返回意图和必要定位参数。规范化、身份检查和截点由宿主处理 | 与固定路由对照意图正确率和缺参处理，工具和权限来自 Task Profile |
| R2 有界补证据 | 对复合问题由执行反馈触发有限的只读补查。输出明确停止原因 | 对比一次固定计划与有界补查的证据覆盖、答复质量、耗时与失败回退 |

AutoGen 的角色/消息契约适合作为接口参考。对当前问题域，路由、执行、验证和复核本身已有明确职责，可以用同一个模型端点提供受限的不同接口，无需引入新的 Agent 协作进程。 [AutoGen 原论文](https://arxiv.org/abs/2308.08155) · [AutoGen 官方仓库](https://github.com/microsoft/autogen)

## 3. 问题与工具映射

| 用户问题 | 首选工具或视图 | 验证和边界 |
| --- | --- | --- |
| 「这个窗口的 HR、RR 和节律依据是什么？」 | `ecg-window-analysis` / `get_ecg_window_analysis` | 核对窗口属于当前患者与流。返回质量、有效 HR/RR、节律生产版本和证据是否引用旧测量 |
| 「上周有哪些 AF 发作？」 | `get_af_events` 或版本化 Episode 查询 | 现有 `af-events` 以截止时间为主；涉及起止日期时由专门区间契约处理交集，并标注删失或可能延续 |
| 「那次为什么告警？」 | `get_alert_records` 定位告警，再读取绑定的 AF Episode 与规则评估 | `get_pinned_episode` 已用于内部复核。问答侧新增专门的只读事件/告警详情入口后才能按版本查询。已有 `event` 工具主要服务操作事件，直接传 AF 事件需先核对路由 |
| 「更正前后 HR 变化多少？」 | `measurement-history` 的底层测量修订读取能力，注册只读比较工具 | 主动给出两次知识截点，比较同一事件/窗口范围。把“发生时间”和“知道更正时间”分别呈现 |
| 「过去两段心率趋势如何变化？」 | two-period 对照的确定性组合函数，复用 `get_hr_trend` 规则 | 对齐事件时段、单位、导联基础及重叠窗口去重政策。同期覆盖差异和可用时间一起输出 |
| 「有指南说运动中这个值一定要终止训练吗？」 | 结构化上下文 → 指南条款索引 → 可选已提交康复报告 | 首先报告已知事实和缺失条件，再展示来源定位。数字和场景以检索契约为准 |

现有入口见 [窗口工具](../../agent/tools/ecg_window.py)、[状态工具](../../agent/tools/state_tools.py)、[测量修订服务](../../agent/reviews/measurement_revision.py) 和 [指南索引](../../agent/guidelines/index.py)。

## 4. 运行契约和失败处理

### 4.1 组合步骤

1. **固定请求身份。** 调用方明确当前患者、流、信号截至时间和知识截止时间。确认使用 recorded 视图或 reconstructed 视图。自然语言中提到的病人、ID 与时间表达式必须由宿主核对范围和时区。
2. **路由与参数检查。** 模型可返回 `intent`、用户指定的范围或正文定位提示，不返回 SQL、患者身份声明或任意工具模块。对于「它」「昨天」等照应，优先从受控会话上下文解析，无法定位时返回缺参字段。
3. **构造和验证计划。** 初版保留有序的 `PlanStep` 和依赖。主工具是 Profile 定义的一部分。通过工具注册表为每个允许步骤生成参数规范，步骤调用与短时间预算仍由 `Executor` 校验。已完成步骤留下不可修改的轨迹。
4. **证据补查。** 依据 `no_matching_data`、范围定位结果或必要证据缺失决定是否补查。首版最多一次补查，按 Profile 执行。禁止扩大患者/流或移动知识截止时间；补查权限同样由注册表限制。操作失败按代码分类，证据不足与可重试的数据库锁单独对待。
5. **组合答复。** 如果使用复合工具，显式给出信号证据、事件版本和临床条款等可见类型。模板先从返回事实生成，只有校验通过的模型表述可替换模板。模型在事务外运行，输出按保存的报告 ID 回查，持久化由宿主负责。

### 4.2 建议结构化返回样例

```json
{
  "status": "partial",
  "intent": "explain_alert",
  "source_run_id": "example-run",
  "claims": [
    {
      "text": "本次告警引用了已确认的疑似 AF 事件版本 2。",
      "evidence_ids": ["episode:example:2"],
      "claim_type": "recorded_event"
    }
  ],
  "missing": ["symptoms", "blood_pressure"],
  "stop_reason": "required_context_unavailable"
}
```

患者输出中的事实和指南引用需要能够回到原始工具报告。对数值型回答，把指标值、单位、区间和版本单独作为机器字段验证，再允许模型组织解释。引用存在只证明能定位，文本承诺还要有语义评阅。分清空集合和证据不可用，比如「在可评分 12 分钟内未检出」与记录缺档时的未知。上下文不全时保留有效事实并回报缺失字段。

### 4.3 工程落点

| 文件 | 改动 |
| --- | --- |
| [reactive/pipeline.py](../../agent/reactive/pipeline.py) | 新增面向自然语言的适配入口，保持现有 `query_state()` 语义。准备数据与模型调用分段 |
| [core/profiles.py](../../agent/core/profiles.py) / [contracts.py](../../agent/core/contracts.py) | 用版本化 Profile 描述历史对照、告警解释及各自证据要求。复合问题给出明确主结果，只有确实存在多步输出需求时扩展契约 |
| [tools/registry.py](../../agent/tools/registry.py) / [core/executor.py](../../agent/core/executor.py) | 扩展受约束的只读工具，保留正负例、带时间预算和原调用入口。已有 `context_only` 不适合作为新增正文数据的隐式通道 |
| [core/verifier.py](../../agent/core/verifier.py) | 扩展组合报告对事件、告警、修订、截点、引用的校验。对纯指南查询按库版本校验，与波形引用区分 |
| [core/orchestrator.py](../../agent/core/orchestrator.py) | 保存确定性的运行轨迹。LLM 答复结果单独关联运行 ID。后续若有长时任务，再评价引入 LangGraph 适配层的成本与收益 |

## 5. 验收和对照

用同一固定快照和问题对比**确定性模板 → 模型路由加固定工具 → 有界补证据**。按任务测意图、参数、证据时间约束、引用、最终答案及延迟，并比较每次尝试的工具调用数。对某些问题允许多个等价工具路径，按事实和约束判定，避免过拟合金标序列。Google ADK 公布的评测方式提供轨迹与最终响应分开检查的模式；VitalBench 提供确定性样例构造、难度和消融思路。 [ADK 评测](https://adk.dev/evaluate/) · [VitalBench 原论文](https://arxiv.org/abs/2605.29483) · [本项目任务集设计](05_Evaluation_and_Hong_Experiments.md)

覆盖无权限、多个同名记录、缺窗口、计划错误、空工具输出、阈值或测量修订、预算耗尽、提示中夹带指令以及模型连接失败。每场景核对 SQLite 除允许的运行审计外的领域状态。问答需走正式入口并兼容历史 CLI。 [现有工具集成测试](../../tests/integration/test_tool_execution.py)

## 6. 已接入的问答入口

`ask` 将自然语言问题路由到固定的操作集合。使用 `--mode template` 测固定路由和答复，使用 `--mode routed --endpoint-profile ...` 测模型路由，使用 `--mode bounded --endpoint-profile ...` 允许现有趋势 Profile 补查一次，并在告警的原始 Episode 版本不可用时尝试核对告警来源窗。路由请求包含调用方提供的问题文本和意图枚举。患者数据实验可将端点部署在 Hong 服务器内部，并使用明确的本地配置。响应中的工具选择、身份、ID 和截点由程序控制。 [实现](../../agent/reactive/ask.py) · [评测](../../agent/evaluation/agent_questions.py)

- 告警解释使用 `--alert-id`，可用 `--alert-version` 指定历史版本。结果包含能核对的事件版本和规则评估。
- 指定窗与测量更正对照使用 `--window-id`。更正对照加 `--reference-available-by`，两次查询固定同一窗和事件截止时间。
- 两段趋势使用 `--since`、`--reference-since`、`--reference-until`。输出各自覆盖率和聚合口径，只有导联和时间域一致时给出差值。
- 指南问题使用 `--guideline-as-of`，需要时明确提供 `--scenario`、`--phase`、`--population` 和 `--af-status`。
