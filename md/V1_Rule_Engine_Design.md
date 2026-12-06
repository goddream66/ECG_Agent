# ECG Agent V1：Rule Engine 设计

**文件名：** `V1_Rule_Engine_Design.md`\
**文档版本：** V1.0\
**日期：** 2026-12-03\
**状态：** V1 工程设计基线（待与 State Repository、Event
Lifecycle、Planner 联调）\
**所属阶段：** 第二阶段------主动监测机制\
**适用范围：** 单导联 ECG 长程监测；首个验证场景为 IRIDIA-AF Offline
Replay

**上游文档：** - `V1_Patient_State_Schema_Design.md` -
`V1_State_Repository_Design.md` - `V1_Health_State_Tracker_Design.md` -
`V1_Event_Detection_Design.md` - `V1_Event_Aggregator_Design.md` -
`V1_Event_Lifecycle_Design.md` -
`V1_Signal_Window_and_Streaming_Design.md` -
`V1_ECG_Processing_Pipeline_Design.md` -
`V1_IRIDIA_AF_End_to_End_Experiment_Addendum.md`

**下游模块：** LLM Judge Gate、Task Schema / Planner、Tool Registry /
Executor、Alert Lifecycle、Verifier。

------------------------------------------------------------------------

# 0. 文档目的与核心决策

## 0.1 文档目的

Patient State Schema 定义患者状态如何表达；State Repository
定义结构化证据、EventEpisode 和 Snapshot 如何持久化；Health State
Tracker 将新证据投影为版本化 PatientStateSnapshot；Event Lifecycle 维护
EventEpisode 的状态演化。

本文档进一步定义 **Rule Engine 如何基于已提交的 Patient State、Event
Lifecycle 和数据质量上下文，判断是否满足预设规则，并生成可审计的
Trigger、Action Proposal 或 Alert Request**。

Rule Engine 要解决：

1.  哪些患者状态变化或事件变化需要触发规则评估；
2.  一条规则如何声明适用范围、条件、时间约束、证据要求和输出；
3.  如何处理持续时间、重复发生、滚动时间窗口和多条件组合；
4.  如何区分条件明确不满足与证据不足、数据缺失、结果冲突；
5.  多条规则同时命中时如何排序、抑制、合并或并行处理；
6.  如何避免同一个事件或同一段时间反复产生重复 Trigger；
7.  Trigger 命中后如何向 Agent Planner 提交明确的任务意图；
8.  何时生成内部 Alert Request，以及如何与 Alert Lifecycle 分工；
9.  如何处理迟到证据、Event Reopen、Retraction 和历史规则重放；
10. 如何保证规则结果确定、可解释、可复现、可审计。

本文档定义 Rule Engine
的领域模型、规则配置、输入输出契约、评估逻辑、时间语义、持久化、接口、测试和验收标准。

本文档不定义具体临床诊断标准，不提供未经验证的 AF
风险阈值，不直接给出药物或治疗调整建议，也不连接真实患者或临床人员通知渠道。

## 0.2 V1 场景约束

V1 首个验证场景为：**基于 IRIDIA-AF 长程 Holter ECG 的单导联纵向监测与
AF Episode 事件驱动分析。**

-   主要 Scope 为 `MonitoringContext-level`；
-   ECG 数据来自单导联处理路径；
-   Lead I 是初始候选，最终以数据审计结果为准；
-   AF Episode 是首个事件类型，不代表 Rule Engine 只能支持 AF；
-   通过 Offline Replay 模拟连续数据到达；
-   Runtime 只读取系统当时已经获得的 Evidence、EventEpisode Version 和
    PatientStateSnapshot；
-   专家 AF onset / termination 标注只用于 Evaluation，不得进入 Runtime
    Rule Evaluation；
-   V1
    不假设已经接入血压、血氧、症状、药物、实验室检查、超声、康复训练或治疗结局；
-   V1 的 Rule Engine 输出以内部 Trigger、Action Proposal 和模拟
    AlertRecord 为主；
-   V1 不向真实患者或临床人员发送通知；
-   临床阈值、风险分层和治疗动作必须有独立临床依据与验证，不能从
    IRIDIA-AF 标签直接推导。

## 0.3 核心架构决策

  -------------------------------------------------------------------------------
  设计项                       V1 决策
  ---------------------------- --------------------------------------------------
  Rule Engine 定位             确定性、配置驱动的状态规则评估层

  主要输入                     已提交的 PatientStateSnapshot、EventEpisode
                               Version、Quality / Gap、Monitoring Status

  触发来源                     Event Lifecycle Outbox、State Repository
                               Outbox、受控定时任务

  规则表示                     版本化 Rule Definition + Rule Set / Rule Profile

  规则执行                     Typed Condition AST；禁止任意 Python `eval`

  条件语义                     True / False / Unknown 三值逻辑

  时间语义                     Event Time、Availability Time、Knowledge Cutoff
                               分离

  主要输出                     RuleEvaluation、TriggerInstance、ActionProposal

  告警输出                     可选 AlertRequest；AlertRecord 由 Alert Lifecycle
                               管理

  工具调用                     Rule Engine 不直接调用工具

  任务规划                     ActionProposal 交给 Planner；Planner 负责形成 Task
                               / Plan

  LLM                          不进入常规规则评估路径；只用于受控的复杂情况复核

  幂等                         相同 Rule Version、Scope、Subject、Evidence Cutoff
                               不重复创建语义相同的 Trigger

  迟到数据                     重新评估受影响规则；追加新版本或
                               Retraction，不覆盖历史

  存储                         复用 State Repository /
                               SQLite，不另建独立事实数据库

  V1 部署                      单机 Offline Replay、单写入协调者、Transactional
                               Outbox

  临床动作                     不自动实施治疗或用药调整
  -------------------------------------------------------------------------------

## 0.4 最重要的职责边界

Rule Engine 不是另一个 Planner，也不是一个只会发送告警的 `if-else`
脚本。

  -----------------------------------------------------------------------------------------
  模块              负责回答的问题                       不负责
  ----------------- ------------------------------------ ----------------------------------
  Event Detection   当前窗口有什么候选异常？             是否应该产生患者级任务或告警

  Event Aggregator  多个 Candidate 是否属于同一          是否应告警或采取临床行动
                    Episode？                            

  Event Lifecycle   Episode 当前是什么状态？             规则优先级和 Alert 状态

  Health State      当前患者状态和历史摘要是什么？       规则判断和风险决策
  Tracker                                                

  **Rule Engine**   当前状态是否满足规则？应该产生什么   复杂任务规划、工具执行、临床诊断
                    Trigger / Action Proposal？          

  LLM Judge Gate    复杂或冲突情况是否需要辅助复核？     直接覆盖确定性规则或修改事实源

  Planner           为 Action Proposal                   修改底层 Event / Patient State
                    规划哪些任务和步骤？                 

  Executor          调用允许的工具执行 Plan              自主改变规则和临床阈值

  Verifier          检查执行结果是否满足目标             代替 Rule Engine 管理 Trigger

  Alert Lifecycle   管理 AlertRecord                     改写 EventEpisode
                    的确认、解决、撤销等状态             

  Notification      在获准环境中传递通知                 重新解释临床证据
  Adapter                                                
  -----------------------------------------------------------------------------------------

**关键原则：Rule Engine 决定"需要启动什么"，Planner
决定"具体怎么完成"，Executor 决定"如何执行"。**

------------------------------------------------------------------------

# 第一部分：Rule Engine 在整体架构中的位置

## 1.1 总体数据流

``` text
Signal Window & Streaming
          |
          v
ECG Processing Pipeline
          |
          +--> QualityAssessment
          +--> ECGObservation
          |
          v
Event Detection -> Event Aggregator -> Event Lifecycle
                                          |
                                          +--> EventEpisode Version
                                          +--> event.lifecycle.* Outbox
                                          |
Patient State Schema                      |
          ^                               |
          |                               |
Health State Tracker                      |
          ^                               |
          |                               |
State Repository <-----------------------+
          |
          +--> PatientStateSnapshot
          +--> State / Evidence Outbox
          +--> As-of Query
          |
          v
Rule Engine
          |
          +--> Trigger Adapter
          +--> Context Resolver
          +--> Rule Registry / Profile Loader
          +--> Rule Evaluator
          +--> Temporal Evaluator
          +--> Evidence Gate
          +--> Conflict / Priority Resolver
          +--> Deduplication / Cooldown
          +--> Decision Builder
          |
          +--> RuleEvaluation
          +--> TriggerInstance
          +--> ActionProposal
          +--> AlertRequest (optional)
          |
          v
State Repository + Transactional Outbox
          |
          +--------------------------+
          |                          |
          v                          v
     Agent Planner              Alert Lifecycle
          |                          |
          v                          v
       Executor                AlertRecord Version
          |
          v
       Verifier
```

## 1.2 Rule Engine 的运行模式

  --------------------------------------------------------------------------------
  模式               触发来源           用途
  ------------------ ------------------ ------------------------------------------
  Event-driven       Event Lifecycle    Episode
                     Outbox             Activated、Interrupted、Closed、Reopened
                                        等

  State-driven       State Repository   PatientStateSnapshot
                     Outbox             更新后评估趋势、覆盖率和组合状态

  Scheduled          Scheduler / Replay 评估持续时间、滚动窗口、超时和冷却期
                     Clock              
  --------------------------------------------------------------------------------

V1 通过 Offline Replay 验证三种模式。定时触发必须使用 Replay
Clock，而不是历史回放时读取真实系统墙上时钟。

## 1.3 运行时组件

``` text
RuleEngine
    |
    +--> RuleTriggerConsumer
    +--> RuleContextResolver
    +--> RuleRegistry
    +--> RuleProfileResolver
    +--> RuleEligibilityGate
    +--> ConditionEvaluator
    +--> TemporalEvaluator
    +--> EvidenceEligibilityGate
    +--> RuleConflictResolver
    +--> TriggerDeduplicator
    +--> ActionProposalBuilder
    +--> AlertRequestBuilder
    +--> RuleDecisionRepository
    +--> RuleOutboxPublisher
```

这些组件可以在 V1 中作为同一 Python Package
内的类实现，不要求拆分为独立服务。

------------------------------------------------------------------------

# 第二部分：输入对象与数据上下文

## 2. Rule Engine 输入对象

Rule Engine 只接受已经通过 Schema 校验并持久化的对象。

  --------------------------------------------------------------------------------------
  输入对象                    产生模块          Rule Engine 用途
  --------------------------- ----------------- ----------------------------------------
  PatientStateSnapshot        Health State      当前状态、趋势、覆盖率、Event / Alert
                              Tracker           Summary

  EventEpisode Version        Event             Episode 身份、状态、事件时间、Evidence
                              Aggregator +      引用
                              Lifecycle         

  EventLifecycleOutboxEvent   Event Lifecycle   唤醒规则评估并说明状态变化

  QualityAssessment           ECG Processing    判断 ECG 证据是否可用
                              Pipeline          

  StreamGap                   Signal Window &   判断监测连续性和数据缺口
                              Streaming         

  MonitoringContext Status    Monitoring        判断监测是否
                              Workflow /        Active、Paused、Interrupted、Completed
                              Tracker           

  TrendSnapshot               Health State      判断已定义的趋势变化
                              Tracker           

  AlertRecord Version         Alert Lifecycle   去重、冲突处理和已有告警上下文

  Rule Profile / Rule Set     Configuration     选择当前生效的规则版本

  Replay Clock / Watermark    Streaming /       时间窗口和迟到数据判断
                              Replay            
  --------------------------------------------------------------------------------------

### 2.1 不允许的输入

以下内容不能直接作为 Runtime Rule Evaluation 的输入：

-   专家 AF onset / termination；
-   Evaluation ReferenceAnnotation；
-   测试集 Oracle Event；
-   未经过 Canonical Adapter 的任意模型输出；
-   未提交的临时 LLM 推理；
-   无法确定 Patient / MonitoringContext Scope 的数据；
-   只存在于聊天上下文中的自然语言描述；
-   未校准且语义不明的模型分数；
-   未来才会获得的证据。

## 2.2 Rule Context

每次规则评估应构建一个明确的只读上下文：

``` python
class RuleContext:
    context_id: str

    patient_id: str
    monitoring_context_id: str
    scope_type: str
    scope_id: str

    patient_state_snapshot_id: str | None
    patient_state_version: int | None

    related_event_ids: list[str]
    related_event_versions: dict[str, int]

    related_quality_assessment_ids: list[str]
    related_gap_ids: list[str]
    related_trend_snapshot_ids: list[str]

    monitoring_status: str | None

    event_time_cutoff: dict | None
    availability_time_cutoff: dict
    knowledge_cutoff: dict

    repository_change_seq: int
    replay_run_id: str | None

    source_trigger_id: str
    resolved_at: str

    provenance: dict
```

要求：

1.  Rule Context 是一次评估的只读证据视图；
2.  不允许评估过程中偷偷读取更晚的 Snapshot；
3.  多个 EventEpisode 必须固定各自的 `event_id + event_version`；
4.  Patient State 与 Event Version 的 Knowledge Cutoff
    必须一致，或明确记录差异；
5.  缺失数据保留为 Unknown，不得填充为正常值；
6.  所有参与判断的对象必须能追溯到 Repository。

## 2.3 State Snapshot 与 EventEpisode 的关系

PatientStateSnapshot 的 EventSummary 是聚合摘要，不取代 EventEpisode
Version。

规则需要具体 Episode 身份、状态或证据时，必须通过
`event_id + event_version` 读取 Episode Version。

规则需要患者级汇总指标时，才使用 PatientStateSnapshot 中的 EventSummary
/ TrendSnapshot。

不能仅凭 `active_event_ids` 推断事件持续时间，也不能把
`candidate_event_count` 当作 Episode 数量。

## 2.4 Scope 约束

V1 规则默认作用于 `monitoring_context` Scope。

-   同一个 MonitoringContext 内可以计算 Episode 频率和数据覆盖；
-   不同 MonitoringContext 不自动合并；
-   不同 Dataset Namespace 的相同原始记录 ID 不代表同一患者；
-   Patient-level Rule 必须明确允许聚合哪些 MonitoringContext；
-   未经身份映射确认，不允许跨记录累计事件次数。

------------------------------------------------------------------------

# 第三部分：Trigger Taxonomy

## 3. Trigger 的定义

Trigger
是一次规则评估的启动原因，或一条规则满足后形成的持久化触发实例。为了避免概念混淆，V1
区分：

-   `RuleEvaluationTrigger`：要求 Rule Engine 开始评估的输入事件；
-   `TriggerInstance`：某条规则满足后形成的持久化触发对象。

二者不能使用同一个 Schema。

## 3.1 RuleEvaluationTrigger 类型

  -------------------------------------------------------------------------
  Trigger Type               触发来源              示例
  -------------------------- --------------------- ------------------------
  `event_lifecycle`          Event Lifecycle       AF Episode 进入 Active
                             Outbox                

  `state_snapshot_updated`   State Repository      PatientStateSnapshot
                             Outbox                新版本提交

  `data_quality_changed`     Quality / Gap Outbox  数据质量转为 Unusable

  `temporal_tick`            Scheduler / Replay    滚动时间窗口到达评估点
                             Clock                 

  `workflow_changed`         Monitoring Workflow   MonitoringContext Paused
                                                   / Completed

  `late_evidence_arrived`    Repository /          迟到 Evidence
                             Reconciliation        影响过去规则判断

  `profile_changed`          Configuration         Rule Set Version 更新
                             Management            

  `manual_replay`            Evaluation / Operator 受控重放规则
  -------------------------------------------------------------------------

## 3.2 Trigger Taxonomy：规则条件类型

  ---------------------------------------------------------------------------
  Rule Condition Type   语义                       ECG 例子
  --------------------- -------------------------- --------------------------
  Event-based           Episode 状态或属性变化     AF Episode Activated

  Threshold-based       指标超过配置阈值           经验证的 HR
                                                   指标达到规则范围

  Temporal-based        条件持续一段时间           某状态连续保持指定时长

  Recurrence-based      指定窗口内重复出现         多个独立 AF Episode

  Trend-based           Trend 相对基线变化         经验证的事件频率趋势改变

  Compound-based        多个条件组合               Episode
                                                   状态与质量状态共同满足

  Data-quality-based    信号质量或数据连续性改变   StreamGap / Unusable
                                                   Signal

  Workflow-based        监测流程状态改变           MonitoringContext
                                                   完成或超时
  ---------------------------------------------------------------------------

## 3.3 V1 支持的 Trigger 入口

V1 必须实现：

1.  Event Lifecycle Outbox Consumer；
2.  Patient State Snapshot Outbox Consumer；
3.  Data Quality / StreamGap Consumer；
4.  Replay Clock Scheduler；
5.  Manual Replay Entry。

V1 不要求分布式消息系统。消费者可通过 State Repository 的 Outbox Poller
读取待处理事件。

## 3.4 Trigger 不等于 Alert

-   一个 RuleEvaluationTrigger 可以导致零条、一个或多条 RuleEvaluation；
-   一个 RuleEvaluation 可以不匹配任何规则；
-   一个 RuleEvaluation 命中后可以产生 TriggerInstance；
-   一个 TriggerInstance 可以只产生 ActionProposal，不产生 Alert；
-   一个 TriggerInstance 可以按 Rule Profile 产生 AlertRequest；
-   一个 Alert 可以由多个 Trigger 共同支持；
-   一个 Trigger 可以关联多个 Alert Request，但必须有明确规则和去重键。

**不得把每次规则命中都自动转化为 Alert。**

------------------------------------------------------------------------

# 第四部分：Rule Definition 与 Rule Profile

## 4. Rule Definition

一条 Rule Definition 描述一个独立、可版本化的规则。

``` python
class RuleDefinition:
    rule_id: str
    rule_version: str

    name: str
    description: str

    enabled: bool
    lifecycle_status: str
    # draft / validated / active / deprecated / disabled

    trigger_types: list[str]

    scope_policy: dict
    applicability: dict

    conditions: dict
    temporal_policy: dict
    evidence_policy: dict

    decision_policy: dict
    action_policy: dict | None
    alert_policy: dict | None

    priority_policy: dict
    conflict_policy: dict

    deduplication_policy: dict
    cooldown_policy: dict
    expiration_policy: dict

    safety_policy: dict

    effective_from: dict | None
    effective_until: dict | None

    created_at: str
    created_by: str

    provenance: dict
```

## 4.1 Rule ID 与 Version

-   `rule_id` 在规则生命周期内保持稳定；
-   任何影响规则语义的修改必须产生新的 `rule_version`；
-   历史 RuleEvaluation 必须记录当时使用的 Rule Version；
-   不允许修改旧版本后覆盖历史评估；
-   停用规则不删除历史 Trigger；
-   同一个 Rule ID 可以存在多个版本，但同一 Scope / Replay Run
    在同一有效时间点只能使用一个明确版本。

## 4.2 Rule Set / Rule Profile

Rule Set 用于将多条 Rule Definition 组合成一个运行配置。

``` python
class RuleSet:
    rule_set_id: str
    rule_set_version: str

    name: str
    scope_policy: dict

    included_rules: list[dict]
    # rule_id + rule_version + enabled

    conflict_groups: list[dict]
    global_safety_policy: dict

    effective_from: dict | None
    effective_until: dict | None

    created_at: str
    provenance: dict
```

Rule Set 的版本变化必须可追溯。一次 Replay Run 必须固定 Rule Set
Version，不能中途静默切换。

## 4.3 Rule Definition 与 Rule Set 的区别

  对象              管理什么
  ----------------- ------------------------------------------
  Rule Definition   单条规则的条件、证据要求、决策和动作
  Rule Set          当前启用哪些规则，以及如何组合和冲突处理
  Rule Evaluation   某次规则评估的实际结果
  TriggerInstance   某条规则命中后产生的持久化触发
  ActionProposal    交给 Planner 的任务意图
  AlertRequest      请求 Alert Lifecycle 创建或更新告警

## 4.4 不允许任意执行 Python 代码

V1 不允许通过 YAML / JSON 配置任意 Python 表达式，也不允许 `eval()`
执行规则字符串。

条件必须解析为有限的 Typed Condition
AST。支持的操作符由代码明确注册，未知操作符直接拒绝加载。

------------------------------------------------------------------------

# 第五部分：Condition DSL 与三值逻辑

## 5. Condition AST

建议使用可验证的表达式树：

``` python
class ConditionNode:
    node_id: str
    operator: str
    arguments: list
    value_type: str | None
    unit: str | None
```

V1 允许的基础操作符：

  Operator                      作用
  ----------------------------- ---------------------------
  `eq` / `ne`                   相等 / 不等
  `gt` / `gte` / `lt` / `lte`   数值比较
  `in` / `not_in`               枚举集合判断
  `and` / `or` / `not`          布尔组合
  `exists`                      对象是否存在
  `is_unknown`                  是否为 Unknown
  `count_distinct`              时间范围内去重计数
  `duration_union`              区间并集时长
  `within`                      是否位于时间窗口
  `persist_for`                 条件是否持续满足
  `trend_compare`               比较已生成的 Trend
  `event_status_in`             Episode 状态集合判断
  `quality_eligible`            Evidence 是否满足质量资格
  `coverage_at_least`           有效覆盖率是否满足要求

所有操作符都必须声明输入类型、单位、缺失值行为和错误处理方式。

## 5.1 条件类型检查

规则加载时必须校验：

-   字段是否存在于允许的 Schema；
-   数值单位是否一致；
-   时间域是否一致；
-   `count_distinct` 的实体 ID 是否明确；
-   `duration_union` 是否使用区间并集；
-   比较对象是否属于相同 Scope；
-   规则引用的字段是否在 V1 可用；
-   未实现的 Operator 是否被拒绝。

不能把字符串形式的 `"10"` 和数值 `10`
静默混用，也不能把不同时间单位直接比较。

## 5.2 三值逻辑

每个条件的结果为：

``` python
class ConditionResult:
    value: str
    # true / false / unknown

    reason_codes: list[str]
    evidence_refs: list[dict]
    evaluated_at: str
```

-   `true`：存在足够有效证据支持条件成立；
-   `false`：存在足够有效证据支持条件不成立；
-   `unknown`：证据缺失、质量不足、处理失败、结果冲突或时间覆盖不足。

**Unknown 不能被转换为 False，更不能被解释为正常。**

## 5.3 AND / OR / NOT 三值逻辑

  A         B         A AND B   A OR B
  --------- --------- --------- ---------
  True      True      True      True
  True      False     False     True
  True      Unknown   Unknown   True
  False     False     False     False
  False     Unknown   False     Unknown
  Unknown   Unknown   Unknown   Unknown

`NOT Unknown = Unknown`。

## 5.4 Unknown 的后续处理

Unknown 不代表必须创建 Alert。Rule Definition 可以指定：

-   `defer`：等待后续证据；
-   `create_data_quality_task`：请求数据质量处理；
-   `request_human_review`：请求人工复核；
-   `suppress_action`：暂不产生动作；
-   `emit_unknown_evaluation`：仅记录不确定结果。

------------------------------------------------------------------------

# 第六部分：Temporal Logic 与长程规则

## 6. 时间条件

长程 ECG
规则必须基于事件时间轴和知识可用时间，而不能只根据当前系统时钟。

  Temporal Operator    语义               示例
  -------------------- ------------------ -------------------------------
  `within`             在过去指定窗口内   过去 N 小时内
  `persist_for`        条件持续满足       某状态连续保持一段时间
  `count_distinct`     统计不同实体       过去窗口内不同 Episode 数量
  `duration_union`     区间并集长度       去重后的候选支持区间总时长
  `since`              自某事件发生后     自最近一次 Episode Active 后
  `until`              直到某状态发生     直到 MonitoringContext Paused
  `cooldown`           冷却时间           同一触发不重复创建
  `allowed_lateness`   允许迟到时间       等待迟到证据后再确认统计

## 6.1 Overlapping Window 去重

例如：

``` text
W1 [0, 10)
W2 [5, 15)
W3 [10, 20)
```

它们的时间并集为 `[0, 20)`，不是 30 秒。

-   `count_distinct` 必须按 Event ID 或 Candidate ID 的明确口径去重；
-   Episode Count 不能使用 Event Version 数量；
-   Event Count 不能把 Merge 前后的 Superseded IDs 重复累计；
-   `duration_union` 必须在同一个 Time Domain 中计算；
-   多个 Episode 时间重叠时必须有明确统计规则。

## 6.2 Recurrence 的统计口径

V1 的 Recurrence Rule 必须明确：

-   统计对象是 Candidate 还是 EventEpisode；
-   是否只统计当前有效 Episode；
-   是否包含 Candidate / Active / Closed；
-   是否排除 Interrupted / Censored；
-   是否排除 Retracted / Superseded；
-   时间范围按 Episode Event Time 还是 Availability Time；
-   同一个 Event ID 的多个 Version 是否只计一次；
-   Merge / Split 后如何重新计算。

推荐 V1 使用当前有效 Event ID 去重计数，并排除 `retracted` 和
`aggregation_status = superseded` 的
Episode。其余状态的纳入范围必须由具体 Rule Definition 声明。

## 6.3 Duration 的使用限制

V1 允许使用 Candidate Support Duration、Candidate Support Interval
Union、带明确边界语义的 Event Episode Envelope Duration、Valid
Monitoring Coverage Duration。

V1 不允许未经验证就把 Candidate Support Duration 或 Episode Envelope
Duration 命名为临床 AF Duration。

AF Burden 只有在 Episode Boundary
Method、分子、分母、有效覆盖率和统计策略都明确并经过验证后，才可作为规则输入。

## 6.4 Watermark 与迟到证据

-   Watermark 用于判断时间范围是否已达到处理稳定条件；
-   Watermark 不代表临床事件终止；
-   Watermark 不替代有效阴性证据；
-   未达到 Allowed Lateness 的统计结果可以是 Pending / Unknown；
-   迟到证据可以改变历史窗口内的规则结果；
-   历史 RuleEvaluation 不覆盖，必须追加新的 Evaluation Revision /
    Reconciliation Record。

------------------------------------------------------------------------

# 第七部分：Evidence Eligibility Gate

## 7. 证据资格检查

规则命中前，必须先判断规则依赖的证据是否有资格参与计算。

``` text
Rule Evaluation Request
          |
          v
Resolve Scope / Knowledge Cutoff
          |
          v
Resolve Patient State / Episode Versions
          |
          v
Check Schema / Profile Compatibility
          |
          v
Check Processing Status
          |
          v
Check Quality / Coverage / Gaps
          |
          v
Check Event Lifecycle / Aggregation Status
          |
          v
Condition Evaluation
```

## 7.1 Event Status 资格

Event Lifecycle V1 状态：

-   `candidate`
-   `active`
-   `interrupted`
-   `closed`
-   `censored`
-   `retracted`

Aggregation Status 与 Event Lifecycle Status 分开管理：

-   `open`
-   `stable`
-   `reconciliation_required`
-   `superseded`

规则必须分别读取两个字段。

特别注意：

-   `aggregation_status = stable` 不等于 `event_status = closed`；
-   `event_status = interrupted` 不等于事件终止；
-   `event_status = censored` 不等于事件终止；
-   `event_status = retracted` 不代表临床上确认没有 AF；
-   `aggregation_status = superseded` 的 Episode 不参与当前有效 Episode
    计数；
-   迟到证据导致 Episode Reopen 后，历史 Trigger 需要重新评估。

## 7.2 Quality Eligibility

规则必须声明是否要求：

-   `quality_status = usable`；
-   允许 `usable_with_caution`；
-   需要 Primary Detector Success；
-   需要指定 Detection Profile；
-   需要指定 ECG Processing Profile；
-   需要完整窗口；
-   需要连续时间覆盖；
-   需要达到最小 Coverage。

没有通过资格门控的证据不能被当成 Negative Evidence。

## 7.3 数据缺失与生理异常分离

  情况                  规则解释
  --------------------- ------------------------------
  Valid AF Candidate    正向候选证据
  Valid Not Candidate   有资格的非候选证据
  Indeterminate         Unknown
  Not Evaluable         Unknown
  Processing Failed     Unknown / Tool Failure
  Missing Assessment    Unknown
  StreamGap             Unknown / Continuity Break
  Unusable Signal       Unknown / Quality Issue
  Monitoring Paused     Workflow State，不是生理阴性

Data Quality Rule
可以因这些情况产生数据恢复或人工检查任务，但不得把它们转换为 AF
阳性或阴性。

------------------------------------------------------------------------

# 第八部分：Rule Evaluation 流程

## 8. 总体决策 Pipeline

``` text
1. Receive RuleEvaluationTrigger
              |
              v
2. Deduplicate Input Trigger
              |
              v
3. Resolve Rule Set Version
              |
              v
4. Resolve Knowledge Cutoff
              |
              v
5. Build Immutable Rule Context
              |
              v
6. Resolve Applicable Rules
              |
              v
7. Validate Evidence Eligibility
              |
              v
8. Evaluate Condition AST
              |
              v
9. Evaluate Temporal Conditions
              |
              v
10. Produce RuleEvaluation
              |
              v
11. Resolve Rule Conflicts / Priority
              |
              v
12. Apply Deduplication / Cooldown
              |
              v
13. Build TriggerInstance
              |
              v
14. Build ActionProposal / AlertRequest
              |
              v
15. Persist Decision + Outbox Atomically
              |
              v
16. Publish to Planner / Alert Lifecycle
```

## 8.1 RuleEvaluation Status

``` python
class RuleEvaluation:
    evaluation_id: str

    rule_id: str
    rule_version: str
    rule_set_id: str
    rule_set_version: str

    context_id: str
    scope_type: str
    scope_id: str

    status: str
    # matched / not_matched / unknown /
    # skipped / error

    condition_results: list[dict]
    evidence_refs: list[dict]
    unknown_reasons: list[str]

    decision_code: str | None

    event_time_cutoff: dict | None
    knowledge_cutoff: dict

    evaluated_at: str
    replay_run_id: str | None

    idempotency_key: str
    provenance: dict
```

状态语义：

-   `matched`：规则条件满足；
-   `not_matched`：条件明确不满足；
-   `unknown`：关键条件无法判断；
-   `skipped`：规则不适用、未启用或被明确排除；
-   `error`：评估执行失败，不等同于 Not Matched。

## 8.2 RuleEvaluation 与 TriggerInstance

RuleEvaluation 是一次计算记录。TriggerInstance
是规则命中后形成的持久化触发对象。

``` text
10:00 RuleEvaluation #1 -> matched -> Trigger T1
10:05 RuleEvaluation #2 -> matched -> same trigger key
10:10 RuleEvaluation #3 -> matched -> same trigger key
```

预期：

-   保留三次 Evaluation 记录；
-   只维护一个语义相同的 TriggerInstance；
-   更新 Trigger 的 `last_seen_at` / `last_evaluation_id`；
-   不重复创建三个 Action Proposal；
-   除非规则明确要求 Repeat / Escalation，否则不重复产生 Alert。

## 8.3 Error Handling

规则评估错误必须记录 Rule ID / Version、Scope、Trigger ID、Context
ID、错误阶段、错误类型、输入对象引用、Retryable、Retry Count
和最后一次错误时间。

错误不能被解释为 `not_matched`，也不能静默忽略。

------------------------------------------------------------------------

# 第九部分：TriggerInstance Schema 与生命周期

## 9. TriggerInstance

``` python
class TriggerInstance:
    trigger_instance_id: str

    rule_id: str
    rule_version: str
    rule_set_id: str
    rule_set_version: str

    patient_id: str
    monitoring_context_id: str
    scope_type: str
    scope_id: str

    subject_type: str
    subject_id: str | None
    # event_episode / patient_state / monitoring_context

    status: str
    # open / acknowledged / resolved /
    # suppressed / expired / retracted

    first_triggered_at: str
    last_seen_at: str
    resolved_at: str | None

    event_time_start: dict | None
    event_time_end: dict | None
    availability_time: dict

    evidence_refs: list[dict]
    evaluation_ids: list[str]

    deduplication_key: str
    cooldown_until: dict | None

    priority: str
    # P0 / P1 / P2 / P3 (internal workflow priority only)

    urgency_assessment: str
    # not_assessed / routine / expedited / urgent
    # V1 default: not_assessed unless clinically validated

    action_proposal_ids: list[str]
    alert_request_ids: list[str]

    trigger_revision: int
    created_at: str
    updated_at: str

    provenance: dict
```

## 9.1 Trigger Lifecycle 语义

  状态             语义
  ---------------- -------------------------------------
  `open`           规则命中，当前仍需要处理
  `acknowledged`   下游 Planner / 人工工作流已确认接收
  `resolved`       触发条件已解决或对应任务完成
  `suppressed`     命中但根据规则策略抑制动作
  `expired`        超过有效期，未再满足处理条件
  `retracted`      迟到证据或事件修订使原触发依据失效

Trigger Lifecycle 不等于 Event Lifecycle，也不等于 Alert Lifecycle。

## 9.2 Trigger Resolution

Trigger 只能由明确的 Resolution Policy 关闭。

例如：

-   数据质量 Trigger：数据质量恢复并经过规定的有效窗口验证；
-   Event Review Trigger：对应 Agent Task 完成，或人工明确关闭；
-   Recurrence Trigger：规则窗口过期，或复核任务完成；
-   Reconciliation Trigger：相关 Event / State 重建完成。

不能因为某个 EventEpisode Closed 就自动把所有相关 Trigger 标记为
Resolved。

## 9.3 Trigger Retraction

当原始证据被撤回、Event Episode 被 Retracted、Merge / Split 改变 Episode
身份或迟到证据推翻原规则判断时：

1.  重新构建 Rule Context；
2.  使用当前有效 Event Version 重算；
3.  如果原 Trigger 不再成立，追加 `retracted` Revision；
4.  保留历史 Trigger 和历史 Evaluation；
5.  检查未执行的 ActionProposal 是否需要取消；
6.  已经执行或已通知的动作不得静默删除；
7.  已存在 Alert 的处理由 Alert Lifecycle Policy 决定。

# 第十部分：ActionProposal 与 Planner 接口

## 10. ActionProposal 的定位

ActionProposal 是 Rule Engine 给 Agent Planner
的结构化任务意图。它说明：

-   为什么需要采取下一步行动；
-   期望完成什么目标；
-   哪些证据支持这个任务；
-   需要读取哪些上下文；
-   哪些操作不允许；
-   是否需要人工批准。

它不是一个完整 Plan，也不是工具调用。

## 10.1 ActionProposal Schema

``` python
class ActionProposal:
    action_proposal_id: str

    trigger_instance_id: str
    rule_id: str
    rule_version: str

    patient_id: str
    monitoring_context_id: str

    proposal_type: str
    # create_agent_task / request_human_review /
    # request_data_quality_review / continue_monitoring /
    # request_measurement / no_action

    task_intent: str
    # review_af_episode / review_af_recurrence /
    # investigate_data_gap / verify_signal_quality

    objective: str
    rationale: str

    evidence_refs: list[dict]
    required_context: list[str]

    suggested_tool_categories: list[str]
    # 提示 Planner，不代表允许直接调用

    constraints: list[str]
    prohibited_actions: list[str]

    priority: str
    urgency_assessment: str

    requires_human_approval: bool
    approval_reason: str | None

    status: str
    # pending_planner / accepted / rejected /
    # expired / cancelled

    expires_at: dict | None

    created_at: str
    provenance: dict
```

## 10.2 Rule Engine 与 Planner 的职责边界

Rule Engine：

-   创建 ActionProposal；
-   附带 RuleEvaluation 和 Evidence；
-   说明期望目标；
-   提供建议工具类别；
-   声明限制和批准要求。

Planner：

-   检查 Proposal 是否可执行；
-   结合 Task Schema 生成 Task；
-   拆分子任务；
-   选择 Tool Registry 中的工具；
-   规划执行顺序；
-   处理任务失败和 Replanning。

Executor：

-   只执行 Planner 授权的 Tool Call；
-   记录输入、输出和执行状态；
-   不改变 Rule Definition；
-   不自行推断临床阈值。

Verifier：

-   检查结果是否达到 Task Objective；
-   检查 Evidence 是否满足要求；
-   判断任务完成、部分完成或失败；
-   将结果返回 Task / Trigger Lifecycle。

## 10.3 V1 Planner 接口

``` python
class PlannerInput:
    proposal: ActionProposal

    patient_state_snapshot_id: str
    event_episode_refs: list[dict]

    evidence_refs: list[dict]
    rule_evaluation_refs: list[str]

    allowed_tool_categories: list[str]
    constraints: list[str]

    knowledge_cutoff: dict
    provenance: dict
```

Planner 的具体 `Task Schema` 尚未在当前模块中定稿。因此本文件只定义
Proposal-to-Planner Contract，不提前锁定完整 Task 字段和 Planner 内部
Plan Schema。

## 10.4 V1 可用 Action 类型

  ---------------------------------------------------------------------------------------
  Action Type                     V1 含义                  是否真实执行
  ------------------------------- ------------------------ ------------------------------
  `continue_monitoring`           继续等待后续有效 ECG     可在 Replay Workflow 中执行
                                  数据                     

  `request_data_quality_review`   创建数据质量检查任务     内部模拟 / Task Proposal

  `request_event_review`          创建 Event Episode       内部模拟 / Planner
                                  复核任务                 

  `request_human_review`          请求人工复核             只生成内部记录，不真实通知

  `request_measurement`           请求额外测量             V1
                                                           不执行，除非存在对应设备接口

  `raise_internal_alert`          请求生成内部 AlertRecord 只保存，不发送真实通知

  `no_action`                     记录规则命中但无需动作   仅记录
  ---------------------------------------------------------------------------------------

V1 不允许 ActionProposal
直接提出或执行药物剂量调整、停药、治疗方案修改或其他未经临床审批的干预。

------------------------------------------------------------------------

# 第十一部分：AlertRequest 与 Alert Lifecycle

## 11. Event、Trigger、Action、Alert 的区别

  对象              含义                         例子
  ----------------- ---------------------------- --------------------------------
  EventEpisode      ECG 中识别并追踪的事件       AF Episode E1
  TriggerInstance   规则条件命中                 AF Episode Active Rule Trigger
  ActionProposal    希望 Planner 完成的任务      Review AF Episode
  AlertRequest      请求创建内部告警             AF Recurrence Review Required
  AlertRecord       具有独立生命周期的告警对象   Alert A1
  AgentTask         Planner 创建的可执行任务     Analyze recurrence pattern

一个 Event 不一定产生 Trigger；一个 Trigger 不一定产生 Alert；一个 Alert
不等于一个 Event；一个 Alert 可以由多个 Trigger 支持。

## 11.1 AlertRequest Schema

``` python
class AlertRequest:
    alert_request_id: str

    trigger_instance_ids: list[str]
    rule_ids: list[str]

    patient_id: str
    monitoring_context_id: str

    alert_type: str
    title: str
    summary: str

    priority: str
    urgency_assessment: str

    evidence_refs: list[dict]
    related_event_ids: list[str]

    requested_action: str
    # review / acknowledge / investigate / monitor

    delivery_mode: str
    # internal_only / simulated

    requires_human_review: bool

    idempotency_key: str
    created_at: str
    provenance: dict
```

## 11.2 Alert Lifecycle 边界

-   Rule Engine 负责生成 AlertRequest；
-   Alert Lifecycle 负责创建或更新 AlertRecord Version；
-   Alert Lifecycle 负责 Acknowledge / Resolve / Dismiss / Retract；
-   Notification Adapter 负责获准的消息投递；
-   V1 `delivery_mode` 固定为 `internal_only` 或 `simulated`；
-   V1 不连接真实临床通知渠道。

Event Closed 不自动等于 Alert Resolved。

Event Retracted 不自动删除 Alert。

Alert Resolved 不删除原始 EventEpisode。

## 11.3 Patient State AlertSummary

Rule Engine / Alert Lifecycle 提交 AlertRecord Version 后，Health State
Tracker 根据已提交的 AlertRecord 更新 PatientStateSnapshot 的
AlertSummary。

Rule Engine 不直接修改 PatientStateSnapshot。

------------------------------------------------------------------------

# 第十二部分：Priority、Conflict Resolution 与 Suppression

## 12. 优先级概念必须分开

  属性                  含义                        V1 约束
  --------------------- --------------------------- -------------------------------
  Rule Priority         规则处理顺序                可配置的内部优先级
  Workflow Priority     Planner / Task 的调度顺序   由 Proposal 提供
  Evidence Confidence   证据可靠性                  由工具 / 质量 / 证据策略提供
  Clinical Urgency      临床紧急程度                未验证时为 `not_assessed`
  Alert Severity        Alert 严重程度              不能由 Rule Priority 直接映射

P0/P1/P2/P3 是工程与工作流优先级，不是医学严重程度。

V1 不得把模型分数、规则命中次数或 Episode Count 直接转换成临床风险等级。

## 12.1 冲突类型

  ---------------------------------------------------------------------------------
  冲突                                 处理方式
  ------------------------------------ --------------------------------------------
  同一 Rule 重复命中                   Deduplication

  多条规则产生相同 Task Intent         合并 Proposal 或共享 Task

  低优先级规则被更高优先级规则覆盖     按 Conflict Group Policy 抑制

  数据质量规则与生理事件规则同时命中   保留两类信息；质量不足时阻止不合格生理结论

  Event Closed 与 Alert Active         允许；两种 Lifecycle 独立
  同时存在                             

  Event Retracted 与历史 Trigger       触发 Reconciliation；重评 Trigger
  Active 同时存在                      

  多个 Episode 发生 Merge / Split      根据当前有效 Event ID 重评

  规则输入冲突                         输出 Unknown / Conflict，不任意选一方
  ---------------------------------------------------------------------------------

## 12.2 Conflict Group

``` python
class RuleConflictGroup:
    conflict_group_id: str

    member_rule_ids: list[str]

    policy: str
    # allow_all / highest_priority_wins /
    # suppress_lower_priority / merge_actions

    tie_breaker: str
    # rule_priority_then_rule_id

    scope: str
    # same_subject / same_monitoring_context / patient
```

V1 默认：

-   不同类型的规则可以并行命中；
-   同一 Conflict Group 内按确定性策略处理；
-   同优先级时按稳定 Rule ID 排序；
-   不能仅因优先级较低而删除已发生的事实记录；
-   被抑制的规则仍保留 RuleEvaluation，并记录 `suppressed_by`。

## 12.3 Evidence Conflict 优先于动作生成

当关键证据冲突时：

1.  保留全部 Evidence References；
2.  RuleEvaluation 返回 `unknown` 或 `error`，具体取决于冲突性质；
3.  不产生基于冲突证据的确定性临床 Action；
4.  可以生成 `request_human_review` 或
    `request_evidence_reconciliation`；
5.  LLM Judge Gate 可以提供复核建议，但不能覆盖事实源。

------------------------------------------------------------------------

# 第十三部分：Deduplication、Cooldown 与 Expiration

## 13. Deduplication Key

``` text
trigger_deduplication_key = hash(
    rule_id,
    rule_version,
    scope_type,
    scope_id,
    subject_type,
    subject_id,
    trigger_window_start,
    trigger_window_end,
    rule_set_version
)
```

对于 Event-based Rule，Subject 通常是 `event_id`。

对于 Recurrence Rule，Subject 通常是
`monitoring_context_id + recurrence_window`。

对于 State Trend Rule，Subject 通常是 `metric_code + trend_window`。

## 13.1 Idempotency Key

``` text
rule_evaluation_idempotency_key = hash(
    source_trigger_id,
    rule_id,
    rule_version,
    rule_set_version,
    scope_id,
    knowledge_cutoff,
    source_change_seq
)
```

相同输入不得重复写入语义相同的 RuleEvaluation。

## 13.2 Cooldown

Cooldown 只控制重复 Action / Alert 的生成频率，不应阻止新证据被记录。

例如同一个 Active Episode 在每个窗口都触发同一 Rule：

-   Rule Evaluation 可以继续记录；
-   TriggerInstance 仍是同一个；
-   ActionProposal 不应每个窗口重复创建；
-   满足新的 Escalation Condition 时，可以创建新的 Proposal Revision
    或升级事件。

## 13.3 Expiration

Trigger 可以设置有效期：

-   超过有效期未处理，进入 `expired`；
-   证据失效，进入 `retracted`；
-   任务完成或明确处理，进入 `resolved`；
-   仅仅没有新数据，不足以自动标记 `resolved`。

## 13.4 Re-trigger

只有在以下条件之一满足时才允许重新触发：

-   新 Event ID；
-   原 Trigger 已 Resolved / Expired，且出现新的有效条件；
-   规则定义明确允许周期性 Repeat；
-   满足 Escalation Policy；
-   迟到证据使原 Trigger 被 Retracted 后，新的有效证据再次满足条件。

------------------------------------------------------------------------

# 第十四部分：V1 初始规则集

## 14. V1 规则集设计原则

V1 规则集的目标是验证 Rule Engine 的机制，而不是宣称已经建立临床 AF
风险分层。

建议分为三组：

1.  Event Lifecycle Rules；
2.  Temporal / Recurrence Rules；
3.  Data Quality / Monitoring Rules。

Trend-based 和多模态 Compound Rules
预留接口，等待相应数据和验证条件具备后启用。

## 14.1 Rule Group A：Event Lifecycle Rules

  -------------------------------------------------------------------------------
  Rule ID        触发条件       规则目的                         输出
  -------------- -------------- -------------------------------- ----------------
  `RE_EVT_001`   AF Episode     启动事件复核或追踪任务           ActionProposal
                 进入 Active                                     

  `RE_EVT_002`   Episode 进入   检查数据连续性和恢复状态         Data Quality
                 Interrupted                                     ActionProposal

  `RE_EVT_003`   Episode        重新评估依赖该 Episode 的历史    Reconciliation
                 Reopened       Trigger                          Trigger

  `RE_EVT_004`   Episode        撤销或重评依赖该 Episode         Trigger
                 Retracted      的规则结果                       Reconciliation

  `RE_EVT_005`   Episode Closed 更新事件相关工作流；不自动关闭   Optional
                                Alert                            ActionProposal

  `RE_EVT_006`   Episode        标记监测结束但事件终止未知       Review / No
                 Censored                                        Action
  -------------------------------------------------------------------------------

### 14.1.1 RE_EVT_001：AF Episode Activated

输入：

-   EventLifecycleOutboxEvent；
-   当前 EventEpisode Version；
-   对应 PatientStateSnapshot；
-   Quality / Detection Assessment References。

条件：

-   Event ID 当前有效；
-   `event_status = active`；
-   `aggregation_status != superseded`；
-   Episode 有效 Candidate / Assessment 可追溯；
-   Profile 与检测结果兼容；
-   没有阻止该规则的关键证据冲突。

输出：

``` yaml
proposal_type: create_agent_task
task_intent: review_af_episode
objective: >
  Review the evidence and temporal context of the active AF episode.
  Do not produce a treatment recommendation.
```

V1 默认只创建内部任务意图，不自动产生临床告警。

### 14.1.2 RE_EVT_002：Episode Interrupted

条件：

-   Event Lifecycle 状态为 `interrupted`；
-   有关联 StreamGap / Quality / Missing Assessment 证据；
-   MonitoringContext 仍预期继续，或存在可恢复的监测工作流。

输出：

``` yaml
proposal_type: request_data_quality_review
task_intent: investigate_data_gap
objective: >
  Determine whether valid ECG monitoring can resume and identify
  the affected observation interval.
```

该规则是数据连续性处理，不是 AF 临床风险告警。

### 14.1.3 RE_EVT_003：Episode Reopened

条件：

-   当前有效 Episode Version 已从 Closed / Censored 等状态重新进入
    Active；
-   Reopen 由 Event Lifecycle 依据同一 Event ID 和迟到证据确认；
-   当前 Rule Context 已读取最新 Version。

动作：

-   重评依赖旧 Event Version 的 Trigger；
-   对未执行 Proposal 进行有效性检查；
-   保留历史 RuleEvaluation；
-   必要时产生新的 Review Proposal。

### 14.1.4 RE_EVT_004：Episode Retracted

条件：

-   Event Lifecycle 发布 `event.lifecycle.retracted`；
-   当前 Episode Version 的 `event_status = retracted`。

动作：

-   检索所有引用该 Event ID / Version 的 Trigger；
-   重新评估依赖该 Episode 的规则；
-   对不再成立的 Trigger 追加 Retraction；
-   对未执行 Proposal 标记为 `cancelled` 或 `needs_revalidation`；
-   已完成动作不自动删除；
-   Alert 是否 Retract 由 Alert Lifecycle 决定。

### 14.1.5 RE_EVT_005 / RE_EVT_006：Closed 与 Censored

Closed 表示 Lifecycle 已满足终止策略；Censored 表示观测结束但终止未知。

两者可以触发不同的内部工作流，但不得：

-   把 Censored 解释为 AF 终止；
-   把 Closed 自动解释为 Alert Resolved；
-   把 Episode Envelope Duration 自动当作临床 AF Duration。

## 14.2 Rule Group B：Temporal / Recurrence Rules

  -----------------------------------------------------------------------------------
  Rule ID        触发条件                     目的               V1 状态
  -------------- ---------------------------- ------------------ --------------------
  `RE_TMP_001`   滚动时间窗口内不同有效       识别重复发生模式   需验证参数后启用
                 Episode 数量达到配置条件                        

  `RE_TMP_002`   Episode                      触发进一步复核     需 Boundary /
                 支持区间达到配置的累计范围                      Duration 语义审查

  `RE_TMP_003`   Episode                      识别趋势变化       V1 默认关闭，待
                 发生频率相对已建立基线变化                      Baseline 验证

  `RE_TMP_004`   某事件状态持续满足配置时间   管理长程状态       需验证时间证据资格
  -----------------------------------------------------------------------------------

### 14.2.1 RE_TMP_001：AF Recurrence

输入：当前 MonitoringContext、当前有效 EventEpisode IDs、Episode Event
Time、Event Lifecycle Status、Aggregation Status、Rule Profile 和
Knowledge Cutoff。

条件结构：

``` yaml
rule_id: RE_TMP_001
trigger_types:
  - event_lifecycle
  - state_snapshot_updated
  - temporal_tick

conditions:
  all:
    - monitoring_context.status == active
    - count_distinct(
        event_id,
        event_type == atrial_fibrillation,
        eligible_statuses == configured_statuses,
        exclude_retracted == true,
        exclude_superseded == true,
        within == configured_lookback
      ) >= configured_minimum
    - evidence_coverage >= configured_minimum_coverage
    - watermark_satisfies_allowed_lateness == true

decision:
  action: create_agent_task
  task_intent: review_af_recurrence
```

注意：

-   `configured_minimum` 和 `configured_lookback` 必须通过 Validation
    Set 确定；
-   不在本文档中指定临床阈值；
-   统计单位是不同 Event ID，不是窗口数或 Episode Version 数；
-   Candidate、Active、Interrupted、Censored 是否纳入必须由 Rule Profile
    明确；
-   Retracted / Superseded 不计入当前有效 Episode；
-   监测覆盖率不足时返回 Unknown；
-   迟到证据可能改变过去时间窗口的计数；
-   该规则命中表示"需要进一步复核重复事件模式"，不等于临床风险等级。

### 14.2.2 RE_TMP_002：Cumulative Support

仅当 Support Interval 定义和边界语义已验证后启用。

默认不把 Candidate Support Duration 命名为 AF
Duration，也不直接使用未经验证的 AF Burden 触发临床 Alert。

### 14.2.3 RE_TMP_003：Trend Change

需要：

-   有足够长度的历史数据；
-   BaselineProfile 已建立；
-   TrendSnapshot 已生成；
-   统计口径和覆盖率满足要求；
-   Trend Algorithm / Profile Version 可追溯；
-   规则阈值经过独立验证。

V1 初始 Rule Set 可以保留该规则定义，但 `enabled = false`。

## 14.3 Rule Group C：Data Quality / Monitoring Rules

  ---------------------------------------------------------------------------------
  Rule ID        触发条件             目的                           输出
  -------------- -------------------- ------------------------------ --------------
  `RE_DQ_001`    StreamGap            处理监测连续性中断             Data Quality
                 超过配置等待期限                                    Proposal

  `RE_DQ_002`    连续窗口质量不合格   检查信号质量                   Data Quality
                                                                     Proposal

  `RE_DQ_003`    Processing /         排查处理链路                   Workflow
                 Assessment                                          Proposal
                 长时间缺失                                          

  `RE_DQ_004`    MonitoringContext    检查监测任务恢复               Workflow
                 Interrupted                                         Proposal

  `RE_DQ_005`    MonitoringContext    结束本次监测工作流并生成回顾   Optional
                 Completed                                           Review
                                                                     Proposal
  ---------------------------------------------------------------------------------

### 14.3.1 RE_DQ_001：StreamGap

条件：

-   存在 StreamGap；
-   Gap 达到配置的工作流等待条件；
-   MonitoringContext 仍为 Active 或预期继续；
-   该 Gap 未被同一个 Trigger 处理。

输出：`request_data_quality_review` / `investigate_data_gap`。

不能把 Gap 当作 AF Negative Evidence。

### 14.3.2 RE_DQ_002：Repeated Unusable Signal

条件：

-   质量评估结果为 Unusable；
-   在指定窗口内达到配置的重复次数或持续时间；
-   质量 Assessment 属于当前有效 Processing Profile；
-   覆盖率和窗口去重符合要求。

输出：

-   检查导联 / 电极 / 设备信号的任务意图；
-   不产生 AF 阴性结论；
-   不把低质量时间计为有效监测时间。

### 14.3.3 RE_DQ_003：Missing Assessment / Processing Failure

Missing Assessment 不等于 Not Candidate。

规则必须区分：

-   窗口尚未到达；
-   窗口已到达但尚在处理；
-   Processing Failed；
-   Assessment Timeout；
-   数据源中断；
-   Repository 消费延迟。

只有满足配置超时条件后才触发工作流处理。

## 14.4 V1 Rule Set 默认启用策略

  -------------------------------------------------------------------------------
  Rule Group           默认状态                          原因
  -------------------- --------------------------------- ------------------------
  Event Activated      Enabled（内部 Review Proposal）   验证事件触发与 Planner
                                                         接口

  Event Interrupted    Enabled（Data Quality Proposal）  验证中断处理

  Event Reopened /     Enabled（Reconciliation）         验证迟到证据与历史修订
  Retracted                                              

  Event Closed /       Enabled（状态记录与工作流更新）   验证生命周期边界
  Censored                                               

  AF Recurrence        参数验证后启用                    需要确认统计窗口与阈值

  Cumulative Support   Disabled                          边界语义尚未验证

  Trend Change         Disabled                          Baseline / Trend
                                                         需先验证

  Repeated Poor        阈值配置后启用                    需要 Quality-stratified
  Quality                                                Evaluation

  Clinical Risk        Not Implemented                   缺少临床数据和验证依据
  Stratification                                         

  Medication /         Not Implemented                   不属于当前 V1 安全边界
  Treatment Action                                       
  -------------------------------------------------------------------------------

# 第十五部分：LLM Judge Gate 接口

## 15. LLM 的定位

V1 的常规 Rule Evaluation 必须由确定性逻辑完成。

LLM Judge Gate 只用于复杂、不确定或多来源冲突情况的辅助复核，不替代 Rule
Engine。

适合触发 LLM Review 的情况：

-   多个有效来源对同一事件给出冲突结果；
-   规则依赖的上下文存在复杂缺失；
-   多条规则同时命中且 Conflict Policy 无法确定；
-   迟到证据导致历史 Trigger 需要可读解释；
-   高优先级内部工作流需要结构化复核摘要；
-   Planner 需要对多个 Action Proposal 进行语义归并。

不适合：

-   每个 ECG Window 都调用 LLM；
-   每个 Rule Evaluation 都调用 LLM；
-   用 LLM 猜测缺失数据；
-   用 LLM 将 Unknown 改成 False；
-   让 LLM 自行修改 Rule Threshold；
-   让 LLM 直接创建临床治疗动作；
-   让 LLM 绕过证据质量门控。

## 15.1 LLM Review Request

``` python
class RuleReviewRequest:
    review_request_id: str

    rule_evaluation_ids: list[str]
    trigger_instance_ids: list[str]

    patient_state_snapshot_id: str | None
    event_episode_refs: list[dict]

    conflict_summary: dict
    evidence_refs: list[dict]

    allowed_review_questions: list[str]
    prohibited_conclusions: list[str]

    knowledge_cutoff: dict
    created_at: str
```

## 15.2 LLM Review Result

``` python
class RuleReviewResult:
    review_result_id: str

    review_request_id: str

    recommendation: str
    # support_existing_trigger / insufficient_evidence /
    # request_more_evidence / request_human_review /
    # no_recommendation

    explanation: str
    evidence_refs: list[dict]

    model_id: str
    model_version: str

    created_at: str
    provenance: dict
```

LLM 输出只能作为 Review Evidence。它不能直接改写
RuleEvaluation、EventEpisode、PatientStateSnapshot，不能直接将 Trigger
标记为 Resolved，不能直接生成真实通知，也不能直接执行治疗或用药操作。

------------------------------------------------------------------------

# 第十六部分：Repository 持久化与版本管理

## 16. 复用 State Repository

Rule Engine 不建立独立患者状态数据库。

复用现有：

-   `patients`
-   `monitoring_contexts`
-   `evidence_objects`
-   `event_episode_heads`
-   `event_episode_versions`
-   `patient_state_snapshots`
-   `state_heads`
-   `outbox_events`
-   `change_seq`
-   As-of Query
-   Idempotency
-   Transactional Outbox

建议在现有 Repository 中新增 Rule Domain 持久化对象。

## 16.1 建议新增的数据表

  --------------------------------------------------------------------------
  表                            作用                   写入策略
  ----------------------------- ---------------------- ---------------------
  `rule_set_versions`           保存 Rule Set 配置版本 Append-only

  `rule_evaluations`            保存每次规则评估       Append-only

  `trigger_instances`           保存 Trigger           Identity + Version
                                身份和当前状态         

  `trigger_versions`            保存 Trigger 状态修订  Append-only

  `action_proposals`            保存 Planner 输入意图  Identity + Version

  `action_proposal_versions`    保存 Proposal 状态变化 Append-only

  `alert_requests`              保存告警请求           Append-only

  `rule_temporal_checkpoints`   保存定时规则处理进度   受控更新

  `rule_outbox_events`          可选独立表；V1         Append-only +
                                优先复用通用 Outbox    Delivery Metadata
  --------------------------------------------------------------------------

如果已有 Repository 的通用 Version / Relation / Outbox
表能够表达上述对象，应优先复用，不重复建表。

## 16.2 RuleEvaluation 持久化

每次评估记录：

-   Evaluation ID；
-   Rule ID / Version；
-   Rule Set ID / Version；
-   Scope；
-   Subject；
-   Condition Results；
-   Evidence References；
-   Knowledge Cutoff；
-   State Snapshot ID；
-   Event Episode IDs / Versions；
-   Evaluation Status；
-   Decision Code；
-   Error Information；
-   Idempotency Key；
-   Replay Run ID；
-   Provenance。

## 16.3 Trigger Version

Trigger 的当前状态可由 Head 指向最新 Version：

``` python
class TriggerHead:
    trigger_instance_id: str
    latest_revision: int
    latest_status: str
    latest_version_id: str
    updated_at: str
```

Trigger Version 不覆盖历史状态。

## 16.4 Transactional Commit

一次命中规则的提交建议在同一 Repository Transaction 中完成：

1.  校验 Rule Version 和 Rule Set Version；
2.  校验当前 Trigger Head / Idempotency Key；
3.  追加 RuleEvaluation；
4.  创建或更新 TriggerInstance Version；
5.  创建 ActionProposal（如需要）；
6.  创建 AlertRequest（如需要）；
7.  写入 Outbox Event；
8.  更新 Rule Temporal Checkpoint（如适用）；
9.  提交事务。

如果事务失败：

-   不发布 Outbox；
-   不推进 Temporal Checkpoint；
-   不留下半个 Trigger；
-   可安全重试；
-   依赖 Idempotency 保证不重复创建。

## 16.5 Optimistic Concurrency

如果两个 Worker 同时评估同一个 Scope：

-   使用 `expected_revision` / `expected_head_version`；
-   一个提交成功；
-   另一个收到 Version Conflict；
-   重新读取最新 Trigger Head；
-   重新检查 Deduplication；
-   必要时重新计算；
-   不允许旧版本覆盖新版本。

V1 推荐单写入协调者，仍保留版本冲突保护。

------------------------------------------------------------------------

# 第十七部分：Rule Engine Repository API

## 17. RuleRepository

``` python
class RuleRepository(Protocol):

    # Rule Configuration
    def get_active_rule_set(self, scope, knowledge_cutoff): ...
    def get_rule_definition(self, rule_id, rule_version): ...
    def list_applicable_rules(self, trigger_type, scope, rule_set_version): ...

    # Context / Evidence
    def get_current_snapshot(self, scope): ...
    def get_snapshot(self, snapshot_id): ...
    def get_snapshot_as_of(self, scope, knowledge_cutoff): ...
    def get_event_episode(self, event_id, version=None): ...
    def query_event_episodes(self, query): ...
    def query_quality_assessments(self, query): ...
    def query_stream_gaps(self, query): ...
    def query_trends(self, query): ...
    def query_monitoring_context(self, monitoring_context_id): ...

    # Rule Evaluation
    def append_rule_evaluation(self, evaluation): ...
    def get_rule_evaluation(self, evaluation_id): ...
    def query_rule_evaluations(self, query): ...

    # Trigger
    def get_trigger_head(self, deduplication_key): ...
    def append_trigger_version(self, request): ...
    def query_triggers(self, query): ...

    # Action Proposal
    def append_action_proposal(self, proposal): ...
    def query_action_proposals(self, query): ...
    def update_action_proposal_status(self, request): ...

    # Alert Request / Alert
    def append_alert_request(self, request): ...
    def query_alert_requests(self, query): ...
    def query_alert_records(self, query): ...

    # Temporal Checkpoint
    def get_rule_temporal_checkpoint(self, scope, rule_id): ...
    def commit_rule_decision(self, request): ...

    # Outbox
    def get_pending_rule_outbox_events(self, limit): ...
    def mark_rule_outbox_published(self, outbox_id): ...
```

该接口为领域层逻辑契约。实现时应复用现有 State
Repository，而不是再创建独立 SQLite Connection / Database。

## 17.1 RuleDecisionCommitRequest

``` python
class RuleDecisionCommitRequest:
    scope: dict

    expected_trigger_revision: int | None

    rule_evaluation: dict
    trigger_version: dict | None

    action_proposals: list[dict]
    alert_requests: list[dict]

    idempotency_key: str
    source_change_seq: int

    rule_set_id: str
    rule_set_version: str

    knowledge_cutoff: dict
    replay_run_id: str | None
```

## 17.2 RuleDecisionCommitResult

``` python
class RuleDecisionCommitResult:
    status: str
    # committed / already_exists / version_conflict /
    # rejected / failed

    evaluation_id: str | None
    trigger_instance_ids: list[str]
    action_proposal_ids: list[str]
    alert_request_ids: list[str]

    outbox_ids: list[str]
    repository_change_seq: int | None
```

------------------------------------------------------------------------

# 第十八部分：Outbox 与下游通知

## 18. Rule Outbox Event

建议事件类型：

  -------------------------------------------------------------------------
  Event Type                    语义                  消费者
  ----------------------------- --------------------- ---------------------
  `rule.evaluation.completed`   一次规则评估完成      Audit / Evaluation

  `rule.trigger.created`        新 Trigger 创建       Planner / Workflow

  `rule.trigger.updated`        Trigger 更新          Planner / Workflow

  `rule.trigger.retracted`      Trigger 被撤回        Planner / Alert
                                                      Lifecycle

  `rule.action.proposed`        新 ActionProposal     Planner

  `rule.action.cancelled`       Proposal 被取消       Planner / Task
                                                      Manager

  `rule.alert.requested`        请求内部告警          Alert Lifecycle

  `rule.review.requested`       请求 LLM / Human      Judge Gate / Review
                                Review                Workflow
  -------------------------------------------------------------------------

## 18.1 Outbox Payload

``` python
class RuleOutboxEvent:
    outbox_id: str
    event_type: str

    rule_id: str
    rule_version: str
    rule_set_id: str
    rule_set_version: str

    scope_type: str
    scope_id: str

    evaluation_id: str | None
    trigger_instance_id: str | None
    action_proposal_id: str | None
    alert_request_id: str | None

    source_change_seq: int
    knowledge_cutoff: dict

    created_at: str
    provenance: dict
```

## 18.2 消费者幂等

Outbox 至少一次投递。

Planner / Alert Lifecycle 必须使用
`outbox_id`、`action_proposal_id`、`alert_request_id` 和对应 Idempotency
Key 进行幂等处理。

不能假设消息只投递一次。

------------------------------------------------------------------------

# 第十九部分：As-of Evaluation、Late Evidence 与 Replay

## 19. 时间语义

Rule Engine 必须区分：

  时间                     含义
  ------------------------ --------------------------------------
  Event Time               ECG 对应的生理时间
  Availability Time        Evidence 何时可以被系统使用
  Rule Evaluation Time     Rule Engine 实际执行评估的时间
  Repository Commit Time   Rule Decision 写入 Repository 的时间
  Knowledge Cutoff         本次评估允许看到的知识时间上限
  Event-time Watermark     上游已处理到的生理时间进度
  Replay Clock             离线回放当前模拟时间

不能用 Rule Evaluation Time 替代 Event Time。

## 19.1 As-of Evaluation

给定 Knowledge Cutoff = T：

-   只读取 Availability Time 不晚于 T 的 PatientStateSnapshot /
    Evidence；
-   只读取 T 时刻可见的 EventEpisode Version；
-   只读取 T 时刻有效的 Rule Set / Rule Definition；
-   不读取 T 之后产生的 Event Lifecycle Transition；
-   不读取测试集 Ground Truth；
-   记录实际 Snapshot ID、Episode Version、Rule Version；
-   输出 `recorded_as_of` 或 `reconstructed_as_of`。

## 19.2 Late Evidence Re-evaluation

当迟到 Candidate、Quality Correction、StreamGap 或 Event Reconciliation
改变过去的 Event / Patient State 时：

1.  Repository 写入新 Evidence / Event Version；
2.  Outbox 通知 Rule Engine；
3.  Rule Engine 找到受影响的 Rule / Trigger；
4.  使用新的 Knowledge Cutoff 重建 Context；
5.  重评原 Rule；
6.  保留旧 RuleEvaluation；
7.  如果原 Trigger 不再成立，追加 Trigger Retraction；
8.  如果新规则条件成立，创建新 Trigger 或 Revision；
9.  检查未执行 ActionProposal 是否需要取消；
10. 已执行任务和已发出告警不能静默删除。

## 19.3 Recorded As-of 与 Reconstructed As-of

-   `recorded_as_of`：系统当时真实记录的规则结果；
-   `reconstructed_as_of`：使用指定 Knowledge Cutoff
    重新构建的历史规则结果。

二者必须明确标记，不能把重建结果冒充为当时系统真实输出。

## 19.4 Replay Determinism

相同 Evidence、PatientStateSnapshot Version、EventEpisode Version、Rule
Definition Version、Rule Set Version、Knowledge Cutoff 和 Replay
Clock，必须得到相同 RuleEvaluation、Trigger Key 和 ActionProposal 内容。

允许审计执行 ID 不同，但语义内容和幂等键必须一致。

------------------------------------------------------------------------

# 第二十部分：V1 Rule Profile 示例

## 20. Rule Set 示例

以下为结构示例。任何 `<required>`
都必须在正式运行前填入验证后的配置值；保留占位符的规则必须禁用。

``` yaml
rule_set:
  rule_set_id: "iridia_af_v1_rule_set"
  version: "1.0"

  scope:
    primary: "monitoring_context"
    event_type: "atrial_fibrillation"

  execution:
    deterministic_only: true
    allow_llm_review: true
    llm_mandatory: false

  global_safety:
    runtime_ground_truth_access: false
    allow_direct_tool_execution: false
    allow_direct_treatment_action: false
    real_notification_enabled: false
    unknown_blocks_clinical_action: true

  rules:
    - rule_id: "RE_EVT_001"
      version: "1.0"
      enabled: true

    - rule_id: "RE_EVT_002"
      version: "1.0"
      enabled: true

    - rule_id: "RE_EVT_003"
      version: "1.0"
      enabled: true

    - rule_id: "RE_EVT_004"
      version: "1.0"
      enabled: true

    - rule_id: "RE_TMP_001"
      version: "1.0"
      enabled: false
      reason: "Awaiting validation of recurrence window and threshold"

    - rule_id: "RE_TMP_003"
      version: "1.0"
      enabled: false
      reason: "Baseline and trend validation not completed"

    - rule_id: "RE_DQ_001"
      version: "1.0"
      enabled: false
      reason: "Awaiting validation of the data-gap timeout"

    - rule_id: "RE_DQ_002"
      version: "1.0"
      enabled: false
      reason: "Quality repetition threshold not yet calibrated"
```

## 20.1 Rule Definition 示例：Event Activated

``` yaml
rule:
  rule_id: "RE_EVT_001"
  rule_version: "1.0"

  name: "AF Episode Activated"
  enabled: true

  trigger_types:
    - "event_lifecycle"

  applicability:
    scope_type: "monitoring_context"
    event_type: "atrial_fibrillation"

  conditions:
    all:
      - field: "event.event_status"
        operator: "eq"
        value: "active"

      - field: "event.aggregation_status"
        operator: "in"
        value: ["open", "stable"]

      # Derived by RuleContext from current Candidate / Assessment references;
      # this is not a new persisted EventEpisode field.
      - field: "event.has_effective_support"
        operator: "eq"
        value: true

  evidence_policy:
    require_event_version: true
    require_candidate_refs: true
    require_assessment_refs: true
    require_quality_gate: true
    require_compatible_detection_profile: true

  decision:
    code: "request_event_review"

  action:
    proposal_type: "create_agent_task"
    task_intent: "review_af_episode"

  alert:
    enabled: false

  deduplication:
    subject_type: "event_episode"
    key_fields:
      - "rule_id"
      - "event_id"
      - "rule_version"

  safety:
    allow_direct_tool_execution: false
    allow_treatment_recommendation: false
    requires_human_approval_for_clinical_action: true
```

## 20.2 Rule Definition 示例：Data Gap

``` yaml
rule:
  rule_id: "RE_DQ_001"
  rule_version: "1.0"

  name: "Monitoring Data Gap"
  enabled: true

  trigger_types:
    - "data_quality_changed"
    - "workflow_changed"
    - "temporal_tick"

  applicability:
    scope_type: "monitoring_context"

  conditions:
    all:
      - field: "monitoring.status"
        operator: "eq"
        value: "active"

      - field: "gap.duration_seconds"
        operator: "gte"
        value: "<validated_timeout>"

  decision:
    code: "request_data_quality_review"

  action:
    proposal_type: "request_data_quality_review"
    task_intent: "investigate_data_gap"

  alert:
    enabled: false

  safety:
    interpret_gap_as_negative_ecg: false
    interpret_gap_as_af_termination: false
```

------------------------------------------------------------------------

# 第二十一部分：Evaluation 与实验设计

## 21. Evaluation 目标

Rule Engine Evaluation 不只验证代码有没有执行，还要回答：

1.  应触发的规则是否触发；
2.  不应触发的规则是否被正确抑制；
3.  Trigger 是否重复；
4.  触发是否及时；
5.  证据不足时是否正确返回 Unknown；
6.  迟到证据是否能正确修订 Trigger；
7.  多规则冲突是否按策略解决；
8.  ActionProposal 是否可被 Planner 正确接收；
9.  是否出现不合理的 Alert Request；
10. 相同输入是否得到确定性结果。

## 21.1 Evaluation 数据隔离

Runtime Rule Engine 不得读取 Ground Truth。

Evaluation Pipeline 可以在 Replay 完成后读取专家标注，评价 AF Event
Detection / Aggregation 的正确性、规则触发是否对应参考事件、Recurrence
统计是否与参考 Episode 对齐以及触发延迟。

数据划分必须按 Patient / Record
级别进行，不能让同一记录的重叠窗口跨训练、验证和测试集合。

阈值只在训练 / 验证数据上确定，最终测试集用于冻结规则后的独立评估。

## 21.2 Rule-level 指标

  Metric                      定义
  --------------------------- -------------------------------------------
  Rule Precision              命中 Trigger 中被参考条件支持的比例
  Rule Recall / Sensitivity   参考应触发情况中成功触发的比例
  False Trigger Rate          单位有效监测时间内错误 Trigger 数量
  Missed Trigger Rate         应触发但未触发的比例
  Trigger Delay               参考触发时点至系统 Trigger 可用时点的延迟
  Duplicate Trigger Rate      重复语义 Trigger 的比例
  Unknown Rate                规则评估返回 Unknown 的比例
  Evaluation Error Rate       规则执行错误的比例
  Suppression Accuracy        被抑制的规则是否符合 Conflict Policy
  Retraction Accuracy         迟到证据后 Trigger 修订是否正确
  Replay Determinism          相同输入重放得到一致结果的比例

## 21.3 Action-level 指标

  Metric                      定义
  --------------------------- -------------------------------------------
  Proposal Validity           Proposal 是否具备充分 Evidence 和明确目标
  Planner Acceptance Rate     Planner 接受 Proposal 的比例
  Proposal Duplication Rate   重复 Proposal 比例
  Task Completion Rate        由 Proposal 创建的任务完成比例
  Task Failure Rate           任务执行失败比例
  Human Review Rate           需要人工复核的 Proposal 比例
  Unsupported Action Rate     缺少证据或超出权限的 Action 数量

## 21.4 Alert-level 指标

V1 只评价内部模拟告警：

-   Alert Request 数量；
-   重复 Alert Request Rate；
-   Alert 与 Trigger 的 Evidence Traceability；
-   Alert Request Retraction Accuracy；
-   Alert Lifecycle 状态一致性；
-   每有效监测小时内部告警数量。

V1 不声称已经评价真实临床告警的患者结局或临床获益。

## 21.5 关键消融实验

  Variant   机制
  --------- -------------------------------------------------
  R0        仅 Event Lifecycle Trigger，不执行规则
  R1        仅单条件 Event-based Rules
  R2        加入 Temporal / Recurrence Rules
  R3        加入 Evidence Eligibility / Quality Gate
  R4        加入三值逻辑与 Unknown Handling
  R5        加入 Deduplication / Cooldown
  R6        加入 Conflict Resolution
  R7        加入 Late Evidence Re-evaluation
  R8        完整 Rule Engine
  R9        完整 Rule Engine + LLM Judge Gate（仅复杂样例）

比较 False Trigger Rate、Missed Trigger Rate、Trigger Delay、Unknown
Rate、Duplicate Trigger Rate、Reconciliation Accuracy、Proposal
Validity、Replay Determinism 和 Runtime Cost。

------------------------------------------------------------------------

# 第二十二部分：测试与验收

## 22. 单元测试

### 22.1 Rule Definition / Profile

-   [ ] Rule ID 稳定；
-   [ ] Rule Version 不可覆盖；
-   [ ] Rule Set Version 固定；
-   [ ] 未知 Operator 被拒绝；
-   [ ] 字段不存在时规则加载失败；
-   [ ] 数值单位不一致时规则加载失败；
-   [ ] 禁用规则不执行；
-   [ ] `<required>` 占位符未填入时规则不能启用；
-   [ ] 运行中切换 Profile 必须产生新版本。

### 22.2 Condition / Tri-state

-   [ ] True / False / Unknown 正确；
-   [ ] `NOT Unknown = Unknown`；
-   [ ] AND / OR 三值逻辑正确；
-   [ ] Missing 不被解释为 False；
-   [ ] Failed 不被解释为 Not Matched；
-   [ ] Indeterminate 不被解释为 Negative；
-   [ ] Not Evaluable 不被解释为 Negative；
-   [ ] 质量不合格时 Evidence Gate 阻止不合格判断；
-   [ ] 证据冲突被保留；
-   [ ] 所有条件结果有 Evidence Reference 或 Unknown Reason。

### 22.3 Temporal

-   [ ] `within` 时间窗口边界正确；
-   [ ] `persist_for` 处理缺失和 Gap；
-   [ ] `count_distinct` 按 Event ID 去重；
-   [ ] Episode Version 不重复计数；
-   [ ] Superseded / Retracted 排除规则正确；
-   [ ] `duration_union` 重叠区间不重复累计；
-   [ ] 不同 Time Domain 不允许直接比较；
-   [ ] Watermark 不被当作临床证据；
-   [ ] Allowed Lateness 未满足时输出 Pending / Unknown。

### 22.4 Trigger / Deduplication

-   [ ] 同一 Outbox Event 重复投递不重复评估；
-   [ ] 相同 Rule / Scope / Subject 产生相同 Dedup Key；
-   [ ] 多个 Window 命中同一 Trigger 不创建多个 Trigger；
-   [ ] Cooldown 不阻止 Evidence 记录；
-   [ ] 新 Event ID 可创建新的 Trigger；
-   [ ] 已 Resolved Trigger 的新一轮有效事件可重新触发；
-   [ ] Trigger Retraction 保留历史；
-   [ ] Trigger Expiration 不自动表示事件消失。

### 22.5 ActionProposal / Alert

-   [ ] Proposal 具有明确 Objective；
-   [ ] Proposal 包含 Evidence References；
-   [ ] Proposal 包含禁止动作；
-   [ ] Planner 可以幂等接收；
-   [ ] Planner 拒绝 Proposal 时保留记录；
-   [ ] Proposal 过期可以取消；
-   [ ] AlertRequest 与 Trigger 分离；
-   [ ] Event Closed 不自动 Resolve Alert；
-   [ ] Event Retracted 不自动删除 Alert；
-   [ ] V1 不发送真实临床通知；
-   [ ] Rule Engine 不直接调用工具。

## 23. 集成测试场景

### Test 1：AF Episode Activated

输入：

``` text
Event E1
event_status = active
aggregation_status = open
valid Candidate / Assessment refs exist
```

预期：

-   `RE_EVT_001` matched；
-   生成 RuleEvaluation；
-   生成一个 TriggerInstance；
-   生成一个 `review_af_episode` ActionProposal；
-   默认不生成 AlertRequest；
-   Outbox 与 Rule Decision 同一事务提交。

### Test 2：重复 Event Lifecycle Outbox

同一个 `event.lifecycle.transitioned` 投递两次。

预期：不重复创建 Trigger / Proposal；Evaluation 按 Idempotency 规则返回
already_exists；下游只接收一个语义相同的 Proposal。

### Test 3：Episode Interrupted

输入：

``` text
E1 event_status = interrupted
StreamGap G1 exists
MonitoringContext = active
```

预期：

-   `RE_EVT_002` matched；
-   生成 Data Quality Proposal；
-   不生成 AF Negative；
-   不生成 AF Termination；
-   不将 Interrupted 自动解释为 Closed。

### Test 4：Gap 不足等待时间

输入 Gap Duration 小于配置 Timeout。

预期：规则不命中或 Unknown（由 Rule Definition
语义确定）；不产生恢复任务；保留 Gap 证据；不影响 AF 阴性判断。

### Test 5：AF Recurrence 达到配置条件

输入多个不同有效 Event ID，均处于配置 Lookback 内。

预期：按 Event ID 去重；Scope 一致；Coverage 满足配置；Watermark
满足迟到条件；`RE_TMP_001` matched；产生 `review_af_recurrence`
Proposal；不直接生成临床风险等级。

### Test 6：AF Recurrence 证据不足

输入部分覆盖或缺少一个必需 Episode Version。

预期：RuleEvaluation = Unknown；不生成确定性 Recurrence Trigger；记录
Unknown Reason；可按规则生成 Data Quality / Review Proposal。

### Test 7：同一 Episode 多个 Version

输入 E1 Version 1、2、3。

预期：Recurrence 只计一个 Event ID，不把三个 Version 计为三个 Episode。

### Test 8：Episode Merge

输入 E1 + E2 -\> Survivor E1，E2 标记 Superseded。

预期：当前 Episode Count 只计有效 Survivor；Recurrence
不重复计数；受影响 Trigger 重新评估；保留旧 Evaluation / Trigger 历史。

### Test 9：Episode Split

输入 E1 -\> E1 + E2。

预期：读取 Aggregator 当前有效 Episode IDs；按当前身份重新计算
Recurrence；不机械复制旧 Trigger；追加 Reconciliation Record。

### Test 10：Episode Retracted

输入 E1 `event_status = retracted`。

预期：依赖 E1 的 Trigger 被重新评估；不再满足规则时追加 Trigger
Retraction；未执行 Proposal 可以取消；已执行动作不删除；Alert Lifecycle
独立决定 Alert 更新。

### Test 11：Episode Reopened

输入 E1 Closed -\> Active，同一 Event ID，迟到 Candidate 已被 Aggregator
/ Lifecycle 确认。

预期：重新读取 E1 最新 Version；重评依赖 E1 的 Rule；需要时创建新
Proposal Revision；旧 Trigger / Evaluation 保留；不创建虚假新 Event ID。

### Test 12：低质量 ECG

输入 QualityAssessment = Unusable，DetectionAssessment = Not Evaluable。

预期：生理异常规则不把它解释为 Not AF；Data Quality Rule
可以命中；可能产生 `investigate_signal_quality` Proposal；AF Recurrence
的 Coverage 按规则变为 Unknown / 不足。

### Test 13：Missing Assessment

输入 Expected Window W2，但尚无 DetectionAssessment。

预期：等待期限内不生成 Negative；超时后可以触发 Processing / Data
Quality Workflow；不产生 AF Termination。

### Test 14：State Snapshot 更新

输入 PatientStateSnapshot Version 10 -\> 11，Trend / Coverage /
EventSummary 发生变化。

预期：State-driven Rule 被唤醒；只评估依赖变化字段的规则；读取 Snapshot
Version 11；记录 Source Change Sequence。

### Test 15：Unknown 三值逻辑

输入 A = True、B = Unknown、Rule = A AND B。

预期：RuleEvaluation = Unknown；不执行确定性 Action；记录 B 的 Unknown
Reason。

### Test 16：多规则冲突

输入 Rule A Priority P1、Rule B Priority P2，属于同一 Conflict
Group，Policy = highest_priority_wins。

预期：两条 RuleEvaluation 均保留；Rule A 按配置命中；Rule B 标记
Suppressed；记录 `suppressed_by = Rule A`；不重复创建相同 Proposal。

### Test 17：不同规则可并行

输入 AF Episode Active，且另一个受影响区间存在 StreamGap。

预期：Event Review Rule 与 Data Quality Rule
可以并行命中；不因一个规则命中而抹掉另一类证据；Proposal 可分别创建。

### Test 18：Cooldown

输入同一 Event E1 在 Cooldown 内反复触发同一规则。

预期：Evaluation 继续记录；Trigger 保持同一身份；不重复创建 Proposal /
AlertRequest；新的 Escalation Condition 按单独规则处理。

### Test 19：Late Evidence 改变 Recurrence 结果

输入历史窗口原有 2 个 Episode，迟到 Evidence / Reconciliation 增加第 3
个有效 Episode。

预期：重建历史时间窗口；使用新的 Knowledge Cutoff；产生新的
RuleEvaluation；旧 Evaluation 不覆盖；满足规则时产生新 Trigger 或
Revision；标记 Reconstructed / Late Evidence 来源。

### Test 20：Late Evidence 使原 Trigger 失效

输入原 Trigger 基于 E1 + E2，迟到 Reconciliation 将 E1 与 E2 Merge
为一个 Episode。

预期：当前有效 Episode Count 从 2 变为 1；重评 Recurrence；原 Trigger
不再成立时追加 Retraction；未执行 Proposal 可取消；历史记录保留。

### Test 21：Rule Version 变化

输入 Rule R1 Version 1.0 Active，随后部署 Version 1.1。

预期：新 Evaluation 使用 1.1；旧 Evaluation 继续引用
1.0；不静默重写历史结果；Replay 可以指定版本。

### Test 22：Planner 不可用

输入 Rule Matched，ActionProposal 已持久化，但 Planner 暂不可用。

预期：Proposal 仍持久化；Outbox 保留待投递状态；后续可以重试；不重复创建
Proposal；Rule Evaluation 不回滚。

### Test 23：LLM Judge Gate 不可用

输入 Rule Evaluation = Unknown / Conflict，LLM Service 不可用。

预期：保留 Unknown / Conflict；不退化为确定性命中；可转 Human Review
或等待；不影响核心 Rule Engine 运行。

### Test 24：Alert 与 Event 生命周期独立

输入 E1 = Closed，Alert A1 = Active。

预期：Event Closed 不自动 Resolve A1；AlertSummary 仍反映 A1 状态；Event
与 Alert 分别保留 Version。

### Test 25：As-of Evaluation

输入 Candidate Event Time = 10:00，Availability Time = 10:05。

-   Knowledge Cutoff A = 10:03：Candidate 不可见；
-   Knowledge Cutoff B = 10:06：Candidate 可见。

预期：两次 Evaluation 可分别重建，不发生未来证据泄漏。

### Test 26：Outbox 重复投递

同一 Rule Outbox Event 投递两次。

预期：Planner 只接收一次语义相同 Proposal；Alert Lifecycle 只处理一次
AlertRequest；消费者使用 Outbox ID / Idempotency Key 幂等。

### Test 27：Ground Truth 隔离

输入 Runtime Repository 有 EventEpisode / PatientState，Evaluation Store
有专家 AF Annotation。

预期：Rule Engine Runtime 不读取 Annotation；Evaluation Pipeline 在
Replay 完成后做匹配；不发生 Ground Truth Leakage。

## 24. End-to-end Replay 验收

至少选择一条经过数据审计的 IRIDIA-AF 记录，完成：

``` text
IRIDIA-AF
    |
    v
Dataset Adapter
    |
    v
Signal Window & Streaming
    |
    v
ECG Processing Pipeline
    |
    v
Event Detection
    |
    v
Event Aggregator
    |
    v
Event Lifecycle
    |
    +--> EventEpisode Version
    |
    v
Health State Tracker
    |
    +--> PatientStateSnapshot
    |
    v
Rule Engine
    |
    +--> RuleEvaluation
    +--> TriggerInstance
    +--> ActionProposal
    +--> AlertRequest (optional)
    |
    v
State Repository / Outbox
    |
    +--> Planner receives Proposal
    +--> Alert Lifecycle receives Request
```

验收要求：

-   [ ] 所有输入均来自已提交 Repository 对象；
-   [ ] RuleEvaluation 有 Rule ID / Version；
-   [ ] RuleSet Version 固定；
-   [ ] Rule Context 有 Knowledge Cutoff；
-   [ ] EventEpisode Version 可追溯；
-   [ ] PatientStateSnapshot Version 可追溯；
-   [ ] Condition AST 经过类型检查；
-   [ ] True / False / Unknown 语义正确；
-   [ ] Missing / Gap / Unusable 不被解释为 Negative；
-   [ ] 重叠窗口不重复累计；
-   [ ] Event Version 不重复计数；
-   [ ] Merge / Split 后规则重新评估；
-   [ ] Deduplication 正常；
-   [ ] Cooldown 不丢失 Evidence；
-   [ ] Conflict Policy 确定；
-   [ ] Trigger Lifecycle 独立；
-   [ ] ActionProposal 与 Planner 接口可联调；
-   [ ] AlertRequest 与 Alert Lifecycle 接口可联调；
-   [ ] V1 不直接调用临床工具；
-   [ ] V1 不发送真实通知；
-   [ ] LLM 不进入常规规则必经路径；
-   [ ] Late Evidence 可以重评 Trigger；
-   [ ] Trigger Retraction 保留历史；
-   [ ] Outbox 原子提交；
-   [ ] 消费者幂等；
-   [ ] As-of Replay 无未来信息泄漏；
-   [ ] Ground Truth 不进入 Runtime；
-   [ ] 相同输入与 Profile 重放结果确定。

------------------------------------------------------------------------

# 第二十三部分：V1 实施顺序

## 25. Step 1：固定 Rule Domain Schema

完成：

-   `RuleDefinition`
-   `RuleSet`
-   `RuleEvaluationTrigger`
-   `RuleContext`
-   `ConditionResult`
-   `RuleEvaluation`
-   `TriggerInstance`
-   `ActionProposal`
-   `AlertRequest`
-   `RuleOutboxEvent`

完成 Pydantic / Dataclass Schema Validation。

## 25.1 Step 2：实现 Rule Registry / Profile Loader

完成 Rule Definition 版本管理、Rule Set 版本管理、生效时间解析、Scope /
Event Type 适用性、Rule Schema Validation、未知 Operator 拒绝、Disabled
Rule 跳过和 Rule Set 固定版本。

## 25.2 Step 3：实现 Trigger Consumer

完成 Event Lifecycle Outbox Consumer、State Snapshot Outbox
Consumer、Quality / Gap Consumer、Replay Clock、Manual
Replay、消费幂等和 Trigger Job / Checkpoint。

## 25.3 Step 4：实现 Context Resolver

完成 MonitoringContext Scope、PatientStateSnapshot 读取、EventEpisode
Version 读取、Quality / Gap 查询、Knowledge Cutoff、Profile
Version、Evidence Provenance 和 As-of Context。

## 25.4 Step 5：实现 Condition Evaluator

先实现：

-   eq / ne；
-   gt / gte / lt / lte；
-   in / not_in；
-   and / or / not；
-   exists；
-   is_unknown；
-   event_status_in；
-   quality_eligible。

再实现：

-   count_distinct；
-   duration_union；
-   within；
-   persist_for；
-   trend_compare。

## 25.5 Step 6：实现 Evidence Eligibility Gate

完成 Quality Gate、Detection Profile Compatibility、Event Status
Eligibility、Aggregation Status Eligibility、Gap / Missing /
Failed、Coverage、Watermark 和 Evidence Conflict。

## 25.6 Step 7：实现 Rule Evaluation / Trigger

完成 Rule Evaluation、Trigger Deduplication、Trigger
Lifecycle、Cooldown、Expiration、Retraction 和 Conflict Resolution。

## 25.7 Step 8：实现 ActionProposal / AlertRequest

完成 Action Proposal Builder、Planner Contract、Alert Request
Builder、Alert Lifecycle Contract、Human Approval Metadata 和 Prohibited
Action Guard。

## 25.8 Step 9：实现 Repository / Outbox

完成 RuleEvaluation Append、Trigger Version、ActionProposal
Version、AlertRequest、Transactional Outbox、Optimistic
Concurrency、Idempotency 和 Recovery。

## 25.9 Step 10：实现 V1 Rule Set

优先：

1.  Event Activated；
2.  Event Interrupted；
3.  Event Reopened；
4.  Event Retracted；
5.  Event Closed / Censored；
6.  StreamGap；
7.  Repeated Unusable Signal；
8.  AF Recurrence（参数验证后）。

Trend Change 和 Cumulative Support 规则先保留接口，不在缺少验证时启用。

## 25.10 Step 11：Planner / Alert 联调

完成 Proposal 被 Planner 接收、Proposal 幂等、Planner 接受 / 拒绝、Task
ID 回写、AlertRequest 被 Alert Lifecycle 接收、AlertRecord Version
产生、PatientState AlertSummary 更新。

## 25.11 Step 12：Evaluation / Replay

完成 Rule Precision / Recall、False Trigger Rate、Trigger
Delay、Duplicate Trigger Rate、Unknown Rate、Retraction
Accuracy、Proposal Validity 和 Replay Determinism。

------------------------------------------------------------------------

# 第二十四部分：V1 暂不实现的功能

  暂不实现                        原因
  ------------------------------- -------------------------------------------
  任意 Python 规则表达式          不安全且难以版本化、复现
  LLM 直接判断所有规则            非确定性、成本高、难以审计
  LLM 直接修改 Patient State      越过事实源和职责边界
  LLM 直接修改 Event Lifecycle    越过 Lifecycle 权限
  Rule Engine 直接调用 ECG 工具   工具调用属于 Planner / Executor
  Rule Engine 直接执行临床动作    超出当前 V1 安全边界
  自动调整药物或治疗方案          缺少临床数据、授权和验证
  自动临床风险分层                缺少验证后的临床模型与阈值
  真实患者 / 医护人员通知         V1 只做内部模拟
  未验证 AF Burden 阈值           Episode Boundary / Denominator 未充分验证
  未验证趋势显著性                Baseline / Trend 尚需独立评估
  多模态 Compound Rules           当前没有对应 Runtime 数据
  跨患者人群风险模型              V1 主要是单监测上下文验证
  分布式规则执行集群              V1 Offline Replay 不需要
  复杂规则编排语言                先使用受限 Typed Condition AST
  自动消除所有冲突                证据冲突应保留并显式暴露

------------------------------------------------------------------------

# 第二十五部分：待确认事项

  -----------------------------------------------------------------------
  待确认事项              当前建议                确认方式
  ----------------------- ----------------------- -----------------------
  Rule Definition Schema  本文档 Typed AST        Schema / Unit Test

  Rule Set 生效策略       Replay Run 固定版本     Replay Test

  Event Activated         创建内部 Review         Planner 联调
  是否创建 Proposal       Proposal                

  Event Activated         默认不创建              Alert Policy 验证
  是否创建 Alert                                  

  Interrupted 是否创建    建议创建                Gap Replay
  Data Quality Proposal                           

  AF Recurrence 统计对象  当前有效 Event ID       Aggregator 联调

  AF Recurrence Lookback  不预设                  Validation Set

  AF Recurrence Minimum   不预设                  Validation Set
  Count                                           

  Recurrence 纳入哪些     Profile 配置            Event-level Evaluation
  Event Status                                    

  Cumulative Support      默认 Disabled           Boundary Method 验证

  Trend Change            默认 Disabled           Baseline / Trend
                                                  Evaluation

  `usable_with_caution`   Rule Profile 配置       Quality-stratified
  资格                                            Evaluation

  Missing Assessment      不预设                  Pipeline Latency Audit
  Timeout                                         

  Allowed Lateness        Replay Profile 配置     Late Data Experiment

  Conflict Group Policy   确定性优先级            Rule Conflict Tests

  Cooldown                规则级配置              Duplicate Trigger
                                                  Experiment

  Trigger Expiration      规则级配置              Workflow Test

  LLM Review 条件         非必经路径              Judge Gate Evaluation

  Alert Lifecycle         独立状态机              Alert Design /
                                                  Repository 联调

  Planner Task Schema     本文件只定义 Proposal   第三阶段设计
                          Contract                

  Real Notification       V1 禁止                 后续安全与临床审批
  -----------------------------------------------------------------------

------------------------------------------------------------------------

# 第二十六部分：与已有文档的对齐

## 26.1 与 Patient State Schema 对齐

沿用：

-   Patient-level / MonitoringContext-level Scope；
-   PatientStateSnapshot；
-   CurrentSignalState；
-   CurrentPhysiologicalState；
-   EventSummary；
-   AlertSummary；
-   DataCoverageSummary；
-   UnresolvedItem；
-   Event / Alert 分离；
-   Event Time / Availability Time；
-   Ground Truth Runtime 隔离。

Rule Engine 只读取 Snapshot，不直接修改 Snapshot。

## 26.2 与 State Repository 对齐

沿用：

-   SQLite；
-   Evidence Envelope；
-   Event Episode Heads / Versions；
-   PatientStateSnapshot；
-   State Head；
-   `change_seq`；
-   Transactional Outbox；
-   Idempotency；
-   As-of Query；
-   Optimistic Concurrency。

Rule Domain 数据应扩展现有 Repository，不另建事实数据库。

## 26.3 与 Health State Tracker 对齐

Tracker 已明确：

-   输入对象包括 EventEpisode Version、AlertRecord
    Version、QualityAssessment；
-   Tracker 负责更新 EventSummary / AlertSummary；
-   Rule Engine 消费 PatientState / Event，输出 Trigger Decision / Alert
    Request；
-   Tracker 不负责告警触发规则；
-   Rule Engine 不直接修改 PatientStateSnapshot。

Rule Engine 生成 AlertRequest 后，由 Alert Lifecycle 生成 AlertRecord
Version，再由 Tracker 更新 AlertSummary。

## 26.4 与 Event Aggregator 对齐

Aggregator 负责 Candidate Membership、Candidate Support
Intervals、Episode Envelope、Internal Gaps、Negative / Unknown
Evidence、Merge / Split、Aggregation Status 和 Episode Version。

Rule Engine 不重新执行 Candidate Aggregation，不自行 Merge / Split
Event。

## 26.5 与 Event Lifecycle 对齐

Lifecycle 负责：

-   `candidate / active / interrupted / closed / censored / retracted`；
-   Activation / Termination；
-   Interruption / Censoring；
-   Reopen / Retraction；
-   Lifecycle Version；
-   Lifecycle Outbox。

Rule Engine 订阅 Lifecycle Outbox，但每次决策仍应读取已提交的最新有效
EventEpisode Version。

Event Closed 不等于 Alert Resolved。

## 26.6 与 Agent Core 对齐

Rule Engine 输出 ActionProposal，不提前替代：

-   Task Schema；
-   Planner；
-   Tool Registry；
-   Executor；
-   Evidence Aggregator；
-   Verifier；
-   Replanner。

后续 Agent Core 文档应定义 Proposal 如何转换为 Task，以及 Task
执行结果如何回写 Trigger / Alert Workflow。

------------------------------------------------------------------------

# 第二十七部分：最终设计结论

ECG Agent V1 的 Rule Engine 采用：

**Committed Patient State / Event Version → Trigger Adapter → Context
Resolver → Rule Registry → Evidence Eligibility Gate → Condition /
Temporal Evaluator → Conflict Resolver → Deduplication → RuleEvaluation
→ TriggerInstance → ActionProposal / AlertRequest → Repository Outbox →
Planner / Alert Lifecycle**

必须遵守以下原则：

1.  Rule Engine 是确定性、配置驱动、可审计的规则评估层。
2.  Rule Engine 不等于 Planner，不负责完整任务规划。
3.  Rule Engine 不等于 Executor，不直接调用工具。
4.  Rule Engine 读取已提交的 PatientStateSnapshot 和 EventEpisode
    Version。
5.  PatientStateSnapshot 是状态摘要，不取代具体 EventEpisode Version。
6.  Event Lifecycle、Trigger Lifecycle、Alert Lifecycle 必须分离。
7.  RuleEvaluation、TriggerInstance、ActionProposal、AlertRequest
    是不同对象。
8.  规则使用 Rule Definition Version 和 Rule Set Version。
9.  规则条件使用受限 Typed Condition AST，不允许任意 `eval()`。
10. 条件结果使用 True / False / Unknown 三值逻辑。
11. Missing、Gap、Unusable、Failed、Indeterminate 和 Not Evaluable
    不得被解释为 Negative。
12. Event `stable` 不等于 Event `closed`。
13. Event `interrupted` / `censored` 不等于 Event 终止。
14. Retracted / Superseded Episode 不参与当前有效 Episode 计数。
15. Overlapping Windows 按区间并集去重。
16. Episode Version 不得被当成多个独立 Episode。
17. Watermark 只处理时间稳定性，不代表临床证据。
18. Recurrence Rule 必须明确 Event ID、状态纳入范围和时间窗口。
19. 未验证 Episode Boundary 不得把 Candidate Support Duration 称为临床
    AF Duration。
20. 未验证 AF Burden 不得用作临床风险阈值。
21. Rule Priority 不等于 Clinical Urgency。
22. Evidence Confidence 不等于 Alert Severity。
23. Rule 命中不必然产生 Alert。
24. ActionProposal 交给 Planner；Planner 负责 Task / Plan。
25. AlertRequest 交给 Alert Lifecycle；Alert Lifecycle 管理
    AlertRecord。
26. Event Closed 不自动 Resolve Alert。
27. Trigger Deduplication 不得阻止新 Evidence 被记录。
28. Cooldown 不得丢失后续 Evidence。
29. Late Evidence 必须重评受影响 Rule / Trigger。
30. Trigger Retraction 不得删除历史记录。
31. LLM Judge Gate 不进入常规规则必经路径。
32. LLM 不得直接修改事实源或执行治疗动作。
33. V1 不发送真实临床通知。
34. Runtime 不读取 Ground Truth。
35. 相同输入、Profile 和 Knowledge Cutoff 必须得到确定性规则结果。

**本模块最终目标：** 将持续变化的 ECG Event 和 Patient State
转化为明确、可审计、可去重、可追溯的 Trigger 与 Action Proposal，使 ECG
Agent
能够在长程监测过程中识别"什么时候需要继续观察、什么时候需要进一步检查、什么时候需要复核、什么时候需要处理数据质量问题"，并把这些决策可靠地交给通用
Agent Core 执行。

------------------------------------------------------------------------

# 参考设计依据

本文档与以下 ECG Agent V1 设计文档保持接口对齐：

1.  `V1_Patient_State_Schema_Design.md`：PatientStateSnapshot、EventSummary
    / AlertSummary、DataCoverageSummary、UnresolvedItem、Event 与 Alert
    分离、Event Time / Availability Time。
2.  `V1_State_Repository_Design.md`：SQLite、Evidence Envelope、Event
    Episode Version、Snapshot Version、`change_seq`、Transactional
    Outbox、Idempotency、As-of Query。
3.  `V1_Health_State_Tracker_Design.md`：Event / Alert
    Projector、PatientStateSnapshot、State Update Trigger、Rule Engine
    输入输出边界、AlertSummary 更新流程。
4.  `V1_Event_Aggregator_Design.md`：EventEpisode、Candidate
    Membership、Aggregation Status、Merge / Split、Watermark、Late
    Evidence Reconciliation。
5.  `V1_Event_Lifecycle_Design.md`：Lifecycle Status、Activation /
    Termination、Interrupted / Censored、Reopen / Retraction、Lifecycle
    Outbox、Event Closed 与 Alert Resolved 分离。
6.  `V1_Signal_Window_and_Streaming_Design.md`：10 秒窗口、5
    秒步长、左闭右开区间、StreamGap、Event Time / Availability
    Time、Replay Cursor。
7.  `V1_ECG_Processing_Pipeline_Design.md`：QualityAssessment、Processing
    Status、单导联处理、不可用信号与处理失败区分。

## 设计状态说明

本文档是 Rule Engine 的 V1
工程设计基线，不代表所有规则阈值已经获得临床验证。

以下参数必须通过数据审计、Validation Set、Event-level Evaluation 和
Replay 实验确定：

-   AF Recurrence Lookback Window；
-   Recurrence Minimum Event Count；
-   Recurrence Eligible Event Status；
-   Quality Repetition Threshold；
-   Missing Assessment Timeout；
-   Allowed Lateness；
-   Cooldown；
-   Trigger Expiration；
-   Trend Change Threshold；
-   Cumulative Support Policy；
-   Alert Priority / Clinical Urgency 映射。

任何未填入验证参数的规则必须保持
Disabled，不得带占位符进入正式运行配置。

**文档状态：V1.0 工程设计基线，待与 State Repository、Event
Lifecycle、Health State Tracker、Alert Lifecycle 和 Planner 联调。**

**下一步建议：** 进入第三阶段 Agent Core 设计，优先定义 `Task Schema` 与
`Planner`，明确 Rule Engine 产生的 ActionProposal 如何转化为可执行
Task，以及任务如何通过 Tool Registry、Executor、Evidence Aggregator 和
Verifier 完成闭环。
