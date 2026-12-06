# ECG Agent V1：Event Lifecycle 设计

**文件名：** `V1_Event_Lifecycle_Design.md`\
**文档版本：** V1.0\
**日期：** 2026-12-02\
**状态：** V1 工程设计基线（待与 Event Aggregator、State
Repository、Rule Engine 联调）\
**所属阶段：** 第二阶段------主动监测机制

**直接上游：** - `V1_Event_Aggregator_Design.md` -
`V1_Event_Detection_Design.md` - `V1_State_Repository_Design.md` -
`V1_Patient_State_Schema_Design.md` -
`V1_Health_State_Tracker_Design.md` -
`V1_Signal_Window_and_Streaming_Design.md` -
`V1_ECG_Processing_Pipeline_Design.md`

**下游模块：** - `V1_Rule_Engine_Design.md` -
`V1_LLM_Judge_Gate_Design.md` - `Health State Tracker` - Agent Planner /
Proactive Workflow / Reactive Query

------------------------------------------------------------------------

# 0. 文档目的与核心决策

## 0.1 文档目的

`Event Aggregator` 已经解决了：

> 哪些 EventCandidate 属于同一个 EventEpisode？Episode
> 包含哪些候选证据？候选支持区间、内部 Gap、合并和拆分关系如何保存？

但聚合出一个 Episode，并不代表系统已经知道：

-   这个 Episode 是否已经形成一个值得持续追踪的事件；
-   事件当前是否仍然有证据支持；
-   后续阴性窗口是否足以说明事件已经结束；
-   信号中断时，事件是结束了，还是只是无法继续观察；
-   监测记录结束时，事件是否已经有可观察到的终止证据；
-   已经关闭的 Episode 遇到迟到数据后是否需要重新打开；
-   Candidate 被撤回后，原 Episode 是否还成立；
-   Episode 生命周期状态变化后，Patient State 和 Rule Engine
    应如何更新。

本文档定义 **Event Lifecycle 如何管理已聚合 EventEpisode
的状态演化、终止证据、数据中断、监测删失、迟到证据修订和状态版本化**。

Event Lifecycle 负责：

1.  接收 Event Aggregator 已提交的 EventEpisode Version 和
    Reconciliation Event；
2.  读取与 Episode 有关的有效
    Candidate、DetectionAssessment、QualityAssessment、StreamGap 和
    MonitoringContext 状态；
3.  维护 Episode 的 Lifecycle Status；
4.  判断 Provisional Candidate Episode 是否满足激活条件；
5.  判断后续阴性证据是否满足终止条件；
6.  区分事件终止、数据中断和监测结束；
7.  在迟到数据或证据更正到达时重新评估状态；
8.  处理关闭事件的 Reopen；
9.  处理 Candidate 撤回和 Episode Reconciliation；
10. 追加不可覆盖的 Episode Lifecycle Version；
11. 向 Health State Tracker 和 Rule Engine 发布状态变化。

本文档定义**生命周期状态机、状态语义、激活策略、终止策略、中断策略、删失策略、迟到证据与重开、Lifecycle
Profile、状态 Schema、Repository 事务、下游接口、Evaluation
和验收测试**。

## 0.2 V1 场景约束

V1 首个验证场景仍然是：

**基于 IRIDIA-AF 长程 Holter ECG 的单导联 AF Candidate / Episode
生命周期管理与 Offline Replay。**

沿用上游设计：

-   IRIDIA-AF 为首个验证数据集；
-   V1 主路径采用一个经过数据审计的单导联；
-   Lead I 为初始候选导联，最终以数据审计结果为准；
-   SignalWindow 初始配置为 10 秒窗口、5 秒步长；
-   窗口采用左闭右开区间 `[start, end)`；
-   EventCandidate 默认使用来源 Window 的完整 Support Interval；
-   V1 首个 Event Type 为 `atrial_fibrillation`；
-   Runtime 不读取专家 AF 起止时间；
-   Ground Truth 只在独立 Evaluation Pipeline 中使用；
-   V1 以 Offline Replay 验证正常到达、乱序、迟到、重复、缺失和更正；
-   V1 不连接真实患者通知或临床工作站。

## 0.3 核心设计决策

  --------------------------------------------------------------------------------------------------------
  设计项                              V1 决策
  ----------------------------------- --------------------------------------------------------------------
  模块定位                            管理 EventEpisode 的生命周期状态

  首个 Event Type                     `atrial_fibrillation`

  主要 Scope                          MonitoringContext-level

  生命周期输入                        已提交 EventEpisode Version + 相关 Runtime Evidence

  生命周期状态                        `candidate / active / interrupted / closed / censored / retracted`

  `pending_end`                       不作为顶层 Lifecycle Status；作为 Termination Assessment 子状态

  Aggregation Status                  由 Event Aggregator 管理，与 Lifecycle Status 分离

  Clinical Certainty                  不由 Lifecycle Status 代替

  激活                                由版本化 Activation Policy 判断，不写死未经验证的阈值

  终止                                需要质量合格、检测成功、时间上位于正向支持之后的有效阴性证据

  阴性证据                            不按窗口数量简单累加；按时间区间并集和独立窗口规则评估

  数据中断                            标记 `interrupted`，不能视为事件结束

  监测结束                            无终止证据时标记 `censored`，不能冒充 `closed`

  迟到证据                            重新评估并追加新 Episode Version

  Reopen                              仅在同一 Event ID 被 Aggregator 保留且新证据改变原终止判断时发生

  Merge / Split                       由 Event Aggregator 决定身份和成员关系，Lifecycle 重新评估结果
                                      Episode

  Event ID                            稳定身份，不因普通状态转换变化

  Event Version                       每次生命周期状态或有意义的 Lifecycle Assessment 变化追加新版本

  Repository                          复用 `event_episode_heads` / `event_episode_versions`

  Outbox                              与 Episode Version 在同一事务中提交

  LLM                                 不进入常规生命周期转换必经路径

  Alert                               Event Lifecycle 不直接产生或关闭 Alert

  AF Burden                           只有经过验证的 Episode Boundary / Duration Method
                                      才可用于临床口径计算
  --------------------------------------------------------------------------------------------------------

## 0.4 Event Lifecycle 在整体架构中的位置

``` text
Signal Window & Streaming
          |
          +--> SignalWindow
          +--> StreamGap
          +--> Monitoring / Replay Status
          |
          v
ECG Processing Pipeline
          |
          +--> QualityAssessment
          +--> ECGObservation
          |
          v
Event Detection
          |
          +--> DetectionAssessment
          +--> EventCandidate
          |
          v
Event Aggregator
          |
          +--> EventEpisode
          +--> Candidate Membership
          +--> Support Intervals / Internal Gaps
          +--> Merge / Split Relations
          |
          v
State Repository
          |
          v
Event Lifecycle                         <-- 本文档
          |
          +--> Lifecycle Evidence Resolver
          +--> Activation Policy Evaluator
          +--> Termination Evidence Evaluator
          +--> Interruption / Censoring Resolver
          +--> Transition Guard
          +--> Lifecycle Version Writer
          |
          v
State Repository
          |
          +-----------------------------+
          |                             |
          v                             v
Health State Tracker               Rule Engine
          |                             |
          v                             v
PatientStateSnapshot              Alert Workflow
                                        |
                                        v
                                  LLM Judge Gate
```

## 0.5 三个必须分离的状态维度

Lifecycle
设计中最容易出现的错误，是把聚合状态、生命周期状态和临床确定性混成一个字段。

V1 必须分开：

  --------------------------------------------------------------------------------------------------
  维度              字段                   管理模块           回答的问题
  ----------------- ---------------------- ------------------ --------------------------------------
  聚合状态          `aggregation_status`   Event Aggregator   Candidate / Episode
                                                              结构是否稳定、是否需要重建？

  生命周期状态      `event_status`         Event Lifecycle    当前 Episode
                                                              处于候选、活动、中断、关闭还是删失？

  临床确定性        `clinical_certainty` / 受控临床审核流程   是否经过临床确认？
                    Review                                    
                    Record（如未来启用）                      
  --------------------------------------------------------------------------------------------------

例如：

``` text
aggregation_status = stable
event_status       = active
```

表示当前 Episode 的 Candidate 聚合结构在当前 Watermark
下暂时稳定，但事件仍处于活动状态。

``` text
aggregation_status = open
event_status       = closed
```

表示该 Episode 的生命周期已经满足关闭条件，但 Aggregator 仍可能接收迟到
Candidate 并修订其结构。

**`aggregation_status = stable` 不等于 `event_status = closed`。**

同样：

**`event_status = active` 不等于患者已经被临床确诊为 AF。**

## 0.6 与上游模块的职责边界

  -------------------------------------------------------------------------------------
  模块                    负责什么                             不负责什么
  ----------------------- ------------------------------------ ------------------------
  Event Detection         窗口级候选和 DetectionAssessment     Episode 生命周期

  Event Aggregator        Candidate Membership、Episode        激活和关闭状态机
                          边界支持、Merge / Split              

  Event Lifecycle         Episode                              Candidate 合并和拆分
                          状态、激活、终止、中断、删失、重开   

  State Repository        版本化持久化、关系、事务和 Outbox    医学判断和状态转换策略

  Health State Tracker    Event Summary / PatientStateSnapshot 重新聚合 Candidate
                                                               或决定事件关闭

  Rule Engine             根据 Episode / Patient State         改写 Event Lifecycle
                          触发规则                             

  LLM Judge Gate          受控复核和解释                       直接覆盖 Lifecycle
                                                               Status
  -------------------------------------------------------------------------------------

------------------------------------------------------------------------

# 第一部分：Lifecycle 核心概念

## 1. Event Lifecycle 的定义

Event Lifecycle 是一个针对 EventEpisode 的**证据驱动状态管理过程**。

它不重新判断某个窗口是不是 AF，也不重新组织
Candidate，而是基于已经形成的 Episode 和后续证据，判断该 Episode
在当前知识截止点下处于什么状态。

它回答：

> 这个 Episode 目前是否仍然有足够证据支持？是否已经观察到足以结束该
> Episode 的后续证据？如果无法继续观察，系统应该如何准确表达不确定性？

Lifecycle 必须具备：

-   状态定义；
-   状态转换条件；
-   转换证据；
-   转换时间；
-   转换原因；
-   Profile Version；
-   当前知识截止点；
-   历史状态；
-   迟到证据修订；
-   可重放和幂等能力。

## 2. Lifecycle Status 不等于临床诊断

Event Lifecycle 的 `event_status` 是系统对 Episode 生命周期的管理状态。

它不是：

-   医生签署的诊断；
-   临床确诊 AF；
-   患者风险等级；
-   抗凝治疗指征；
-   消融治疗指征；
-   临床干预建议。

V1 的 `active` 应解释为：

> 在当前检测策略和证据质量约束下，该 Episode
> 仍有足够的运行时证据支持其处于活动阶段。

不能把 `active` 直接表述成"患者当前临床确诊 AF"。

同理：

-   `closed` 表示生命周期满足当前终止策略，不代表已完成临床诊断；
-   `interrupted` 表示数据连续性不足，不能确定事件是否持续；
-   `censored` 表示观测结束时没有足够证据确定事件终止；
-   `retracted` 表示原候选证据被撤回或不再有效，不代表患者临床上一定没有
    AF。

## 3. Lifecycle 与 Event Aggregation 的关系

### 3.1 Aggregator 决定 Episode 的身份与成员

Event Aggregator 负责：

-   哪些 Candidate 属于同一个 Episode；
-   Episode 的 Candidate Membership；
-   Candidate Support Intervals；
-   Internal Gap；
-   Episode Merge / Split；
-   `aggregation_status`；
-   Event ID / Aggregation Lineage。

### 3.2 Lifecycle 决定 Episode 当前状态

Event Lifecycle 负责：

-   Episode 是否仍处于候选状态；
-   是否满足激活条件；
-   是否有足够后续阴性证据结束；
-   是否因数据 Gap 而中断；
-   是否因监测结束而删失；
-   是否因迟到证据需要重开；
-   是否因 Candidate 撤回而撤销。

### 3.3 两个模块必须通过 Version 和 Event 交互

Aggregator 提交新 Episode Version 后，Lifecycle
才能基于该版本进行状态判断。

Lifecycle 不允许：

-   修改 Candidate Membership；
-   修改 Aggregator 的 Support Union；
-   自行决定 Episode Merge / Split；
-   将两个不同 Event ID 合并；
-   将一个 Event ID 拆成多个；
-   覆盖 Aggregator 的时间边界来源。

如果 Lifecycle 发现新的证据可能改变 Episode 结构，应向 Aggregator 提交
Reconciliation Request，而不是自行修改 Candidate Membership。

------------------------------------------------------------------------

# 第二部分：生命周期状态模型

## 4. V1 Lifecycle Status

V1 建议采用以下六种顶层状态：

  --------------------------------------------------------------------------------------------------------
  状态             中文含义         定义                                                  是否代表临床确诊
  ---------------- ---------------- ------------------------------------------------ ---------------------
  `candidate`      候选             Episode 已创建，但尚未满足激活策略                                  否

  `active`         活动             当前有效证据满足活动策略，仍需持续监测                              否

  `interrupted`    中断             监测或信号连续性中断，无法判断事件是否仍在持续                      否

  `closed`         关闭             满足版本化终止策略，已观察到足够终止证据                            否

  `censored`       删失             观测范围结束，但没有足够证据确定事件已终止                          否

  `retracted`      撤回             支持该 Episode 的有效候选证据被撤回或失效                           否
  --------------------------------------------------------------------------------------------------------

说明：

1.  `candidate`、`active`、`closed`、`interrupted` 和 `censored` 与已有
    Repository 设计中的生命周期示例保持一致。
2.  `retracted` 是为了与 Event Aggregator 的 `episode_retracted`
    Reconciliation Action 对齐而增加的生命周期状态，需在实现时与 Schema
    一起确认。
3.  `superseded` 不作为 Lifecycle Status；它属于 Event Aggregator 的
    `aggregation_status`。
4.  `pending_end` 不作为顶层 Lifecycle Status，而是
    `termination_assessment.status` 的一种状态。
5.  `stable` 不作为 Lifecycle Status，而是 Event Aggregator 的
    `aggregation_status`。

## 5. 各状态详细定义

### 5.1 `candidate`

含义：

Event Aggregator 已经生成 EventEpisode，但当前证据还没有满足 Activation
Policy。

典型情况：

-   只有一个窗口级 Candidate；
-   有效正向支持区间不足；
-   Candidate 之间存在冲突；
-   当前 Detection Profile 要求更多独立窗口；
-   质量门控尚未达到激活要求；
-   仍需等待后续有效窗口。

状态特征：

-   可以继续接收 Candidate；
-   可以被激活；
-   可以被中断；
-   可以在监测结束时被删失；
-   如果所有支持 Candidate 被撤回，可以被撤回；
-   不应自动产生高等级 Alert。

V1 建议：

``` yaml
single_candidate_creates_provisional_episode: true
initial_event_status: "candidate"
```

一个 Candidate 可以形成 Episode，但不代表该 Episode 已经 Active。

### 5.2 `active`

含义：

当前有效证据满足 Activation Policy，Episode 进入持续监测阶段。

状态特征：

-   后续 Candidate 可以继续加入；
-   后续有效阴性证据可以触发 Termination Assessment；
-   有效阴性证据不足时保持 Active；
-   遇到数据中断转为 Interrupted；
-   MonitoringContext 结束且没有足够终止证据时转为 Censored；
-   迟到证据可以改变其状态和时间支持范围。

`active` 表示运行时 Episode 状态，不代表临床确诊。

### 5.3 `interrupted`

含义：

Episode 的连续性无法继续判断，原因是数据或处理链路出现中断。

可能原因：

-   StreamGap；
-   长时间不可用信号；
-   监测设备暂停；
-   处理链路失败；
-   关键窗口的 Assessment 缺失且超过等待期限；
-   MonitoringContext 暂停。

状态特征：

-   不是 Closed；
-   不是 Negative；
-   不允许把 Gap 计入有效阴性时间；
-   保留中断前最后有效支持时间；
-   保留 Gap 起止时间和原因；
-   可以在同一 Episode Identity 被 Aggregator 保留且连续性得到恢复时重新
    Active；
-   如果 Aggregator 为中断后的新证据创建了新 Episode，旧 Episode
    不得自行吸收新 Candidate。

### 5.4 `closed`

含义：

Episode 已满足 Termination
Policy，后续存在足够、有效、可追溯的证据支持生命周期结束。

状态特征：

-   仍保留完整 Episode 历史；
-   不删除 Candidate；
-   不删除 DetectionAssessment；
-   不自动关闭 Alert；
-   可以因迟到证据而 Reopen；
-   关闭时间与临床精确终止边界可以不同。

**关键约束：** `closed` 必须由有效终止证据触发，不能由"后面没有新的
Candidate"触发。

### 5.5 `censored`

含义：

当前观测范围已经结束，但系统没有足够证据确认 Episode 已终止。

典型情况：

``` text
Monitoring Start
      |
      v
Candidate -> Active
                |
                v
         Monitoring Ends
                |
                v
      No Valid Termination Evidence
                |
                v
             Censored
```

状态特征：

-   不是 Closed；
-   不推断事件在监测结束时自然终止；
-   保存最后一次有效正向支持时间；
-   保存监测结束时间和删失原因；
-   未来若有迟到数据，可以重新评估；
-   不应把整个监测结束后的未知时间计入 AF 阴性时长。

### 5.6 `retracted`

含义：

Aggregator 已经确认当前 Episode 不再具有有效支持 Candidate，或所有相关
Candidate 已被更正、撤回。

例如：

``` text
E1 = {C1, C2, C3}

Later:
    C1 -> Superseded
    C2 -> Retracted
    C3 -> Retracted

No Effective Candidate Remains
```

此时：

-   Lifecycle 接收 `episode_retracted`；
-   Event Status 变为 `retracted`；
-   保存撤回原因；
-   保留历史 Episode Version；
-   不将其解释为临床 Negative；
-   不将其计入当前有效 Episode Count；
-   触发 Tracker 重算；
-   如果相关 Alert 已经产生，Alert Lifecycle 独立处理。

`retracted` 是系统证据状态，不是医学排除诊断。

## 6. `pending_end` 为什么不是独立 Lifecycle Status

V1 不建议把 `pending_end` 与 `active`、`closed`、`interrupted` 并列。

原因：

-   一个 Episode 仍然可以处于 Active；
-   但系统已经观察到可能的终止信号；
-   这些阴性证据尚未达到关闭条件；
-   后续仍可能出现新的正向 Candidate；
-   如果此时把 Episode 从 Active 改为 Pending End，容易让 Tracker 和
    Rule Engine 将其误认为已经结束。

因此使用：

``` python
class TerminationAssessment:
    status: str
    # none / suspected / pending_confirmation /
    # confirmed / rejected / unresolved_due_to_gap

    evidence_ids: list[str]
    first_negative_event_time: dict | None
    latest_negative_event_time: dict | None

    valid_negative_window_count: int
    valid_negative_union_duration_seconds: float

    confirmation_time: dict | None
    termination_boundary: dict | None

    policy_id: str
    policy_version: str
```

示例：

``` text
event_status = active
termination_assessment.status = pending_confirmation
```

表示事件仍处于活动状态，但已有终止信号正在累积。

如果后续出现新的正向 Candidate：

``` text
event_status = active
termination_assessment.status = rejected
```

如果终止条件全部满足：

``` text
event_status = closed
termination_assessment.status = confirmed
```

------------------------------------------------------------------------

# 第三部分：状态转换图与转换规则

## 7. V1 状态转换图

``` mermaid
stateDiagram-v2
    [*] --> candidate: EventEpisode created

    candidate --> active: Activation policy satisfied
    candidate --> closed: Termination policy satisfied
    candidate --> interrupted: Signal or processing gap
    candidate --> censored: Monitoring ended unresolved
    candidate --> retracted: All support withdrawn

    active --> closed: Valid termination evidence
    active --> interrupted: Continuity lost
    active --> censored: Monitoring ended unresolved
    active --> retracted: All support withdrawn

    interrupted --> active: Same Episode resumes
    interrupted --> closed: Valid post-gap closure policy
    interrupted --> censored: Observation ends unresolved
    interrupted --> retracted: All support withdrawn

    closed --> active: Late evidence reopens same Episode
    closed --> interrupted: Late gap invalidates continuity
    closed --> retracted: Supporting evidence withdrawn

    censored --> active: Late evidence restores same Episode
    censored --> interrupted: Late gap / unresolved continuity
    censored --> closed: Late follow-up proves termination
    censored --> retracted: Supporting evidence withdrawn

    retracted --> candidate: Explicit restoration by reconciliation
```

说明：

-   `retracted -> candidate` 只允许由明确的 Candidate Revision /
    Aggregator Reconciliation 触发，不是普通状态转换；
-   Merge / Split 不属于 Lifecycle 状态转换，由 Event Aggregator 决定
    Episode Identity；
-   旧 Episode 因 Merge / Split 失效时，使用
    `aggregation_status = superseded`；
-   Lifecycle 不应把 `superseded` 伪装成 `closed`；
-   所有状态转换都必须写入新 Episode Version。

## 8. 状态转换矩阵

  ------------------------------------------------------------------------------------------------
  当前状态         目标状态                      是否允许 触发条件
  ---------------- ---------------- --------------------- ----------------------------------------
  `candidate`      `active`                            是 Activation Policy 满足

  `candidate`      `closed`                            是 已有足够有效终止证据，且策略允许未激活
                                                          Candidate 直接结束

  `candidate`      `interrupted`                       是 信号或处理连续性中断

  `candidate`      `censored`                          是 MonitoringContext 结束但未解决

  `candidate`      `retracted`                         是 支持 Candidate 全部撤回

  `active`         `closed`                            是 Termination Policy 满足

  `active`         `interrupted`                       是 Stream / Quality / Processing 中断

  `active`         `censored`                          是 MonitoringContext 结束且没有终止证据

  `active`         `retracted`                         是 所有有效支持 Candidate 失效

  `interrupted`    `active`                        有条件 同一 Event ID 恢复，Aggregator 确认
                                                          Episode Identity

  `interrupted`    `closed`                        有条件 明确启用且验证过的 Gap 后终止策略

  `interrupted`    `censored`                          是 监测结束，事件连续性仍未解决

  `interrupted`    `retracted`                         是 所有有效支持 Candidate 失效

  `closed`         `active`                        有条件 迟到正向证据使同一 Episode
                                                          重新满足激活条件

  `closed`         `interrupted`                   有条件 迟到 Gap / 质量证据使原关闭判断不再成立

  `closed`         `retracted`                         是 关闭 Episode 的所有支持证据被撤回

  `censored`       `active`                        有条件 迟到数据恢复同一 Episode 且满足
                                                          Activation Policy

  `censored`       `interrupted`                   有条件 迟到数据揭示连续性仍不确定

  `censored`       `closed`                        有条件 迟到后续证据满足 Termination Policy

  `censored`       `retracted`                         是 所有支持 Candidate 失效

  `retracted`      `candidate`                     极少数 明确的 Revision Restoration
  ------------------------------------------------------------------------------------------------

未列出的转换默认拒绝。

## 9. 状态转换的统一 Guard

任何状态转换都必须经过 Transition Guard。

``` python
class LifecycleTransitionGuard:
    event_id: str
    expected_event_version: int

    current_event_status: str
    target_event_status: str

    aggregation_status: str

    patient_id: str
    monitoring_context_id: str

    knowledge_cutoff: dict
    event_time_watermark: dict | None

    trigger_evidence_ids: list[str]

    lifecycle_profile_id: str
    lifecycle_profile_version: str

    transition_reason: str
    validation_errors: list[str]
```

必须检查：

1.  Event ID 是否仍是当前有效 Episode Identity；
2.  Aggregation Status 是否为 `superseded`；
3.  Episode Version 是否为最新版本；
4.  Patient / MonitoringContext Scope 是否一致；
5.  所有触发证据是否在 Knowledge Cutoff 内；
6.  证据的 Time Domain 是否可比较；
7.  触发证据是否已经被 Supersede；
8.  Quality Gate 是否满足策略；
9.  Detection Profile 是否兼容；
10. 当前状态到目标状态是否属于允许转换；
11. Lifecycle Profile 是否有效；
12. 当前 Head 是否发生并发更新。

任何关键校验失败：

-   不提交状态转换；
-   保留失败原因；
-   创建可重试或人工检查的 Lifecycle Job；
-   不静默降级成 `closed`。

------------------------------------------------------------------------

# 第四部分：Activation Policy

## 10. 激活判断的目标

Activation Policy 解决：

> 一个已经聚合成 Episode 的候选事件，何时足以进入 Active 状态？

这里的 Active 不是临床确诊，而是运行时监测状态。

V1 应避免两个极端：

### 10.1 过早激活

如果任何一个窗口出现 AF Candidate 就直接 Active：

-   单个误报会形成活动 Episode；
-   后续状态和 Rule Engine 容易被噪声触发；
-   低质量窗口的误判可能放大；
-   长程监测中会出现大量短暂 Active / Closed 抖动。

### 10.2 过晚激活

如果要求过多窗口才能 Active：

-   真实短事件可能被漏掉；
-   激活时间延迟过大；
-   Agent 无法及时追踪早期事件；
-   事件级敏感度可能下降。

因此激活阈值必须通过 Validation Set 和 Event-level Evaluation 确定。

## 11. Activation Evidence

Lifecycle 从 Repository 读取：

-   EventEpisode 当前 Version；
-   当前有效 Candidate Membership；
-   EventCandidate；
-   DetectionAssessment；
-   QualityAssessment；
-   对应 SignalWindow；
-   Candidate Support Intervals；
-   Evidence Conflict；
-   Aggregation Profile；
-   Detection Profile；
-   Knowledge Cutoff。

Activation Evaluator 不直接读取原始 Ground Truth。

## 12. Activation 条件

建议采用组合式策略：

``` text
Activation Decision
        |
        +--> Episode Identity Valid?
        |
        +--> Candidate Revision Valid?
        |
        +--> Detection Assessment Valid?
        |
        +--> Quality Gate Passed?
        |
        +--> Positive Evidence Sufficient?
        |
        +--> Evidence Conflict Acceptable?
        |
        +--> Profile Compatible?
        |
        v
Activation Policy Result
```

建议配置项：

  ------------------------------------------------------------------------------------
  条件                                             目的
  ------------------------------------------------ -----------------------------------
  `minimum_unique_candidate_windows`               防止同一 Window 的重复 Candidate
                                                   造成虚假增强

  `minimum_candidate_supported_duration_seconds`   按支持区间并集计算有效正向覆盖

  `minimum_positive_coverage_ratio`                限制正向证据在 Episode
                                                   时间范围中的覆盖要求

  `require_quality_gate_pass`                      不允许低质量信号直接推动激活

  `require_primary_detector_success`               确保候选来源于成功执行的检测

  `allowed_detection_profile_groups`               保证检测语义兼容

  `maximum_unresolved_conflict_ratio`              限制无法解释的正反证据冲突

  `require_distinct_window_support`                防止同一窗口重复计数

  `activation_watermark_policy`                    决定是否需要等待必要输入完成
  ------------------------------------------------------------------------------------

上述阈值均为待验证参数，不在文档中预设临床数值。

## 13. Activation Evaluator

``` python
class ActivationAssessment:
    assessment_id: str

    event_id: str
    event_version: int

    decision: str
    # satisfied / pending / rejected / not_evaluable

    unique_candidate_count: int
    candidate_supported_duration_seconds: float
    positive_coverage_ratio: float | None

    eligible_candidate_ids: list[str]
    eligible_assessment_ids: list[str]
    eligible_quality_assessment_ids: list[str]

    excluded_candidate_ids: list[str]
    exclusion_reasons: list[dict]

    unresolved_conflict_ids: list[str]

    activation_policy_id: str
    activation_policy_version: str

    knowledge_cutoff: dict
    event_time_watermark: dict | None

    created_at: str
    provenance: dict
```

### 13.1 `satisfied`

Activation Policy 的所有必需条件满足，可以将 `event_status` 转为
`active`。

### 13.2 `pending`

当前证据不足，但也没有明确否定。

例如：

-   Candidate 数量不足；
-   有效正向覆盖不足；
-   仍有预期 Assessment 未到达；
-   Watermark 尚未越过必要范围；
-   存在尚未解决的 Evidence Conflict。

状态保持 `candidate`。

### 13.3 `rejected`

明确的策略条件不满足，且没有继续等待的必要。

注意：

-   `rejected` 是 Activation Assessment 的决策；
-   不能直接解释为患者没有 AF；
-   如果所有支持 Candidate 都失效，Aggregator 才能进一步产生
    `episode_retracted`。

### 13.4 `not_evaluable`

当前数据质量、时间或执行状态不允许判断。

状态保持 `candidate` 或按中断策略转为 `interrupted`，不能自动视为
Negative。

## 14. 重叠窗口与激活证据去重

V1 使用 10 秒窗口、5 秒步长。

例如：

``` text
C1 = [00:00, 00:10)
C2 = [00:05, 00:15)
C3 = [00:10, 00:20)
```

不能把三个 Candidate 当成 30 秒独立正向证据。

Activation Policy 应使用：

``` text
candidate_supported_duration
    = duration(union(candidate_support_intervals))
```

而不是：

``` text
candidate_count * window_duration
```

同时：

-   Candidate Count 用于审计；
-   Unique Window Count 用于去重；
-   Support Union 用于时间覆盖；
-   不同 Window 之间仍可能存在统计相关性；
-   不能把重叠窗口数量当成独立临床证据数量。

## 15. Candidate → Active 的状态转换

当 Activation Assessment = `satisfied`：

1.  验证当前 Episode Head；
2.  验证 Candidate Membership 仍有效；
3.  验证 Profile Version；
4.  生成 Lifecycle Transition；
5.  `event_status = active`；
6.  保存 Activation Assessment ID；
7.  追加 Episode Version；
8.  写入 `event.lifecycle.transitioned` Outbox Event；
9.  通知 Tracker / Rule Engine。

如果相同 Activation Assessment 重复到达：

-   不重复生成状态转换；
-   不重复发送 Outbox；
-   返回幂等结果。

------------------------------------------------------------------------

# 第五部分：Termination Policy

## 16. 终止判断的核心问题

Termination Policy 解决：

> 在一个 Episode 已经 Active 的情况下，系统何时有足够证据认为这个
> Episode 的运行时生命周期已经结束？

这是整个 Lifecycle 模块最关键的部分。

**不能使用以下规则：**

``` python
if no_new_candidate:
    event_status = "closed"
```

因为没有 Candidate 可能来自：

-   AF 确实结束；
-   SignalWindow 不可用；
-   ECG 质量不足；
-   Detector 运行失败；
-   Assessment 缺失；
-   StreamGap；
-   数据还没有到达；
-   Event Detection 漏检；
-   处理任务被延迟。

这些情况的语义完全不同。

## 17. 有效终止证据

V1 主要使用 `not_candidate` DetectionAssessment
作为潜在阴性证据，但必须满足：

1.  Assessment 当前有效，没有被 Supersede；
2.  Assessment 的 Event Type 与 Episode 一致；
3.  Patient / MonitoringContext / Stream / Lead 一致；
4.  Detection Profile 属于允许的兼容组；
5.  Primary Detector 成功执行；
6.  Quality Gate 满足 Termination Policy；
7.  Assessment Availability Time 不晚于 Knowledge Cutoff；
8.  Assessment 的 Event Time 可以与 Episode 时间轴比较；
9.  Assessment 没有与同一时间范围的有效正向 Candidate 冲突；
10. Assessment 不属于 StreamGap 或不可分析区间；
11. Assessment 的支持区间满足终止证据时间位置要求。

以下结果不能作为终止证据：

  结果                     是否可作为终止证据 原因
  ---------------------- -------------------- ----------------------
  有效 `not_candidate`             有条件可以 需要质量和时间门控
  `candidate`                              否 正向证据
  `indeterminate`                          否 不确定不等于阴性
  `not_evaluable`                          否 无法评估
  `failed`                                 否 工具失败
  Missing Assessment                       否 未知
  StreamGap                                否 无信号证据
  Unusable Signal                          否 无法可靠判断
  Processing Failure                       否 执行失败
  Monitoring End                           否 观测结束不是生理终止

## 18. Termination Evidence 必须位于正向支持之后

由于窗口长度 10 秒、步长 5 秒，相邻窗口存在重叠。

例如：

``` text
C1 Candidate = [00:00, 00:10)
N1 Negative  = [00:05, 00:15)
N2 Negative  = [00:10, 00:20)
N3 Negative  = [00:15, 00:25)
```

N1 与 C1 有 5 秒重叠。

因此 N1 不能直接作为 C1 之后完整的终止确认窗口。

V1 保守默认：

``` yaml
require_full_window_after_latest_positive_support: true
```

即终止证据窗口应完整位于最新正向 Candidate Support End
之后，或满足一个经过验证的等价时间定位策略。

这样可以减少把窗口内部混合节律误判为终止的风险。

如果未来使用 Sample-localized Evidence，可以单独设计更精细的 Boundary
Policy。

## 19. 终止证据的时间覆盖

不能简单累加阴性窗口时长。

例如：

``` text
N1 = [10, 20)
N2 = [15, 25)
N3 = [20, 30)
```

三个窗口各 10 秒，但区间并集只有 20 秒。

因此：

``` text
negative_supported_duration
    = duration(union(valid_negative_intervals))
```

并且必须同时保存：

-   有效阴性 Assessment 数量；
-   Unique Window 数量；
-   阴性区间并集；
-   阴性覆盖时长；
-   阴性覆盖率；
-   最早有效阴性时间；
-   最新有效阴性时间；
-   是否存在正向冲突；
-   是否存在 Unknown / Gap；
-   对应 QualityAssessment IDs。

## 20. Termination Policy 配置

建议：

``` yaml
event_lifecycle_profile:
  termination:
    enabled: true

    eligible_assessment_status:
      - "not_candidate"

    require_quality_gate_pass: true
    require_primary_detector_success: true
    require_same_event_type: true
    require_compatible_detection_profile: true

    require_full_window_after_latest_positive_support: true

    minimum_unique_negative_windows: "<required>"
    minimum_negative_union_duration_seconds: "<required>"
    minimum_negative_coverage_ratio: "<required>"

    require_no_positive_conflict: true
    require_no_unresolved_stream_gap: true
    require_no_unusable_signal_gap: true

    require_event_time_watermark: true
    allowed_lateness_seconds: "<required>"
    termination_stability_horizon_seconds: "<required>"

    allow_close_after_gap_with_interval_censored_end: false

    boundary_estimation:
      enabled: false
      method_id: null
      method_version: null
```

所有 `<required>` 字段必须在 Profile Validator 中校验。

在没有验证集结果之前，不应填入未经验证的临床时间阈值。

## 21. TerminationAssessment

``` python
class TerminationAssessment:
    assessment_id: str

    event_id: str
    event_version: int

    status: str
    # none / suspected / pending_confirmation /
    # confirmed / rejected / unresolved_due_to_gap

    trigger_reason: str
    # negative_evidence / positive_evidence_conflict /
    # stream_gap / quality_gap / processing_gap /
    # monitoring_end / late_evidence / manual_reconciliation

    eligible_negative_assessment_ids: list[str]
    excluded_assessment_ids: list[str]
    exclusion_reasons: list[dict]

    unique_negative_window_count: int

    negative_support_intervals: list[dict]
    merged_negative_support_intervals: list[dict]

    negative_supported_duration_seconds: float
    negative_coverage_ratio: float | None

    first_qualifying_negative_time: dict | None
    latest_qualifying_negative_time: dict | None

    positive_conflict_ids: list[str]
    gap_ids: list[str]
    quality_assessment_ids: list[str]

    policy_id: str
    policy_version: str

    knowledge_cutoff: dict
    event_time_watermark: dict | None

    confirmation_time: dict | None

    termination_boundary: dict | None
    # Only populated if a validated boundary method exists.

    created_at: str
    provenance: dict
```

## 22. Termination Assessment 状态

  --------------------------------------------------------------------------------------
  Assessment Status         含义                                 Lifecycle 行为
  ------------------------- ------------------------------------ -----------------------
  `none`                    尚未出现终止信号                     保持当前状态

  `suspected`               出现初步阴性证据                     保持 Active

  `pending_confirmation`    阴性证据正在累积，尚未达到条件       保持 Active

  `confirmed`               满足 Termination Policy              可以转为 Closed

  `rejected`                新正向证据或冲突否定了当前终止假设   保持 / 恢复 Active

  `unresolved_due_to_gap`   终止证据受到 Gap 影响                转为 Interrupted
                                                                 或保持未解决
  --------------------------------------------------------------------------------------

## 23. 终止判断示例

### 23.1 单个阴性窗口

``` text
C1 [00:00, 00:10) -> Candidate
N1 [00:10, 00:20) -> Valid Not Candidate
```

预期：

-   N1 可以进入 Termination Assessment；
-   只出现一个阴性窗口不自动意味着 Closed；
-   根据 Profile 判断是否达到最小覆盖要求；
-   不满足时
    `termination_assessment = suspected / pending_confirmation`；
-   `event_status` 保持 Active。

### 23.2 连续有效阴性

``` text
C1 [00:00, 00:10) -> Candidate

N1 [00:10, 00:20) -> Valid Not Candidate
N2 [00:15, 00:25) -> Valid Not Candidate
N3 [00:20, 00:30) -> Valid Not Candidate
```

预期：

-   N1、N2、N3 的区间先求并集；
-   只统计有效、去重后的阴性覆盖；
-   检查质量和检测执行状态；
-   检查没有正向冲突；
-   检查 Watermark 是否满足稳定条件；
-   全部策略满足后才 Closed。

### 23.3 阴性与正向冲突

``` text
C1 [00:00, 00:10) -> Candidate
N1 [00:10, 00:20) -> Valid Not Candidate
C2 [00:15, 00:25) -> Candidate
```

预期：

-   C2 与 N1 存在时间重叠；
-   不能简单累积 N1 作为终止证据；
-   记录 Positive / Negative Evidence Conflict；
-   Termination Assessment 变为 `rejected` 或 `pending_confirmation`；
-   Lifecycle 保持 Active；
-   Aggregator 根据其规则决定是否需要 Reconciliation。

### 23.4 低质量窗口

``` text
C1 -> Candidate
Q1 -> Unusable
Q2 -> Unusable
```

预期：

-   Q1 / Q2 不作为阴性；
-   不能因后续没有 Candidate 就关闭事件；
-   如果连续性已经无法判断，转为 Interrupted；
-   不可分析区间不计入有效阴性覆盖。

### 23.5 监测结束

``` text
C1 -> Candidate
C2 -> Candidate
MonitoringContext -> completed
No Valid Negative Follow-up
```

预期：

-   不自动 Closed；
-   进入 Censored；
-   保存右删失时间；
-   Episode Duration 仍然可以是 null；
-   Tracker 不把监测结束时间当作 AF 终止时间。

## 24. Watermark 与关闭确认

Watermark 不是生理终止证据。

它只用于确认：

> 当前终止判断所依赖的 Event Time
> 范围，是否已经越过配置的迟到数据等待窗口。

建议关闭条件：

``` text
Termination Policy satisfied
        AND
Event-time Watermark >=
    latest_qualifying_negative_end
    + allowed_lateness
    + termination_stability_horizon
```

实际比较必须在同一 Time Domain 内完成。

即使 Watermark 已经推进：

-   如果没有有效阴性证据，不能 Closed；
-   如果存在 StreamGap，不能把 Watermark 当成终止；
-   如果有迟到 Candidate，仍允许 Reopen；
-   如果历史证据被更正，必须追加新版本。

## 25. 事件关闭与终止边界的区别

V1 Aggregator 默认使用：

``` text
boundary_semantics = candidate_support_envelope
```

因此：

-   `event_time_start` 是最早 Candidate Support Start；
-   `event_time_end` 是最晚 Candidate Support End；
-   该范围不是精确临床 onset / termination。

Lifecycle 的 Closed 状态只表示终止策略已经满足。

建议在 Episode 中增加独立字段：

``` python
class LifecycleTermination:
    termination_status: str
    termination_evidence_ids: list[str]

    last_positive_support_end: dict | None
    first_qualifying_negative_start: dict | None
    confirmation_time: dict | None

    estimated_termination_time: dict | None

    boundary_semantics: str
    # not_estimated / interval_censored /
    # sample_localized / validated_episode_boundary

    boundary_method_id: str | None
    boundary_method_version: str | None

    uncertainty: dict | None
```

约束：

-   不得把 `confirmation_time` 直接写成真实 AF Termination Time；
-   不得把 `first_qualifying_negative_start` 直接解释为 AF Termination
    Time；
-   V1 默认 `estimated_termination_time = null`；
-   V1 默认 `episode_duration_seconds = null`；
-   只有经过验证的 Boundary Method 才允许填充真实 Episode Duration
    估计。

------------------------------------------------------------------------

# 第六部分：Interruption Policy

## 26. Interruption 的目标

Interruption 解决：

> 如果系统暂时无法观察 ECG，应该如何表达事件连续性未知？

核心原则：

**无法观察不等于事件不存在。**

## 27. Interruption Trigger

以下情况可能触发 Interrupted：

  Trigger                说明
  ---------------------- ------------------------------------
  `stream_gap`           原始 ECG 信号中断
  `unusable_signal`      信号存在但质量不可用
  `processing_gap`       关键处理任务失败
  `detection_gap`        检测结果未产生或失败
  `assessment_timeout`   预期 Assessment 超过等待期限仍缺失
  `monitoring_paused`    MonitoringContext 明确暂停
  `unknown_continuity`   时间或数据连续性无法确认

必须区分：

-   短暂等待中的 Missing Assessment；
-   已超过等待期限的 Missing Assessment；
-   明确 StreamGap；
-   信号质量差；
-   Processing Failure。

不能一发现 Assessment Missing 就立即 Interrupted。

## 28. InterruptionAssessment

``` python
class InterruptionAssessment:
    interruption_id: str

    event_id: str
    event_version: int

    reason: str

    interruption_start: dict
    interruption_end: dict | None

    source_gap_ids: list[str]
    source_quality_assessment_ids: list[str]
    source_processing_run_ids: list[str]

    last_valid_positive_support_end: dict | None
    last_valid_evaluable_time: dict | None

    continuity_status: str
    # unknown / interrupted / restored

    recovery_status: str
    # pending / resumed_same_episode /
    # resumed_new_episode / unresolved

    knowledge_cutoff: dict
    provenance: dict
```

## 29. Active → Interrupted

触发条件：

-   当前 Episode 为 Candidate 或 Active；
-   发生满足 Interruption Policy 的 Gap；
-   Gap 不是简单的尚未完成处理；
-   Gap 影响当前 Episode 的连续性判断；
-   Gap 来源和时间范围可追溯。

处理：

1.  读取当前 Episode Version；
2.  读取 StreamGap / Quality / Processing 状态；
3.  判断是否达到 Interruption Trigger；
4.  创建 InterruptionAssessment；
5.  保留最后正向支持时间；
6.  `event_status = interrupted`；
7.  保留 `termination_assessment.status = unresolved_due_to_gap`；
8.  追加新 Episode Version；
9.  发布 Lifecycle Transition Event。

不能把 Interrupted 当成 Closed。

## 30. Interrupted 后的数据恢复

恢复分两种情况。

### 30.1 同一 Episode Identity 恢复

如果：

-   后续数据恢复；
-   Aggregator 仍将新 Candidate 组织在同一个 Event ID；
-   Aggregator 没有将该 Episode 标记为 Superseded；
-   Profile 和 Scope 兼容；

Lifecycle 可以重新评估并从 Interrupted 转为 Active。

### 30.2 Aggregator 创建了新的 Episode

如果：

-   StreamGap 仍然存在；
-   Aggregator 不允许跨 Gap 聚合；
-   后续 Candidate 被分配到新的 Event ID；

则：

-   旧 Episode 保持 Interrupted；
-   新 Episode 从 Candidate 开始；
-   两者通过 `possible_continuation` 关系关联；
-   Lifecycle 不允许自行将新 Episode 的 Candidate 加入旧 Episode；
-   是否存在真实连续事件留给后续证据和 Evaluation 判断。

## 31. Gap 后关闭策略

V1 默认：

``` yaml
interruption:
  allow_close_after_gap_with_interval_censored_end: false
```

原因：

-   Gap 中没有 ECG；
-   无法确定事件在 Gap 中何时结束；
-   Gap 后出现阴性窗口，只能说明恢复观测时没有检测到事件；
-   不应自动把 Gap 起点或恢复时间当作真实 AF Termination。

未来如需启用 Gap 后关闭策略，必须：

-   明确 Gap 类型；
-   明确 Gap 时长；
-   要求恢复后的有效阴性覆盖；
-   记录终止时间的不确定区间；
-   使用 `interval_censored` Boundary Semantics；
-   经过独立验证。

------------------------------------------------------------------------

# 第七部分：Censoring Policy

## 32. Censoring 的定义

Censoring 表示观测窗口结束时，事件的真实终止时间不可观察或不可确定。

它不是：

-   事件已经关闭；
-   事件已经消失；
-   事件在监测结束时自然终止；
-   后续时间全部为阴性。

## 33. Right Censoring

V1 最常见的情况：

``` text
Monitoring Context
      |
      +--> Candidate
      |
      +--> Active
      |
      +--> More Candidate
      |
      +--> Monitoring End
                 |
                 v
           No Termination Evidence
                 |
                 v
              Censored
```

需要保存：

-   MonitoringContext End；
-   最后一次有效 Candidate Support End；
-   最后一次有效可评估窗口；
-   是否存在 StreamGap；
-   最后一次有效阴性 Assessment；
-   Censoring Reason；
-   Knowledge Cutoff；
-   Event-time Watermark。

## 34. Left Censoring

如果 AF Candidate 在监测记录的第一个可观察窗口中已经存在：

-   不能假设 AF 从监测开始时才发生；
-   不能将首个 Candidate Start 直接视为真实 AF Onset；
-   可以将 `left_censored = true` 作为边界标记；
-   需要保留最早可观察支持时间；
-   不自动创建一个精确的发作起点。

Left Censoring 是 Episode Boundary 的观测属性，不一定要求 Lifecycle
Status 变成 `censored`。

## 35. Censoring Schema

``` python
class CensoringAssessment:
    is_censored: bool

    left_censored: bool
    right_censored: bool

    censoring_reason: str
    # monitoring_start / monitoring_end /
    # stream_end / unresolved_gap / recording_boundary

    censoring_event_time: dict | None

    last_observed_positive_support_end: dict | None
    last_valid_evaluable_time: dict | None

    related_gap_ids: list[str]

    knowledge_cutoff: dict
    provenance: dict
```

## 36. Censored 与 Closed 的区别

  -----------------------------------------------------------------------------------
  维度                     Closed                             Censored
  ------------------------ ---------------------------------- -----------------------
  是否有终止证据           有，且满足策略                     没有足够终止证据

  是否表示观测结束         不一定                             通常是

  是否能确定事件已经结束   在当前策略下可以判定生命周期结束   不可以

  是否可用于 Episode       只有 Boundary Method 验证后才可以  默认不可以
  Duration                                                    

  是否可用于 AF Burden     由 Profile 和 Boundary Method 决定 V1 默认排除

  是否可能被迟到数据修订   是                                 是
  -----------------------------------------------------------------------------------

------------------------------------------------------------------------

# 第八部分：Late Evidence、Reopen 与 Retraction

## 37. 迟到证据的基本原则

所有生命周期判断都必须使用：

-   Event Time；
-   Availability Time；
-   Repository Commit Time；
-   Event-time Watermark；
-   Knowledge Cutoff。

不能用数据到达顺序替代生理时间顺序。

对于历史 Knowledge Cutoff = T：

``` text
evidence.availability_time <= T
```

只有满足该条件的证据才能参与 As-of Lifecycle Decision。

## 38. Late Positive Evidence

例如：

``` text
已有 Episode:
    E1 = closed
    Event Time Support = [10:00, 10:20)

Late Candidate:
    C3 Event Time = [10:15, 10:25)
    Availability Time = 10:40
```

处理：

1.  Event Aggregator 先重建 Candidate Timeline；
2.  判断 C3 是否属于 E1；
3.  如果 Aggregator 保留同一个 Event ID，通知 Lifecycle；
4.  Lifecycle 重新评估原 Termination Assessment；
5.  如果新 Candidate 否定原关闭判断，执行 Reopen；
6.  `event_status` 从 Closed 转为 Active 或 Interrupted；
7.  新版本记录 `late_positive_evidence_reopen`；
8.  Tracker 产生新的 Snapshot；
9.  Rule Engine 收到新 Lifecycle Event；
10. 历史 Closed Version 保留。

如果 Aggregator 将 C3 分配到新 Event ID：

-   E1 保持 Closed；
-   新 Episode 从 Candidate 开始；
-   两者是否连续由 Aggregator 的 Relation 表达；
-   Lifecycle 不自行 Reopen E1。

## 39. Late Negative Evidence

迟到有效阴性证据可能：

-   让原来 Pending 的 Termination Assessment 满足条件；
-   让 Active Episode 变为 Closed；
-   让原来 Closed Episode 的终止判断更可靠；
-   触发 Aggregator Split；
-   改变 Episode 的 Candidate Membership。

处理：

-   重新计算阴性区间并集；
-   检查 Quality Gate；
-   检查正向冲突；
-   检查 Gap；
-   检查 Watermark；
-   根据最新有效证据追加 Lifecycle Version。

## 40. Late Gap / Quality Evidence

迟到 Gap 或质量更正可能使原先的终止判断失效。

例如：

``` text
E1:
    event_status = closed

Late Quality Correction:
    Previous Negative Windows -> unusable
```

处理：

-   之前的阴性证据不再符合 Termination Policy；
-   重新计算 Termination Assessment；
-   如果没有其他有效终止证据，不能继续维持原来的关闭结论；
-   如果 Episode 的连续性无法判断，可以转为 Interrupted；
-   如果后续仍有有效正向支持且满足 Activation Policy，可以转回 Active；
-   保存旧 Closed Version 和更正关系。

## 41. Reopen Policy

V1 允许 Reopen，但必须严格受控。

``` yaml
late_evidence:
  allow_reopen_closed_episode: true

  require_same_event_id: true
  require_aggregator_reconciliation: true

  reopen_on_late_positive_evidence: true
  reopen_on_termination_evidence_retraction: true
  reopen_on_gap_or_quality_correction: true

  require_activation_policy_recheck: true

  preserve_previous_closed_version: true
```

Reopen 条件：

1.  Event Aggregator 确认仍是同一个 Event ID；
2.  迟到证据在 Event Time 上影响原 Episode；
3.  原 Termination Evidence 被否定或不再满足策略；
4.  新的 Activation / Continuity Assessment 满足要求；
5.  当前 Aggregation Status 不是 `superseded`；
6.  Knowledge Cutoff 明确；
7.  新版本具有完整 Provenance。

不能仅因为关闭后出现一个时间更晚的 Candidate 就 Reopen 旧 Episode。

如果它属于一个新的事件，应由 Aggregator 创建新的 Event ID。

## 42. Retraction Policy

当 Candidate 被 Supersede / Retract：

1.  等待 Event Aggregator 更新 Episode Membership；
2.  读取最新 EventEpisode Version；
3.  检查是否仍存在有效 Candidate；
4.  如果仍有有效 Candidate，重新计算 Activation / Termination；
5.  如果所有支持 Candidate 均失效，接收 `episode_retracted`；
6.  将 Lifecycle Status 设为 `retracted`；
7.  保存所有被撤回的 Candidate ID 和原因；
8.  不删除旧 Episode Version；
9.  Tracker 排除该 Episode 的当前有效统计；
10. Alert Lifecycle 独立处理已存在 Alert。

Retraction 不能被当成 Negative Evidence。

## 43. Merge / Split 后的 Lifecycle Reconciliation

Aggregator 可能发生：

-   Episode Merge；
-   Episode Split；
-   Candidate Membership Reassignment；
-   Episode Supersede；
-   Episode Rebuild。

Lifecycle 必须：

-   读取所有 Resulting Event IDs；
-   对每个当前有效 Episode 重新计算 Lifecycle Assessment；
-   不把旧 Episode 的状态机械复制给所有新 Episode；
-   不把旧 Episode 的 Closed 状态直接继承给新 Episode；
-   不把旧 Episode 的 Active 状态直接继承给所有 Split Component；
-   保留旧 Episode Version；
-   保留 Merge / Split Lineage；
-   仅对当前有效 Episode Identity 产生状态转换。

------------------------------------------------------------------------

# 第九部分：Lifecycle Profile

## 44. Profile 的作用

Activation、Termination、Interruption、Censoring 和 Reopen
规则必须集中在版本化 Lifecycle Profile 中。

不能把临床相关阈值散落在代码里。

## 45. V1 Lifecycle Profile 示例

``` yaml
event_lifecycle_profile:
  profile_id: "iridia_af_event_lifecycle"
  version: "1.0"

  scope:
    primary: "monitoring_context"
    event_type: "atrial_fibrillation"

  initial_state:
    event_status: "candidate"
    single_candidate_episode_allowed: true

  activation:
    enabled: true

    minimum_unique_candidate_windows: "<required>"
    minimum_candidate_supported_duration_seconds: "<required>"
    minimum_positive_coverage_ratio: "<required>"

    require_quality_gate_pass: true
    require_primary_detector_success: true
    require_compatible_detection_profile: true
    require_no_unresolved_critical_conflict: true

    allow_single_candidate_activation: false

    pending_policy: "remain_candidate"

  termination:
    enabled: true

    eligible_assessment_status:
      - "not_candidate"

    require_quality_gate_pass: true
    require_primary_detector_success: true
    require_compatible_detection_profile: true

    require_full_window_after_latest_positive_support: true

    minimum_unique_negative_windows: "<required>"
    minimum_negative_union_duration_seconds: "<required>"
    minimum_negative_coverage_ratio: "<required>"

    require_no_positive_conflict: true
    require_no_unresolved_stream_gap: true
    require_no_unusable_signal_gap: true

    require_event_time_watermark: true
    allowed_lateness_seconds: "<required>"
    termination_stability_horizon_seconds: "<required>"

    allow_close_after_gap_with_interval_censored_end: false

    boundary_estimation:
      enabled: false
      method_id: null
      method_version: null

  interruption:
    on_stream_gap: true
    on_unusable_signal_after_threshold: true
    on_processing_gap_after_timeout: true
    on_missing_assessment_after_timeout: true
    on_monitoring_paused: true

    missing_assessment_wait_seconds: "<required>"

    allow_resume_same_episode: true
    require_same_event_id: true
    require_aggregator_identity_confirmation: true

  censoring:
    on_monitoring_completed_without_termination: true
    on_record_end_without_termination: true
    preserve_left_censoring: true
    preserve_right_censoring: true

  retraction:
    enabled: true
    retract_when_no_effective_candidates_remain: true

  late_evidence:
    allow_reopen_closed_episode: true
    require_same_event_id: true
    require_aggregator_reconciliation: true
    preserve_previous_versions: true

  llm_review:
    mandatory: false
    can_directly_change_event_status: false

  persistence:
    append_only: true
    optimistic_concurrency: true
    transactional_outbox: true

  provenance:
    include_episode_version: true
    include_candidate_ids: true
    include_assessment_ids: true
    include_quality_assessment_ids: true
    include_gap_ids: true
    include_profile_versions: true
    include_knowledge_cutoff: true
```

`<required>` 表示必须在正式启用前填写的配置字段。

不能把占位符留在实际运行配置中。

## 46. Profile 版本变化

以下变化必须创建新的 Lifecycle Profile Version：

-   Activation Threshold；
-   Termination Threshold；
-   Negative Evidence Coverage；
-   Quality Gate；
-   Missing Assessment Timeout；
-   Gap Interruption Policy；
-   Close-after-Gap Policy；
-   Allowed Lateness；
-   Reopen Policy；
-   Censoring Policy；
-   Boundary Estimation Method；
-   是否允许 Single Candidate Activation。

历史 Lifecycle Decision 必须保留当时的 Profile Version。

不同 Profile Version 的 Episode Lifecycle 结果不能在 Evaluation
中无标记地混合。

------------------------------------------------------------------------

# 第十部分：Lifecycle Schema

## 47. EventEpisode Lifecycle 字段

沿用 Event Aggregator 定义的 `EventEpisode`，建议补充：

``` python
class EventEpisodeLifecycleFields:
    event_status: str
    # candidate / active / interrupted /
    # closed / censored / retracted

    lifecycle_version: int

    lifecycle_profile_id: str
    lifecycle_profile_version: str

    activation_assessment_id: str | None
    termination_assessment_id: str | None
    interruption_assessment_ids: list[str]
    censoring_assessment_id: str | None

    last_lifecycle_transition_id: str | None
    last_transition_reason: str | None
    last_transition_time: dict | None

    first_activated_time: dict | None
    last_active_time: dict | None
    closed_time: dict | None
    censored_time: dict | None
    retracted_time: dict | None

    termination_status: str
    # none / suspected / pending_confirmation /
    # confirmed / rejected / unresolved_due_to_gap

    termination_boundary: dict | None

    censoring: dict | None

    lifecycle_knowledge_cutoff: dict
    lifecycle_event_time_watermark: dict | None

    lifecycle_provenance: dict
```

说明：

-   `event_version` 仍是 Repository 中 EventEpisode 的全局版本；
-   `lifecycle_version` 可以作为 Lifecycle 专属递增版本，也可以仅通过
    `event_version` 追踪；
-   V1 最小实现可以只使用 `event_version`，避免重复维护版本号；
-   若未来需要独立查询 Lifecycle History，再引入单独的
    `lifecycle_version`。

## 48. Lifecycle Transition Record

每次有效状态转换必须生成记录：

``` python
class EventLifecycleTransition:
    transition_id: str

    event_id: str

    from_event_version: int
    to_event_version: int

    from_status: str
    to_status: str

    transition_reason: str

    trigger_object_ids: list[str]

    activation_assessment_id: str | None
    termination_assessment_id: str | None
    interruption_assessment_id: str | None
    censoring_assessment_id: str | None

    event_time: dict | None
    availability_time: dict
    repository_commit_time: dict

    lifecycle_profile_id: str
    lifecycle_profile_version: str

    aggregation_profile_id: str
    aggregation_profile_version: str

    knowledge_cutoff: dict
    event_time_watermark: dict | None

    previous_transition_id: str | None

    created_at: str
    provenance: dict
```

## 49. Transition Reason

建议枚举：

``` text
episode_created
activation_policy_satisfied
termination_evidence_started
termination_evidence_confirmed
termination_evidence_rejected
stream_gap_detected
quality_gap_detected
processing_gap_detected
assessment_timeout
monitoring_paused
monitoring_resumed
monitoring_completed
record_end
late_positive_evidence
late_negative_evidence
late_gap_detected
late_quality_correction
termination_evidence_retracted
candidate_retracted
episode_retracted
episode_reconciliation
profile_changed
reopen_after_late_evidence
manual_reconciliation
recovery_rebuild
```

Transition Reason 必须对应可追溯的触发对象或明确的系统事件。

## 50. Lifecycle Decision Log

除了 Transition Record，还建议保留未触发状态变化的关键判断。

例如：

-   Activation Pending；
-   Termination Suspected；
-   Termination Pending Confirmation；
-   Termination Rejected；
-   Interruption Trigger Not Reached；
-   Censoring Not Applicable；
-   Reopen Rejected；
-   Invalid Transition Rejected。

``` python
class EventLifecycleDecisionLog:
    decision_id: str

    event_id: str
    event_version: int

    decision_type: str

    decision_result: str
    # satisfied / pending / rejected / not_evaluable

    current_event_status: str
    proposed_event_status: str | None

    trigger_object_ids: list[str]
    reason_codes: list[str]

    lifecycle_profile_id: str
    lifecycle_profile_version: str

    knowledge_cutoff: dict

    created_at: str
    provenance: dict
```

Decision Log 不等于 Lifecycle Transition。

没有状态变化时，不必创建新的 EventEpisode
Version；但有审计价值的判断可以进入 Decision Log。

------------------------------------------------------------------------

# 第十一部分：Lifecycle Manager 内部架构

## 51. 模块组成

``` text
Event Lifecycle Manager
    |
    +--> Lifecycle Event Consumer
    |
    +--> Episode Version Resolver
    |
    +--> Lifecycle Evidence Resolver
    |       |
    |       +--> Candidate Resolver
    |       +--> Assessment Resolver
    |       +--> Quality Resolver
    |       +--> Gap Resolver
    |       +--> Monitoring Status Resolver
    |       +--> Watermark Resolver
    |
    +--> Activation Evaluator
    |
    +--> Termination Evaluator
    |
    +--> Interruption Resolver
    |
    +--> Censoring Resolver
    |
    +--> Retraction / Reopen Resolver
    |
    +--> Transition Guard
    |
    +--> Lifecycle Version Builder
    |
    +--> Repository Committer
    |
    +--> Transactional Outbox
```

## 52. Lifecycle Event Consumer

消费 Event Aggregator 的 Outbox Event：

-   `episode_created`；
-   `episode_updated`；
-   `episode_merged`；
-   `episode_split`；
-   `episode_retracted`；
-   `episode_reconciliation_required`。

消费者必须幂等。

同一个 Aggregator Event 被重复投递时：

-   不重复执行同一 Lifecycle Transition；
-   不重复创建 Transition Record；
-   不重复追加相同 Payload Hash；
-   不重复通知下游。

## 53. Episode Version Resolver

读取：

-   当前 EventEpisode Head；
-   当前 EventEpisode Version；
-   历史 Lifecycle Transition；
-   当前 Aggregation Status；
-   当前 Candidate Membership；
-   Episode Merge / Split Lineage。

如果：

``` text
aggregation_status = superseded
```

则：

-   不再对该旧 Episode 执行新的常规 Lifecycle Transition；
-   根据 Aggregator 提供的 Resulting Event IDs 转向当前有效 Episode；
-   保留旧 Episode 的历史 Lifecycle Status；
-   不把 Superseded 直接改写为 Closed。

## 54. Lifecycle Evidence Resolver

为一个 Episode 构建截至 Knowledge Cutoff 的有效证据视图。

输入至少包括：

-   EventEpisode Version；
-   EventCandidate；
-   DetectionAssessment；
-   QualityAssessment；
-   SignalWindow；
-   StreamGap；
-   MonitoringContext Status；
-   Processing Run；
-   Event-time Watermark；
-   Availability-time Watermark；
-   Lifecycle Profile；
-   Aggregation Profile；
-   Detection Profile。

输出：

``` python
class LifecycleEvidenceView:
    event_id: str
    event_version: int

    effective_candidate_ids: list[str]
    effective_positive_assessment_ids: list[str]
    effective_negative_assessment_ids: list[str]

    indeterminate_assessment_ids: list[str]
    not_evaluable_assessment_ids: list[str]
    failed_assessment_ids: list[str]

    quality_assessment_ids: list[str]
    gap_ids: list[str]

    monitoring_status: str

    latest_positive_support_end: dict | None
    latest_valid_evaluable_time: dict | None

    positive_support_intervals: list[dict]
    negative_support_intervals: list[dict]

    unknown_intervals: list[dict]
    unusable_intervals: list[dict]
    gap_intervals: list[dict]

    evidence_conflicts: list[dict]

    knowledge_cutoff: dict
    event_time_watermark: dict | None

    provenance: dict
```

------------------------------------------------------------------------

# 第十二部分：Lifecycle Decision Pipeline

## 55. 总体流程

``` text
1. Receive Aggregator Outbox Event
                  |
                  v
2. Resolve Current EventEpisode Head
                  |
                  v
3. Check Aggregation Status / Identity
                  |
                  v
4. Resolve Knowledge Cutoff
                  |
                  v
5. Build Lifecycle Evidence View
                  |
                  v
6. Evaluate Retraction / Reconciliation
                  |
                  v
7. Evaluate Interruption / Censoring
                  |
                  v
8. Evaluate Activation
                  |
                  v
9. Evaluate Termination
                  |
                  v
10. Apply Transition Guard
                  |
                  v
11. Build New Episode Version
                  |
                  v
12. Commit Version + Transition + Outbox
                  |
                  v
13. Notify Tracker / Rule Engine
```

## 56. 优先级规则

如果多个条件同时发生，V1 按以下顺序处理：

1.  **Identity / Supersede Check**：先判断 Episode
    是否仍是当前有效身份；
2.  **Retraction Check**：所有有效支持证据撤回时优先处理；
3.  **Confirmed Termination
    Check**：先判断在当前有效证据中，是否已经满足完整 Termination
    Policy；
4.  **Censoring Check**：如果 MonitoringContext
    已结束且没有确认终止，标记 Censored；
5.  **Interruption Check**：如果监测仍预期继续，但连续性无法判断，标记
    Interrupted；
6.  **Activation Check**：评估 Candidate 是否达到 Active；
7.  **Pending Termination Check**：对尚未达到关闭条件的阴性证据更新
    Termination Assessment；
8.  **No-change Check**：没有语义变化则不创建冗余 Version。

注意：

-   Retraction 优先于普通生命周期转换；
-   如果有效终止证据在监测结束前已经满足，状态保持 Closed，不被
    Censoring 覆盖；
-   如果 MonitoringContext 已完成且没有确认终止，即使此前发生过
    Gap，最终状态也应表达为 Censored，并在 Censoring Assessment 中保留
    Gap；
-   如果监测仍预期继续，Gap 才使 Episode 进入 Interrupted；
-   Gap 不作为终止证据；
-   迟到证据必须先重建 Evidence View，再执行上述优先级。

## 57. 伪代码

``` python
def process_lifecycle_event(event):
    episode = repository.get_latest_episode(event.event_id)

    if episode is None:
        return "not_found"

    if episode.aggregation_status == "superseded":
        return "skip_superseded"

    cutoff = resolve_knowledge_cutoff(event)

    evidence = evidence_resolver.build(
        episode=episode,
        knowledge_cutoff=cutoff,
    )

    current_status = episode.event_status

    if evidence.no_effective_support_candidates:
        decision = evaluate_retraction(episode, evidence)

    elif termination_policy_is_satisfied(episode, evidence):
        decision = evaluate_confirmed_termination(episode, evidence)

    elif evidence.monitoring_completed:
        decision = evaluate_censoring(episode, evidence)

    elif evidence.has_unresolved_continuity_break:
        decision = evaluate_interruption(episode, evidence)

    elif current_status == "candidate":
        decision = evaluate_activation(episode, evidence)

    elif current_status in {"active", "interrupted"}:
        decision = evaluate_pending_termination_or_resume(
            episode,
            evidence,
        )

    elif current_status in {"closed", "censored"}:
        decision = evaluate_late_evidence_reconciliation(
            episode,
            evidence,
        )

    else:
        decision = no_change()

    guard.validate(
        episode=episode,
        decision=decision,
        evidence=evidence,
    )

    if decision.has_semantic_change:
        repository.append_lifecycle_version(
            episode=episode,
            decision=decision,
            expected_head_version=episode.event_version,
        )

    return decision.result
```

以上伪代码表达职责和优先级，不代表已实现代码。

------------------------------------------------------------------------

# 第十三部分：Repository 持久化与并发控制

## 58. 复用已有 State Repository

沿用 `V1_State_Repository_Design.md`：

-   `event_episode_heads`；
-   `event_episode_versions`；
-   `event_id` 稳定；
-   `event_version` 单调递增；
-   Episode Version 不可覆盖；
-   Snapshot 引用具体 Episode Version；
-   Merge / Split 使用明确关系；
-   `change_seq`；
-   Transactional Outbox；
-   Idempotency；
-   As-of Query。

Lifecycle 不另建一套独立 Event Database。

## 59. Lifecycle 写入 API

建议：

``` python
class EventLifecycleRepository(Protocol):

    def get_event_episode_head(self, event_id): ...

    def get_event_episode_version(self, event_id, event_version): ...

    def get_latest_event_episode(self, event_id, as_of): ...

    def list_episode_evidence(self, event_id, knowledge_cutoff): ...

    def get_monitoring_context_status(
        self,
        monitoring_context_id,
        knowledge_cutoff,
    ): ...

    def get_event_time_watermark(self, stream_id, time_domain_id): ...

    def append_lifecycle_version(self, request): ...

    def append_lifecycle_decision_log(self, decision): ...

    def list_lifecycle_transitions(self, event_id, as_of): ...

    def publish_lifecycle_outbox(self, event): ...
```

## 60. Episode Version Commit

Lifecycle 每次提交必须在一个 Repository Transaction 中完成：

1.  读取当前 Episode Head；
2.  校验 `expected_head_version`；
3.  构建完整的新 Episode Payload；
4.  保留 Aggregator 拥有的字段；
5.  更新 Lifecycle 拥有的字段；
6.  追加 `event_episode_versions`；
7.  更新 `event_episode_heads.latest_version`；
8.  更新 `event_episode_heads.latest_status`；
9.  追加 Lifecycle Transition Record；
10. 追加 Outbox Event；
11. 提交事务。

不能：

``` text
先更新 Episode Status
再单独发送通知
```

否则进程可能在两步之间崩溃。

## 61. Aggregator / Lifecycle 并发写入

Aggregator 和 Lifecycle 都需要追加
`event_episode_versions`，但负责不同字段。

必须使用字段所有权：

  字段                           Owner
  ------------------------------ ------------------
  Candidate Membership           Event Aggregator
  Candidate Support Intervals    Event Aggregator
  Internal Evidence Intervals    Event Aggregator
  Merge / Split Relations        Event Aggregator
  `aggregation_status`           Event Aggregator
  `event_status`                 Event Lifecycle
  Activation Assessment          Event Lifecycle
  Termination Assessment         Event Lifecycle
  Interruption Assessment        Event Lifecycle
  Censoring Assessment           Event Lifecycle
  Lifecycle Transition History   Event Lifecycle

### 61.1 Optimistic Concurrency

提交时带：

``` python
expected_head_version: int
```

如果 Head 已变化：

-   返回 `version_conflict`；
-   重新读取最新 Episode Version；
-   重新构建 Evidence View；
-   重新计算 Lifecycle Decision；
-   不允许用旧 Payload 覆盖新 Version；
-   不允许丢失 Aggregator 新增的 Candidate Membership。

### 61.2 Supersede 冲突

如果 Lifecycle 计算过程中 Aggregator 已经将 Episode 标记为 Superseded：

-   Lifecycle 事务必须失败或中止；
-   不允许对旧 Episode 执行新的常规状态转换；
-   读取 Aggregator 的 Resulting Event IDs；
-   对当前有效 Episode 重新评估。

## 62. 幂等性

建议 Idempotency Key：

``` text
lifecycle_idempotency_key = hash(
    event_id,
    source_event_id,
    current_event_version,
    target_status,
    lifecycle_profile_id,
    lifecycle_profile_version,
    knowledge_cutoff,
    trigger_evidence_ids
)
```

要求：

-   相同输入不重复提交；
-   相同 Transition 不重复写入；
-   不重复推进版本；
-   不重复发送 Outbox；
-   Outbox 至少一次投递时消费者必须幂等；
-   不同 Knowledge Cutoff 可以形成不同 As-of Decision；
-   不同 Profile Version 可以形成不同决策版本。

------------------------------------------------------------------------

# 第十四部分：时间语义与 As-of Lifecycle

## 63. 必须区分的时间

  时间                     含义                             用途
  ------------------------ -------------------------------- ----------------------------
  Event Time               ECG 生理时间                     判断证据先后和事件时间范围
  Availability Time        证据何时可被系统使用             防止未来证据泄漏
  Repository Commit Time   Episode Version 实际写入时间     审计
  Transition Time          Lifecycle 状态转换的系统时间     状态历史
  Event-time Watermark     当前已完成处理的生理时间进度     稳定性判断
  Knowledge Cutoff         本次决策允许看到的知识时间上限   As-of 重建

不能使用 Transition Time 代替 Event Time。

## 64. As-of Lifecycle

给定 Knowledge Cutoff = T：

-   只读取 Availability Time 不晚于 T 的 Candidate；
-   只读取 Availability Time 不晚于 T 的 Assessment；
-   只读取 T 时刻可见的 Quality / Gap；
-   使用 T 时刻适用的 Lifecycle Profile；
-   使用 T 时刻适用的 Aggregation / Detection Profile；
-   不读取 T 之后产生的 Lifecycle Transition；
-   输出 `recorded_as_of` 或 `reconstructed_as_of`；
-   历史重建结果不能冒充当时系统实际做出的判断。

## 65. Watermark 的使用限制

Watermark 只能帮助判断：

-   终止证据是否已经完成预期迟到等待；
-   相关窗口是否已经处理；
-   是否可以将 Termination Assessment 从 Pending 推进到 Confirmed。

Watermark 不能证明：

-   患者 AF 已经终止；
-   缺失时间内没有 AF；
-   StreamGap 内没有事件；
-   MonitoringContext 结束时事件自然结束。

------------------------------------------------------------------------

# 第十五部分：与 Event Aggregator 的接口

## 66. Aggregator 输出给 Lifecycle

Lifecycle 订阅：

``` python
class EpisodeAggregationEvent:
    event_id: str

    action: str
    # episode_created / episode_updated /
    # episode_merged / episode_split /
    # episode_retracted / episode_reconciliation_required

    previous_event_ids: list[str]
    resulting_event_ids: list[str]

    previous_event_versions: list[int]
    resulting_event_versions: list[int]

    changed_candidate_ids: list[str]
    changed_assessment_ids: list[str]
    changed_gap_ids: list[str]

    event_time_affected_start: dict
    event_time_affected_end: dict

    aggregation_profile_id: str
    aggregation_profile_version: str

    knowledge_cutoff: dict
    repository_change_seq: int

    reason_codes: list[str]
    provenance: dict
```

## 67. Lifecycle 对不同 Aggregator Action 的处理

  -----------------------------------------------------------------------
  Aggregator Action                   Lifecycle 行为
  ----------------------------------- -----------------------------------
  `episode_created`                   初始化 `candidate`，运行 Activation
                                      Policy

  `episode_updated`                   重建 Evidence
                                      View，评估状态是否变化

  `episode_merged`                    对 Survivor Episode
                                      重新评估，不盲目继承旧状态

  `episode_split`                     对每个 Resulting Episode
                                      独立重新评估

  `episode_retracted`                 进入 `retracted`，保留历史

  `episode_reconciliation_required`   暂缓普通转换，先完成 Aggregator
                                      Reconciliation
  -----------------------------------------------------------------------

## 68. Lifecycle 不得反向改变 Aggregator 结构

如果 Lifecycle 发现：

-   两个 Episode 可能连续；
-   一个 Candidate 可能属于另一个 Episode；
-   一个 Episode 内部出现新的 Gap；
-   Negative Evidence 可能导致 Split；

必须通过 Reconciliation Request 通知 Aggregator。

不能直接修改：

-   Candidate IDs；
-   Episode Membership；
-   Support Intervals；
-   `event_time_start`；
-   `event_time_end`；
-   Merge / Split Relations。

------------------------------------------------------------------------

# 第十六部分：与 Health State Tracker 的接口

## 69. Tracker 消费已提交 Episode Version

Health State Tracker 只读取 Repository 中已经提交的 Episode Version。

Tracker 不负责：

-   判断 Candidate 是否足以激活；
-   判断终止阴性窗口数量；
-   判断 StreamGap 是否中断事件；
-   判断 Episode 是否 Censored；
-   Reopen Episode；
-   修改 Lifecycle Status。

## 70. Event Summary 投影

沿用 `V1_Patient_State_Schema_Design.md`：

``` python
class EventSummary:
    active_event_ids: list[str]
    recent_event_ids: list[str]

    candidate_event_count: int
    aggregated_episode_count: int

    first_episode_time: str | None
    latest_episode_time: str | None

    total_episode_duration_seconds: float | None

    af_burden: dict | None

    event_summary_period_start: str | None
    event_summary_period_end: str | None

    event_aggregation_profile_id: str
    event_aggregation_profile_version: str

    source_event_ids: list[str]
    updated_at: str
```

### 70.1 Active Event IDs

已有 Schema 将 `active_event_ids` 定义为当前尚未关闭的 Episode 引用。

为了避免 `interrupted` 和 `censored` 被误解释为当前正在活动，建议
Tracker 在实现时明确投影口径：

-   `candidate`：尚未关闭，正在等待激活判断；
-   `active`：当前满足活动策略；
-   `interrupted`：尚未解决，但当前无法观察连续性；
-   `closed`：已满足终止策略；
-   `censored`：观测结束，终止状态未知；
-   `retracted`：当前有效证据已撤回；
-   `aggregation_status = superseded`：不是当前有效 Episode Identity。

建议新增可选投影字段：

``` python
class EventSummaryExtension:
    unresolved_event_ids: list[str]
    interrupted_event_ids: list[str]
    censored_event_ids: list[str]
```

其中：

-   `active_event_ids` 建议只包含 `candidate` 和 `active`；
-   `unresolved_event_ids` 包含尚未解决的 Candidate / Active /
    Interrupted / Censored；
-   `interrupted_event_ids` 单独列出数据连续性不确定的 Episode；
-   `censored_event_ids` 单独列出观测结束但没有终止证据的 Episode。

这是对现有 Patient State Schema 的建议扩展，不应在未更新 Schema Version
的情况下静默加入必需字段。

## 71. Episode Count

必须分开：

``` text
candidate_event_count
    = 当前有效 EventCandidate 数量

aggregated_episode_count
    = 当前有效、非 Superseded、非 Retracted Episode Identity 数量
```

不能：

-   把 Event Version 数量当成 Episode 数量；
-   把 Candidate 数量当成 Episode 数量；
-   把 Merge 前后所有历史 Event ID 都计入当前 Episode Count；
-   把 Superseded Episode 计入当前 Episode Count；
-   把 Retracted Episode 计入当前有效 Episode Count。

## 72. AF Burden 与 Lifecycle Status

Tracker 的 AF Burden Calculator 已要求：

-   EventEpisode Version；
-   Event Status；
-   Event Time Start / End；
-   Monitoring Period；
-   Coverage Interval；
-   AF Burden Profile；
-   Knowledge Cutoff。

Lifecycle 必须提供明确状态和边界来源。

V1 约束：

-   `candidate` 不默认计入 AF Burden；
-   `interrupted` 不默认计入；
-   `censored` 不默认计入；
-   `retracted` 不计入；
-   `active` 是否计入部分时长由 Profile 明确决定；
-   `closed` 只有在 Episode Boundary / Duration Method
    满足要求时才可计入；
-   `candidate_supported_duration_seconds` 不等于临床 AF Duration；
-   如果无法确定分子或分母，`value = null`，不能估算补齐。

## 73. Snapshot 更新

Lifecycle 状态变化后：

1.  Repository 提交新 EventEpisode Version；
2.  Transactional Outbox 发布事件；
3.  Tracker 收到通知；
4.  Tracker 读取 Knowledge Cutoff 下最新有效 Episode Version；
5.  更新 Event Summary；
6.  按 Profile 重算 AF Burden；
7.  重算受影响 Trend；
8.  追加新的 PatientStateSnapshot；
9.  历史 Snapshot 保留旧 Event Version 引用。

------------------------------------------------------------------------

# 第十七部分：与 Rule Engine / Alert 的接口

## 74. Lifecycle 不直接生成 Alert

Event Lifecycle 只负责维护 Episode 状态。

它不负责：

-   Alert Threshold；
-   Alert Severity；
-   Alert Deduplication；
-   Alert Escalation；
-   Notification Channel；
-   Patient Message；
-   Clinician Message；
-   Treatment Recommendation。

这些由 Rule Engine / Alert Lifecycle 负责。

## 75. Lifecycle Outbox Event

建议：

``` python
class EventLifecycleOutboxEvent:
    outbox_id: str

    event_type: str
    # event.lifecycle.transitioned
    # event.lifecycle.updated
    # event.lifecycle.reopened
    # event.lifecycle.retracted
    # event.lifecycle.interrupted
    # event.lifecycle.censored
    # event.lifecycle.closed

    event_id: str
    event_version: int

    previous_status: str
    current_status: str

    transition_id: str

    reason_codes: list[str]

    event_time: dict | None
    availability_time: dict

    lifecycle_profile_id: str
    lifecycle_profile_version: str

    knowledge_cutoff: dict
    provenance: dict
```

## 76. Event Closed 不等于 Alert Resolved

已有 Patient State 和 Repository 设计明确区分 Event 与 Alert：

-   Event 表示系统识别到的事件；
-   Alert 表示系统根据规则或工作流生成的告警；
-   Event Closed 不自动等于 Alert Resolved；
-   Alert Resolved 不删除原始 Event。

例如：

``` text
Event E1:
    event_status = closed

Alert A1:
    alert_status = acknowledged
```

Event Lifecycle 不应擅自把 A1 改为 Resolved。

同样：

``` text
Event E1:
    event_status = retracted

Alert A1:
    alert_status = active
```

Lifecycle 只发布撤回事件，Alert Lifecycle 根据自己的规则决定是否更新。

## 77. Rule Engine 触发建议

Rule Engine 可以订阅：

-   Episode Activated；
-   Episode Closed；
-   Episode Interrupted；
-   Episode Censored；
-   Episode Reopened；
-   Episode Retracted；
-   Episode Reconciliation Required。

但是否触发 Alert 必须由独立 Rule Profile 决定。

V1 不连接真实临床通知渠道。

------------------------------------------------------------------------

# 第十八部分：与 LLM Judge Gate 的接口

## 78. LLM 不进入常规状态转换必经路径

V1 不建议每个窗口或每个 Episode 状态转换都调用 LLM。

原因：

-   Lifecycle 必须可重复；
-   状态转换需要明确证据；
-   LLM 输出具有非确定性；
-   调用成本随长程监测累积；
-   不应让自然语言判断绕过质量、时间和版本校验。

## 79. LLM Judge Gate 可以做什么

未来可以针对以下情况触发受控复核：

-   Positive / Negative Evidence Conflict；
-   Termination Assessment 长时间 Pending；
-   多个检测工具之间存在冲突；
-   Episode 被频繁 Reopen；
-   Episode Merge / Split 后仍存在不确定性；
-   高优先级事件需要解释性复核。

LLM Judge Gate 的输出应是：

``` python
class LifecycleReviewRecommendation:
    review_id: str

    event_id: str
    event_version: int

    recommendation: str
    # support_active
    # support_termination
    # insufficient_evidence
    # request_additional_measurement
    # request_human_review

    evidence_ids: list[str]
    explanation: str

    model_id: str
    model_version: str

    created_at: str
    provenance: dict
```

## 80. LLM 的权限边界

V1：

-   LLM 不直接写 `event_status`；
-   LLM 不直接关闭 Episode；
-   LLM 不直接 Reopen Episode；
-   LLM 不直接把 Gap 解释为 Negative；
-   LLM 不直接改变 Candidate Membership；
-   LLM 不直接改变 Episode Boundary；
-   LLM 只能提供带证据引用的 Review Recommendation；
-   最终状态仍由 Lifecycle Policy 和 Transition Guard 决定。

------------------------------------------------------------------------

# 第十九部分：Evaluation 与实验设计

## 81. Evaluation 目标

Lifecycle Evaluation 不只看状态转换是否执行成功，还要评价：

1.  Episode Activation 是否及时且准确；
2.  Termination 是否过早或过晚；
3.  是否把数据中断误判为事件结束；
4.  是否把监测结束误判为事件结束；
5.  是否能正确处理 Late Evidence；
6.  Reopen 是否准确；
7.  状态转换是否稳定；
8.  As-of Replay 是否确定；
9.  是否出现非法转换；
10. Lifecycle 是否对 Episode Duration / AF Burden 产生不当影响。

## 82. Lifecycle Evaluation 的 Ground Truth 隔离

Runtime Lifecycle 不允许读取：

-   专家 AF Episode 起止时间；
-   ReferenceAnnotation；
-   Evaluation Label；
-   测试集人工事件边界。

Evaluation Pipeline 可以在 Lifecycle Replay 完成后进行匹配。

数据划分应按 Patient / Record
级别进行，不能让同一长程记录的重叠窗口跨越训练、验证和测试。

Activation / Termination Policy 阈值只能在训练 /
验证数据上确定，最终测试集用于锁定后的评估。

## 83. Activation 指标

  -----------------------------------------------------------------------
  指标                                含义
  ----------------------------------- -----------------------------------
  Activation Precision                被激活 Episode 中匹配参考事件的比例

  Activation Sensitivity              参考事件中成功激活的比例

  False Activation Rate               单位监测时间内错误激活的 Episode
                                      数量

  Activation Delay                    从参考事件开始到系统激活的延迟

  Candidate-to-Active Conversion      Candidate Episode 中进入 Active
                                      的比例

  Activation Churn                    短时间内反复 Active / Candidate
                                      的次数
  -----------------------------------------------------------------------

如果 Episode Boundary 仍是 Candidate Support Envelope，Activation Delay
的边界解释必须谨慎，不得声称精确临床 onset 检测性能。

## 84. Termination 指标

  -----------------------------------------------------------------------
  指标                                含义
  ----------------------------------- -----------------------------------
  Termination Precision               被关闭 Episode 中正确终止的比例

  Termination Sensitivity             参考事件中成功判定终止的比例

  Premature Closure Rate              事件仍持续时被错误关闭的比例

  Closure Delay                       参考终止与系统确认关闭之间的延迟

  False Closure due to Gap            因数据中断错误关闭的次数

  Pending End Duration                Termination Assessment 从 Suspected
                                      到 Confirmed 的时间

  Termination Evidence Coverage       关闭判断所依赖的有效阴性覆盖
  -----------------------------------------------------------------------

只有当参考边界和系统 Boundary Method 可比时，才报告精确终止边界误差。

## 85. Interruption / Censoring 指标

  指标                           含义
  ------------------------------ ---------------------------------------
  Interruption Detection Rate    真实数据中断被识别的比例
  False Interruption Rate        正常连续数据被误判为中断的比例
  Censoring Rate                 观测结束但未能确认终止的 Episode 比例
  Censoring Reason Accuracy      删失原因识别正确率
  Gap Recovery Rate              数据恢复后同一 Episode 成功恢复的比例
  Continuity Misclassification   将中断误判为连续或终止的比例

## 86. Late Evidence / Reopen 指标

  指标                                    含义
  --------------------------------------- ---------------------------------------------
  Reopen Precision                        Reopen 后确实需要修正的比例
  Reopen Recall                           应该 Reopen 的 Episode 中成功重开的比例
  Late Evidence Reconciliation Accuracy   迟到证据导致的状态修订正确率
  Version Consistency                     Episode Version 与 Transition Record 一致性
  As-of Reproducibility                   相同 Knowledge Cutoff 重建结果的一致性
  Duplicate Transition Rate               重复 Outbox 导致的重复状态转换率

## 87. 关键消融实验

  Variant   策略
  --------- ----------------------------------------------
  L0        Candidate 创建后一直保持 Candidate，不做激活
  L1        单 Candidate 即激活
  L2        基于验证后的正向支持覆盖激活
  L3        加入 Quality Gate
  L4        加入有效阴性终止策略
  L5        加入 Watermark / Allowed Lateness
  L6        加入 Interruption / Censoring
  L7        加入 Late Evidence Reopen
  L8        完整 Lifecycle Policy

比较：

-   Activation Precision / Sensitivity；
-   False Activation Rate；
-   Premature Closure Rate；
-   Closure Delay；
-   False Closure due to Gap；
-   Censoring Rate；
-   Reopen Accuracy；
-   Transition Churn；
-   Replay Latency。

------------------------------------------------------------------------

# 第二十部分：测试与验收

## 88. 单元测试

### 88.1 Status / Transition

-   [ ] 六种 Lifecycle Status Schema 合法；
-   [ ] `pending_end` 不作为顶层 Lifecycle Status；
-   [ ] `stable` 不作为 Lifecycle Status；
-   [ ] `superseded` 由 Aggregator 管理；
-   [ ] 非法状态转换被拒绝；
-   [ ] 每次有效转换追加新 Episode Version；
-   [ ] 状态未发生语义变化时不创建冗余 Version；
-   [ ] 同一 Transition 重复提交幂等；
-   [ ] Transition Record 可追溯；
-   [ ] `retracted` 不被解释为临床 Negative。

### 88.2 Activation

-   [ ] 单 Candidate 可以创建 Candidate Episode；
-   [ ] 单 Candidate 不自动 Active，除非 Profile 明确允许；
-   [ ] 重叠 Candidate 不重复计算支持时间；
-   [ ] Unique Window Count 正确；
-   [ ] 低质量 Candidate 不满足质量门控；
-   [ ] Detection Failure 不作为激活证据；
-   [ ] Indeterminate 不作为 Negative；
-   [ ] Evidence Conflict 可阻止激活；
-   [ ] Activation Policy Version 可追溯。

### 88.3 Termination

-   [ ] 只有有效 Not Candidate 可作为终止候选证据；
-   [ ] 低质量 Not Candidate 不作为有效终止证据；
-   [ ] Indeterminate 不作为终止证据；
-   [ ] Not Evaluable 不作为终止证据；
-   [ ] Failed 不作为终止证据；
-   [ ] Missing Assessment 不作为终止证据；
-   [ ] StreamGap 不作为终止证据；
-   [ ] 与 Candidate Support 重叠的阴性窗口不直接确认终止；
-   [ ] 阴性窗口区间并集正确；
-   [ ] 重叠阴性窗口不重复计时；
-   [ ] Positive / Negative Conflict 被保留；
-   [ ] Watermark 不单独触发 Closed；
-   [ ] Termination Policy Version 可追溯；
-   [ ] 未验证 Boundary Method 时 Episode Duration 保持 null。

### 88.4 Interruption / Censoring

-   [ ] StreamGap 可触发 Interrupted；
-   [ ] Unusable Signal 不作为 Negative；
-   [ ] Processing Failure 不作为 Negative；
-   [ ] Missing Assessment 等待期限内不立即 Interrupted；
-   [ ] 超过等待期限可按 Profile 触发 Interrupted；
-   [ ] Interrupted 不等于 Closed；
-   [ ] Monitoring End 无终止证据时触发 Censored；
-   [ ] Censored 不等于 Closed；
-   [ ] Left Censoring 不伪造精确 Onset；
-   [ ] Gap 后恢复不自动合并 Episode；
-   [ ] 同一 Event ID 恢复需要 Aggregator Identity Confirmation。

### 88.5 Late Evidence / Retraction

-   [ ] Late Positive Evidence 可触发 Reopen；
-   [ ] 只有同一 Event ID 才允许 Reopen 原 Episode；
-   [ ] 新 Event ID 不得导致旧 Episode 自动 Reopen；
-   [ ] Late Negative Evidence 可推进 Termination Assessment；
-   [ ] Late Gap 可使 Closed 判断失效；
-   [ ] Late Quality Correction 可撤销原终止证据资格；
-   [ ] Candidate Retraction 可触发 Reconciliation；
-   [ ] 所有 Candidate 失效后 Episode 可变为 Retracted；
-   [ ] 历史 Closed / Active Version 不被覆盖；
-   [ ] Merge / Split 后每个新 Episode 独立评估。

## 89. 集成测试

### Test 1：单 Candidate Provisional Episode

输入：

``` text
C1 [0, 10) -> Candidate
```

预期：

-   Aggregator 创建一个 EventEpisode；
-   `aggregation_status = provisional`；
-   `event_status = candidate`；
-   不自动 Active；
-   不自动 Closed；
-   不产生临床确诊结论。

### Test 2：Activation Policy 满足

输入：

``` text
C1 [0, 10) -> Candidate
C2 [5, 15) -> Candidate
C3 [10, 20) -> Candidate
```

配置：测试 Profile 中 Activation Policy 所需条件已满足。

预期：

-   Support Union = `[0, 20)`；
-   不把三个窗口计为 30 秒；
-   Activation Assessment = satisfied；
-   `event_status = active`；
-   写入 Activation Assessment ID；
-   追加 Episode Version。

### Test 3：Activation Evidence 不足

输入：

``` text
C1 [0, 10) -> Candidate
```

配置：Activation Policy 要求更多有效正向覆盖。

预期：

-   `event_status = candidate`；
-   Activation Assessment = pending；
-   不生成 Active Alert；
-   后续窗口可以继续推动激活。

### Test 4：一个有效阴性窗口

输入：

``` text
C1 [0, 10) -> Candidate
N1 [10, 20) -> Valid Not Candidate
```

配置：终止策略要求多个窗口或更长覆盖。

预期：

-   N1 进入 Termination Assessment；
-   `termination_assessment.status = suspected / pending_confirmation`；
-   `event_status = active`；
-   不立即 Closed。

### Test 5：连续有效阴性满足终止策略

输入：

``` text
C1 [0, 10) -> Candidate

N1 [10, 20) -> Valid Not Candidate
N2 [15, 25) -> Valid Not Candidate
N3 [20, 30) -> Valid Not Candidate
```

配置：测试 Profile 中所需窗口数量、阴性覆盖和 Watermark 条件满足。

预期：

-   阴性区间按并集计算；
-   检查 Quality Gate；
-   检查没有正向冲突；
-   检查 Watermark；
-   `termination_assessment.status = confirmed`；
-   `event_status = closed`；
-   `event_time_end` 不被错误改写成确认时间；
-   Episode Duration 仍按 Boundary Method 决定。

### Test 6：阴性与正向 Candidate 冲突

输入：

``` text
C1 [0, 10) -> Candidate
N1 [10, 20) -> Not Candidate
C2 [15, 25) -> Candidate
```

预期：

-   N1 与 C2 冲突；
-   不直接 Closed；
-   Termination Assessment = rejected 或 pending；
-   Event Status 保持 Active；
-   冲突证据可追溯。

### Test 7：低质量窗口不能关闭 Episode

输入：

``` text
C1 -> Candidate
Q1 -> Unusable
Q2 -> Unusable
```

预期：

-   Q1 / Q2 不作为阴性；
-   不 Closed；
-   满足 Interruption Policy 时转 Interrupted；
-   保留 QualityAssessment ID。

### Test 8：StreamGap 触发 Interrupted

输入：

``` text
E1 = active
StreamGap occurs
```

预期：

-   `event_status = interrupted`；
-   `termination_assessment.status = unresolved_due_to_gap`；
-   不 Closed；
-   不将 Gap 计入阴性时长；
-   写入 InterruptionAssessment。

### Test 9：Missing Assessment 等待超时

输入：

``` text
Expected Window W2
No DetectionAssessment
```

预期：

-   等待期限内保持原状态；
-   超过 Profile Timeout 后才允许触发 Interruption；
-   Missing 不转换为 Not Candidate；
-   Timeout Reason 可追溯。

### Test 10：Monitoring End 导致 Censored

输入：

``` text
E1 = active
MonitoringContext = completed
No valid termination evidence
```

预期：

-   `event_status = censored`；
-   `right_censored = true`；
-   不 Closed；
-   不把 Monitoring End 当作 AF Termination；
-   Episode Duration 不自动填充。

### Test 11：Monitoring End 前已经满足终止条件

输入：

``` text
E1 = active
Valid termination evidence satisfies policy
MonitoringContext = completed
```

预期：

-   如果 Termination Policy 已经满足，状态为 Closed；
-   不因 MonitoringContext 完成而改为 Censored；
-   保留 TerminationAssessment；
-   Censoring 不覆盖已确认的终止状态。

### Test 12：Interrupted 后同一 Episode 恢复

输入：

``` text
E1 = active
StreamGap
E1 = interrupted

Later:
Aggregator keeps same Event ID
New valid Candidate arrives
```

预期：

-   Lifecycle 重新读取完整 Episode；
-   Aggregator Identity Confirmation 通过；
-   Activation / Resume Policy 满足；
-   `interrupted -> active`；
-   追加新 Episode Version；
-   保留中断历史。

### Test 13：Gap 后 Aggregator 创建新 Episode

输入：

``` text
E1 = interrupted
StreamGap remains unresolved

Later:
C2 belongs to E2
```

预期：

-   E1 不吸收 C2；
-   E1 保持 Interrupted；
-   E2 从 Candidate 开始；
-   保留 `possible_continuation` Relation；
-   不自动认定两个 Episode 连续。

### Test 14：Closed Episode 收到迟到正向证据

输入：

``` text
E1 = closed

Late Candidate C3:
Event Time overlaps E1
Availability Time is later

Aggregator retains Event ID E1
```

预期：

-   重建 Evidence View；
-   原 Termination Assessment 重新评估；
-   满足 Reopen Policy 后 `closed -> active`；
-   追加新 Version；
-   旧 Closed Version 保留；
-   Tracker 生成新 Snapshot。

### Test 15：Closed Episode 后出现一个全新 Episode

输入：

``` text
E1 = closed

Later:
Aggregator creates E2 with a different Event ID
```

预期：

-   E1 保持 Closed；
-   E2 从 Candidate 开始；
-   不因为新 Episode 出现就 Reopen E1；
-   两个 Episode 的身份关系由 Aggregator 决定。

### Test 16：Late Quality Correction

输入：

``` text
E1 = closed

Late Quality Correction:
Previously eligible negative windows become unusable
```

预期：

-   重新计算 Termination Assessment；
-   旧阴性窗口不再作为有效终止证据；
-   如果关闭条件不再成立，Lifecycle 可转为 Active 或 Interrupted；
-   追加新 Version；
-   保留旧 Closed Version。

### Test 17：Candidate Retraction

输入：

``` text
E1 = {C1, C2}

C1 and C2 are retracted
Aggregator emits episode_retracted
```

预期：

-   Lifecycle 转为 Retracted；
-   保留撤回原因和 Candidate IDs；
-   不将其解释为临床 Negative；
-   Tracker 当前有效 Episode Count 排除 E1。

### Test 18：Episode Merge / Split

输入：

``` text
Existing E1 = active
Existing E2 = closed

Aggregator merges E1 and E2 into E1
```

预期：

-   Lifecycle 不盲目继承 E1 或 E2 的状态；
-   对合并后的 Candidate Timeline 重新运行 Activation / Termination；
-   只对当前有效 Survivor 写 Lifecycle Version；
-   E2 的旧身份由 Aggregator 标记 Superseded；
-   保存完整 Lineage。

### Test 19：As-of Lifecycle

输入：

``` text
Candidate Event Time = 10:00
Candidate Availability Time = 10:05

Knowledge Cutoff A = 10:03
Knowledge Cutoff B = 10:06
```

预期：

-   Cutoff A 不可见 Candidate；
-   Cutoff B 可以使用 Candidate；
-   两个 As-of Lifecycle Result 分别可重建；
-   不把未来知识泄漏到历史状态。

### Test 20：重复 Outbox Event

输入同一个 `episode_updated` Outbox Event 两次。

预期：

-   Lifecycle 只处理一次语义变更；
-   不重复创建 Transition；
-   不重复追加 Episode Version；
-   不重复通知 Tracker / Rule Engine。

### Test 21：Aggregator / Lifecycle 并发提交

输入：

-   Aggregator 正在追加 Candidate Membership Version；
-   Lifecycle 同时准备追加 Active → Closed Version。

预期：

-   一个事务先提交；
-   另一个事务遇到 Version Conflict；
-   失败方重新读取最新 Version；
-   重新计算 Evidence View；
-   不丢失 Candidate Membership；
-   不覆盖新 Version。

### Test 22：Ground Truth 隔离

输入：

-   Runtime Repository 中有 Candidate / Assessment；
-   Evaluation Store 中有专家 Annotation。

预期：

-   Lifecycle Runtime 不读取 ReferenceAnnotation；
-   Evaluation Pipeline 在 Replay 完成后进行状态匹配；
-   不发生 Ground Truth Leakage。

## 90. End-to-end Replay 验收

至少选择一条经过数据审计的 IRIDIA-AF 记录：

``` text
IRIDIA-AF HDF5
      |
      v
Dataset Adapter
      |
      v
Signal Window & Streaming
      |
      +--> SignalWindow
      +--> StreamGap
      |
      v
ECG Processing Pipeline
      |
      +--> QualityAssessment
      +--> ECGObservation
      |
      v
Event Detection
      |
      +--> DetectionAssessment
      +--> EventCandidate
      |
      v
Event Aggregator
      |
      +--> EventEpisode
      +--> Candidate Membership
      +--> Support Intervals
      |
      v
Event Lifecycle
      |
      +--> candidate
      +--> active
      +--> interrupted
      +--> closed / censored / retracted
      |
      v
State Repository
      |
      +--> EventEpisode Versions
      +--> Lifecycle Transition Records
      +--> Outbox Events
      |
      v
Health State Tracker
      |
      v
PatientStateSnapshot
```

验收要求：

-   [ ] Candidate 可追溯到 Source Window；
-   [ ] Episode 可追溯到 Candidate 和 Assessment；
-   [ ] Lifecycle Status 与 Aggregation Status 分离；
-   [ ] `candidate` 不自动等于 `active`；
-   [ ] `active` 不被解释为临床确诊；
-   [ ] 终止需要有效后续证据；
-   [ ] 阴性区间按并集去重；
-   [ ] Gap 不被当作阴性；
-   [ ] Missing Assessment 不被当作阴性；
-   [ ] Interruption 不被当作 Closed；
-   [ ] Monitoring End 无终止证据时标记 Censored；
-   [ ] Closed 与 Censored 区分明确；
-   [ ] Late Evidence 可以触发 Reopen；
-   [ ] 新 Event ID 不导致旧 Episode 自动 Reopen；
-   [ ] Candidate Retraction 可触发 Retracted；
-   [ ] Merge / Split 后重新评估 Lifecycle；
-   [ ] Episode Version 不被覆盖；
-   [ ] Transition Record 完整；
-   [ ] Outbox 与 Episode Version 原子提交；
-   [ ] 并发冲突可恢复；
-   [ ] As-of Replay 无未来信息泄漏；
-   [ ] Ground Truth 不进入 Runtime；
-   [ ] Candidate-supported Duration 不冒充 AF Duration；
-   [ ] 相同输入和 Profile 重放结果确定。

------------------------------------------------------------------------

# 第二十一部分：V1 实施顺序

## 91. Step 1：固定 Lifecycle Contract

先定义：

-   `EventLifecycleProfile`
-   `ActivationAssessment`
-   `TerminationAssessment`
-   `InterruptionAssessment`
-   `CensoringAssessment`
-   `EventLifecycleTransition`
-   `EventLifecycleDecisionLog`
-   `EventLifecycleOutboxEvent`
-   `LifecycleEvidenceView`

完成 Schema Validation。

## 92. Step 2：实现 Lifecycle Status Machine

完成：

-   六种状态；
-   状态转换矩阵；
-   Transition Guard；
-   非法转换拒绝；
-   Transition Reason；
-   Event Version 追加；
-   Status History 查询。

## 93. Step 3：实现 Activation Evaluator

完成：

-   Candidate Revision Resolver；
-   Quality Gate；
-   Detection Profile Compatibility；
-   Unique Window Count；
-   Support Interval Union；
-   Activation Assessment；
-   Candidate → Active。

## 94. Step 4：实现 Termination Evaluator

完成：

-   Valid Not Candidate Resolver；
-   Negative Evidence Timeline；
-   Negative Interval Union；
-   Positive / Negative Conflict；
-   Termination Assessment；
-   Watermark Gate；
-   Active → Closed。

## 95. Step 5：实现 Interruption / Censoring

完成：

-   StreamGap；
-   Unusable Signal；
-   Processing Failure；
-   Missing Assessment Timeout；
-   Monitoring Pause / Complete；
-   Interrupted；
-   Censored；
-   Left / Right Censoring。

## 96. Step 6：实现 Late Evidence / Reopen / Retraction

完成：

-   Late Positive Evidence；
-   Late Negative Evidence；
-   Late Quality Correction；
-   Late Gap；
-   Reopen；
-   Candidate Retraction；
-   Episode Reconciliation。

## 97. Step 7：实现 Repository Version / Outbox

完成：

-   Episode Version；
-   Lifecycle Transition Record；
-   Decision Log；
-   Optimistic Concurrency；
-   Transactional Outbox；
-   Idempotency；
-   Recovery。

## 98. Step 8：与 Tracker / Rule Engine 联调

完成：

-   Event Summary Projection；
-   Active / Unresolved / Interrupted / Censored IDs；
-   AF Burden Input Contract；
-   Lifecycle Outbox；
-   Rule Engine Trigger；
-   Alert Lifecycle 分离。

## 99. Step 9：完成 Evaluation

完成：

-   Activation Precision / Sensitivity；
-   False Activation Rate；
-   Premature Closure Rate；
-   Closure Delay；
-   False Closure due to Gap；
-   Interruption Detection；
-   Censoring；
-   Reopen Accuracy；
-   Replay Determinism。

------------------------------------------------------------------------

# 第二十二部分：V1 暂不实现的功能

  -----------------------------------------------------------------------
  暂不实现                            原因
  ----------------------------------- -----------------------------------
  Lifecycle 内重新执行 AF 分类器      属于 ECG Processing / Event
                                      Detection

  Lifecycle 自己合并 / 拆分 Candidate 属于 Event Aggregator

  单 Candidate 无条件 Active          容易放大单窗口误报

  无 Candidate 就自动 Closed          缺失数据不等于阴性

  一个阴性窗口自动 Closed             缺少足够终止证据

  Indeterminate 作为终止证据          不确定不等于阴性

  Not Evaluable 作为终止证据          无法评估不等于阴性

  StreamGap 作为终止证据              数据缺失不代表生理终止

  Monitoring End 自动 Closed          观测结束不代表事件结束

  Watermark 单独触发 Closed           Watermark 不是生理证据

  把 Candidate Support End            窗口级证据无法提供精确边界
  当作临床终止                        

  未验证就计算 AF Episode Duration    缺少可靠 Boundary Method

  未验证就计算临床 AF Burden          时长和分母口径不充分

  LLM 直接修改 Lifecycle Status       非确定性和权限边界问题

  Lifecycle 直接生成 Alert            属于 Rule Engine

  Lifecycle 直接通知患者 / 医生       V1 不连接真实通知渠道

  Runtime 读取 Ground Truth           防止标签泄漏

  V1 引入复杂分布式消息系统           SQLite + Outbox 足以支持首轮
                                      Offline Replay
  -----------------------------------------------------------------------

------------------------------------------------------------------------

# 第二十三部分：待确认事项

  -----------------------------------------------------------------------------------------
  待确认事项                             当前建议                   确认方式
  -------------------------------------- -------------------------- -----------------------
  Activation 最小 Candidate 数量         不预设                     Validation Set

  Activation 正向覆盖时长                不预设                     Event-level Evaluation

  是否允许 Single Candidate Activation   V1 默认否，保留 Profile    消融实验
                                         开关                       

  `usable_with_caution`                  默认保守，Profile 控制     Quality-stratified
  是否可作为激活证据                                                Evaluation

  Termination 最小阴性窗口数             不预设                     Validation Set

  Termination 最小阴性覆盖时长           不预设                     Event-level Evaluation

  Termination 最小阴性覆盖率             不预设                     Validation Set

  阴性窗口是否必须完整位于正向支持之后   V1 默认是                  Window-level Boundary
                                                                    Experiment

  Watermark / Allowed Lateness           Replay Profile 配置        迟到数据实验

  Missing Assessment Timeout             配置化                     Pipeline Latency Audit

  Gap 后是否允许 Interval-censored       V1 默认否                  Gap Injection
  Closure                                                           Experiment

  Monitoring End 的 Censoring            无终止证据时标记 Censored  Replay 验证

  Closed Episode Reopen                  允许，但必须同 Event ID    Late Evidence Replay

  Retracted 是否作为 Lifecycle Status    建议增加，需 Schema Review Repository 联调

  `unresolved_event_ids`                 建议作为 Patient State     Tracker 联调
                                         扩展                       

  Episode Boundary Method                V1 不估计精确边界          Sample-localization
                                                                    验证

  AF Burden                              只有 Boundary Method       Tracker Evaluation
                                         验证后才报告               

  LLM Review                             非必经、无直接状态写权限   LLM Judge Gate 设计
  -----------------------------------------------------------------------------------------

------------------------------------------------------------------------

# 第二十四部分：与已有文档的对齐与必要修订

## 100. 对 Event Aggregator 的对齐

已有 `V1_Event_Aggregator_Design.md` 已定义：

-   EventEpisode Schema；
-   `event_status` 由 Lifecycle 管理；
-   `aggregation_status` 由 Aggregator 管理；
-   `candidate / active / closed / interrupted / censored`
    等生命周期语义示例；
-   Aggregator 不负责关闭 Episode；
-   Watermark 不等于临床终止；
-   Candidate Support Envelope 不等于精确 AF Onset / Termination；
-   `episode_retracted` Reconciliation Action；
-   Episode Version 不可覆盖；
-   Merge / Split Lineage；
-   Tracker 只读取已提交 Episode Version。

Lifecycle 直接消费 Aggregator 输出，不重新执行 Candidate Aggregation。

## 101. 对 State Repository 的对齐

已有 `V1_State_Repository_Design.md` 已定义：

-   `event_episode_heads`；
-   `event_episode_versions`；
-   `event_status`；
-   `latest_status`；
-   `supersedes_version`；
-   `change_reason`；
-   Event ID 稳定；
-   Lifecycle / Boundary Revision 新增 Version；
-   Snapshot 引用具体 Episode Version；
-   Repository 不决定 Merge / Split 策略；
-   Transactional Outbox；
-   至少一次投递和消费者幂等。

建议在实现时补充：

1.  Lifecycle Transition Record；
2.  Activation / Termination Assessment；
3.  Interruption / Censoring Assessment；
4.  Lifecycle Profile ID / Version；
5.  Knowledge Cutoff；
6.  Event-time Watermark；
7.  Lifecycle Decision Log；
8.  `retracted` 状态的 Schema 支持；
9.  Aggregator / Lifecycle 并发写入的 Optimistic Concurrency；
10. Lifecycle Outbox Event。

## 102. 对 Patient State Schema 的对齐

已有 `V1_Patient_State_Schema_Design.md` 已定义：

-   `active_event_ids`；
-   `recent_event_ids`；
-   `candidate_event_count`；
-   `aggregated_episode_count`；
-   Event Summary；
-   AF Burden；
-   Event 与 Alert 分离；
-   Event 关闭不等于 Alert 关闭；
-   Patient State 不重新实现 Event Lifecycle。

建议 Tracker 明确：

-   Active IDs 的状态映射；
-   Interrupted IDs 的单独投影；
-   Censored IDs 的单独投影；
-   Retracted / Superseded Episode 的排除规则；
-   AF Burden 的 Included Event Status；
-   Active Episode 的部分时长策略；
-   Censored Episode 的默认排除策略。

## 103. 对 Health State Tracker 的对齐

Tracker 只消费 Episode Version。

Lifecycle 状态变化后：

-   Event Summary 更新；
-   AF Burden 按 Profile 重算；
-   相关 Trend 重算；
-   Snapshot 追加新版本；
-   旧 Snapshot 保留旧 Event Version；
-   Tracker 不自行判断 Episode 是否结束。

## 104. 对 Event Detection 的对齐

Lifecycle 使用 Event Detection 已产出的：

-   EventCandidate；
-   DetectionAssessment；
-   Quality Gate 结果；
-   Detector / Detection Profile Version；
-   Candidate Revision / Supersedes；
-   `candidate / not_candidate / indeterminate / not_evaluable / failed`
    等检测状态。

Lifecycle 不重新执行检测，也不把不确定或不可评估状态当成阴性。

## 105. 对 Signal Window & Streaming 的对齐

Lifecycle 复用上游：

-   10 秒窗口；
-   5 秒步长；
-   左闭右开区间；
-   StreamGap；
-   不跨 Gap 生成完整模型窗口；
-   物理文件连续边界不自动拆分事件；
-   迟到数据和 Replay Cursor。

Lifecycle 不重新定义第二套时间轴。

------------------------------------------------------------------------

# 第二十五部分：最终设计结论

ECG Agent V1 的 Event Lifecycle 采用：

**EventEpisode Version → Lifecycle Evidence Resolution → Activation /
Termination / Interruption / Censoring Evaluation → Transition Guard →
Versioned Lifecycle Update → Repository Outbox → Tracker / Rule Engine**

必须遵守以下原则：

1.  Event Lifecycle 管理 Episode 的状态演化，不重新检测 AF。
2.  Event Aggregator 决定 Candidate Membership 和 Episode
    Identity；Lifecycle 不做 Merge / Split。
3.  `aggregation_status` 与 `event_status` 必须分离。
4.  `stable` 不等于 `closed`。
5.  `active` 不等于临床确诊 AF。
6.  一个 Candidate 可以创建 Provisional Episode，但不应无条件 Active。
7.  `pending_end` 是 Termination Assessment 状态，不是独立 Lifecycle
    Status。
8.  Episode 关闭必须有质量合格、检测成功、时间位置合理的后续证据。
9.  `not_candidate` 只有通过质量、Scope、Profile
    和时间门控后才能作为终止证据。
10. `indeterminate`、`not_evaluable`、`failed`、Missing、StreamGap 和
    Unusable Signal 都不能作为阴性。
11. 重叠阴性窗口必须按区间并集去重。
12. 与正向支持区间重叠的阴性窗口不能直接确认终止。
13. Watermark 只控制迟到数据稳定性，不提供生理终止证据。
14. Interrupted 表示连续性无法判断，不等于 Closed。
15. Censored 表示观测结束但终止未知，不等于 Closed。
16. Monitoring End 不能直接当作 AF Termination。
17. Candidate Support Envelope 不等于真实 AF onset / termination。
18. V1 不使用未经验证的 Episode Duration 计算临床 AF Burden。
19. Late Evidence 可以触发 Reopen，但必须保持同一个 Event ID 并经过
    Aggregator Reconciliation。
20. 新 Event ID 不应导致旧 Episode 自动 Reopen。
21. Candidate Retraction 不等于临床 Negative。
22. Merge / Split 后必须对当前有效 Episode 重新评估 Lifecycle。
23. Event ID 稳定，Lifecycle 状态变化通过新 Event Version 保存。
24. Repository 采用 Append-first、Optimistic Concurrency 和
    Transactional Outbox。
25. Tracker 只消费已提交 Episode Version，不自行判断生命周期。
26. Event Closed 不等于 Alert Resolved。
27. LLM Judge Gate 不直接修改 Lifecycle Status。
28. Runtime 不读取 Ground Truth。
29. 所有 Activation / Termination / Gap / Reopen 参数必须版本化。
30. 相同输入、相同 Profile 和相同 Knowledge Cutoff 必须得到确定性
    Lifecycle Decision。

**本模块最终目标：** 将 Event Aggregator 产生的 EventEpisode
转化为可持续追踪、可审计、可处理数据中断和迟到证据的生命周期对象，使 ECG
Agent
不仅能够识别一个候选事件，还能够判断当前证据是否支持继续追踪、何时可以结束、何时必须保持不确定，以及何时需要修订历史判断。

------------------------------------------------------------------------

# 参考依据

## A. ECG Agent 项目已有设计

1.  `V1_Event_Aggregator_Design.md`
    -   EventEpisode；
    -   `event_status` / `aggregation_status` 分离；
    -   Candidate Support Envelope；
    -   Gap / Negative Evidence；
    -   Watermark；
    -   Late Evidence Reconciliation；
    -   Merge / Split；
    -   `episode_retracted`。
2.  `V1_State_Repository_Design.md`
    -   `event_episode_heads`；
    -   `event_episode_versions`；
    -   稳定 Event ID；
    -   Lifecycle / Boundary Revision 追加版本；
    -   `latest_status`；
    -   Transactional Outbox；
    -   Idempotency；
    -   As-of Query；
    -   Optimistic Concurrency / Recovery。
3.  `V1_Patient_State_Schema_Design.md`
    -   Event Summary；
    -   `active_event_ids`；
    -   `recent_event_ids`；
    -   Candidate Count / Episode Count 分离；
    -   AF Burden；
    -   Event 与 Alert 分离；
    -   Patient State 不重复实现 Lifecycle。
4.  `V1_Health_State_Tracker_Design.md`
    -   Event Projector；
    -   Event Version 选择；
    -   Knowledge Cutoff；
    -   Event Summary；
    -   AF Burden Calculator；
    -   Snapshot Version；
    -   迟到数据重算。
5.  `V1_Data_Schema_and_Adapter_Design.md`
    -   EventCandidate / EventEpisode / Alert 分离；
    -   Runtime 与 Ground Truth 隔离；
    -   时间语义和来源追溯。
6.  `V1_Signal_Window_and_Streaming_Design.md`
    -   10 秒窗口、5 秒步长；
    -   左闭右开区间；
    -   StreamGap；
    -   物理文件边界与逻辑 Stream；
    -   迟到和乱序处理。
7.  `V1_ECG_Processing_Pipeline_Design.md`
    -   QualityAssessment；
    -   Processing Status；
    -   不可用信号和处理失败的区分。

## B. 设计状态说明

本文档是 ECG Agent V1 的工程设计基线。

以下参数仍需通过数据审计、Validation Set、Event-level Evaluation 和
Replay 实验确定：

-   Activation 最小 Candidate 数量；
-   Activation 正向支持时长；
-   Termination 最小阴性窗口数量；
-   Termination 阴性覆盖时长 / 覆盖率；
-   `usable_with_caution` 的资格；
-   Missing Assessment Timeout；
-   Allowed Lateness；
-   Gap 后关闭策略；
-   Reopen 策略；
-   Episode Boundary / Duration Method。

本文档不声称窗口级 Candidate 已经达到临床 AF Episode
起止边界检测性能，也不把 Lifecycle Status 解释为临床诊断。

**文档状态：V1.0 工程设计基线，待与 Event Aggregator、State
Repository、Health State Tracker 和 Rule Engine 联调。**

**下一步建议：** 设计 `V1_Rule_Engine_Design.md`，明确系统如何根据
Patient State、EventEpisode
Lifecycle、风险规则和监测策略生成可解释、可去重、可升级和可撤销的
Trigger / Alert Decision。
