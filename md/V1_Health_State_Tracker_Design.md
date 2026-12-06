# ECG Agent V1：Health State Tracker 设计

**文件名：** `V1_Health_State_Tracker_Design.md`\
**文档版本：** V1.0\
**日期：** 2026-12-02\
**状态：** V1 工程设计基线（待与 State Repository、Processing Pipeline
联调）\
**所属阶段：** 第一阶段------基础数据与患者状态

**上游文档：** - `V1_Use_Case_and_Dataset_Selection.md` -
`V1_Data_Schema_and_Adapter_Design.md` -
`V1_Signal_Window_and_Streaming_Design.md` -
`V1_ECG_Processing_Pipeline_Design.md` -
`V1_Patient_State_Schema_Design.md` - `V1_State_Repository_Design.md`

**下游模块：** - `Event Detection` - `Event Aggregator` -
`Rule Engine` - `Event Lifecycle` - `LLM Judge Gate` -
`Planner / Reactive Query / Proactive Workflow`

------------------------------------------------------------------------

# 0. 文档目的与核心决策

## 0.1 文档目的

`Patient State Schema`
已经定义了患者状态由哪些对象和字段组成；`State Repository`
已经定义了这些对象如何持久化、查询、版本化和恢复。

本文档进一步定义 **Health State Tracker 如何持续地把 Repository
中的新证据转换成新的 PatientStateSnapshot**。

Health State Tracker 负责：

1.  接收或发现新写入的
    SignalWindow、QualityAssessment、ECGObservation、EventCandidate、EventEpisode
    和 AlertRecord；
2.  校验输入对象的身份、Scope、时间语义和 Schema；
3.  判断新证据影响哪些状态字段、时间尺度和统计时间桶；
4.  更新 CurrentSignalState 和 CurrentPhysiologicalState；
5.  计算 Short-term、Medium-term 和 Long-term State；
6.  维护 DataCoverageSummary 和 UnresolvedItem；
7.  按配置更新 BaselineProfile；
8.  按配置计算 TrendSnapshot；
9.  根据 EventEpisode 和 AlertRecord 更新 EventSummary / AlertSummary；
10. 构建、校验并提交新的 PatientStateSnapshot；
11. 处理重复、迟到、乱序、更正、部分成功和恢复重算；
12. 为下游主动监测与 Agent 提供一致、可追溯、带时间语义的患者状态。

本文档定义**Tracker
的职责、内部组件、状态更新算法、聚合规则、配置契约、执行流程、异常处理和验收标准**。

本文档不负责：

-   读取 IRIDIA-AF、AFDB 等数据集原始文件；
-   生成 SignalWindow；
-   实现滤波、ECGFounder 预处理、R 峰检测、RR / HR 测量；
-   决定 AF 检测模型或工具；
-   将多个 EventCandidate 合并为 EventEpisode；
-   决定 EventEpisode 的 onset / termination；
-   定义临床诊断阈值或风险阈值；
-   生成告警触发规则；
-   生成自然语言诊断或治疗建议；
-   直接向患者或临床人员发送真实通知；
-   直接操作 SQLite 表或其他数据库底层接口。

## 0.2 V1 场景约束

V1 首个验证场景为：

**基于 IRIDIA-AF 长程 Holter ECG 的单导联纵向监测与 AF Episode
事件驱动分析。**

因此：

-   以 MonitoringContext-level State 为主要更新对象；
-   Patient-level State 接口保留，但不假设 V1 已具备多个真实监测上下文；
-   ECG Observation 来自单导联处理路径；
-   Lead I 是初始候选导联，是否锁定以数据审计为准；
-   通过 Offline Replay 模拟连续数据到达；
-   原始 ECG、QualityAssessment、ECGObservation 和 EventEpisode
    必须保持来源关系；
-   专家 AF Ground Truth 只用于 Evaluation，Tracker Runtime 不得读取；
-   V1 的 Long-term State
    只能描述当前记录或监测周期内的纵向变化，不能包装成多年临床病史；
-   V1
    不假设已经接入用药、症状、血压、血氧、实验室检查、超声或康复记录。

## 0.3 核心设计决策

  设计项                 V1 决策
  ---------------------- ------------------------------------------------------
  Tracker 定位           Evidence-to-State Projection
  输入来源               State Repository 中已持久化的结构化对象
  主要 Scope             MonitoringContext-level
  Patient-level          保留接口，按明确允许的 Context 集合汇总
  更新方式               增量触发 + 受影响范围重算
  首要正确性策略         可重复、可追溯、可重建，优先于过早优化
  Current State          按 Event Time、Availability Time、质量和处理状态选择
  Short / Medium State   根据 Monitoring Profile 定义的时间范围计算
  Long-term State        基于较长监测周期、Trend 和 Baseline 引用形成
  Overlapping Windows    按时间并集和非重叠贡献单元避免重复累计
  Candidate / Episode    分开计数，Tracker 不负责合并 Candidate
  AF burden              只根据 EventEpisode 和明确的分子、分母定义计算
  Coverage               基于时间区间并集，不直接累加重叠窗口时长
  Baseline               独立版本化，采用明确 Inclusion Policy
  Trend                  以时间桶为单位，迟到数据重算受影响桶
  As-of                  仅使用 Availability Time 不晚于知识截止点的证据
  迟到数据               新建 Snapshot Version，不修改旧 Snapshot
  重复数据               依赖 Repository 幂等 ID，不重复累计
  Snapshot               完整、不可变、可追溯
  LLM                    不进入常规状态计算路径
  临床判断               不由 Tracker 承担

## 0.4 Tracker 在整体架构中的位置

``` text
Dataset Adapter
      |
      v
Signal Window & Streaming
      |
      v
ECG Processing Pipeline
      |
      +--> SignalWindow
      +--> QualityAssessment
      +--> ECGObservation
      |
      v
State Repository
      |
      +--> Evidence History
      +--> State Update Job
      +--> Event / Baseline / Trend Versions
      +--> PatientStateSnapshot
      |
      v
Health State Tracker                 <-- 本文档
      |
      +--> Input / Scope Validation
      +--> Change Reader
      +--> Current State Selector
      +--> Timescale Aggregator
      +--> Coverage Calculator
      +--> Event / Alert Projector
      +--> Baseline Manager
      +--> Trend Manager
      +--> Snapshot Builder / Validator
      |
      v
State Repository.commit_state_projection()
      |
      +--> New Snapshot
      +--> State Head
      +--> Projection Checkpoint
      +--> Outbox Event
      |
      v
Rule Engine / Event Detection / Agent Core
```

注意：Event Detection 与 Event Aggregator 是独立模块。它们可以和 Tracker
并行消费 Observation，但 Tracker 只读取它们已经提交的 EventCandidate /
EventEpisode，不代替它们计算事件边界。

## 0.5 与上游文档的职责边界

  --------------------------------------------------------------------------------
  模块              输入              输出                       是否计算 Patient
                                                                 State
  ----------------- ----------------- -------------------------- -----------------
  Data Adapter      原始数据集文件    Canonical Record / Chunk   否

  Signal Window &   SignalChunk /     SignalWindow / Gap /       否
  Streaming         Stream            Replay Cursor              

  ECG Processing    SignalWindow      QualityAssessment /        否
  Pipeline                            ECGObservation             

  Event Detection   Observation /     EventCandidate             否
                    Quality                                      

  Event Aggregator  Candidate /       EventEpisode Version       否
                    时间证据                                     

  State Repository  结构化对象和      持久化、查询、版本、恢复   否
                    Snapshot                                     

  Health State      Repository        PatientStateSnapshot /     **是**
  Tracker           Evidence / Event  Baseline / Trend           
                    / Quality                                    

  Rule Engine       PatientState /    Trigger Decision / Alert   否
                    Event             Request                    

  Agent Core        Task /            Plan / Tool Calls /        否
                    PatientState /    Verified Result            
                    Evidence                                     
  --------------------------------------------------------------------------------

------------------------------------------------------------------------

# 第一部分：总体设计

## 1. Tracker 的核心职责

Health State Tracker 是一个**确定性的状态投影与聚合服务**。

它读取已经持久化的输入对象，按照固定版本的 Monitoring
Profile、Aggregation Profile 和 Baseline Inclusion Policy
计算状态，并通过 Repository 提交新的 Snapshot。

Tracker 不是一个自由推理
Agent。它的核心计算应当尽量是可解释、可测试、可重放的确定性逻辑。

### 1.1 Tracker 必须回答的问题

-   新 Observation 到达后，Current HR / Rhythm 是否需要更新？
-   新窗口是否改变 Short-term State？
-   新数据是否影响 Medium-term 统计？
-   迟到数据会影响哪些历史时间桶？
-   新 EventEpisode Version 是否改变 Event Summary？
-   当前 Coverage 是否因 Gap 或低质量区间发生变化？
-   Baseline 是否满足更新条件？
-   哪些 TrendSnapshot 需要重算？
-   当前 Snapshot 是否应标记为 `partial` 或 `stale`？
-   新状态是否可以安全提交？
-   如果提交冲突或进程崩溃，怎样恢复？

### 1.2 Tracker 不应该回答的问题

-   当前窗口是不是 AF？------由 ECG Processing / Event Detection
    提供证据；
-   两个 Candidate 是否属于同一个 Episode？------由 Event Aggregator
    决定；
-   这个 Episode 是否需要告警？------由 Rule Engine 决定；
-   患者是否需要改变治疗？------不属于 V1 Tracker；
-   应该调用哪个 LLM 工具？------由 Agent Planner 决定。

## 2. Tracker 内部组件

``` text
State Update Job
       |
       v
1. Change Reader
       |
       v
2. Input Validator & Scope Resolver
       |
       v
3. Impact Analyzer
       |
       +-----------------------------+
       |             |               |
       v             v               v
4. Current       5. Timescale     6. Coverage
   State            Aggregator       Calculator
   Selector
       |             |               |
       +-------------+---------------+
                     |
          +----------+-----------+
          |          |           |
          v          v           v
     7. Event     8. Baseline  9. Trend
        Projector    Manager     Manager
          |          |           |
          +----------+-----------+
                     |
                     v
              10. Snapshot Builder
                     |
                     v
              11. State Validator
                     |
                     v
              12. Repository Commit
                     |
                     v
                 State Updated
```

  --------------------------------------------------------------------------------
  组件                    核心职责                         输出
  ----------------------- -------------------------------- -----------------------
  Change Reader           读取待投影的 Repository 变更     Change Batch

  Input Validator         校验对象结构、Scope 和时间语义   Validated Inputs

  Impact Analyzer         判断哪些状态和时间桶受影响       Impact Plan

  Current State Selector  选择最近有效观察和信号状态       Current State

  Timescale Aggregator    计算 Short / Medium / Long       StateWindowSummary
                          Summary                          

  Coverage Calculator     计算覆盖率、Gap 和质量时长       DataCoverageSummary

  Event Projector         汇总 Candidate / Episode / Alert EventSummary /
                                                           AlertSummary

  Baseline Manager        管理基线初始化、纳入和版本更新   BaselineProfile

  Trend Manager           计算和重算趋势时间桶             TrendSnapshot

  Snapshot Builder        组装完整 Snapshot                PatientStateSnapshot

  State Validator         校验字段和统计一致性             Validation Report

  Repository Committer    原子提交 Snapshot 和进度         Commit Result
  --------------------------------------------------------------------------------

## 3. V1 采用的计算策略：先保证正确，再优化增量

V1 不应一开始就为所有指标实现复杂的流式增量算法。

推荐采用：

**增量识别受影响范围 + 对受影响范围进行确定性重算。**

例如：

-   新 HR Observation：重算当前状态、Short-term 和覆盖该时间点的
    Medium-term 时间桶；
-   新 EventEpisode Version：重算涉及的 Event Summary、AF burden 和相关
    Trend 桶；
-   迟到
    Observation：重算它覆盖的历史时间桶，以及依赖这些时间桶的滚动摘要；
-   Baseline 定时刷新：重新读取参考期内符合条件的
    Observation，构建新版本；
-   Trend 定时刷新：重算到期时间桶和受迟到数据影响的时间桶。

这样可以先建立可信的结果，再通过真实 Replay
的耗时和数据库读写数据决定是否需要更复杂的增量聚合。

------------------------------------------------------------------------

# 第二部分：输入对象与更新触发

## 4. Tracker 的输入对象

Tracker 只接受 Repository 已经持久化、通过基础 Schema 校验的对象。

  ----------------------------------------------------------------------------
  输入对象                产生模块                Tracker 更新内容
  ----------------------- ----------------------- ----------------------------
  SignalWindow            Streaming               CurrentSignalState /
                                                  Coverage

  QualityAssessment       ECG Processing          Signal Quality / Coverage /
                                                  Unresolved Items

  ECGObservation          ECG Processing          Current Physiology / Short /
                                                  Medium / Trend

  EventCandidate          Event Detection         Candidate Summary

  EventEpisode Version    Event Aggregator        Event Summary / AF burden /
                                                  Trend

  AlertRecord Version     Rule Engine / Alert     Alert Summary
                          Lifecycle               

  HumanReviewRecord       Review Workflow         仅更新 Schema
                                                  已定义的审核引用或相关状态

  MonitoringContext       Monitoring Workflow     MonitoringStatus
  Status Change                                   

  Scheduled Refresh       Scheduler               Baseline / Trend / Timescale
                                                  Refresh

  Profile Version Change  Configuration           按新 Profile 重建受影响状态
                          Management              
  ----------------------------------------------------------------------------

### 4.1 不允许的输入

以下内容不得作为 Runtime Tracker 的输入：

-   Ground Truth AF onset / termination；
-   Evaluation ReferenceAnnotation；
-   测试集 Oracle Event；
-   尚未持久化的临时 LLM 推理结论；
-   未经过 Canonical Adapter 的任意模型输出；
-   无法确定 Patient / MonitoringContext Scope 的对象。

## 5. 更新触发类型

建议定义统一的 `StateUpdateTrigger`：

``` python
class StateUpdateTrigger:
    trigger_id: str

    trigger_type: str
    # evidence_appended
    # event_version_appended
    # alert_version_appended
    # monitoring_status_changed
    # scheduled_refresh
    # profile_changed
    # late_arrival_rebuild
    # manual_rebuild
    # recovery

    scope_type: str
    scope_id: str

    target_change_seq: int | None
    affected_object_ids: list[str]

    knowledge_time: dict
    replay_run_id: str | None

    requested_at: str
    requested_by: str
```

触发对象只说明"为什么需要更新"，不直接包含临床判断。

## 6. 更新任务与批处理

State Repository 已经定义
`StateUpdateJob`、`target_change_seq`、Ingestion Checkpoint 和 State
Projection Checkpoint。

Tracker 采用 Repository Job 驱动模式：

1.  Repository 持久化 Evidence；
2.  Repository 创建或合并对应 Scope 的 State Update Job；
3.  Tracker Worker 领取 Job；
4.  Tracker 读取该 Scope 在目标 `change_seq` 范围内的变更；
5.  Tracker 计算并提交 Snapshot；
6.  Repository 在 Snapshot Commit 事务中推进 Projection Checkpoint
    并完成 Job。

### 6.1 Job 合并

同一个 Scope 在 Tracker 尚未处理期间可能收到多个窗口的 Observation。

允许将多个待处理变更合并为一个 Job，但必须满足：

-   不丢失最小和最大 Change Sequence；
-   不丢失受影响的 Event Time 范围；
-   不丢失触发对象 ID 或可查询的变更记录；
-   迟到数据必须标记其历史影响范围；
-   不允许把不同 Patient / MonitoringContext Scope 合并为一个 Job。

### 6.2 一个窗口的多个输出

同一个 Processing Run 可能产生多个对象：

-   Raw QualityAssessment；
-   Processed QualityAssessment；
-   HR Observation；
-   RR Observation；
-   Rhythm Observation；
-   Model Observation。

建议 Processing Pipeline 在完成本窗口的预期输出后，以批量 Evidence
Append 的方式提交这些结果，Repository 创建一个可合并的 State Update
Job。

若 Pipeline 采用逐对象追加方式，Tracker
仍必须支持部分结果更新；后续对象到达时再产生新版本。不得假设多个
Observation 一定同时到达。

### 6.3 更新频率与 Snapshot 频率分离

Tracker 可以对每个新对象执行影响分析，但不要求每个对象都产生一份
Snapshot。

V1 建议：

-   重要的 Current State 变化：允许立即提交；
-   同一窗口的多项处理输出：优先合并后提交；
-   EventEpisode 生命周期变化：及时提交；
-   Trend：按时间桶完成或被迟到数据影响时提交；
-   Baseline：按配置的刷新策略提交；
-   无语义变化且水位未推进：返回 `no_change`。

具体频率由 Profile 和 Replay 实验确定，不能将 Snapshot 频率与 ECG
原始采样率绑定。

------------------------------------------------------------------------

# 第三部分：时间语义与 Scope

## 7. Scope 解析

Tracker 每次运行必须显式指定：

``` python
class TrackerScope:
    scope_type: str
    # monitoring_context / patient

    scope_id: str
    patient_id: str
    monitoring_context_id: str | None
```

V1 规则：

-   优先更新 `monitoring_context` Scope；
-   Patient Scope 只汇总被明确允许的 Monitoring Context；
-   不同 Dataset Namespace 不自动合并；
-   一个 MonitoringContext 不能关联多个 Patient；
-   所有输入对象必须与 Scope 匹配；
-   Scope 不匹配时拒绝更新并创建可审计错误。

## 8. 时间字段与知识截止点

Tracker 必须同时处理：

  --------------------------------------------------------------------------------
  时间                    含义                    使用方式
  ----------------------- ----------------------- --------------------------------
  Event Time              生理信号对应的时间      排列状态和统计时间轴

  Availability Time       证据何时可供系统使用    限制可见证据，避免未来信息泄漏

  Generated At            Snapshot 生成时间       记录状态计算时间

  Repository Commit Time  Snapshot 实际提交时间   审计持久化

  Valid Time              Baseline / Profile      版本适用范围
                          生效时间                

  Replay Knowledge Time   Offline Replay          As-of 和回放决策
                          模拟系统知识时钟        
  --------------------------------------------------------------------------------

### 8.1 Knowledge Cutoff

每次 Tracker Run 必须显式携带：

``` python
class KnowledgeCutoff:
    availability_time: dict
    event_time_watermark: dict | None
    time_domain_id: str
```

只允许使用：

``` text
evidence.availability_time <= knowledge_cutoff.availability_time
```

如果不同对象的时间域不同，必须先通过明确的时间映射处理；不能只因为两个相对时间数值相同就直接比较。

### 8.2 As-of 更新

对于历史知识截止点 T：

-   只读取 Availability Time 不晚于 T 的证据；
-   使用 T 时点适用的 Monitoring Profile；
-   使用指定 Tracker / Aggregation Profile Version；
-   不读取 T 之后才产生的 Event Version；
-   输出应标记为 Recorded As-of 或 Reconstructed As-of；
-   历史重建结果不能冒充当时实际已生成的 Snapshot。

### 8.3 迟到数据

例如：

``` text
当前已处理到 Event Time 10:30
新 Observation:
    event_time       = 10:10
    availability_time = 10:35
```

Tracker 必须：

1.  把 Observation 放入 10:10 对应的生理时间范围；
2.  记录它在 10:35 才可用；
3.  找出受影响的 Short / Medium / Trend 时间范围；
4.  重新计算受影响的状态；
5.  生成新的 Snapshot Version；
6.  保留 10:30 时已经提交的历史 Snapshot；
7.  不把 Current State 的生理时间错误回退到 10:10。

## 9. Event Time Watermark 与 Availability Watermark

Tracker 需要区分：

-   `availability_time_watermark`：已处理到的知识时间；
-   `event_time_watermark`：在当前处理策略下，已经完成状态投影的生理时间进度。

两者不能简单设置成相同值。

Event Time Watermark 的推进应考虑 Streaming / Replay
提供的窗口完成状态和迟到数据策略。Tracker 不自行假定"当前已收到的最大
Event Time 之前绝不会再有迟到数据"。

对于 V1 Offline Replay：

-   由 Replay / Streaming 提供明确的处理游标和完成信息；
-   Tracker 保存本次 Snapshot 纳入的最大 Change Sequence；
-   对迟到对象仍执行受影响范围重算；
-   记录重算原因和原始 Snapshot 引用。

------------------------------------------------------------------------

# 第四部分：输入校验与影响分析

## 10. Input Validator

所有输入在进入状态计算前必须通过校验。

### 10.1 身份校验

-   `patient_id` 必须存在；
-   `monitoring_context_id` 必须存在或符合 Patient-level 规则；
-   MonitoringContext 必须属于对应 Patient；
-   Dataset Namespace 必须明确；
-   Source Record / Stream / Window 引用必须一致；
-   EventEpisode 必须属于当前 MonitoringContext。

### 10.2 Schema 校验

-   Schema Version 必须受支持；
-   对象类型必须明确；
-   必需字段完整；
-   数值单位明确；
-   时间范围合法；
-   Source Reference 可解析；
-   工具和模型版本可追溯。

### 10.3 时间校验

-   Event Time Start 不晚于 Event Time End；
-   Availability Time 存在；
-   时间域可比较；
-   样本索引与采样率、窗口长度关系合理；
-   相对时间不得被当作 UTC；
-   Event Version 的时间边界必须来自 Event Aggregator。

### 10.4 质量和执行状态校验

-   `unusable` 不作为有效生理测量输入；
-   `unknown` 不默认等同 `usable`；
-   `usable_with_caution` 按 Profile 处理；
-   Processing Failure 不覆盖最近有效 Observation；
-   `analysis_unavailable` 不作为 `non_AF`；
-   未校准分数不转换为概率。

### 10.5 校验失败处理

  情况                       行为
  -------------------------- ----------------------------------
  Scope Mismatch             拒绝该对象进入当前 Scope
  Unsupported Schema         隔离并记录错误
  Missing Source Reference   不更新依赖该引用的状态
  Invalid Time               标记 unresolved，不参与时间统计
  Unknown Unit               对单位敏感的聚合拒绝计算
  Low Quality                保留质量证据，不纳入相应生理统计
  Tool Failure               保留失败状态，不覆盖最近有效测量
  Ground Truth Detected      拒绝并记录数据隔离违规

## 11. Impact Analyzer

Impact Analyzer 根据输入对象类型和时间范围生成 `ImpactPlan`。

``` python
class ImpactPlan:
    scope: dict

    trigger_object_ids: list[str]
    target_change_seq: int

    update_current_signal_state: bool
    update_current_physiological_state: bool

    affected_timescales: list[str]
    affected_metrics: list[str]

    affected_event_summary: bool
    affected_alert_summary: bool
    affected_coverage: bool

    affected_trend_buckets: list[dict]
    baseline_refresh_requested: bool

    rebuild_required: bool
    rebuild_reason: str | None
```

### 11.1 影响范围映射

  --------------------------------------------------------------------------------------------------------
  输入对象              Current      Current       Short      Medium      Long   Coverage Baseline / Trend
                         Signal   Physiology                                              
  ------------------- --------- ------------ ----------- ----------- --------- ---------- ----------------
  SignalWindow               是         间接          是          是        视         是 Coverage Trend
                                                                       Profile            

  QualityAssessment          是         可能          是          是        视         是 Quality /
                                                                       Profile            Coverage Trend

  HR Observation             否           是          是          是        视       可能 HR Trend /
                                                                       Profile            Baseline

  RR Observation             否           是          是          是        视       可能 RR Trend /
                                                                       Profile            Baseline

  Rhythm Observation         否           是          是          是        视       可能 Rhythm Trend
                                                                       Profile            

  EventCandidate             否           否   Candidate   Candidate        视         否 Candidate Trend
                                                 Summary     Summary   Profile            

  EventEpisode               否           否       Event       Event     Event       可能 Event / Burden
  Version                                        Summary   Summary / Summary /            Trend
                                                              Burden    Burden            

  Alert Version              否           否       Alert       Alert        视         否 通常不更新生理
                                                 Summary     Summary   Profile            Trend

  Monitoring Status          是           否        可能        可能      可能         是 Coverage Trend

  Profile Change           按需         按需        重建        重建      重建     按配置 按需重建
  --------------------------------------------------------------------------------------------------------

### 11.2 影响范围必须可解释

每次更新应记录：

-   哪些字段发生变化；
-   哪些时间桶被重算；
-   哪些输入对象触发更新；
-   使用了哪个 Profile Version；
-   哪些统计因数据不足未能更新；
-   是否需要完整 Rebuild。

------------------------------------------------------------------------

# 第五部分：Current State 更新

## 12. CurrentSignalState 更新

CurrentSignalState 描述最新信号接入和处理情况，不等于最新有效生理观察。

### 12.1 更新规则

Tracker 应维护至少以下概念：

-   最新已接收窗口；
-   当前生理时间轴上最新窗口；
-   最近一次成功处理窗口；
-   最近一次有效质量评估；
-   最近一次成功处理时间；
-   最近一次数据接收时间；
-   当前 Stream / Replay 状态。

### 12.2 最新窗口选择

优先根据：

1.  Scope；
2.  `time_domain_id`；
3.  Event Time End；
4.  Availability Time；
5.  Window / Processing Profile Version；
6.  稳定 Window ID；

确定可比较顺序。

迟到窗口可以更新"最近收到的数据时间"，但不能把当前生理时间轴的最新位置回退。

**与上游 Schema 的兼容说明：** 当前 `CurrentSignalState` 已包含
`latest_window_id`、Event Time、Availability Time 和
`last_data_received_time`，但没有单独区分 `latest_received_window_id` 与
`latest_event_time_window_id`。为避免乱序输入造成语义歧义，建议在实现前对
Schema 增加这两个可选字段，或明确 `latest_window_id` 只表示按 Event Time
选择的最新窗口。

## 13. CurrentPhysiologicalState 更新

CurrentPhysiologicalState 保存最近可用证据支持的生理观察。

### 13.1 选择规则

针对每种指标分别选择：

-   `latest_hr`
-   `latest_rhythm`
-   `latest_rr_summary`

选择顺序：

1.  Scope 匹配；
2.  Availability Time 不晚于 Knowledge Cutoff；
3.  Event Time 位于有效 Monitoring Context；
4.  Observation Schema 有效；
5.  工具执行状态满足 Profile 要求；
6.  相关质量评估满足该指标的质量策略；
7.  以 Event Time End 选择最近的有效观察；
8.  同一 Event Time 下以 Availability Time 和稳定 ID 做确定性
    Tie-break。

### 13.2 不能采用简单的"最后写入覆盖"

例如：

  窗口   Event Time   Availability Time   质量         HR
  ------ ------------ ------------------- ---------- ----
  W1     10:00        10:01               usable       72
  W2     10:05        10:06               usable       75
  W3     10:10        10:11               unusable     无
  W4     10:02        10:15               usable       73

在知识时间 10:16：

-   最新收到的窗口是 W4；
-   生理时间轴最新窗口是 W3；
-   最新有效 HR 仍可能来自 W2 或 W4，按有效性和 Event Time 选择；
-   W3 的低质量状态必须反映在 CurrentSignalState；
-   W4 的迟到属性必须保留；
-   不能把 W3 的失败结果当作 HR = 0 或正常。

### 13.3 新鲜度

`observation_freshness_seconds` 根据 Knowledge Cutoff 与最近有效
Observation 的 Event Time / Availability Time 语义计算。

对于相对时间数据，只能在相同 Time Domain 内计算时间差。

Freshness 阈值由 Monitoring Profile 配置。超过阈值时可以将状态标记为
`stale`，但不得删除最近有效 Observation。

### 13.4 Rhythm 状态

Tracker 不重新分类 Rhythm Label。

它只负责：

-   选择最新有效 RhythmObservation；
-   保留 `label`、`score` 和 `score_semantics`；
-   保留 Quality 和来源；
-   保留候选、不可判定和分析不可用之间的区别；
-   将未解决冲突写入 Unresolved Items。

若最新窗口的 Rhythm 分析失败，保留最近有效 Rhythm
Observation，同时暴露最新分析尝试失败或不可用的信息。

------------------------------------------------------------------------

# 第六部分：多时间尺度聚合

## 14. 时间尺度配置原则

Patient State Schema 定义 Short / Medium / Long 三层，但具体时间范围由
Monitoring Profile 决定。

Tracker 不应在代码中散落固定的：

-   Short Lookback；
-   Medium Lookback；
-   Long Lookback；
-   Aggregation Interval；
-   Trend Bucket；
-   Baseline Reference Period；
-   Minimum Coverage；
-   Freshness Threshold。

所有参数应进入版本化配置。

### 14.1 Aggregation Profile

``` yaml
aggregation_profile:
  profile_id: "iridia_af_state_aggregation"
  version: "1.0"

  short_term:
    enabled: true
    lookback_duration: "<configured>"
    aggregation_interval: "<configured>"
    minimum_valid_observations: "<configured>"
    minimum_valid_coverage: "<configured>"

  medium_term:
    enabled: true
    lookback_duration: "<configured>"
    aggregation_interval: "<configured>"
    minimum_valid_observations: "<configured>"
    minimum_valid_coverage: "<configured>"

  long_term:
    enabled: true
    lookback_duration: "<monitoring_context_or_configured>"
    aggregation_interval: "<configured>"

  contribution_grid:
    duration: "<configured>"
    overlap_policy: "single_winner_per_cell"

  quality_policy:
    usable: "include"
    usable_with_caution: "configurable"
    unusable: "exclude"
    unknown: "do_not_assume_usable"

  trend:
    bucket_duration: "<configured>"
    refresh_policy: "on_bucket_close_or_late_arrival"

  baseline:
    refresh_policy: "scheduled_or_minimum_new_data"
```

`<configured>` 是配置占位符，不代表运行时允许缺少值。Profile Validator
必须在启用相应功能前验证必需参数。

## 15. 通用 StateWindowSummary

每个时间尺度生成符合 Patient State Schema 的 `StateWindowSummary`：

-   `timescale`
-   `window_start_time`
-   `window_end_time`
-   `generated_at`
-   `summary_status`
-   `heart_rate_summary`
-   `rr_summary`
-   `rhythm_summary`
-   `event_summary`
-   `quality_summary`
-   `coverage_summary`
-   `source_observation_ids`
-   `source_event_ids`
-   `aggregation_profile_id`
-   `aggregation_profile_version`
-   `provenance`

### 15.1 Summary Status

  状态                  使用条件
  --------------------- ------------------------------------
  `complete`            必需数据满足 Profile 条件
  `partial`             部分指标可计算，部分缺失或质量不足
  `insufficient_data`   数据数量或有效覆盖不足
  `unavailable`         当前无可用输入

不允许把 `insufficient_data` 转成零值或正常状态。

## 16. Overlapping Window 去重

V1 Signal Window 使用重叠窗口策略。若每个窗口都直接计入 HR
Summary，重叠区间可能被重复统计。

例如：

``` text
W1 = [00:00, 00:10)
W2 = [00:05, 00:15)
W3 = [00:10, 00:20)
```

不能将三个 10 秒窗口简单相加为 30 秒有效数据。其时间并集只有 20 秒。

### 16.1 Coverage 去重

Coverage 一律根据时间区间并集计算：

``` text
received_duration = duration(union(received_intervals))
valid_duration    = duration(union(valid_intervals))
```

同一时间区间被多个重叠窗口覆盖，只计一次。

### 16.2 Measurement Summary 去重

对 HR 等窗口级 Measurement Observation，V1 建议采用固定的非重叠
`contribution_grid`：

1.  按 Profile 将统计范围划分为不重叠时间单元；
2.  找出覆盖每个时间单元的候选 Observation；
3.  先排除不满足质量和执行状态要求的 Observation；
4.  按 Profile 规定的确定性优先级选择一个代表 Observation；
5.  每个时间单元最多贡献一次；
6.  记录被选中的 Observation ID 和未选中的原因。

推荐的 Tie-break 顺序：

1.  质量等级更高；
2.  工具执行状态更完整；
3.  与时间单元中心的重叠比例更高；
4.  Availability Time 更早（在同一 Knowledge Cutoff 内）；
5.  稳定 Observation ID。

该策略是工程去重规则，不是临床判断。具体 contribution grid
大小需由实验确定。

### 16.3 RR Interval 去重

若 RR Observation 能提供 beat / interval ID，优先按稳定 ID 去重。

若只提供样本位置，应使用：

-   Time Domain；
-   Lead；
-   Source Record；
-   R Peak Sample Index；
-   相邻 R Peak 样本索引；

形成稳定 Interval Key。

若缺少可用于去重的身份字段，不应直接把重叠窗口中的 RR
列表拼接后统计。应将该能力标记为待补充的 Observation Schema 契约。

### 16.4 Candidate 去重

-   Candidate Count 按稳定 Candidate ID 统计；
-   不按 AF 阳性窗口数量直接替代；
-   同一个 Candidate 重复入库不重复累计；
-   Candidate 合并为 Episode 的规则由 Event Aggregator 负责。

## 17. Short-term State

目标：反映当前及最近一段时间的即时状态。

### 17.1 V1 计算字段

-   最近有效 HR；
-   HR mean / median / min / max；
-   有效 HR Observation 数量；
-   最近有效 Rhythm Observation；
-   AF Candidate Count；
-   Active Event IDs；
-   RR Summary；
-   Signal Quality Summary；
-   Valid Data Coverage；
-   Last Valid Observation Time。

### 17.2 更新规则

-   新 Observation 到达后，更新其覆盖的 Short Window；
-   新 QualityAssessment 到达后，重新评估对应时间单元；
-   EventEpisode Version 变化后，更新 Active Event 引用；
-   迟到 Observation 到达后，重算它覆盖的 Short Window；
-   Short Window 超过新鲜度阈值时，状态可以变为 `stale`；
-   无有效数据时返回 `insufficient_data` 或 `unavailable`。

### 17.3 不允许的推断

-   一个 AF Candidate 不等于 AF Episode；
-   没有 AF Candidate 不等于长期无 AF；
-   HR 均值正常不等于节律正常；
-   低质量信号不能被计作正常观察；
-   短期无异常不能自动改变 Baseline。

## 18. Medium-term State

目标：描述近期监测周期的变化和异常频率。

V1 字段包括：

-   HR mean / median / quantiles / range；
-   RR 汇总统计；
-   Candidate Count；
-   Episode Count；
-   Episode Total Duration；
-   AF burden；
-   Valid Coverage；
-   Low-quality Window Ratio；
-   Gap Count / Gap Duration；
-   Event Frequency / Time-bin Distribution。

### 18.1 计算规则

-   以 Profile 定义的 Medium Window 为统计范围；
-   HR / RR 采用去重后的贡献单元；
-   Candidate 与 Episode 分开计数；
-   Episode Duration 采用区间裁剪和并集；
-   AF burden 必须有明确分子、分母和 Coverage；
-   时间范围和 Profile Version 必须随 Summary 保存；
-   迟到数据只重算受影响的时间桶和窗口；
-   数据不足时输出 `partial` 或 `insufficient_data`。

## 19. Long-term State

目标：描述当前 Monitoring Context 中较长周期的状态、Baseline 和 Trend。

V1 Long-term State 不是患者多年健康史。IRIDIA-AF
单次记录只能支持记录级或监测周期级描述。

字段包括：

-   当前 BaselineProfile 引用；
-   HR / RR 长期分布摘要；
-   Rhythm 类别分布；
-   Episode Count；
-   Episode Total Duration；
-   AF burden；
-   Long-term Coverage；
-   TrendSnapshot References；
-   Baseline Version History；
-   Unresolved Data Quality Items。

### 19.1 计算策略

-   不重复加载全部原始 ECG；
-   优先读取已保存的 TrendSnapshot 和 EventEpisode Version；
-   若受迟到数据影响，则重算相应 Trend Bucket；
-   如需重建完整 Long-term State，按 Profile 范围读取证据；
-   记录覆盖率、时间范围和来源；
-   不跨 Monitoring Context 自动合并。

------------------------------------------------------------------------

# 第七部分：Data Coverage Calculator

## 20. Coverage 的输入

Coverage Calculator 读取：

-   SignalWindow；
-   SourceSpan / Stream Segment；
-   Gap / Stream Integrity Metadata；
-   QualityAssessment；
-   MonitoringContext Expected Duration（若可用）；
-   Window / Quality Profile Version。

Coverage
不是简单统计窗口数量，而是计算监测时间轴上数据实际存在、可分析和不可分析的范围。

## 21. Coverage 字段

输出遵循 `DataCoverageSummary`：

-   `period_start_time`
-   `period_end_time`
-   `expected_duration_seconds`
-   `received_duration_seconds`
-   `valid_duration_seconds`
-   `unusable_duration_seconds`
-   `missing_duration_seconds`
-   `coverage_ratio`
-   `valid_coverage_ratio`
-   `total_window_count`
-   `valid_window_count`
-   `caution_window_count`
-   `rejected_window_count`
-   `failed_window_count`
-   `gap_count`
-   `total_gap_duration_seconds`
-   `duplicate_window_count`
-   `out_of_order_window_count`
-   `quality_assessment_ids`
-   `calculation_profile_id`
-   `calculation_profile_version`

## 22. Coverage 计算口径

### 22.1 Received Duration

`received_duration_seconds`
表示目标时间范围内已接收到的有效原始信号时间并集。

不能对重叠 SignalWindow 的时长直接求和。

### 22.2 Valid Duration

`valid_duration_seconds` 表示满足 Coverage Profile
的质量条件、可用于相应分析的时间区间并集。

`usable_with_caution` 是否纳入 Valid Duration 由 Profile 决定。

### 22.3 Unusable Duration

`unusable_duration_seconds`
表示已经收到，但质量策略判定不可用于相应分析的时间区间并集。

### 22.4 Missing Duration

只有在 Expected Duration 已知时，才可以计算：

``` text
missing_duration =
    expected_duration - received_duration
```

若 Expected Duration 未知：

-   `missing_duration_seconds = null`；
-   `coverage_ratio = null`；
-   不得把未观测时段自动视为缺失或正常；
-   可以报告已接收时长和有效时长。

### 22.5 Valid Coverage Ratio

只有分母可确定时才计算：

``` text
valid_coverage_ratio =
    valid_duration / expected_duration
```

若项目采用其他分母定义，必须通过 Profile
明确标记，不能在不同患者或实验之间无说明地切换。

### 22.6 多质量阶段

Raw Signal Quality、Processed Signal Quality 和 Model Input Quality
是不同阶段。

Coverage Calculator 必须按分析用途选择质量阶段：

-   原始信号覆盖；
-   预处理后可用覆盖；
-   特定模型输入可用覆盖。

不能用模型输入质量结果覆盖原始信号质量，也不能将不同阶段的质量区间混成一个无定义的指标。

## 23. Coverage 与 State Status 的关系

  情况                     Tracker 行为
  ------------------------ -------------------------------------------------
  数据覆盖充分、质量可用   正常计算对应 Summary
  部分窗口质量不足         Summary 可为 `partial`
  Expected Duration 未知   覆盖率返回 null，但保留已知时长
  长时间 Gap               记录 Gap 与 UnresolvedItem
  最新窗口不可用           CurrentSignalState 反映不可用，保留最近有效测量
  质量评估缺失             质量状态为 unknown，不默认 usable
  重叠窗口                 按区间并集去重
  跨文件连续窗口           使用逻辑 Stream 时间轴，不把文件边界当 Gap
  未知长度 Gap             不推断精确 Gap Duration

------------------------------------------------------------------------

# 第八部分：Event / Alert Projection

## 24. Event Projector 的边界

Tracker 不负责生成 EventCandidate，也不负责将 Candidate 合并为
EventEpisode。

Event Projector 只读取 Event Detection / Event Aggregator
已经提交的对象和版本。

### 24.1 Candidate Summary

-   Candidate Count 按稳定 Candidate ID 统计；
-   保留候选时间范围；
-   保留来源 Observation ID；
-   不将 Candidate Count 转换成 Episode Count；
-   不因同一 Candidate 被多次通知而重复累计。

### 24.2 EventEpisode Summary

根据当前知识截止点下可用的 EventEpisode Version 计算：

-   Active Event IDs；
-   Recent Event IDs；
-   Aggregated Episode Count；
-   First Episode Time；
-   Latest Episode Time；
-   Total Episode Duration；
-   Event Summary Period；
-   Aggregator Profile ID / Version；
-   Source Event IDs。

### 24.3 Event Version 选择

-   同一个 Event ID 只选择 Availability Time 不晚于 Knowledge Cutoff
    的最新可用 Version；
-   不把未来生成的 Version 用于历史 Snapshot；
-   Event 边界修订后生成新的 Snapshot；
-   旧 Snapshot 继续引用旧 Event Version；
-   Event 拆分 / 合并关系由 Event Aggregator 提供，Tracker
    只按最新有效身份和关系统计。

## 25. AF Burden Calculator

AF burden 是 Tracker 中需要重点验证的派生指标。

### 25.1 计算输入

-   EventEpisode Version；
-   Event Status；
-   Event Time Start / End；
-   Monitoring Period；
-   Coverage Interval；
-   AF Burden Profile；
-   Knowledge Cutoff。

### 25.2 分子

分子来自符合 Profile 规则的 AF EventEpisode 时间区间。

计算步骤：

1.  选择 Availability Time 不晚于 Knowledge Cutoff 的 Episode Version；
2.  根据 Profile 选择可纳入的 Event Status；
3.  将 Episode 区间裁剪到目标统计 Period；
4.  处理活动 Episode：按 Profile 决定是否使用截至当前已观察时长；
5.  对所有纳入区间求时间并集；
6.  得到 `numerator_seconds`；
7.  保存 `included_event_ids` 和被排除区间。

不允许把重叠 Episode 的持续时间简单相加导致重复计算。

### 25.3 分母

分母必须由 Profile 明确选择：

-   `elapsed_monitoring_duration`；
-   `valid_monitoring_duration`；
-   `configured_eligible_duration`。

若分母无法可靠确定：

-   `denominator_seconds = null`；
-   `value = null`；
-   保存可计算的分子；
-   保存 Coverage 和质量状态；
-   不通过估算补出百分比。

### 25.4 AF Burden 输出

输出遵循 Schema 的 `BurdenMetric`：

-   metric_code；
-   value；
-   unit；
-   numerator_seconds；
-   denominator_seconds；
-   denominator_definition；
-   period_start_time；
-   period_end_time；
-   included_event_ids；
-   excluded_intervals；
-   coverage_ratio；
-   quality_status；
-   calculation_method；
-   calculation_version；
-   uncertainty。

### 25.5 Candidate 不进入 AF Episode Burden

EventCandidate 数量可以用于 Candidate Summary，但不能直接作为 AF Episode
Duration 或 AF burden 分子。

若未来需要 Candidate Burden，应建立独立指标，不与 Episode-based AF
burden 混淆。

## 26. Alert Summary

Tracker 只读取 AlertRecord 的已提交版本，更新：

-   Active Alert IDs；
-   Recent Alert IDs；
-   Active Alert Count；
-   Unresolved Alert Count；
-   Latest Alert Time；
-   Latest Alert Status；
-   Source Event IDs。

Event Closed 不代表 Alert 自动 Resolved；Alert Resolved 也不删除 Event
历史。

Tracker 不负责发送通知、重试通知或决定告警升级。

------------------------------------------------------------------------

# 第九部分：Baseline Manager

## 27. Baseline Manager 的职责

Baseline Manager 从患者自身历史有效 Observation 中构建
`BaselineProfile`。

Baseline 是 ECG-derived / monitoring
baseline，不是人群正常值、临床诊断阈值或患者完整临床健康史。

### 27.1 V1 指标

  指标             Baseline 内容                              输入
  ---------------- ------------------------------------------ --------------------
  HR               mean / median / quantiles / range          HR Observation
  RR               median / quantiles / variability summary   RR Observation
  Rhythm           类别分布与观察覆盖率                       Rhythm Observation
  AF Episode       历史事件频率与持续时间                     EventEpisode
  Signal Quality   质量状态分布                               QualityAssessment

## 28. Baseline 初始化状态机

``` text
NOT_CREATED
     |
     v
INITIALIZING
     |
     | 数据达到 Profile 的初始条件
     v
PROVISIONAL
     |
     | 质量、覆盖率和样本要求满足
     v
ACTIVE
     |
     +----> STALE
     |
     +----> RETIRED
```

状态含义：

  状态             说明
  ---------------- ----------------------------------------------
  `initializing`   正在收集初始参考数据
  `provisional`    有初步参考结果，但仍需更多有效数据或质量确认
  `active`         满足配置条件，可作为当前监测基线引用
  `stale`          已超过 Profile 规定的有效性或刷新条件
  `retired`        被后续版本替代或不再适用

具体样本数、有效覆盖率和参考期长度由 Baseline Profile
配置，不在代码中硬编码。

## 29. Baseline Inclusion Policy

每条候选 Observation 需要通过以下检查：

1.  Patient / MonitoringContext Scope 匹配；
2.  Event Time 位于 Reference Period；
3.  Availability Time 不晚于本次 Baseline Knowledge Cutoff；
4.  Observation Schema 有效；
5.  工具执行状态满足策略；
6.  质量状态满足策略；
7.  单位和测量定义一致；
8.  Processing / Aggregation Profile 兼容；
9.  未被更正或 Supersede；
10. 未命中 Profile 明确规定的排除条件。

### 29.1 异常期间处理

Baseline 是否排除以下区间，必须由 Inclusion Policy 明确配置：

-   `unusable` 或 `unknown` Quality；
-   不完整窗口；
-   工具运行失败；
-   未解决 Rhythm Conflict；
-   EventCandidate 期间；
-   Active EventEpisode 期间；
-   数据分布明显变化期间；
-   未验证的新工具版本或 Processing Profile 期间。

不能把所有最新窗口无条件加入 Baseline。

### 29.2 防止基线自我污染

V1 不应仅依据"当前 HR 与当前 Baseline 偏差较大"就自动把 Observation
排除，也不能仅因为新数据接近旧 Baseline 就无条件纳入。

建议：

-   使用独立的质量、执行状态和事件状态作为基础纳入条件；
-   如需统计离群排除，必须使用固定、版本化的规则；
-   保存所有 Included / Excluded Observation ID；
-   保存 Exclusion Reason；
-   Baseline 版本更新必须可重放；
-   不允许 LLM 自由决定某条 Observation 是否纳入。

## 30. Baseline 更新触发

建议使用以下触发：

-   初始数据达到最小样本要求；
-   达到 Profile 配置的新数据量；
-   到达计划刷新时间；
-   新数据更正影响 Reference Period；
-   Processing Profile 或 Inclusion Policy 变更；
-   人工审核确认需要重新建立参考期。

不要求每个 ECG Window 都重新计算 Baseline。

## 31. Baseline Version Commit

每次更新：

1.  读取旧 Baseline Version；
2.  根据固定 Reference Period 和 Inclusion Policy 选择输入；
3.  计算各 Metric Profile；
4.  计算样本数、有效时长、质量和覆盖率；
5.  记录 Included / Excluded Observation IDs；
6.  构建新的 BaselineProfile；
7.  保存新版本；
8.  新 Snapshot 引用新版本；
9.  旧 Baseline 保留，不覆盖。

若 Snapshot Commit 失败，新 Baseline 可以作为未被当前 Snapshot
引用的不可变候选版本保留，但不能在没有 Snapshot
引用的情况下被当作当前生效基线。

------------------------------------------------------------------------

# 第十部分：Trend Manager

## 32. Trend Manager 的职责

Trend Manager 根据时间桶和指标定义生成 `TrendSnapshot`。

V1 只要求描述性趋势，不直接输出"病情恶化""治疗无效"等临床结论。

## 33. V1 Trend 指标

  -----------------------------------------------------------------------
  Trend                   输入                    统计摘要
  ----------------------- ----------------------- -----------------------
  HR Trend                HR Observation          mean / median / min /
                                                  max / quantiles

  RR Trend                RR Observation          median / quantiles /
                                                  valid interval count

  Rhythm Trend            Rhythm Observation      类别计数 / Candidate
                                                  频率 / Indeterminate
                                                  比例

  AF Event Trend          EventEpisode            Episode Count /
                                                  Duration / Frequency

  AF Burden Trend         Episode + Coverage      Numerator / Denominator
                                                  / Burden

  Signal Quality Trend    QualityAssessment       Usable / Caution /
                                                  Unusable 比例

  Coverage Trend          SignalWindow / Gap      Received / Valid /
                                                  Missing Duration
  -----------------------------------------------------------------------

## 34. Trend Bucket 更新策略

### 34.1 Bucket 状态

``` text
OPEN
  |
  | 时间桶结束或达到刷新条件
  v
CLOSED_PROVISIONAL
  |
  | 迟到数据窗口结束 / 配置允许的修订周期
  v
FINALIZED
```

这里的 `FINALIZED`
表示当前统计版本在所用知识截止点下完成计算，不表示未来永远不会有迟到数据或更正。

### 34.2 新数据到达

-   找到其 Event Time 覆盖的 Bucket；
-   重新读取该 Bucket 内可用证据；
-   重新计算去重后的统计；
-   生成新的 TrendSnapshot Version 或新 ID；
-   保存旧版本和修订原因；
-   新 PatientStateSnapshot 引用当前适用版本。

### 34.3 迟到数据到达

迟到数据可能影响过去的 Trend Bucket。

Tracker 必须：

1.  根据 Event Time 定位受影响 Bucket；
2.  根据 Availability Time 保留它的知识可用时间；
3.  重算该 Bucket；
4.  重算依赖该 Bucket 的 Medium / Long Summary；
5.  创建新 Snapshot；
6.  保留历史 Snapshot。

### 34.4 Trend 方向

V1 可以保存：

-   `increasing`
-   `decreasing`
-   `stable`
-   `insufficient_data`
-   `unavailable`

趋势方向应是描述性统计，不应自动翻译成临床恶化或改善。

如果未来增加统计显著性检验或异常变化检测，应产生独立分析对象，记录算法、阈值和不确定性。

------------------------------------------------------------------------

# 第十一部分：Snapshot Builder 与 Validator

## 35. Snapshot Builder

Snapshot Builder 将各组件的计算结果组装为完整 `PatientStateSnapshot`。

必须包含：

-   Identity / Scope；
-   Snapshot ID / Version；
-   Schema Version；
-   Monitoring Profile ID / Version；
-   Snapshot Status；
-   Generated At；
-   As-of Event Time；
-   As-of Availability Time；
-   Event / Availability Watermark；
-   MonitoringStatus；
-   CurrentSignalState；
-   CurrentPhysiologicalState；
-   Short / Medium / Long State；
-   Baseline Reference；
-   Trend References；
-   EventSummary；
-   AlertSummary；
-   DataCoverageSummary；
-   Unresolved Items；
-   SourceRefs；
-   Provenance；
-   Created By。

### 35.1 Snapshot Status

  状态           语义
  -------------- --------------------------------------------
  `complete`     Profile 要求的字段均达到可用条件
  `partial`      部分状态可用，部分数据不足或质量受限
  `stale`        Snapshot 存在，但超过配置的新鲜度范围
  `rebuilding`   正在执行历史重建，不应作为最终当前结果发布

若某个可选 Baseline 尚处于 `initializing`，不一定阻止 Snapshot
生成；应由 Profile 定义其是否影响 Snapshot Status。

## 36. State Validator

提交前必须校验：

### 36.1 身份一致性

-   Patient ID 一致；
-   MonitoringContext 归属正确；
-   Scope Type 与 Scope ID 对应；
-   所有引用对象属于允许的 Scope。

### 36.2 时间一致性

-   Event Time Start \<= Event Time End；
-   Availability Time \<= Snapshot Knowledge Cutoff；
-   不跨 Time Domain 直接计算；
-   Summary 时间范围与来源数据一致；
-   Snapshot 不包含未来才可用的证据。

### 36.3 数值一致性

-   HR 单位为 BPM；
-   RR 单位明确；
-   统计样本数与实际输入一致；
-   Coverage Duration 不为负；
-   Valid Duration 不大于 Received Duration；
-   Unusable / Missing 区间计算口径明确；
-   Burden Numerator 不大于合理的统计范围；
-   Burden Denominator 与定义一致；
-   分母为 null 时 Burden Value 必须为 null；
-   事件持续时间不得重复累计重叠区间。

### 36.4 证据完整性

-   Summary 来源 ID 可查询；
-   Event Summary 使用明确 Episode Version；
-   Baseline / Trend Version 可查询；
-   Provenance 包含 Tracker 和 Profile Version；
-   输入对象 ID 完整；
-   Ground Truth 不在来源集合中。

### 36.5 状态语义

-   `unknown` 不映射为 `normal`；
-   `analysis_unavailable` 不映射为 `non_AF`；
-   Candidate Count 与 Episode Count 分开；
-   低质量区间不被默认视为无事件；
-   没有 Baseline 不伪造正常基线；
-   统计不足时使用明确状态。

------------------------------------------------------------------------

# 第十二部分：Tracker 执行流程

## 37. 标准增量更新流程

``` text
1. Repository claims StateUpdateJob
              |
              v
2. Read Current Snapshot + Projection Checkpoint
              |
              v
3. Read Scope Changes up to target_change_seq
              |
              v
4. Validate Scope / Schema / Time / References
              |
              v
5. Build ImpactPlan
              |
              v
6. Read Required Historical Evidence
              |
              v
7. Update CurrentSignalState
              |
              v
8. Update CurrentPhysiologicalState
              |
              v
9. Recompute affected Short / Medium State
              |
              v
10. Recompute Coverage
              |
              v
11. Update Event / Alert Summary
              |
              v
12. Refresh Baseline / Trend if triggered
              |
              v
13. Build PatientStateSnapshot
              |
              v
14. Validate Snapshot
              |
              v
15. Repository commits Projection Bundle
              |
              +--> Snapshot
              +--> State Head
              +--> Projection Checkpoint
              +--> Job Completion
              +--> Outbox Event
```

## 38. 核心伪代码

``` python
def process_state_update_job(job_id: str) -> StateUpdateResult:
    job = repository.claim_state_update_job(job_id)

    if job is None:
        return StateUpdateResult(status="no_change")

    scope = resolve_scope(job.scope)

    current = repository.get_current_snapshot(scope)
    projection_cursor = repository.get_projection_checkpoint(scope)

    changes = repository.list_scope_changes(
        scope=scope,
        after_change_seq=projection_cursor.last_applied_change_seq,
        through_change_seq=job.target_change_seq,
    )

    validated = input_validator.validate_batch(
        changes=changes,
        scope=scope,
        knowledge_cutoff=job.knowledge_time,
    )

    impact = impact_analyzer.build(
        validated_inputs=validated,
        current_snapshot=current,
        profile=profile_registry.get_active(scope),
    )

    if not impact.has_semantic_change:
        return repository.commit_no_change_projection(
            scope=scope,
            target_change_seq=job.target_change_seq,
            completed_job_ids=[job.job_id],
        )

    current_signal = current_state_selector.update_signal_state(
        current=current,
        inputs=validated,
        impact=impact,
    )

    current_physiology = current_state_selector.update_physiology_state(
        current=current,
        inputs=validated,
        impact=impact,
    )

    timescales = timescale_aggregator.recompute_affected(
        scope=scope,
        impact=impact,
        knowledge_cutoff=job.knowledge_time,
    )

    coverage = coverage_calculator.recompute_affected(
        scope=scope,
        impact=impact,
        knowledge_cutoff=job.knowledge_time,
    )

    events = event_projector.recompute_if_affected(
        scope=scope,
        impact=impact,
        knowledge_cutoff=job.knowledge_time,
    )

    baseline_result = baseline_manager.refresh_if_triggered(
        scope=scope,
        impact=impact,
        knowledge_cutoff=job.knowledge_time,
    )

    trends = trend_manager.recompute_if_affected(
        scope=scope,
        impact=impact,
        knowledge_cutoff=job.knowledge_time,
    )

    snapshot = snapshot_builder.build(
        scope=scope,
        current_signal=current_signal,
        current_physiology=current_physiology,
        timescales=timescales,
        coverage=coverage,
        events=events,
        baseline=baseline_result,
        trends=trends,
        provenance=build_provenance(job, validated, impact),
    )

    report = state_validator.validate(snapshot)

    if not report.is_valid:
        return StateUpdateResult(
            status="rejected",
            unresolved_items=report.errors,
        )

    return repository.commit_state_projection(
        snapshot=snapshot,
        expected_previous_version=current.state_version,
        source_change_seq=job.target_change_seq,
        completed_job_ids=[job.job_id],
        baseline_versions=baseline_result.new_versions,
        trend_snapshots=trends.new_snapshots,
    )
```

伪代码用于说明模块协作，不是要求最终 Python 实现必须逐字采用该函数结构。

## 39. 无变化更新

如果输入对象已持久化，但没有改变当前状态内容，也没有推进需要对外暴露的水位：

-   不必生成无意义 Snapshot；
-   返回 `no_change`；
-   仍必须正确推进已完成的 Projection Checkpoint；
-   Job 必须按 Repository 事务语义完成；
-   输入对象仍保留在 Evidence History。

若输入对象虽然没有改变 HR 数值，但改变了 Coverage、SourceRefs、Quality
或 Unresolved Items，则属于状态变化，不能返回 `no_change`。

------------------------------------------------------------------------

# 第十三部分：增量计算与重建

## 40. 增量计算范围

V1 采用以下策略：

  状态内容                    更新策略
  --------------------------- -------------------------------------------
  CurrentSignalState          根据最新有效窗口和处理状态更新
  CurrentPhysiologicalState   从最近有效 Observation 中选择
  Short-term                  重算受影响的滚动窗口
  Medium-term                 重算受影响时间桶 / 滚动窗口
  Long-term                   更新引用和相关汇总，必要时重建
  Coverage                    重算受影响时间区间并集
  Candidate Summary           按稳定 ID 增量计数或受影响范围重算
  Event Summary               根据最新 Episode Version 重算受影响范围
  AF Burden                   重算受影响统计 Period 的 Episode 区间并集
  Baseline                    按配置触发完整参考期重算
  Trend                       重算受影响 Bucket

## 41. 什么时候需要完整 Rebuild

以下情况应触发指定 Scope 或指定时间范围的 Rebuild：

-   Monitoring Profile 发生不兼容变更；
-   Aggregation Profile 发生影响统计语义的变更；
-   Baseline Inclusion Policy 发生变更；
-   发现历史 Observation 更正；
-   EventEpisode 大范围拆分 / 合并；
-   Checkpoint 或 Snapshot 完整性校验失败；
-   历史数据导入或重新处理；
-   Tracker 版本变更且结果语义不兼容；
-   发现旧版本计算存在确定性 Bug。

## 42. Rebuild 流程

``` text
Rebuild Request
      |
      v
Select Scope + Time Range + Knowledge Cutoff
      |
      v
Load Required Evidence Versions
      |
      v
Load Applicable Profile Versions
      |
      v
Recompute Current / Timescale / Coverage
      |
      v
Recompute Event Summary / Baseline / Trend
      |
      v
Build New Snapshot Version
      |
      v
Validate
      |
      v
Commit as Rebuild Snapshot
      |
      v
Keep Previous Snapshots Immutable
```

### 42.1 Rebuild 元数据

必须记录：

-   `rebuild_id`
-   `scope`
-   `target_time_range`
-   `knowledge_cutoff`
-   `source_change_seq`
-   `previous_snapshot_id`
-   `tracker_version`
-   `schema_version`
-   `monitoring_profile_version`
-   `aggregation_profile_version`
-   `baseline_policy_version`
-   `rebuild_reason`
-   `started_at`
-   `completed_at`
-   `result_status`

### 42.2 Rebuild 不等于改写历史

重建生成新 Snapshot Version。Recorded As-of
查询仍应返回历史时点实际提交的版本；Reconstructed As-of
则返回明确标记的重建结果。

------------------------------------------------------------------------

# 第十四部分：与 State Repository 的接口

## 43. Tracker 使用的 Repository API

Tracker 通过 Repository Interface 访问数据，不直接连接 SQLite。

``` python
class StateRepositoryForTracker(Protocol):

    # Job
    def claim_state_update_jobs(self, worker_id, limit): ...
    def get_state_update_job(self, job_id): ...
    def release_state_update_job(self, job_id, reason): ...

    # Scope / State
    def get_current_snapshot(self, scope): ...
    def get_snapshot(self, snapshot_id): ...
    def get_projection_checkpoint(self, scope): ...

    # Evidence
    def list_scope_changes(
        self,
        scope,
        after_change_seq: int,
        through_change_seq: int,
    ): ...

    def query_evidence(self, query): ...
    def get_evidence(self, object_id): ...

    # Event / Alert
    def query_event_episodes(self, query): ...
    def get_event_episode(self, event_id, version=None): ...
    def query_alerts(self, query): ...

    # Baseline / Trend
    def get_active_baseline(self, scope): ...
    def query_baseline_candidates(self, query): ...
    def save_baseline_profile(self, baseline): ...
    def query_trends(self, query): ...
    def save_trend_snapshot(self, trend): ...

    # Commit
    def commit_state_projection(self, request): ...
    def commit_no_change_projection(self, request): ...
```

## 44. 与现有 State Repository 文档需要对齐的接口

当前 `V1_State_Repository_Design.md` 已定义：

-   `append_evidence`
-   `get_evidence`
-   `query_evidence`
-   `get_current_snapshot`
-   `commit_snapshot`
-   `get_projection_checkpoint`
-   `StateUpdateJob`
-   `BaselineProfile` / `TrendSnapshot` 保存接口。

为了让 Tracker 能够可靠地工作，建议在 Repository 实现前补充以下接口：

### 44.1 `list_scope_changes`

按 `change_seq` 读取某个 Scope 的变更：

``` python
list_scope_changes(
    scope,
    after_change_seq,
    through_change_seq,
)
```

不能只依赖"查最近 N 条 Observation"，否则无法保证恢复时不漏处理。

### 44.2 `append_evidence_batch`

允许一个 Processing Run 的多个输出作为一批提交，并在同一事务中创建或合并
State Update Job。

### 44.3 `commit_state_projection`

建议扩展当前 `commit_snapshot`，让以下操作在同一事务内完成：

1.  保存本次新建的 Baseline / Trend 不可变版本；
2.  插入 PatientStateSnapshot；
3.  更新 State Head；
4.  推进 State Projection Checkpoint；
5.  标记 State Update Job 完成；
6.  插入 Outbox Event。

若 Baseline / Trend 在前置步骤已经保存，也必须确保它们在 Snapshot
成功引用前不会被误认为当前生效版本。

### 44.4 `commit_no_change_projection`

当输入已经被检查，但没有语义状态变化时，仍需推进 Projection Checkpoint
并完成 Job，不应为此伪造一个内容完全相同的 Snapshot。

### 44.5 CAS 冲突

若 `expected_previous_version` 与 Repository 当前版本不一致：

-   不得直接提交旧计算结果；
-   重新读取最新 Snapshot；
-   重新读取未处理的 Change；
-   重新构建受影响状态；
-   再次提交。

## 45. StateUpdateResult

沿用 Patient State Schema 的输出契约：

``` python
class StateUpdateResult:
    status: str
    # updated / no_change / rejected / partial / failed

    patient_id: str
    monitoring_context_id: str | None

    previous_state_version: int | None
    new_state_version: int | None
    snapshot_id: str | None

    affected_timescales: list[str]
    affected_metrics: list[str]

    unresolved_items: list[str]
    input_object_ids: list[str]

    update_reason: str
    created_at: str
```

可选扩展字段：

-   `processed_change_seq`
-   `rebuild_id`
-   `job_id`
-   `validation_errors`
-   `retryable`
-   `processing_duration_ms`

新增字段应在 Schema Version 中明确登记，不静默改变已有契约。

------------------------------------------------------------------------

# 第十五部分：错误处理与恢复

## 46. Tracker 错误分类

  错误                          行为
  ----------------------------- --------------------------------------
  `scope_mismatch`              拒绝当前对象
  `schema_validation_error`     隔离输入，不更新依赖字段
  `time_domain_mismatch`        拒绝相关时间聚合
  `missing_reference`           标记 unresolved，等待引用补齐
  `quality_insufficient`        记录质量问题，不生成生理正常结论
  `tool_output_invalid`         不纳入对应 Observation 统计
  `idempotency_duplicate`       不重复累计
  `late_arrival`                重算受影响历史范围
  `event_version_conflict`      重新读取 Event Head
  `snapshot_version_conflict`   重新读取 Snapshot 并重算
  `repository_unavailable`      保留 Job，等待重试
  `profile_missing`             停止对应计算，不使用默认配置
  `profile_incompatible`        要求 Rebuild 或显式迁移
  `baseline_not_ready`          保留 initializing / provisional 状态
  `trend_insufficient_data`     保存 unavailable / insufficient_data
  `ground_truth_leakage`        拒绝处理并记录严重错误

## 47. 部分成功

Tracker 应支持部分字段成功：

例如：

-   HR Observation 有效；
-   Rhythm Model 失败；
-   QualityAssessment 可用；
-   RR 检测部分成功。

此时：

-   Current HR 可以更新；
-   Current Rhythm 保留最近有效结果，并暴露最新失败；
-   RR Summary 根据有效 Interval 数量决定是否可用；
-   Coverage 正常更新；
-   Snapshot 可以是 `partial`；
-   不允许因一个模型失败而丢弃其他有效结果；
-   不允许把失败的 Rhythm 分析写成 `non_AF`。

## 48. 重启恢复

Tracker 重启后：

1.  从 Repository 领取未完成 Job；
2.  读取 Scope 的 State Head；
3.  读取 Projection Checkpoint；
4.  从 `last_applied_change_seq` 之后重新读取变更；
5.  按目标 Change Sequence 重算；
6.  使用 CAS 提交；
7.  只有提交成功才推进 Projection Checkpoint；
8.  Outbox 由 Repository 的 Poller 单独投递。

Tracker 内存缓存丢失不应影响正确性。

## 49. 确定性与可复现

在相同条件下，Tracker 应得到一致结果：

-   相同 Evidence Version；
-   相同 Knowledge Cutoff；
-   相同 Monitoring Profile；
-   相同 Aggregation Profile；
-   相同 Baseline Inclusion Policy；
-   相同 Event Version；
-   相同 Tracker Version；
-   相同时间域和排序规则。

必须固定：

-   输入排序；
-   区间并集算法；
-   Observation Tie-break；
-   数值单位；
-   统计精度和舍入规则；
-   缺失数据处理；
-   Event Version 选择；
-   Baseline 纳入规则；
-   Trend Bucket 边界。

对于非确定性计算，必须记录随机种子或将其排除在 V1 确定性状态路径之外。

------------------------------------------------------------------------

# 第十六部分：配置管理

## 50. Monitoring Profile 组成

Tracker 至少读取以下版本化配置：

``` text
MonitoringProfile
    +---- StateTimescaleProfile
    +---- AggregationProfile
    +---- QualityPolicy
    +---- CoverageProfile
    +---- BaselineInclusionPolicy
    +---- TrendProfile
    +---- FreshnessPolicy
    +---- AFBurdenProfile
    +---- SnapshotPolicy
```

各 Profile
可以作为独立文件，也可以由一个总配置引用，但必须保存独立版本号和内容
Hash。

## 51. 配置示例

以下只展示配置结构，不给出未经实验确定的医学阈值：

``` yaml
monitoring_profile:
  profile_id: "iridia_af_singlelead_monitoring"
  version: "1.0"

  scope:
    primary: "monitoring_context"
    patient_aggregation: false

  state_timescales:
    short_term:
      enabled: true
      lookback_duration: "<required>"
    medium_term:
      enabled: true
      lookback_duration: "<required>"
    long_term:
      enabled: true
      lookback_duration: "<monitoring_context_or_required>"

  quality_policy:
    usable: "include"
    usable_with_caution: "configurable"
    unusable: "exclude"
    unknown: "not_assumed_usable"

  coverage:
    expected_duration_source: "monitoring_context_or_stream_metadata"
    interval_union: true
    overlapping_windows_count_once: true

  aggregation:
    contribution_grid_duration: "<required>"
    overlap_policy: "single_winner_per_cell"
    tie_break_policy:
      - "quality_rank"
      - "processing_status"
      - "overlap_ratio"
      - "availability_time"
      - "stable_object_id"

  baseline:
    enabled: true
    reference_period: "<required>"
    refresh_policy: "scheduled_or_minimum_new_data"
    inclusion_policy_id: "baseline-inclusion-v1"

  trend:
    enabled: true
    bucket_duration: "<required>"
    refresh_policy: "on_bucket_close_or_late_arrival"

  af_burden:
    denominator_definition: "<required_before_value_is_reported>"
    included_event_statuses: "<explicitly_configured>"
    active_episode_policy: "<explicitly_configured>"
    interval_union: true

  freshness:
    thresholds: "<configured_per_metric>"

  snapshot:
    commit_policy: "on_semantic_change"
    coalesce_processing_outputs: true
```

## 52. Profile 变更规则

-   Profile 必须版本化；
-   Snapshot 必须记录 Profile Version；
-   只改变展示字段的配置可以按兼容规则处理；
-   改变聚合口径、质量筛选、时间桶或 Burden
    分母定义时，必须触发受影响范围重建；
-   新旧 Profile 计算结果不能无标记地混在同一统计序列中；
-   不允许在运行中静默修改配置文件而不改变版本号。

------------------------------------------------------------------------

# 第十七部分：日志、监控与运行指标

## 53. Tracker Run Log

每次 Tracker Run 记录：

-   `tracker_run_id`
-   `job_id`
-   `scope`
-   `trigger_type`
-   `target_change_seq`
-   `processed_change_seq`
-   `input_object_ids`
-   `affected_timescales`
-   `affected_metrics`
-   `profile_versions`
-   `previous_snapshot_id`
-   `new_snapshot_id`
-   `result_status`
-   `validation_errors`
-   `retry_count`
-   `started_at`
-   `completed_at`
-   `duration_ms`

日志中不应复制完整 ECG 波形，也不应将不必要的患者敏感信息写入普通日志。

## 54. 运行指标

V1 至少监控：

  指标                                  目的
  ------------------------------------- ---------------------------------------------------
  `state_update_latency`                Evidence 可用到 Snapshot 提交的耗时
  `state_update_job_backlog`            待处理状态更新任务数量
  `snapshot_commit_rate`                Snapshot 提交频率
  `snapshot_commit_failure_rate`        提交失败比例
  `state_rebuild_duration`              历史重建耗时
  `late_arrival_rebuild_count`          迟到数据触发重算次数
  `duplicate_input_count`               重复输入数量
  `projection_lag`                      Evidence Change Seq 与 Projection Checkpoint 差距
  `baseline_refresh_duration`           Baseline 更新耗时
  `trend_recompute_duration`            Trend 重算耗时
  `coverage_calculation_duration`       Coverage 计算耗时
  `snapshot_validation_failure_count`   Snapshot 校验失败数量

这些是工程运行指标，不是临床性能指标。

------------------------------------------------------------------------

# 第十八部分：测试与验收

## 55. 单元测试

### 55.1 Input Validation

-   [ ] Scope 正确匹配；
-   [ ] 不同 Namespace 的同名患者不合并；
-   [ ] Unsupported Schema 被拒绝；
-   [ ] 无效时间范围不进入聚合；
-   [ ] 相对时间不伪造成 UTC；
-   [ ] Ground Truth 输入被拒绝；
-   [ ] 未知单位不进入单位敏感统计。

### 55.2 Current State

-   [ ] 最新有效 HR 被正确选择；
-   [ ] 最新低质量窗口不覆盖最近有效 HR；
-   [ ] 迟到 Observation 不使 Current State 回退；
-   [ ] Processing Failure 不覆盖最近成功结果；
-   [ ] Rhythm `analysis_unavailable` 不被映射为 `non_AF`；
-   [ ] 新鲜度超过配置阈值时正确标记 stale；
-   [ ] CurrentSignalState 与 CurrentPhysiologicalState 分开更新。

### 55.3 Timescale Aggregation

-   [ ] Short / Medium / Long 时间范围来自 Profile；
-   [ ] Summary 保存样本数和覆盖率；
-   [ ] 重叠窗口不重复累计时间；
-   [ ] HR Observation 不重复贡献同一时间单元；
-   [ ] RR Interval 能按稳定 ID 或样本位置去重；
-   [ ] Candidate Count 与 Episode Count 分开；
-   [ ] 数据不足时输出 insufficient_data；
-   [ ] 迟到数据触发受影响时间桶重算。

### 55.4 Coverage

-   [ ] Overlapping Window 使用时间并集；
-   [ ] Gap 不计入 Received / Valid Duration；
-   [ ] Expected Duration 未知时 Coverage Ratio 为 null；
-   [ ] Quality Unknown 不默认 usable；
-   [ ] Raw / Processed / Model Input Quality 分开；
-   [ ] 有效时长不大于接收时长；
-   [ ] 跨文件连续记录不被错误计为 Gap；
-   [ ] 未知长度 Gap 不伪造精确时长。

### 55.5 Event / Burden

-   [ ] Candidate 不直接变成 Episode；
-   [ ] Event ID 重复不重复计数；
-   [ ] Event Version 按 Knowledge Cutoff 选择；
-   [ ] Episode 时间区间正确裁剪到统计 Period；
-   [ ] 重叠 Episode Duration 使用区间并集；
-   [ ] Burden Numerator / Denominator / Definition 完整；
-   [ ] Denominator 为 null 时 Burden Value 为 null；
-   [ ] Active Episode 计入策略来自 Profile；
-   [ ] Alert 状态不由 Event 状态自动覆盖。

### 55.6 Baseline / Trend

-   [ ] Baseline 初始化状态正确；
-   [ ] Baseline 只纳入满足 Inclusion Policy 的 Observation；
-   [ ] Included / Excluded IDs 完整；
-   [ ] Baseline 新版本不覆盖旧版本；
-   [ ] Trend Bucket 时间边界正确；
-   [ ] 迟到数据重算受影响 Trend；
-   [ ] Trend 方向不被翻译为临床恶化结论；
-   [ ] Profile 版本变化触发必要重建。

## 56. 时间语义集成测试

### Test 1：正常按序输入

输入：

-   Event Time 按序；
-   Availability Time 按序；
-   每个 Window 有完整 Quality / HR / RR / Rhythm Observation。

预期：

-   Current State 按规则更新；
-   Short / Medium Summary 正确；
-   Coverage 不重复计数；
-   Snapshot Version 单调增加；
-   SourceRefs 完整。

### Test 2：迟到数据

输入：

``` text
已处理 Event Time = 10:30
新 Observation:
  Event Time = 10:10
  Availability Time = 10:35
```

预期：

-   旧 Snapshot 不变；
-   10:10 对应时间桶重算；
-   新 Snapshot 的知识时间不早于 10:35；
-   Current Physiological State 不错误回退；
-   Trend 和 Coverage 的受影响部分更新。

### Test 3：低质量窗口

输入：

-   W1 Quality = usable，HR = 72；
-   W2 Quality = unusable，无 HR；
-   W2 Event Time 晚于 W1。

预期：

-   CurrentSignalState 反映 W2；
-   CurrentPhysiologicalState 仍可引用 W1；
-   W2 记录 Unresolved Quality Item；
-   Coverage 按 Profile 统计；
-   不将 W2 解释为正常节律。

### Test 4：重复 Observation

输入同一 Observation ID 两次。

预期：

-   Repository 只保留一份对象；
-   Tracker 不重复计入统计；
-   不重复增加 Candidate Count；
-   不重复累计 Episode Duration；
-   Projection Checkpoint 正确推进。

### Test 5：Overlapping Windows

输入：

``` text
W1 = [0, 10)
W2 = [5, 15)
W3 = [10, 20)
```

预期：

-   Received Duration = 20 秒；
-   不按三个窗口相加成 30 秒；
-   HR Summary 按 Contribution Grid 每个时间单元最多贡献一次；
-   所有输入 Window ID 仍保留在证据历史中。

### Test 6：Event Version 修订

输入：

-   Event E v1；
-   Event E v2 修订起止时间；
-   两个版本 Availability Time 不同。

预期：

-   修订前 Snapshot 引用 v1；
-   修订后 Snapshot 引用 v2；
-   历史 Snapshot 不被覆盖；
-   AF burden 按新版本重新计算。

### Test 7：As-of 查询

输入：

-   Observation Event Time = 10:00；
-   Availability Time = 10:05；
-   两个知识截止点：10:03 和 10:06。

预期：

-   10:03 的状态不包含该 Observation；
-   10:06 的状态可以包含该 Observation；
-   重建结果明确标记为 Reconstructed As-of。

## 57. Baseline / Trend 测试

### Test 8：Baseline 数据不足

输入：有效 Observation 数量或覆盖率低于 Profile 要求。

预期：

-   Baseline 为 `initializing` 或 `provisional`；
-   不生成虚假的稳定基线；
-   Long-term State 明确标记 Baseline 不可用或未成熟。

### Test 9：Baseline 异常污染保护

输入：

-   正常质量 Observation；
-   低质量 Observation；
-   未解决 AF Candidate 期间的 Observation；
-   Active EventEpisode 期间的 Observation。

预期：

-   纳入 / 排除由 Inclusion Policy 决定；
-   每条数据有明确原因；
-   不因 Tracker 自身输出循环修改 Inclusion Policy。

### Test 10：Trend Late Arrival

输入：某个已计算 Bucket 收到迟到 Observation。

预期：

-   原 Trend Snapshot 保留；
-   新 Trend Snapshot 版本生成；
-   受影响的 Medium / Long Summary 更新；
-   新 Snapshot 指向新 Trend Version。

## 58. Repository 与故障恢复测试

-   [ ] Job 被领取后进程退出，可重新领取；
-   [ ] Tracker 计算中退出，不推进 Projection Checkpoint；
-   [ ] Snapshot Commit 失败，State Head 不变；
-   [ ] CAS 冲突后重新读取并计算；
-   [ ] Projection Checkpoint 与 Snapshot Commit 原子推进；
-   [ ] Outbox 失败不影响已提交 Snapshot；
-   [ ] 同一 Job 重试不重复累计统计；
-   [ ] Tracker 内存缓存丢失后能从 Repository 重建；
-   [ ] Rebuild 后相同输入与配置产生一致结果。

## 59. IRIDIA-AF 端到端验收

至少选择一条经过数据审计的 IRIDIA-AF 记录，完成：

``` text
HDF5 / Source
      |
      v
SignalWindow & Streaming
      |
      v
ECG Processing Pipeline
      |
      +--> QualityAssessment
      +--> ECGObservation
      |
      v
State Repository
      |
      v
Health State Tracker
      |
      +--> Current State
      +--> Short / Medium / Long State
      +--> Coverage
      +--> Baseline / Trend
      +--> Event Summary (Event Aggregator 接入后)
      |
      v
PatientStateSnapshot
      |
      v
Stop / Restart / Continue Replay
      |
      v
Compare with uninterrupted replay
```

验收要求：

-   [ ] 相同输入不会重复累计；
-   [ ] 迟到输入能触发历史重算；
-   [ ] Snapshot Version 单调递增；
-   [ ] Coverage 不因重叠窗口虚高；
-   [ ] Current State 不被低质量窗口覆盖；
-   [ ] Candidate 与 Episode 分开统计；
-   [ ] AF burden 分子、分母和 Coverage 完整；
-   [ ] Baseline / Trend Profile Version 可追溯；
-   [ ] 旧 Snapshot 不被覆盖；
-   [ ] Replay 重启后可恢复；
-   [ ] 相同输入、Profile 和 Tracker Version 得到一致结果；
-   [ ] Runtime 不读取 Ground Truth。

------------------------------------------------------------------------

# 第十九部分：V1 实施顺序

## 60. Step 1：固定 Tracker Contract

先实现：

-   `TrackerScope`
-   `KnowledgeCutoff`
-   `StateUpdateTrigger`
-   `ImpactPlan`
-   `StateUpdateResult`
-   `TrackerRunRecord`
-   `MonitoringProfile`
-   `AggregationProfile`
-   `BaselineInclusionPolicy`

先固定类型和接口，不急于实现全部聚合算法。

## 61. Step 2：实现最小 Current State Tracker

先支持：

-   SignalWindow；
-   QualityAssessment；
-   HR Observation；
-   RR Observation；
-   Rhythm Observation；
-   CurrentSignalState；
-   CurrentPhysiologicalState。

验收低质量窗口、迟到数据、重复数据和 As-of 语义。

## 62. Step 3：实现 Short-term Aggregator

先实现：

-   HR Summary；
-   RR Summary；
-   Rhythm Summary；
-   Candidate Count；
-   Active Event Reference；
-   Short-term Coverage；
-   Contribution Grid 去重。

## 63. Step 4：实现 Coverage Calculator

完成：

-   Received / Valid / Unusable Duration；
-   Gap；
-   Overlapping Window Union；
-   Expected Duration；
-   Coverage Ratio；
-   Quality Stage 选择。

## 64. Step 5：实现 Medium-term Aggregator

完成：

-   HR / RR 统计；
-   Rhythm Summary；
-   Candidate / Episode Summary；
-   Event Duration；
-   AF burden；
-   Coverage / Quality / Gap Summary。

EventEpisode 相关部分必须在 Event Aggregator
提供稳定对象和版本接口后联调。

## 65. Step 6：实现 Baseline Manager

完成：

-   Initializing / Provisional / Active 状态；
-   Inclusion Policy；
-   Included / Excluded Observation；
-   Baseline Metric；
-   Version Commit；
-   异常期间保护。

## 66. Step 7：实现 Trend Manager

完成：

-   Trend Bucket；
-   HR / RR / Rhythm / Event / Burden / Quality / Coverage Trend；
-   Late Arrival Recompute；
-   Trend Version；
-   Long-term State Reference。

## 67. Step 8：实现 Snapshot Builder / Validator

完成：

-   完整 Snapshot 组装；
-   来源引用；
-   Profile Version；
-   状态可用性；
-   数值一致性；
-   Snapshot Hash / Version；
-   Repository Commit。

## 68. Step 9：Replay / Recovery 联调

先完成一条真实记录的：

-   正常 Replay；
-   乱序输入；
-   重复输入；
-   迟到输入；
-   低质量区间；
-   Event Version 修订；
-   Stop / Restart；
-   Rebuild；
-   Snapshot 一致性比较。

------------------------------------------------------------------------

# 第二十部分：V1 不做的事情

  暂不实现                        原因
  ------------------------------- ---------------------------------------
  LLM 直接生成 Patient State      状态聚合必须确定性、可复现
  LLM 判断 HR / AF 是否正常       属于临床判断或模型分析，不是 Tracker
  Tracker 自己合并 AF Candidate   属于 Event Aggregator
  Tracker 自己检测 AF             属于 ECG Processing / Event Detection
  自动临床风险分层                需要明确任务、临床标准和验证
  自动药物 / 治疗建议             当前数据与安全机制不足
  多模态状态融合                  V1 仅单导联 ECG
  多年患者纵向基线                IRIDIA-AF 记录时长不支持
  复杂在线漂移检测                先完成描述性统计和可追溯基线
  分布式流计算                    单机 Replay 阶段不需要
  每个原始样本生成 Snapshot       计算和存储成本高，无必要
  自动跨数据集身份合并            患者身份依据不足
  Runtime 读取 Ground Truth       防止标签泄漏

------------------------------------------------------------------------

# 第二十一部分：待确认事项

  ----------------------------------------------------------------------------
  待确认事项              当前建议                     确认方式
  ----------------------- ---------------------------- -----------------------
  Short / Medium / Long   由 Profile                   Replay 实验
  时间范围                配置，不在代码写死           

  Contribution Grid 大小  与窗口步长和指标语义匹配     HR / RR 去重实验

  `usable_with_caution`   每种指标独立配置             Quality Benchmark
  是否纳入统计                                         

  Rhythm 最新值选择策略   最近有效                     单元测试
                          Observation，保留失败尝试    

  Baseline 最小样本数 /   配置项，不直接设医学阈值     数据审计
  覆盖率                                               

  Baseline 是否排除 AF    显式 Inclusion Policy        任务和专家评审
  Candidate / Active                                   
  Episode                                              

  AF burden 分母          固定一种 V1 口径并记录版本   Evaluation Protocol

  Active Episode 是否计入 显式配置                     Event Lifecycle 设计
  Burden                                               

  Trend Bucket 长度       由监测周期和目标确定         实验

  Snapshot Commit 频率    按语义变化和批次合并         Replay 性能测试

  Patient-level 聚合      V1 暂不默认开启              多 Context 数据可用后

  迟到数据重算范围        按受影响时间桶和滚动窗口     故障注入

  Tracker 多 Worker 并发  V1 单写入协调者              性能需求

  Schema 新增 latest      建议增加或明确既有字段语义   与 Patient State Schema
  received 字段                                        联审
  ----------------------------------------------------------------------------

------------------------------------------------------------------------

# 第二十二部分：与前后文档的对齐与必要修订

## 69. 对 Patient State Schema 的对齐

本文档遵守：

-   Patient-level / MonitoringContext-level 两级 Scope；
-   CurrentSignalState 与 CurrentPhysiologicalState 分离；
-   Short / Medium / Long 三层；
-   BaselineProfile 独立版本；
-   TrendSnapshot 独立对象；
-   EventCandidate / EventEpisode / Alert 分离；
-   AF burden 保存分子、分母、定义和 Coverage；
-   Quality 与 Physiology 分离；
-   Event Time / Availability Time / Snapshot Generated At 分离；
-   State Update Result 的既有状态枚举；
-   Ground Truth Runtime 隔离。

建议补充的最小 Schema 澄清：

1.  `CurrentSignalState.latest_window_id` 的语义需要明确是按 Event Time
    还是按最近接收时间选择；
2.  若需要同时表达两者，增加 `latest_received_window_id` 和
    `latest_event_time_window_id`；
3.  对 RR Interval 去重，确认 Observation 是否提供稳定 Interval ID 或 R
    Peak Sample Index；
4.  对状态重算，Provenance 建议增加 `source_change_seq` 或可追溯的
    Projection Range；
5.  对 Trend / Baseline 更正，明确 Snapshot 引用具体
    Version，而不只是逻辑 ID。

这些是为了让现有 Schema 可被确定性实现，不改变其总体设计方向。

## 70. 对 State Repository 的对齐

建议在 `V1_State_Repository_Design.md` 中补充：

-   `list_scope_changes(scope, after_change_seq, through_change_seq)`；
-   `append_evidence_batch()`；
-   `commit_state_projection()`；
-   `commit_no_change_projection()`；
-   Snapshot Commit 中 Baseline / Trend Version 的引用一致性；
-   Tracker Job 的 Claim / Lease / Retry 细节；
-   Scope-level Change Sequence 查询索引。

其中 `commit_state_projection()` 应保证 Snapshot、State Head、Projection
Checkpoint、Job Completion 和 Outbox 在同一事务中完成。

## 71. 对 ECG Processing Pipeline 的对齐

Processing Pipeline 应保证：

-   每个 Observation 有稳定 ID；
-   每个 Observation 有明确 Event Time / Availability Time；
-   HR / RR / Rhythm 分别有清晰的类型和单位；
-   每个 Observation 记录 Source Window；
-   QualityAssessment 指向具体 Target 和 Processing Stage；
-   工具失败不能生成伪正常 Observation；
-   RR Interval 最好能追溯到 R Peak Sample Index；
-   同一 Processing Run 的输出可批量提交或明确标记部分完成。

## 72. 对 Streaming 的对齐

Streaming 应提供：

-   稳定 Window ID；
-   明确 Window Start / End；
-   SourceSpan；
-   Gap / Duplicate / Out-of-order 信息；
-   Replay Knowledge Time；
-   Ingestion Checkpoint；
-   Window / Stream Profile Version；
-   迟到数据的可识别标记。

Tracker 不应重新实现 Streaming 的窗口和 Gap
识别逻辑，而是消费其结构化结果。

------------------------------------------------------------------------

# 第二十三部分：最终设计结论

ECG Agent V1 的 Health State Tracker 采用：

**Repository Evidence → Change Detection → Scope / Time Validation →
Impact Analysis → Current State + Timescale Aggregation + Coverage +
Event Projection → Baseline / Trend → Snapshot Validation → Atomic
Commit**

必须遵守以下原则：

1.  Tracker 是确定性的 Evidence-to-State Projection，不是自由推理
    Agent。
2.  Tracker 只消费 Repository 已持久化的结构化对象。
3.  Patient-level 与 MonitoringContext-level Scope 必须明确区分。
4.  CurrentSignalState 与 CurrentPhysiologicalState 分开更新。
5.  当前生理观察按 Event Time、Availability
    Time、质量和执行状态选择，不采用最后写入覆盖。
6.  Short / Medium / Long 的范围和聚合周期由版本化 Profile 决定。
7.  Overlapping Windows 必须通过时间并集和贡献单元避免重复统计。
8.  RR Interval 必须有稳定身份或可追溯样本索引，才能可靠去重。
9.  Coverage 以时间区间并集计算，Expected Duration 未知时不伪造 Coverage
    Ratio。
10. Candidate Count 与 Episode Count 分开。
11. EventEpisode 的生命周期和边界由 Event Aggregator 管理，Tracker
    只读取其版本。
12. AF burden 必须保留分子、分母、分母定义、Coverage 和计算版本。
13. Baseline 采用独立 Inclusion Policy
    和版本化更新，不无条件纳入新数据。
14. Trend 以时间桶计算，迟到数据触发受影响范围重算。
15. Event Time 与 Availability Time 分开，支持 Recorded As-of 和
    Reconstructed As-of。
16. 迟到数据生成新 Snapshot，不修改历史 Snapshot。
17. Tracker 不直接操作数据库，所有持久化经过 State Repository。
18. Snapshot、Head、Projection Checkpoint、Job Completion 和 Outbox
    必须遵守 Repository 的原子提交契约。
19. Runtime 不读取 Ground Truth。
20. V1 优先实现确定性、可重建和可测试的状态更新，再优化性能。
21. Tracker 不生成临床诊断、风险分层或治疗建议。

**本模块最终目标：** 将持续产生的 ECG
Observation、质量信息和事件状态转换为可信、可追溯、可恢复的患者纵向状态，使后续
Event Detection、Rule Engine、LLM Judge Gate 和 Agent Core
能够基于同一份持续更新的 Patient State 工作。

------------------------------------------------------------------------

# 参考依据

## A. ECG Agent 项目已有设计

1.  `V1_Patient_State_Schema_Design.md`
    -   Patient-level 与 MonitoringContext-level 两级 Scope；
    -   CurrentSignalState / CurrentPhysiologicalState；
    -   Short / Medium / Long State；
    -   BaselineProfile / TrendSnapshot；
    -   EventSummary / AlertSummary / DataCoverageSummary；
    -   Event Time / Availability Time / As-of State；
    -   State Update Contract；
    -   Health State Tracker 的既有职责边界与接口。
2.  `V1_State_Repository_Design.md`
    -   Append-only Evidence；
    -   Versioned Event / Baseline / Trend；
    -   Immutable PatientStateSnapshot；
    -   State Head；
    -   State Update Job；
    -   Ingestion / Projection Checkpoint；
    -   As-of Query；
    -   Transactional Outbox；
    -   Repository API 和恢复流程。
3.  `V1_Data_Schema_and_Adapter_Design.md`
    -   Canonical Entity；
    -   SignalWindow、QualityAssessment、ECGObservation、EventCandidate、EventEpisode；
    -   SourceSpan、DataProvenance 和 Ground Truth 隔离。
4.  `V1_Signal_Window_and_Streaming_Design.md`
    -   单导联模型输入路径；
    -   10 秒窗口、5 秒步长的 V1 起始配置；
    -   Gap、重复、乱序和 Replay；
    -   Event Time 与 Replay / Availability Time；
    -   Window 来源追溯。
5.  `V1_ECG_Processing_Pipeline_Design.md`
    -   单导联 ECG Processing；
    -   ECGFounder 单导联预处理 Adapter；
    -   原始与处理后 QualityAssessment；
    -   R Peak / RR / HR；
    -   RhythmObservation / AF Candidate；
    -   部分成功与工具失败语义。

## B. 设计边界说明

本文档是 ECG Agent V1 的工程设计基线。时间尺度、Coverage 策略、Baseline
Inclusion Policy、AF burden 分母和 Snapshot 频率仍需通过数据审计、Replay
实验和 Evaluation Protocol 确定。文中的接口扩展是为了让现有 Patient
State Schema 与 State Repository 可实现地衔接，不代表相关代码已经实现。

**文档状态：V1.0 工程设计基线，待与 State Repository、ECG Processing
Pipeline 和 Event Aggregator 联调。**

下一步建议进入第二阶段，先设计
`V1_Event_Detection_Design.md`，明确如何从
ECGObservation、QualityAssessment 和 RR 证据中产生可追溯的
EventCandidate，再由独立 Event Aggregator 形成 EventEpisode。
