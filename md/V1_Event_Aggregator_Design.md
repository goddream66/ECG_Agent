# ECG Agent V1：Event Aggregator 设计

**文件名：** `V1_Event_Aggregator_Design.md`  
**文档版本：** V1.0  
**日期：** 2026-12-02  
**状态：** V1 工程设计基线（待与 Event Detection、State Repository、Event Lifecycle 联调）  
**所属阶段：** 第二阶段——主动监测机制

**上游文档：**
- `V1_Data_Schema_and_Adapter_Design.md`
- `V1_Signal_Window_and_Streaming_Design.md`
- `V1_ECG_Processing_Pipeline_Design.md`
- `V1_Patient_State_Schema_Design.md`
- `V1_State_Repository_Design.md`
- `V1_Health_State_Tracker_Design.md`
- `V1_Event_Detection_Design.md`

**下游模块：**
- `V1_Event_Lifecycle_Design.md`
- `V1_Rule_Engine_Design.md`
- `V1_LLM_Judge_Gate_Design.md`
- `Health State Tracker`
- Agent Planner / Reactive Query / Proactive Workflow

---

# 0. 文档目的与核心决策

## 0.1 文档目的

`Event Detection` 已经定义如何从一个 SignalWindow 的结构化 ECG 证据中生成 `EventCandidate`。`State Repository` 已经定义 EventEpisode 的版本化持久化方式，但不负责决定 Candidate 如何合并、Episode 如何拆分。`Patient State Schema` 已经区分 EventCandidate、EventEpisode 和 PatientStateSnapshot：Candidate 是检测器提出的候选，Episode 是跨窗口聚合后的事件实例，Patient State 只保存事件摘要和引用。

本文档定义 **Event Aggregator 如何把多个时间相关、证据兼容的 EventCandidate 组织成 EventEpisode，并在迟到证据、更正证据或检测策略变化时重建受影响的事件结构**。

Event Aggregator 负责：

1. 消费 Repository 中已持久化的 EventCandidate、DetectionAssessment 和相关时间证据；
2. 按 Patient / MonitoringContext / Record / Stream / Event Type 组织候选；
3. 解析 Candidate 当前有效版本，排除已被 Supersede 或撤回的旧结果；
4. 检查候选的时间域、导联、Detector Profile 和 Aggregation Profile 兼容性；
5. 处理 10 秒窗口、5 秒步长带来的候选重叠；
6. 判断多个 Candidate 是否属于同一个 Episode；
7. 综合有效阴性证据、Indeterminate、Not Evaluable、StreamGap 和缺失窗口；
8. 维护 Episode 的 Candidate Membership、证据链、支持区间和时间范围；
9. 处理 Candidate 迟到、更正、Profile 变化、Episode 合并和拆分；
10. 生成可版本化、可追溯的 EventEpisode 更新；
11. 将 Episode 变化通知 Event Lifecycle 和 Health State Tracker。

本文档定义**事件聚合边界、输入契约、时间语义、Candidate 关联规则、Gap 与阴性证据策略、Episode Schema、合并 / 拆分算法、版本化、Repository 接口、Watermark、Evaluation 和验收标准**。

本文档不负责：

- 读取原始 HDF5 文件；
- 重新执行 ECG 滤波、R-Peak 检测、RR / HR 计算或 AF 分类；
- 重新判断单个 Window 是否为 AF Candidate；
- 把 Candidate 直接解释为临床确诊 AF；
- 在没有足够证据时推断精确 AF onset / termination；
- 代替 Event Lifecycle 管理 Episode 的完整生命周期状态机；
- 计算未经验证的临床 AF burden；
- 决定是否触发临床 Alert；
- 直接通知患者或医护人员；
- 生成治疗建议；
- 访问 Ground Truth Annotation。

## 0.2 V1 场景约束

V1 首个验证场景为：

**基于 IRIDIA-AF 长程 Holter ECG 的单导联 AF Candidate 跨窗口聚合与 Offline Replay。**

遵循上游设计：

- IRIDIA-AF 是首个验证数据集；
- V1 主处理路径只选择一个明确的单导联；
- Lead I 是初始候选导联，最终以数据审计结果为准；
- 原始 SignalWindow 初始配置为 10 秒窗口、5 秒步长；
- 窗口使用左闭右开区间 `[start, end)`；
- 不跨越 StreamGap 生成完整模型输入窗口；
- 物理文件边界如果已经确认连续，不自动创建新 Stream 或新 EventEpisode；
- EventCandidate 默认使用来源 SignalWindow 的完整支持区间；
- V1 只启用 `atrial_fibrillation` 一种 Event Type；
- Runtime 不读取专家 AF 起止时间；
- V1 通过 Offline Replay 验证乱序、迟到、重复和更正证据。

## 0.3 核心设计决策

| 设计项 | V1 决策 |
|---|---|
| 模块定位 | EventCandidate → EventEpisode |
| 首个 Event Type | `atrial_fibrillation` |
| 主要 Scope | MonitoringContext-level |
| 聚合粒度 | Candidate / Window-level evidence |
| 输入来源 | State Repository 中已持久化的 Candidate、Assessment、Window、Gap |
| 候选时间 | 使用 EventCandidate 的 Window Support Interval |
| 区间约定 | 左闭右开 `[start, end)` |
| 重叠候选 | 按时间区间并集和 Candidate Membership 处理，不按数量重复计时 |
| 默认合并 | 支持区间重叠或相接，且 Scope / Profile / Stream 兼容 |
| 默认 Gap Bridging | 不跨未知 Gap 自动合并；桥接阈值待验证 |
| 阴性证据 | 只使用质量合格、检测成功的 `not_candidate` Assessment |
| 不确定证据 | 不作为阴性，不自动关闭 Episode |
| 不可分析证据 | 不作为阴性，必须显式保留未知区间 |
| Episode 边界 | 默认是 Candidate Support Envelope，不是精确临床 onset / termination |
| 支持区间 | 保存区间并集，同时保留每个 Candidate 的原始区间 |
| Episode Duration | 与 Candidate-supported Duration 分开；V1 不冒充临床持续时间 |
| Episode Identity | 稳定 Event ID，生命周期和边界变化使用新 Version |
| Merge / Split | 由 Aggregator 决定，Repository 只保存结果和关系 |
| Lifecycle | Event Lifecycle 负责状态转换；Aggregator 不擅自关闭事件 |
| Watermark | Event Time Watermark + Availability / Knowledge Cutoff |
| 迟到数据 | 重算受影响时间范围，追加 Episode Version |
| Ground Truth | 仅 Evaluation 可访问 |
| LLM | 不进入常规 Candidate 聚合必经路径 |

## 0.4 Event Aggregator 在整体架构中的位置

```text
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
State Repository
          |
          v
Event Detection
          |
          +--> DetectionAssessment
          +--> EventCandidate
          |
          v
State Repository
          |
          v
Event Aggregator                    <-- 本文档
          |
          +--> Candidate Revision Resolver
          +--> Scope / Time / Profile Validator
          +--> Candidate Timeline Builder
          +--> Temporal Association Engine
          +--> Gap / Negative Evidence Analyzer
          +--> Episode Reconciler
          +--> Episode Version Builder
          |
          v
State Repository
          |
          v
Event Lifecycle
          |
          +--> Lifecycle State Machine
          +--> Episode Open / Close / Interrupt / Censor
          +--> Lifecycle History
          |
          +-----------------------------+
          |                             |
          v                             v
Health State Tracker               Rule Engine
          |                             |
          v                             v
PatientStateSnapshot              LLM Judge Gate / Agent
```

Event Aggregator 与 Event Lifecycle 必须分开：

- **Event Aggregator** 决定哪些 Candidate 属于同一 Episode、Episode 包含哪些证据、支持区间如何变化，以及何时需要 Merge / Split；
- **Event Lifecycle** 决定 Episode 当前处于什么生命周期状态，以及何时可以从候选状态进入活动、关闭、中断或删失等状态；
- **State Repository** 保存 Episode 版本和关系，不替 Aggregator 决定聚合策略；
- **Health State Tracker** 读取已持久化 Episode，更新 PatientStateSnapshot，不重新聚合 Candidate。

## 0.5 与上游模块的职责边界

| 模块 | 输入 | 输出 | 核心职责 |
|---|---|---|---|
| Signal Window & Streaming | SignalChunk / Stream | SignalWindow / StreamGap / Replay Cursor | 窗口、时间轴和连续性 |
| ECG Processing Pipeline | SignalWindow | QualityAssessment / ECGObservation | 信号处理和窗口级观察 |
| Event Detection | Window / Quality / Observation | DetectionAssessment / EventCandidate | 窗口级候选识别 |
| Event Aggregator | Candidate / Assessment / Gap | EventEpisode Version / Merge-Split Relation | 跨窗口事件组织 |
| Event Lifecycle | EventEpisode / 新证据 / Watermark | EventEpisode Lifecycle Version | Episode 生命周期 |
| Health State Tracker | Candidate / Episode / Alert | PatientStateSnapshot | 纵向状态投影 |
| Rule Engine | Episode / Patient State / Rules | Trigger Decision / Alert Request | 规则判断 |
| LLM Judge Gate | 指定待复核证据 | Review Result | 受控复核 |

---

# 第一部分：概念定义与设计边界

## 1. Event Aggregation 的定义

Event Aggregation 是一个基于时间关系和证据关系的**跨窗口事件组织过程**。它把多个 EventCandidate 组织成一个或多个 EventEpisode，并保留 Candidate Membership、Candidate 时间支持范围、DetectionAssessment、QualityAssessment、中间的阴性 / 未知 / Gap 区间，以及 Detector / Detection Profile / Aggregation Profile 版本和 Episode 的创建、合并、拆分、修订历史。

它回答：

> 哪些窗口级候选可以被组织为同一个事件实例？当前证据支持这个事件的哪些时间区间？哪些区间仍然未知或存在冲突？

它不是重新训练的 AF 分类器，也不是只按时间间隔做 `groupby` 的脚本。

## 2. Candidate、Episode、Lifecycle 和 Alert 的区别

| 对象 | 表达内容 | 产生 / 管理模块 |
|---|---|---|
| RhythmObservation | 一个窗口的节律工具输出 | ECG Processing Pipeline |
| DetectionAssessment | 一个窗口在指定检测策略下的检测结论 | Event Detection |
| EventCandidate | 一个窗口产生的候选事件证据 | Event Detection |
| EventEpisode | 跨窗口组织后的事件实例 | Event Aggregator |
| Episode Lifecycle | Episode 当前的生命周期状态 | Event Lifecycle |
| Alert | 规则或工作流产生的告警 | Rule Engine / Alert Workflow |
| PatientStateSnapshot | 某个知识截止点下的患者状态投影 | Health State Tracker |

### 2.1 Candidate 不等于 Episode

例如：

```text
W1 [00:00, 00:10) -> Candidate C1
W2 [00:05, 00:15) -> Candidate C2
W3 [00:10, 00:20) -> Candidate C3
```

三个 Candidate 代表三个窗口分别产生了候选证据。它们不等于三个临床 AF Episode。如果三个 Candidate 的 Scope、时间域和检测策略兼容，且中间没有足以分隔事件的证据，Aggregator 可以将其组织成一个 Episode。

### 2.2 Episode 不等于确诊

EventEpisode 表示系统将一组相关 Candidate 组织为同一个事件实例。它不自动表示临床确诊 AF、真实 AF onset 已被精确定位、真实 AF termination 已被精确定位、持续时间已准确测量或需要立即告警。

Episode 的聚合状态和临床确定性必须分开表达。

### 2.3 Event Aggregator 不等于 Event Lifecycle

Aggregator 负责事件证据的组织和重建。Event Lifecycle 负责 Episode 状态机、何时进入 Active、何时可以 Closed、数据中断时如何标记 Interrupted、监测结束但缺少终止证据时如何标记 Censored，以及已关闭事件被迟到证据影响时如何 Reopen / Revise。

Aggregator 可以提出 Episode 创建、更新、合并或拆分结果，但不能仅凭“后面暂时没有 Candidate”就宣布 AF 已经终止。

---

# 第二部分：输入对象与聚合上下文

## 3. 输入对象

Event Aggregator 只消费 Repository 中已经持久化的结构化对象。

| 输入对象 | 必需程度 | 用途 |
|---|---|---|
| EventCandidate | 必需 | Episode 的主要正向证据 |
| DetectionAssessment | 强烈建议 | 区分候选、有效阴性、不确定和不可评估 |
| SignalWindow | 必需 | 确定窗口索引、时间、Stream 和来源 |
| StreamGap | 如果存在则必需 | 识别信号不连续区间 |
| QualityAssessment | 按需 | 解释阴性或不可评估窗口的质量 |
| MonitoringContext | 必需 | Scope、Record 和监测范围 |
| Window Profile | 必需 | 解释窗口长度、步长和窗口序列 |
| Detection Profile | 必需 | 解释 Candidate 来源和兼容性 |
| Aggregation Profile | 必需 | 决定 Candidate 关联、Gap 和分隔策略 |
| Existing EventEpisode Versions | 必需 | 增量更新、合并、拆分和恢复 |
| Repository Change Sequence | 必需 | 增量消费和幂等 |
| Event-time Watermark | 推荐 | 判断聚合结果是否稳定 |
| Knowledge Cutoff | 必需 | 限制本次运行可使用的证据 |

## 4. 输入来源约束

### 4.1 不直接读取原始 Ground Truth

Runtime Aggregator 不允许读取专家 AF Episode 起止时间、ReferenceAnnotation、Evaluation Label、测试集事件边界或由 Ground Truth 预先生成的 Episode。Ground Truth 只能由独立 Evaluation Pipeline 使用。

### 4.2 不重新执行 Event Detection

Aggregator 不重新读取波形并判断 AF。如果某个 Candidate 的检测结果被更正，应等待 Event Detection 写入新的 Assessment / Candidate Revision，再消费 Repository 中的更新。Aggregator 不应私自覆盖原始 Candidate 或重算其模型分数。

### 4.3 不依赖 PatientState 决定 Candidate 归属

V1 不使用 PatientState 中的 AF burden、Baseline 或历史事件数量来改变 Candidate 的聚合规则。聚合必须由明确的 Aggregation Profile 和时间证据决定，避免状态投影与事件聚合形成循环依赖。未来若引入患者个体化 Episode Policy，必须单独版本化和验证。

## 5. Aggregation Context

```python
class AggregationContext:
    patient_id: str
    monitoring_context_id: str

    record_id: str
    stream_id: str
    stream_segment_id: str | None

    event_type: str
    time_domain_id: str
    selected_lead: str | None

    window_profile_id: str
    window_profile_version: str

    accepted_detection_profile_refs: list[dict]

    aggregation_profile_id: str
    aggregation_profile_version: str

    knowledge_cutoff: dict
    event_time_watermark: dict | None

    target_change_seq_start: int
    target_change_seq_end: int

    replay_run_id: str | None
    provenance: dict
```

### 5.1 Scope 约束

V1 默认在 `MonitoringContext-level` 聚合。`patient_id`、`monitoring_context_id`、`record_id`、`stream_id`、`time_domain_id` 和 `event_type` 必须匹配。不得跨 Patient 或 MonitoringContext 聚合。

### 5.2 Record 与 Stream

- 同一个逻辑 ECG Record 可以由多个物理文件组成；
- 物理文件边界不自动创建新 Episode；
- 如果两个文件的样本连续性已经验证，且属于同一逻辑 Stream，允许 Candidate 跨文件边界关联；
- 如果出现 `gap_detected`、`overlap_ambiguous` 或 `metadata_conflict`，必须保留相应边界信息；
- 不同 Stream Segment 只有在 Profile 明确允许且时间映射可靠时才可关联；
- V1 默认不跨不兼容 Stream Segment 聚合。

### 5.3 Lead 约束

V1 主路径是单导联。Candidate 必须记录来源 Lead；不同导联的 Candidate 默认不合并；不允许将 Lead I 与 Lead II 的两个检测结果视为同一个检测器的重复结果。未来多导联融合需要独立的 Cross-lead Aggregation Policy；V1 不启用 Cross-lead Episode Fusion。

---

# 第三部分：时间语义与 Candidate Support

## 6. Candidate 时间区间

Event Detection V1 默认：

```text
Candidate Support Interval = Source SignalWindow Event Time Interval
```

区间采用 `[start, end)`。例如 W1 = `[00:00, 00:10)`，C1 = `[00:00, 00:10)`；W2 = `[00:05, 00:15)`，C2 = `[00:05, 00:15)`。Candidate 的时间区间代表该窗口支持候选事件的范围，不代表真实 AF onset / termination。

## 7. 为什么不能直接用 Candidate 数量计算 Episode Duration

由于窗口重叠：

```text
C1 = [00:00, 00:10)
C2 = [00:05, 00:15)
C3 = [00:10, 00:20)
```

直接相加 `10 + 10 + 10 = 30 seconds` 会重复计算重叠时间。正确的 Candidate Support Union 是 `[00:00, 00:20)`，并集长度为 20 秒，而不是 30 秒。

但即使使用区间并集，20 秒也只是候选窗口支持范围的长度，不是已经精确测得的临床 AF 持续时间。因此 V1 必须同时保存：

- `candidate_support_intervals`：每个 Candidate 的原始支持区间；
- `merged_support_intervals`：对重叠 / 相接区间求并集后的结果；
- `candidate_supported_duration_seconds`：支持区间并集长度；
- `episode_duration_seconds`：只有存在经过验证的 Episode Boundary Method 时才填写；
- `duration_semantics`：明确当前时长属于哪一种口径。

## 8. Episode Envelope 与 Support Intervals

Episode 需要一个方便查询和索引的外层时间范围：

```text
episode_envelope_start = min(candidate_support.start)
episode_envelope_end   = max(candidate_support.end)
```

但 Envelope 不能替代 Support Intervals。例如：

```text
C1 support: [00:00, 00:10)
C2 support: [00:20, 00:30)

Episode envelope: [00:00, 00:30)
Merged support intervals:
    [00:00, 00:10)
    [00:20, 00:30)
Unobserved gap:
    [00:10, 00:20)
```

不能因为 Envelope 是 `[00:00, 00:30)`，就声称整个 30 秒都存在 AF 证据。Episode 必须保留内部 Gap / Unknown / Negative 区间。

## 9. Boundary Semantics

V1 默认：

```text
boundary_semantics = "candidate_support_envelope"
```

含义：`event_time_start` 是最早 Candidate 的支持区间起点；`event_time_end` 是最晚 Candidate 的支持区间终点；它们是 Candidate Support Envelope，不是精确 AF onset / termination，不能直接用于临床精确持续时间计算。

```python
class EpisodeBoundary:
    boundary_semantics: str
    # candidate_support_envelope
    # sample_localized_support
    # validated_episode_boundary

    start_time: dict | None
    end_time: dict | None

    start_uncertainty: dict | None
    end_uncertainty: dict | None

    localization_method: str | None
    localization_version: str | None

    validation_status: str
    # not_validated / research_validated / clinically_validated
```

V1 默认不生成 `validated_episode_boundary`。

### 9.1 未来的 Sample-localized Boundary

如果未来 Detector 可以输出样本级局部支持区间，Aggregator 可以使用该结果重建更精细的支持区间。但必须保留原始 Candidate Window Interval、局部样本索引、原始采样率和时间映射，记录定位工具和版本及验证状态；不能把局部定位自动解释为临床真实 onset / termination。

---

# 第四部分：Candidate Revision 与有效候选集合

## 10. 为什么必须先解析 Candidate Revision

Event Detection 允许新 Candidate、Candidate 被更正、Candidate 被新 Assessment 否定、Candidate 被 Supersede、Detector Version 变化和 Detection Profile Version 变化。如果 Aggregator 直接读取所有历史 Candidate，就会把已经失效的旧 Candidate 继续合并到 Episode 中。

因此必须先构建当前 Knowledge Cutoff 下的有效 Candidate 集合。

## 11. Candidate Effective View

```python
class EffectiveCandidate:
    candidate_id: str

    candidate_revision_group_id: str
    revision_number: int

    is_current: bool
    is_superseded: bool
    is_retracted: bool

    supersedes_candidate_ids: list[str]
    retracted_by_assessment_id: str | None

    event_time_start: dict
    event_time_end: dict
    availability_time: dict

    source_window_id: str
    source_observation_ids: list[str]

    event_type: str
    detector_id: str
    detector_version: str

    detection_profile_id: str
    detection_profile_version: str

    candidate_score: float | None
    score_semantics: str | None

    provenance: dict
```

### 11.1 有效性规则

在 Knowledge Cutoff = T 的聚合运行中：

1. 只读取 `availability_time <= T` 的 Candidate；
2. 只保留当前有效 Revision；
3. 已被更正或撤回的 Candidate 不进入当前聚合集合；
4. 旧 Candidate 仍保留在历史 Episode Version 和 Evidence Relation 中；
5. 如果撤回 Candidate 后某个 Episode 不再有有效 Candidate，必须触发 Episode Reconciliation；
6. 不允许直接删除 Candidate 或历史 Episode Version。

### 11.2 Candidate 撤回与 Episode 修订

```text
C1 -> Candidate
C2 -> Candidate
C3 -> Candidate

Aggregator:
    E1 = {C1, C2, C3}

Later:
    C2's Observation is corrected
    DetectionAssessment(C2) = not_candidate
    C2 is superseded / retracted
```

Aggregator 必须重新计算 E1。如果 C1 与 C3 之间不再满足聚合规则，可能需要将 E1 拆分成两个 Episode。不能仅仅把 C2 从 Episode 的 JSON 列表中删除而不生成新 Version。

## 12. 同一窗口的重复 Candidate

V1 只有一个 Primary Detector，因此默认同一个 Window、Event Type、Detection Profile Version、Detector Version 和输入 Revision 只形成一个逻辑 Candidate Revision Group。

如果多个工具产生不同 Candidate：

- 必须由 Detection Profile 明确其 Primary / Secondary 关系；
- 不允许按 Candidate 数量重复计算时间；
- 不允许直接把多个模型分数平均；
- 未配置多模型聚合时，保留冲突关系，不自动合并。

---

# 第五部分：Candidate 兼容性与关联规则

## 13. Candidate 能否进入同一个 Episode

两个 Candidate 要进入同一个 Episode，必须同时满足：

1. Patient 相同；
2. MonitoringContext 相同；
3. Event Type 相同；
4. Record / Stream 兼容；
5. Time Domain 可比较；
6. Lead 兼容；
7. Detection Profile 兼容；
8. Aggregation Profile 相同；
9. 时间关系满足聚合策略；
10. 中间没有足以分隔事件的明确证据。

只满足“时间相近”不能保证 Candidate 属于同一个 Episode。

## 14. Candidate Compatibility Key

```python
class CandidateCompatibilityKey:
    patient_id: str
    monitoring_context_id: str

    record_id: str
    stream_id: str
    stream_segment_id: str | None

    event_type: str
    time_domain_id: str

    lead_name: str | None

    aggregation_profile_id: str
    aggregation_profile_version: str

    detection_compatibility_group: str
```

`detection_compatibility_group` 由 Aggregation Profile 显式配置。

默认规则：

- 相同 Detection Profile ID + Version：兼容；
- 不同 Detection Profile Version：默认不兼容；
- 不同 Detector Version：默认不兼容；
- 如果实验已验证两个版本可连续使用，可以在兼容矩阵中显式登记；
- 不允许仅因 Event Type 相同就自动跨版本合并。

## 15. 时间关系

对 Candidate A、B：

```text
A = [A_start, A_end)
B = [B_start, B_end)
```

定义：

```text
overlap = max(0, min(A_end, B_end) - max(A_start, B_start))

gap = max(0, max(A_start, B_start) - min(A_end, B_end))
```

| 关系 | 条件 | 默认策略 |
|---|---|---|
| `overlap` | `overlap > 0` | 可合并 |
| `touching` | A_end == B_start 或 B_end == A_start | 可合并 |
| `small_gap` | `0 < gap <= configured_bridge_gap` | 仅在 Profile 明确允许时合并 |
| `large_gap` | `gap > configured_bridge_gap` | 不合并 |
| `unknown_time_relation` | 时间域不可比较 | 拒绝关联 |

### 15.1 V1 默认关联策略

```yaml
merge_on_overlap: true
merge_on_touch: true
max_candidate_gap_seconds: 0
```

即：Candidate 支持区间重叠，可以进入同一 Episode；支持区间相接，可以进入同一 Episode；支持区间之间存在正 Gap 时，默认不跨 Gap 自动合并。后续可以通过验证实验增加 Gap Bridging，但不能在代码中静默写死一个临床阈值。

### 15.2 为什么默认不跨未知 Gap 合并

两个 Candidate 中间没有候选证据，可能意味着真正的事件中断、一个或多个窗口检测失败、ECG 质量不足、Stream 数据缺失、Observation 尚未到达或 Detector 漏检。仅凭两个 Candidate 时间接近，无法判断中间是否仍然存在同一个事件。因此 V1 默认将未知 Gap 保留为独立区间，并通过 Episode Relation 表达可能的连续关系。

### 15.3 必须同时检查 Window Sequence，不能只检查时间区间

这是 V1 重叠窗口设置下的一项重要约束。

假设窗口长度为 10 秒、步长为 5 秒：

```text
W1 index=0: [00:00, 00:10) -> Candidate C1
W2 index=1: [00:05, 00:15) -> Assessment Missing
W3 index=2: [00:10, 00:20) -> Candidate C3
```

C1 与 C3 的 Support Interval 在时间上相接，但中间预期的 W2 没有 Assessment。若只看区间，Aggregator 会错误地把两个 Candidate 合并，忽略了一个完整的检测窗口缺失。

因此聚合器必须同时检查：

- Candidate Support Interval 的 overlap / touching / gap；
- 来源 Window 的 `window_index`；
- Window Profile 的 stride；
- 两个 Candidate 之间是否存在预期窗口；
- 每个预期窗口是否有有效 Candidate / Not Candidate / Unknown Assessment；
- 是否存在 StreamGap 或 Stream Segment Boundary。

V1 默认规则：

1. 相邻窗口（`window_index` 连续）且 Candidate 时间支持区间重叠时，可以合并；
2. 中间窗口是有效 `not_candidate` 时，保留阴性冲突证据；若其 Support Interval 与正向 Candidate 重叠，不自动拆分；
3. 中间窗口为 `indeterminate`、`not_evaluable`、`failed` 或 Assessment Missing 时，视为 Unknown Decision Gap；
4. Unknown Decision Gap 默认阻止自动合并，即使两侧 Candidate Support Interval 恰好相接；
5. 只有 Profile 显式允许桥接一定数量的 Unknown Window，才可将其放入同一 Episode，并必须标记 `continuity_status = uncertain_gap`；
6. StreamGap 和不兼容 Segment Boundary 是更强的连续性边界，默认禁止跨越。

Profile 增加：

```yaml
max_missing_window_bridge_count: 0
require_assessment_for_intermediate_windows: true
```

这条规则避免“区间相接”掩盖窗口序列中的数据缺失或检测失败。

---

# 第六部分：DetectionAssessment 时间线

## 16. 为什么 Aggregator 不应只看 EventCandidate

EventCandidate 只记录正向候选。如果 Aggregator 只读取 Candidate，就无法区分两个 Candidate 中间是有效阴性窗口、信号质量很差、根本没有数据、模型运行失败、检测结果不确定，还是窗口尚未处理。

这些情况对 Episode 关联有不同意义。因此 Aggregator 应读取 DetectionAssessment，构建窗口级 Evidence Timeline。

## 17. Assessment 状态映射

沿用 Event Detection：

| DetectionAssessment Status | Aggregator 语义 | 是否作为阴性证据 |
|---|---|---:|
| `candidate` | 正向候选证据 | 否 |
| `not_candidate` | 有效阴性候选判断 | 是，但需通过质量门控 |
| `indeterminate` | 结果不确定 | 否 |
| `not_evaluable` | 不具备检测资格 | 否 |
| `failed` | 检测执行失败 | 否 |
| Assessment Missing | 未知 / 尚未处理 | 否 |

### 17.1 只有有效 Not Candidate 才能作为阴性

必须确认：

- Quality Gate = `passed` 或 Profile 允许的受限通过；
- Primary Rhythm Detector 已成功执行；
- Assessment 的 Scope 与 Window 匹配；
- Assessment 的 Detection Profile 版本明确；
- Assessment 的 Availability Time 不晚于 Knowledge Cutoff；
- 没有被后续 Assessment Supersede。

低质量窗口不能作为“无 AF”证据。

### 17.2 Indeterminate 不等于 Negative

`indeterminate` 表示证据无法稳定支持阳性或阴性结论。它可以形成 Episode 内部的 `uncertain_interval`，但不能用来关闭 Episode。

### 17.3 Not Evaluable 不等于 Negative

`not_evaluable` 可能由 Signal Quality 不足、缺失 Primary Rhythm Observation、Lead 不兼容、Window 不完整、Tool 未运行或失败、输入 Schema 不合法产生。这些区间必须保留为未知或不可分析区间。

---

# 第七部分：Gap、阴性证据与连续性策略

## 18. Gap 类型

Aggregator 至少区分：

| Gap Type | 来源 | 含义 |
|---|---|---|
| `signal_gap` | StreamGap | 原始信号缺失或不连续 |
| `unusable_signal_gap` | QualityAssessment | 信号存在但不可分析 |
| `not_evaluable_gap` | DetectionAssessment | 检测不具备资格 |
| `processing_gap` | Processing Trace | Pipeline 未成功产出所需结果 |
| `unknown_assessment_gap` | Repository / Change Feed | Assessment 缺失或尚未到达 |
| `negative_evidence_interval` | DetectionAssessment | 有效 Not Candidate 区间 |
| `indeterminate_interval` | DetectionAssessment | 有证据但结论不确定 |

这些 Gap 不能全部折叠成一个 `no_event` 状态。

## 19. Gap 的基本处理原则

### 19.1 StreamGap

- 不用缺失波形拼接连续信号；
- 保留 Gap 起止时间和来源；
- 不把 Gap 当成阴性；
- 不自动把 Gap 两侧 Candidate 合并为连续 Episode；
- 可以通过 `possible_continuation` 关系记录两侧 Episode 的关联。

### 19.2 Unusable Signal

- 记录 Unusable Interval；
- 不把它当成阴性；
- 不默认跨越它合并 Candidate；
- 若未来 Profile 允许桥接，必须记录 Episode 的连续性不确定性；
- 不能把该区间计入有效 AF 阴性时间。

### 19.3 Processing Failure

- 不生成阴性结论；
- 保留 Tool Failure Trace；
- Aggregator 不把失败窗口当作 Episode 终止证据；
- 后续处理成功后允许重算。

### 19.4 Missing Assessment

- 先检查是否仍在 Processing / Detection 任务中；
- 未超过等待期限时标记 `pending_evidence`；
- 超过期限仍缺失时标记 `unknown_assessment_gap`；
- 不自动填充 `not_candidate`。

## 20. Candidate Gap Bridging

V1 可以支持 Gap Bridging，但默认关闭。

```yaml
candidate_grouping:
  max_candidate_gap_seconds: 0
  max_unknown_gap_bridge_seconds: 0
  max_unusable_gap_bridge_seconds: 0
  max_processing_gap_bridge_seconds: 0
  max_cumulative_bridged_gap_seconds: 0
```

如果后续实验启用 Bridging，必须同时记录 Gap 类型、Gap 时长、被桥接的 Episode、Bridge Policy ID / Version、为什么允许桥接、桥接后 Episode 的 `continuity_status`、该区间是否计入 Candidate Support Duration，以及该区间是否允许进入 AF burden 分子。

### 20.1 不允许无边界的 Single-linkage Chaining

例如：

```text
C1 -- 4s gap -- C2 -- 4s gap -- C3 -- 4s gap -- C4
```

如果只规定“相邻 Candidate Gap 小于 5 秒就合并”，就可能把很长的时间范围不断串成一个 Episode。因此 Profile 应同时配置 `max_candidate_gap_seconds`、`max_cumulative_bridged_gap_seconds`、`max_episode_span_without_positive_support_seconds`（如果需要）、`max_unknown_gap_bridge_seconds` 和 `negative_separator_policy`。V1 默认不启用跨未知 Gap 的自动桥接。

## 21. 阴性证据分隔规则

有效 `not_candidate` 可以帮助区分两个事件，但不能简单地采用“出现一个阴性窗口就拆分”。10 秒窗口、5 秒步长的相邻窗口有重叠；一个阴性窗口可能同时覆盖前后两个 Candidate 的支持范围；窗口级分类无法精确定位窗口内部的 AF 起止；单个阴性结果也可能受到窗口内混合节律或检测不确定性的影响。

V1 采用保守策略：

1. 先计算前后 Candidate 的 Support Interval；
2. 如果两个 Candidate 的 Support Interval 重叠或相接，单个阴性窗口不自动拆分 Episode；
3. 如果两个 Candidate 之间存在正 Gap，检查该 Gap 是否被有效阴性 Assessment 覆盖；
4. 只有当阴性覆盖满足版本化的 `Negative Separation Policy` 时，才把它作为明确分隔证据；
5. 未达到分隔条件时，保留为 `discordant_evidence` 或 `uncertain_interval`；
6. 不允许将 Indeterminate / Not Evaluable / Failed 当成阴性分隔。

### 21.1 Negative Separation Policy

```yaml
negative_separation_policy:
  enabled: false
  eligible_assessment_status:
    - "not_candidate"
  require_quality_gate_pass: true
  require_primary_detector_success: true
  minimum_negative_coverage_ratio: null
  minimum_negative_separation_duration_seconds: null
  minimum_consecutive_negative_windows: null
  conflict_policy: "preserve_and_flag"
  split_requires_non_overlapping_candidate_support: true
```

上述阈值在 V1 设计阶段不预设数值，必须通过验证集和事件级 Evaluation 确定。

### 21.2 一个阴性窗口的处理示例

```text
C1: [00:00, 00:10)
N2: [00:05, 00:15)
C3: [00:10, 00:20)
```

C1 与 C3 的支持区间相接，N2 与 C1、C3 都存在时间重叠。V1 不因为 N2 单独出现就把 C1 和 C3 强制拆成两个 Episode。Aggregator 应保留 C1、C3 和 N2，记录 Positive / Negative Evidence Conflict，维持候选聚合的保守结果，并将该情况纳入后续 Evaluation 和必要的复核策略。

### 21.3 明确阴性分隔示例

```text
C1: [00:00, 00:10)
N2: [00:05, 00:15)
N3: [00:10, 00:20)
C4: [00:15, 00:25)
```

C1 与 C4 之间存在 5 秒正 Gap：`[00:10, 00:15)`。如果 N2、N3 的质量、工具状态和有效覆盖满足 Negative Separation Policy，可以将它们作为该 Gap 的阴性分隔证据。此时可生成两个 Episode，并记录 `separated_by_negative_evidence` Relation。但 Episode 的真实临床边界仍不能仅凭窗口标签精确确定。

---

# 第八部分：Event Aggregation Profile

## 22. Profile 的作用

窗口长度、候选间隔、Gap Bridging、阴性分隔和 Detector 兼容策略都不能散落在代码中。V1 使用版本化 `EventAggregationProfile`。

## 23. V1 Profile 示例

```yaml
event_aggregation_profile:
  profile_id: "iridia_af_episode_aggregation"
  version: "1.0"

  scope:
    primary: "monitoring_context"
    event_type: "atrial_fibrillation"

  input:
    candidate_granularity: "window_level"
    candidate_time_semantics: "window_support"
    interval_convention: "left_closed_right_open"
    consume_detection_assessments: true
    consume_stream_gaps: true
    consume_quality_assessments: true

  compatibility:
    require_same_patient: true
    require_same_monitoring_context: true
    require_same_record: true
    require_same_stream: true
    require_same_time_domain: true
    require_same_lead: true
    accepted_detection_profile_groups:
      - "<validated_detection_compatibility_group>"
    allow_cross_profile_version: false
    allow_cross_detector_version: false
    allow_cross_stream_segment: false

  candidate_grouping:
    merge_on_overlap: true
    merge_on_touch: true
    max_candidate_gap_seconds: 0
    max_unknown_gap_bridge_seconds: 0
    max_unusable_gap_bridge_seconds: 0
    max_processing_gap_bridge_seconds: 0
    max_cumulative_bridged_gap_seconds: 0
    max_missing_window_bridge_count: 0
    require_assessment_for_intermediate_windows: true
    deduplicate_same_window_candidates: true
    require_candidate_revision_resolution: true

  negative_separation_policy:
    enabled: false
    minimum_negative_coverage_ratio: null
    minimum_negative_separation_duration_seconds: null
    minimum_consecutive_negative_windows: null
    require_quality_gate_pass: true
    require_primary_detector_success: true
    split_requires_non_overlapping_candidate_support: true

  episode:
    single_candidate_creates_provisional_episode: true
    preserve_candidate_support_intervals: true
    preserve_internal_gaps: true
    boundary_semantics: "candidate_support_envelope"
    calculate_clinical_duration: false

  watermark:
    allowed_lateness_seconds: "<validated_or_replay_configured>"
    aggregation_stability_horizon_seconds: 0
    late_data_policy: "reconcile_and_append_version"

  revision:
    immutable_episode_versions: true
    merge_policy: "deterministic_survivor"
    split_policy: "retain_anchor_component"
    preserve_lineage: true

  output:
    emit_episode_created: true
    emit_episode_updated: true
    emit_episode_merged: true
    emit_episode_split: true
    emit_episode_reconciliation_required: true

  provenance:
    include_candidate_ids: true
    include_assessment_ids: true
    include_gap_ids: true
    include_profile_versions: true
```

`<validated_or_replay_configured>` 是配置占位符。Profile Validator 必须检查必需字段，不允许静默替换成未经验证的默认阈值。

## 24. Profile 版本变化

以下变化必须生成新的 Aggregation Profile Version：Candidate Gap Bridging 阈值、Negative Separation Policy、Detector Compatibility Group、Cross-stream / Cross-segment 策略、Candidate 时间语义、Merge / Split 规则、Watermark / Allowed Lateness、Episode Boundary Method 或 Duration Calculation Policy 发生变化。

不同 Profile Version 的 Episode 不能直接混成同一个实验结果。如果需要对历史数据重新聚合，必须创建新的 Aggregation Run，并明确是否生成一套新的 Episode Revision Lineage。

---

# 第九部分：Episode 生成与聚合算法

## 25. 总体流程

```text
1. Read Repository Changes / Aggregation Job
                    |
                    v
2. Resolve Knowledge Cutoff and Watermark
                    |
                    v
3. Load Candidate / Assessment / Window / Gap
                    |
                    v
4. Resolve Current Candidate Revisions
                    |
                    v
5. Validate Scope / Time / Profile Compatibility
                    |
                    v
6. Build Candidate Evidence Timeline
                    |
                    v
7. Sort Candidates by Event Time
                    |
                    v
8. Build Initial Temporal Components
                    |
                    v
9. Apply Gap / Negative Separation Policy
                    |
                    v
10. Reconcile Existing Episode Membership
                    |
                    v
11. Create / Update / Merge / Split Episode Drafts
                    |
                    v
12. Validate Episode Drafts
                    |
                    v
13. Commit Episode Versions + Relations + Outbox
                    |
                    v
14. Notify Event Lifecycle / Health State Tracker
```

## 26. Step 1：读取增量证据

从 Repository Change Feed 或 Aggregation Job 读取 EventCandidate、DetectionAssessment、SignalWindow、StreamGap、QualityAssessment、对应 Processing Trace、Existing EventEpisode Head / Version、Candidate Revision Relations、当前 Knowledge Cutoff 和 Event-time Watermark。

只允许读取 Availability Time 不晚于 Knowledge Cutoff 的对象。

## 27. Step 2：解析有效 Candidate

执行：

1. 按 Candidate Revision Group 查询历史版本；
2. 根据 Supersedes / Retraction 关系构建当前有效版本；
3. 排除已被 Supersede 的旧 Candidate；
4. 排除 Availability Time 晚于 Knowledge Cutoff 的 Candidate；
5. 验证 Candidate 对应的 DetectionAssessment；
6. 验证 Candidate 来源 Window；
7. 生成 EffectiveCandidate 集合。

## 28. Step 3：Scope 和 Profile Validation

验证 Patient ID、MonitoringContext ID、Record ID、Stream ID、Stream Segment、Event Type、Time Domain、Lead、Detection Profile、Aggregation Profile、Event Time、Availability Time、Source Window 和 Provenance。不兼容对象不得进入同一个聚合分区。

## 29. Step 4：构建 Evidence Timeline

```python
class WindowEvidenceTimelineItem:
    window_id: str

    event_time_start: dict
    event_time_end: dict
    availability_time: dict

    window_index: int
    stream_segment_id: str

    assessment_status: str
    # candidate / not_candidate / indeterminate /
    # not_evaluable / failed / missing

    candidate_ids: list[str]
    assessment_ids: list[str]

    quality_status: str
    quality_assessment_ids: list[str]

    gap_ids: list[str]

    detection_profile_id: str
    detection_profile_version: str

    provenance: dict
```

Timeline 必须同时保留正向 Candidate、有效阴性、不确定、不可评估、工具失败、缺失窗口和 StreamGap。

## 30. Step 5：建立初始 Candidate Components

### 30.1 排序

先按 Time Domain、Event Time Start、Event Time End、Window Index、Candidate ID 排序。同一时间范围的 Candidate 使用稳定 ID 打破排序平局，保证确定性。

### 30.2 区间组件

对兼容 Candidate 的支持区间执行：

- 重叠区间合并；
- 相接区间合并；
- 正 Gap 保留；
- 未经 Profile 允许，不跨正 Gap 合并。

示例：

```text
C1 [00:00, 00:10)
C2 [00:05, 00:15)
C3 [00:10, 00:20)

Component 1:
    Candidates = {C1, C2, C3}
    Support Union = [00:00, 00:20)
```

另一个例子：

```text
C1 [00:00, 00:10)
C2 [00:20, 00:30)

Component 1: {C1}
Component 2: {C2}
Gap: [00:10, 00:20)
```

除非 Profile 明确允许桥接，否则不能因为两者属于同一患者、同一 Event Type 就合并。

### 30.3 Window Sequence 连续性检查

区间组件生成后，还必须按 `window_index` 检查预期窗口序列：

```python
def can_join_by_window_sequence(left, right, timeline, profile):
    missing_or_unknown = timeline.intermediate_unknown_windows(
        left.window_index,
        right.window_index,
    )

    if timeline.has_stream_gap(left, right):
        return False

    if timeline.has_incompatible_segment_boundary(left, right):
        return False

    if len(missing_or_unknown) > profile.max_missing_window_bridge_count:
        return False

    return True
```

这是示意接口，实际实现应由 Window Profile 计算预期窗口索引，不能假设所有数据集的窗口编号都无缺失或全局连续。

如果两个 Candidate 时间区间重叠或相接，但中间存在未评估窗口，默认仍不合并；可建立 `possible_continuation` Relation。若中间是有效 `not_candidate`，则记录 Positive / Negative Conflict，是否分隔仍由 Negative Separation Policy 决定。

## 31. Step 6：应用 Negative Separation Policy

对两个相邻 Candidate Component 之间的正 Gap：

1. 查询覆盖 Gap 的 DetectionAssessment；
2. 只选择当前有效的 `not_candidate`；
3. 检查质量门控；
4. 检查 Primary Detector 执行状态；
5. 检查时间覆盖；
6. 计算有效阴性覆盖率；
7. 检查连续阴性窗口数量；
8. 检查是否存在 Candidate Support 与阴性证据冲突；
9. 根据 Negative Separation Policy 决定是否确认为分隔证据。

如果策略未启用，不根据阴性窗口自动拆分；仅按默认 Candidate Gap 规则处理；阴性 Assessment 仍保留在 Evidence Timeline。

## 32. Step 7：处理未知 Gap

| Gap 情况 | V1 默认处理 |
|---|---|
| 已确认连续且没有 Gap | 可按时间关系聚合 |
| 有效阴性覆盖并满足分隔策略 | 分成两个 Episode |
| StreamGap | 不跨 Gap 自动合并 |
| Unusable Signal | 不视为阴性，不默认桥接 |
| Not Evaluable | 保留未知区间 |
| Processing Failed | 保留失败区间 |
| Missing Assessment | 保留待处理 / 未知区间 |
| 小于配置桥接阈值的未知 Gap | 只有 Profile 显式允许时才桥接 |

当两侧 Candidate 不合并时，可以建立：

```text
E1 -- possible_continuation --> E2
```

这表示两个 Episode 在时间上可能连续，但现有证据不足以把它们组织为一个连续 Episode。

## 33. Step 8：生成 Episode Draft

```python
class EventEpisodeDraft:
    event_id: str | None

    patient_id: str
    monitoring_context_id: str

    record_id: str
    stream_id: str
    stream_segment_ids: list[str]

    event_type: str

    candidate_ids: list[str]
    detection_assessment_ids: list[str]
    quality_assessment_ids: list[str]
    gap_ids: list[str]

    event_time_start: dict
    event_time_end: dict
    time_domain_id: str

    boundary_semantics: str

    candidate_support_intervals: list[dict]
    merged_support_intervals: list[dict]

    candidate_supported_duration_seconds: float
    episode_duration_seconds: float | None
    duration_semantics: str

    continuity_status: str
    # continuous / uncertain_gap / interrupted_by_gap /
    # separated_by_negative_evidence

    internal_intervals: list[dict]
    evidence_conflicts: list[dict]

    aggregation_status: str
    # provisional / open / stable / reconciliation_required

    anchor_candidate_id: str

    aggregation_profile_id: str
    aggregation_profile_version: str
    detection_profile_refs: list[dict]

    knowledge_cutoff: dict
    event_time_watermark: dict | None
    provenance: dict
```

## 34. 单个 Candidate 是否可以形成 Episode

V1 建议：

```yaml
single_candidate_creates_provisional_episode: true
```

一个 Candidate 也可以形成一个 Provisional EventEpisode。这样不会丢弃孤立但可能有价值的候选，也不会在 Aggregator 中擅自增加未经验证的最小 Candidate 数量阈值。

但必须明确：单 Candidate Episode 不是确诊；`aggregation_status = provisional`；不因为一个 Candidate 就计算精确 Episode Duration；不因为一个 Candidate 就自动产生 Alert。

---

# 第十部分：EventEpisode Schema

## 35. V1 EventEpisode

```python
class EventEpisode:
    event_id: str
    event_version: int
    schema_version: str

    patient_id: str
    monitoring_context_id: str

    record_id: str
    stream_id: str
    stream_segment_ids: list[str]

    event_type: str
    # atrial_fibrillation

    event_status: str
    # Lifecycle-owned; values defined by Event Lifecycle

    aggregation_status: str
    # provisional / open / stable / reconciliation_required /
    # superseded

    event_time_start: dict
    event_time_end: dict
    time_domain_id: str

    boundary_semantics: str
    # candidate_support_envelope

    candidate_support_intervals: list[dict]
    merged_support_intervals: list[dict]
    internal_intervals: list[dict]

    candidate_supported_duration_seconds: float
    episode_duration_seconds: float | None
    duration_semantics: str

    candidate_count: int
    unique_window_count: int

    candidate_ids: list[str]
    detection_assessment_ids: list[str]
    primary_observation_ids: list[str]
    supporting_observation_ids: list[str]
    quality_assessment_ids: list[str]
    gap_ids: list[str]

    evidence_conflicts: list[dict]
    continuity_status: str

    anchor_candidate_id: str

    aggregation_profile_id: str
    aggregation_profile_version: str
    detection_profile_refs: list[dict]

    first_candidate_availability_time: dict
    latest_candidate_availability_time: dict

    knowledge_cutoff: dict
    event_time_watermark: dict | None

    created_at: str
    updated_at: str

    supersedes_event_versions: list[dict]
    merged_from_event_ids: list[str]
    split_from_event_id: str | None
    related_event_ids: list[str]

    provenance: dict
```

## 36. 字段语义

### 36.1 `event_status`

由 Event Lifecycle 管理。Aggregator 不自行定义完整生命周期状态机，不得把 `aggregation_status = stable` 直接写成 `event_status = closed`。

### 36.2 `aggregation_status`

由 Event Aggregator 管理：

| 状态 | 含义 |
|---|---|
| `provisional` | 当前只形成初步 Episode 结构，仍需更多证据或生命周期判断 |
| `open` | Candidate 仍可能继续加入 |
| `stable` | 当前 Event-time Watermark 已越过配置的聚合稳定范围 |
| `reconciliation_required` | 迟到 / 更正证据要求重新聚合 |
| `superseded` | 当前 Episode Identity 已被 Merge / Split 的新结构替代 |

### 36.3 `candidate_support_intervals`

保存每个 Candidate 原始支持区间。不要只保留最小开始时间和最大结束时间。

### 36.4 `merged_support_intervals`

对重叠或相接的 Candidate Support Interval 求并集。如果 Episode 中存在内部 Gap，必须保留为多个区间。

### 36.5 `internal_intervals`

用于记录 Episode Envelope 内部但不属于正向 Candidate Support 的区间：

```python
class EpisodeInternalInterval:
    interval_id: str

    start_time: dict
    end_time: dict
    time_domain_id: str

    interval_type: str
    # negative_evidence / indeterminate / not_evaluable /
    # unusable_signal / processing_gap / stream_gap / unknown

    source_assessment_ids: list[str]
    source_quality_assessment_ids: list[str]
    source_gap_ids: list[str]

    is_bridged: bool
    bridge_policy_id: str | None
    bridge_policy_version: str | None

    included_in_candidate_support_duration: bool
    included_in_episode_duration: bool

    uncertainty: dict
```

### 36.6 Duration 字段

`candidate_supported_duration_seconds` 只计算 `merged_support_intervals` 的区间并集长度。不能重复累加重叠 Candidate。

V1 默认：

```text
episode_duration_seconds = null
duration_semantics = "not_estimated"
```

只有经过验证的 Episode Boundary Method 可用时，才允许计算。不能直接把 Candidate Support Envelope 长度填入 `episode_duration_seconds`。

---

# 第十一部分：Episode Identity 与版本化

## 37. Event ID 与 Event Version

沿用 State Repository 的设计：`event_id` 表示稳定 Episode 身份；`event_version` 单调递增；每次成员、时间支持范围、生命周期或关系发生变化时新增 Version；同一个 Version 不可覆盖；`event_episode_heads` 指向最新版本；历史 Snapshot 必须引用实际使用的 Episode Version。

## 38. Episode ID 生成

建议新 Episode 使用稳定的 Seed Candidate：

```text
event_id = stable_id(
    namespace = "ecg-agent-event",
    patient_id,
    monitoring_context_id,
    event_type,
    aggregation_profile_id,
    aggregation_profile_version,
    anchor_candidate_id
)
```

`anchor_candidate_id` 在 Episode 创建时确定。后续普通 Candidate 加入 Episode 时不改变 Event ID。

### 38.1 为什么不用每次运行生成随机 ID

随机 ID 会导致 Replay 每次产生不同 Episode、同一个事件无法稳定追踪、Merge / Split 难以复现、Repository 幂等性变差、历史 Snapshot 难以对齐。

## 39. Episode Version 变化条件

以下变化必须创建新 Version：新 Candidate 加入、Candidate 被撤回、Candidate Revision 更新、Support Interval 变化、Internal Gap 变化、Evidence Conflict 变化、Episode Merge、Episode Split、Aggregation Profile 变化、Watermark / Stability 状态变化、Event Lifecycle 更新状态、时间边界或持续时间估计方法变化。

## 40. 版本变更原因

建议 `change_reason`：

```text
initial_aggregation
candidate_added
candidate_retracted
candidate_superseded
late_candidate_arrival
late_negative_evidence
gap_detected
gap_resolved
episode_merged
episode_split
profile_changed
watermark_advanced
boundary_method_updated
lifecycle_transition
manual_reconciliation
recovery_rebuild
```

每个新版本必须记录 `supersedes_version`、`change_reason`、触发对象 ID、Aggregation Run ID、Knowledge Cutoff、Aggregation Profile Version 和 Repository Change Sequence。

---

# 第十二部分：Episode Merge

## 41. Merge 的触发条件

两个已有 Episode 可能因为迟到 Candidate 填补了两个 Episode 之间的时间间隔、原来被识别为 Gap 的区间后来恢复了有效数据、旧 Candidate 被更正导致原先的分隔证据不再成立、Aggregation Profile 的兼容性规则更新，或原来分开的两个 Candidate Component 被重建为同一个连通组件而需要合并。

Merge 必须重新运行 Candidate Compatibility 和 Gap / Negative Evidence Policy。不能仅因为两个 Episode 时间接近就合并。

## 42. Merge 过程

```text
Episode E1: {C1, C2}
Episode E2: {C4, C5}
Late Candidate C3 arrives
             |
             v
Rebuild affected timeline
             |
             v
C1 - C2 - C3 - C4 - C5
             |
             v
Compatibility + Gap + Negative Evidence Check
             |
             v
Merge Decision
             |
             +--> Survivor Episode ID
             +--> New Episode Version
             +--> Merged-from Relation
             +--> Superseded Episode Version
             +--> Outbox Event
```

## 43. Merge Survivor Policy

为了避免 Merge 结果依赖 Worker 的处理顺序，V1 使用确定性 Survivor Policy：

1. 收集所有待合并 Episode ID；
2. 排除已被 Supersede 的旧 Head；
3. 按稳定 `event_id` 字典序排序；
4. 选择最小 `event_id` 作为 Survivor；
5. Survivor 追加新 Version，包含合并后的 Candidate 集合；
6. 其他 Episode 追加 Superseded Version；
7. 保存 `merged_into_event_id` Relation；
8. 保存原 Episode Version 的历史引用；
9. 通过同一 Repository Transaction 提交。

该规则是工程身份规则，不代表 Survivor 在医学上更重要。

## 44. Merge 后的 Episode

合并后的 Episode 必须保留全部有效 Candidate ID、全部 DetectionAssessment ID、重新计算 Support Interval Union 和 Candidate-supported Duration、保留原有 Internal Gap、保留历史 Episode ID、保存 `merged_from_event_ids`，记录触发 Merge 的 Candidate / Assessment / Gap，并通知 Event Lifecycle 和 Health State Tracker。

---

# 第十三部分：Episode Split

## 45. Split 的触发条件

Episode 可能因为迟到的有效阴性证据证明原先被桥接的区间存在分隔、Candidate 被撤回后原 Episode 不再满足连通条件、新增 StreamGap 或 Quality Gap、新的 Observation 使旧 Candidate 被 Supersede、Aggregation Profile 更新后原聚合策略不再成立，或原 Episode 被证明包含两个不兼容的 Candidate Component 而需要拆分。

## 46. Split 过程

```text
Existing Episode E1 = {C1, C2, C3, C4}
                 |
                 v
Late Negative Evidence / Candidate Retraction
                 |
                 v
Rebuild Candidate Timeline
                 |
                 v
Find separator
                 |
                 v
Split into:
    Component A: {C1, C2}
    Component B: {C3, C4}
                 |
                 v
Episode Reconciliation
    +--> Retain original ID for anchor component
    +--> Create new ID for other component
    +--> Record split lineage
    +--> Notify Lifecycle / Tracker
```

## 47. Split Identity Policy

V1 规则：

- 每个 Episode 创建时保存不可变 `anchor_candidate_id`；
- Split 后，包含原 `anchor_candidate_id` 的 Component 保留原 Event ID；
- 其他 Component 创建新的 Event ID；
- 新 Episode 的 Seed Candidate 选择该 Component 中时间最早的有效 Candidate；
- 新 Episode 记录 `split_from_event_id`；
- 原 Episode Version 保留，不删除；
- 所有 Candidate Membership 变化都写入新 Episode Version；
- 如果原 Anchor Candidate 已被撤回，原 Episode 标记为需要 Reconciliation；不静默重分配身份。

## 48. Split 的限制

V1 不允许在以下情况下自动 Split：两个 Candidate 的 Support Interval 重叠且没有可验证的 Sample-localized Evidence；只有一个 `not_candidate` 窗口但它与正向 Candidate Support 重叠；中间只有 Indeterminate、Not Evaluable、Tool Failure 或 Unknown Assessment；时间域不可比较；缺少足够的 Gap / Negative Evidence Provenance。

这些情况应保留冲突或不确定性，交由后续证据或受控复核。

---

# 第十四部分：Episode 与 Candidate 的关系

## 49. Candidate Membership

V1 默认一个有效 Candidate 在同一个 Aggregation Profile 下只属于一个当前有效 Episode。

```python
class CandidateEpisodeRelation:
    relation_id: str

    candidate_id: str
    event_id: str
    event_version: int

    relation_type: str
    # member_of / supports / superseded_membership

    valid_from_change_seq: int
    valid_to_change_seq: int | None

    created_at: str
    provenance: dict
```

### 49.1 为什么 Membership 需要版本

迟到数据可能导致 Candidate 从 E1 转入 E2、E1 和 E2 合并、E1 被拆成 E1 和 E3、Candidate 被撤回或新 Candidate 被加入。如果只在 Candidate Payload 中写一个 `event_id`，就无法解释历史版本的归属变化。

## 50. Candidate 与多个 Episode

V1 不允许同一个 Window-level Candidate 默认同时支持两个 Episode。如果一个 Candidate 的完整 Window Support Interval 跨越两个可能的真实事件，中间又存在阴性证据，当前窗口级结果无法精确定位两个事件。此时不应把一个 Candidate 强行拆成两个 Candidate，不应复制 Candidate 并伪造两个独立来源，应标记 `ambiguous_candidate_assignment`，等待更精细的局部定位工具或人工复核。

未来如果有 Sample-localized Candidate，可通过明确的子区间引用支持多个 Episode，但必须建立新的关系 Schema。

---

# 第十五部分：Event Lifecycle 接口

## 51. Aggregator 与 Lifecycle 的边界

Event Aggregator 维护 Candidate Membership、Candidate Support Intervals、Episode Envelope、Internal Gaps、Negative / Unknown Evidence、Merge / Split、Aggregation Status 和 Episode Version 的证据内容。

Event Lifecycle 维护 Episode Lifecycle State、Candidate → Active 的转换、Active → Closed 的条件、Interrupted / Censored 状态、Reopen、Lifecycle History，以及与 Rule Engine 相关的事件状态。

### 51.1 不允许的行为

Aggregator 不得：

- 仅凭“没有新 Candidate”把 Episode 设为 Closed；
- 把 `aggregation_status = stable` 当作临床事件结束；
- 把 StreamGap 当作阴性证据；
- 把 Not Evaluable 当作事件终止；
- 把监测记录结束自动解释为 AF 终止；
- 直接将 Episode 转换成 Alert。

## 52. Aggregator 输出给 Lifecycle 的事件

```python
class EpisodeReconciliationEvent:
    reconciliation_id: str

    action: str
    # episode_created / episode_updated / episode_merged /
    # episode_split / episode_retracted /
    # episode_reconciliation_required

    patient_id: str
    monitoring_context_id: str

    affected_event_ids: list[str]
    resulting_event_ids: list[str]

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

Lifecycle 收到该事件后：

1. 查询最新 Episode Version；
2. 检查 Lifecycle 当前状态；
3. 判断是否需要状态转换；
4. 追加新的 Lifecycle Version；
5. 保留 Aggregator 产生的 Membership / Support 信息；
6. 通过 Repository Outbox 通知 Tracker / Rule Engine。

## 53. Episode Creation 与 Closure

### 53.1 Creation

一个 Candidate 可以创建 Provisional Episode。创建 Episode 不代表该事件已经 Active 或 Confirmed。初始 Lifecycle State 由 Event Lifecycle 设计确定。

### 53.2 Aggregation Stability

Aggregator 可以将 Episode 标记为 `open`、`stable`、`reconciliation_required` 或 `superseded`。这些是 Aggregation Status，不是 Lifecycle Status。

### 53.3 Closure

Episode 关闭必须由 Event Lifecycle 根据明确策略决定。至少需要考虑有效阴性证据、后续可分析窗口覆盖、连续阴性时间、Stream 是否连续、是否存在 Gap、是否仍有迟到数据可能到达、Event-time Watermark、MonitoringContext 是否结束，以及是否存在尚未解决的 Evidence Conflict。

没有足够后续证据时，应考虑 Interrupted / Censored，而不是强行 Closed。

---

# 第十六部分：Watermark、迟到数据与 As-of

## 54. 时间字段

Aggregator 必须同时处理：

| 时间 | 含义 | 用途 |
|---|---|---|
| Event Time | ECG 对应的生理时间 | Candidate 排序和 Episode 时间轴 |
| Availability Time | Candidate / Assessment 何时可供系统使用 | 限制知识可见性 |
| Repository Commit Time | 何时写入 Repository | 审计和版本历史 |
| Event-time Watermark | 当前认为已完成处理到的 Event Time | 判断聚合结果稳定性 |
| Knowledge Cutoff | 本次聚合允许看到的 Availability Time 上限 | As-of 重建 |

不能用 Repository Commit Time 替代 Event Time。

## 55. Aggregation Watermark

```python
class AggregationWatermark:
    scope_type: str
    scope_id: str

    stream_id: str
    time_domain_id: str

    event_time_watermark: dict
    availability_time_watermark: dict

    last_applied_change_seq: int
    updated_at: str
```

### 55.1 Watermark 的语义

Watermark 表示：对当前 Stream 和 Processing / Detection Pipeline 而言，系统认为 Event Time 不晚于该位置的预期输入已经完成或已达到配置的迟到处理条件。它不代表未来绝不会出现更正数据。

### 55.2 Aggregation Stability Horizon

Episode 是否可以标记为 `stable`，建议检查：

```text
event_time_watermark
    > episode_latest_candidate_end
      + max_candidate_gap_seconds
      + allowed_lateness_seconds
```

实际计算必须使用同一个 Time Domain。如果 Profile 启用了 Gap Bridging，还应考虑相应的最大桥接时间。

Stable 只表示当前聚合范围在当前 Watermark 下暂时稳定，不代表临床事件已经终止。

## 56. Late Candidate

例如：

```text
已处理 Event Time Watermark = 10:30

新到 Candidate:
    Event Time = 10:10
    Availability Time = 10:35
```

处理：

1. 记录 Candidate 的 Event Time = 10:10；
2. 记录 Availability Time = 10:35；
3. 找到受影响的 Episode 时间范围；
4. 读取相邻 Candidate、Assessment、Gap 和现有 Episode；
5. 重建受影响时间范围；
6. 判断是否需要更新、Merge 或 Split；
7. 追加 Episode Version；
8. 保留旧 Episode Version；
9. 记录 `late_candidate_arrival`；
10. 通知 Event Lifecycle 和 Health State Tracker。

## 57. Late Negative Evidence

迟到的 `not_candidate` Assessment 可能改变 Episode 结构。例如，原来两个 Candidate 因没有中间证据而被桥接，后来补到有效阴性窗口，Negative Separation Policy 现在满足。Aggregator 必须重新评估原 Episode 是否仍应保持一个、是否需要 Split、是否存在 Candidate Assignment Ambiguity、Lifecycle 是否需要修订，以及已提交 Snapshot 是否需要产生新版本。

不能修改旧 Episode Version。

## 58. As-of Aggregation

给定 Knowledge Cutoff = T：

- 只读取 Availability Time 不晚于 T 的 Candidate；
- 只读取 Availability Time 不晚于 T 的 Assessment；
- 只读取 T 时刻已经可用的 Gap / Quality 信息；
- 使用 T 时刻适用的 Detection Profile；
- 使用指定 Aggregation Profile Version；
- 不使用 T 之后才产生的 Episode Version；
- 输出标记 `recorded_as_of` 或 `reconstructed_as_of`。

历史 As-of 重建不能冒充系统当时实际生成的 Episode。

---

# 第十七部分：Repository 持久化与接口

## 59. 复用 State Repository

沿用已有 `V1_State_Repository_Design.md`：`event_episode_heads`、`event_episode_versions`、Evidence Envelope、Evidence Relations、`change_seq`、Transactional Outbox、Idempotency、As-of Query、Append-first 和不可变 Episode Version。Aggregator 不应另建一套独立 Episode 数据库。

## 60. 建议补充的 Repository API

```python
class EventAggregationRepository(Protocol):

    # Input Evidence
    def list_effective_candidates(
        self, scope, event_type, knowledge_cutoff, profile_compatibility
    ): ...

    def list_detection_assessments(
        self, scope, event_time_range, knowledge_cutoff
    ): ...

    def list_signal_windows(self, scope, event_time_range): ...
    def list_stream_gaps(self, stream_id, event_time_range): ...
    def get_quality_assessments(self, assessment_ids): ...

    # Existing Episodes
    def list_event_episode_heads(self, scope, event_time_range): ...
    def get_event_episode_versions(self, event_ids, as_of): ...

    # Relations
    def list_candidate_episode_relations(self, candidate_ids, as_of): ...
    def append_candidate_episode_relations(self, relations): ...
    def append_event_relations(self, relations): ...

    # Commit
    def commit_episode_reconciliation(self, request): ...

    # Checkpoint / Recovery
    def get_event_aggregation_checkpoint(self, scope, profile): ...
    def advance_event_aggregation_checkpoint(self, request): ...
```

## 61. Episode Version Commit

建议 `commit_episode_reconciliation()` 在同一事务中完成：

1. 写入新增 EventEpisode Version；
2. 更新 `event_episode_heads`；
3. 写入 Candidate-Episode Membership；
4. 写入 Merge / Split / Possible Continuation Relation；
5. 写入 Supersedes Relation；
6. 写入 Episode 与 Evidence 的 Relation；
7. 更新 Aggregation Checkpoint；
8. 插入 Outbox Event；
9. 标记 Aggregation Job 完成。

如果事务失败：不推进 Checkpoint、不发送 Outbox、Job 保持可重试，并依靠稳定 ID 和 Payload Hash 保证幂等。

## 62. 建议增加的关系类型

在已有 Evidence Relation 基础上，建议增加：

| Relation Type | 语义 |
|---|---|
| `contains_candidate` | Episode 包含 Candidate |
| `supported_by` | Episode 得到 Observation / Assessment 支持 |
| `contradicted_by` | Episode 存在冲突证据 |
| `merged_into` | Episode 被合并到另一个 Episode |
| `split_from` | 新 Episode 来源于拆分 |
| `split_into` | 原 Episode 被拆分成多个 Episode |
| `possible_continuation` | 两个 Episode 可能连续，但证据不足以合并 |
| `separated_by_negative_evidence` | 两个 Episode 之间存在有效阴性分隔 |
| `interrupted_by_gap` | Episode 连续性受到数据 Gap 影响 |
| `supersedes` | 新版本或结果替代旧结果 |

关系必须有创建时间、来源、触发 Change Sequence 和适用 Version。

## 63. Candidate / Episode 双向查询

必须支持 Candidate → 当前所属 Episode、Candidate → 历史所属 Episode、Episode → 当前有效 Candidate、Episode → 历史 Candidate Membership、Episode → 所有 DetectionAssessment、Episode → 所有 QualityAssessment、Episode → 内部 Gap、Episode → Merge / Split Lineage、Episode → 历史版本和 Episode → As-of Version。

---

# 第十八部分：Aggregation Job 与 Checkpoint

## 64. EventAggregationJob

```python
class EventAggregationJob:
    job_id: str

    patient_id: str
    monitoring_context_id: str

    record_id: str
    stream_id: str
    event_type: str

    affected_event_time_start: dict
    affected_event_time_end: dict

    changed_candidate_ids: list[str]
    changed_assessment_ids: list[str]
    changed_gap_ids: list[str]

    target_change_seq_start: int
    target_change_seq_end: int

    aggregation_profile_id: str
    aggregation_profile_version: str

    knowledge_cutoff: dict
    event_time_watermark: dict | None

    trigger_type: str
    # new_candidate / candidate_superseded / late_candidate /
    # late_negative_evidence / gap_detected / gap_resolved /
    # profile_changed / manual_rebuild / recovery

    status: str
    # pending / running / completed / failed

    retry_count: int
    created_at: str
```

## 65. Job 合并

同一个 MonitoringContext 中多个相邻 Window 的 Candidate 可以合并为一个 Aggregation Job，但必须不丢失最小和最大 Change Sequence、受影响 Event Time 范围、触发 Candidate / Assessment / Gap ID；不跨 Patient、MonitoringContext、不兼容 Stream；不混合不同 Aggregation Profile Version；并保留迟到数据的历史影响范围。

## 66. Checkpoint

```python
class EventAggregationCheckpoint:
    scope_type: str
    scope_id: str

    stream_id: str
    event_type: str

    aggregation_profile_id: str
    aggregation_profile_version: str

    last_applied_change_seq: int

    event_time_watermark: dict | None
    availability_time_watermark: dict | None

    last_reconciled_event_time_start: dict | None
    last_reconciled_event_time_end: dict | None

    updated_at: str
```

`change_seq`、`event_time_watermark` 和 `availability_time_watermark` 是不同语义，不能合并为一个时间字段。

---

# 第十九部分：与 Health State Tracker 的接口

## 67. Tracker 消费什么

Health State Tracker 只读取已经提交的 EventEpisode Version。Tracker 不负责合并 Candidate、拆分 Episode、重新决定 Candidate Membership、推断 Episode Onset / Termination 或重新计算 Episode Support Interval。

Aggregator 提交 Episode Version 后，Tracker 根据其最新有效版本更新 `active_event_ids`、`recent_event_ids`、`candidate_event_count`、`aggregated_episode_count`、Event Summary、AF Event Trend，以及在具备可靠 Duration Method 时才更新 AF Burden。

## 68. Candidate Count 与 Episode Count

必须分开：

```text
candidate_event_count
    = 当前有效 EventCandidate 数量

aggregated_episode_count
    = 当前非 Superseded EventEpisode 的逻辑数量
```

不能用 Candidate 数量代替 Episode 数量、用窗口数代替 Episode 数量、把 Episode Version 数量代替 Episode 数量，或把 Merge 前后所有历史 Episode ID 全部计入当前 Episode Count。

### 68.1 Episode Count 的当前口径

V1 建议只统计当前有效 Episode Identity；被 Merge 后 Superseded 的 Episode 不计入当前 Episode Count；被 Split 后的有效新 Episode 分别计数；历史 As-of 查询仍可看到当时的 Episode Count。Provisional Episode 是否计入当前 `aggregated_episode_count` 必须由 State Projection Profile 明确，并在 Evaluation 中保持一致。

## 69. AF Burden 的边界

Patient State Schema 要求 AF burden 保存分子、分母、分母定义、时间范围、纳入的 Event IDs、排除区间、Coverage、Calculation Method / Version 和 Uncertainty。V1 Event Aggregator 只提供 Episode 证据和时间支持范围。

**不能直接把 `candidate_supported_duration_seconds` 当作 AF Episode Duration，也不能直接把 Candidate Support Union 当作 AF Burden 分子。**

V1 如果尚未建立经过验证的 Episode Boundary Method：

```text
episode_duration_seconds = null
AF burden = unavailable / not_estimated
```

可以在研究分析中单独报告 Candidate-supported Time，但必须标明它不是临床 AF burden。

---

# 第二十部分：Evaluation 与实验设计

## 70. Evaluation 分层

Event Aggregator 的评价不能只看 Candidate 数量是否减少。至少区分 Candidate-to-Episode Association、Episode Detection Performance、Episode Fragmentation、Episode Merging Error、Gap / Negative Evidence Handling、Boundary Observability、Late-data Reconciliation 和 Replay Determinism。

## 71. Event-level Matching

Evaluation Pipeline 可以读取 ReferenceAnnotation，但 Runtime Aggregator 不得访问。匹配协议需要明确 Event Type、Time Domain、Reference Episode Interval、Predicted Episode Support Interval、Overlap Metric、One-to-one Matching、Boundary Tolerance（若适用）、是否排除 Censored / Interrupted Episode、如何处理一个预测匹配多个参考事件，以及如何处理多个预测匹配一个参考事件。

V1 建议使用一对一匹配，避免一个预测 Episode 同时重复匹配多个 Ground Truth Event。具体 IoU / Temporal Overlap Threshold 必须在 Evaluation Protocol 中固定，不能在测试集上反复调整。

## 72. 主要指标

| 指标 | 目的 |
|---|---|
| Episode Sensitivity | 参考事件中被系统检出的比例 |
| Episode Precision | 预测 Episode 中匹配参考事件的比例 |
| Event-level F1 | Episode 级综合表现 |
| False Episodes per Hour | 单位监测时长的错误 Episode 数量 |
| Episode Fragmentation Rate | 一个参考事件被拆成多个预测 Episode 的比例 |
| Episode Merging Error | 多个参考事件被聚合成一个预测 Episode 的比例 |
| Episode Count Error | 预测与参考事件数量差异 |
| Temporal Overlap | 预测支持范围与参考区间的重叠 |
| Onset / Termination Error | 仅在边界方法可验证时报告 |
| Candidate-to-Episode Reduction | Candidate 数量与 Episode 数量的关系 |
| Reconciliation Rate | 迟到 / 更正证据导致的 Episode 重建比例 |
| Replay Determinism | 同一输入和配置重复 Replay 的一致性 |

### 72.1 Boundary Metrics 的限制

如果 V1 Episode 使用 `boundary_semantics = candidate_support_envelope`，可以评价 Candidate Support 与 Reference Episode 的重叠，可以评价 Episode Detection；但不能把 Envelope Start 当作精确 AF Onset，也不能把 Envelope End 当作精确 AF Termination，不应把基于 Envelope 的时长误差包装成临床边界精度。

只有未来采用经过验证的 Sample-localized / Episode Boundary Method，才报告真实边界误差。

## 73. Fragmentation 与 Merging Error

### Fragmentation

一个 Reference Episode 被预测为多个 Episode：

```text
Reference: R1 [0, 100)
Prediction:
    E1 [0, 30)
    E2 [35, 65)
    E3 [70, 100)
```

可能原因：Gap Bridging 太保守、Candidate 漏检、不可分析区间过多、Negative Separation Policy 过于激进，或 Profile 不兼容导致人为分裂。

### Merging Error

多个 Reference Episode 被预测为一个 Episode：

```text
Reference:
    R1 [0, 30)
    R2 [50, 80)
Prediction:
    E1 [0, 80)
```

可能原因：Candidate Gap Bridging 过宽、阴性证据未被正确识别、低质量窗口被错误当成连续、StreamGap 未被正确处理，或 Merge Policy 未保留内部不确定区间。

## 74. 数据划分与 Ground Truth 隔离

- 先按 Patient / Record 级别划分，再生成窗口；
- 同一长程记录的重叠窗口不能跨训练、验证和测试集合；
- Aggregation Profile 的阈值和 Gap Policy 只能使用训练 / 验证数据确定；
- 测试集用于最终锁定后的评价；
- Runtime 不查询 ReferenceAnnotation；
- 不允许根据测试集 Episode 边界反复修改 Gap Threshold 后继续报告独立测试成绩。

## 75. Ablation

| Variant | 聚合策略 |
|---|---|
| A0 | 每个 Candidate 独立形成 Provisional Episode |
| A1 | 仅重叠区间合并 |
| A2 | 重叠 + 相接区间合并 |
| A3 | 增加验证后的 Candidate Gap Bridging |
| A4 | 增加有效阴性分隔策略 |
| A5 | 增加 Gap-aware Continuity |
| A6 | 增加 Late Evidence Reconciliation |

对比 Episode Sensitivity、Episode Precision、False Episodes per Hour、Fragmentation、Merging Error、Candidate-supported Time、Reconciliation Cost 和 Replay Latency。

---

# 第二十一部分：测试与验收

## 76. 单元测试

### 76.1 Scope / Compatibility

- [ ] Patient ID 匹配；
- [ ] MonitoringContext ID 匹配；
- [ ] Record / Stream 匹配；
- [ ] Time Domain 可比较；
- [ ] Lead 兼容；
- [ ] Event Type 相同；
- [ ] Detection Profile 兼容；
- [ ] Aggregation Profile 相同；
- [ ] 不跨不兼容 Stream Segment；
- [ ] Ground Truth 不可访问。

### 76.2 Candidate Revision

- [ ] 当前 Candidate Revision 可正确解析；
- [ ] Superseded Candidate 不进入当前聚合集合；
- [ ] Retracted Candidate 不进入当前聚合集合；
- [ ] 迟到 Candidate 可触发重算；
- [ ] 相同 Candidate 重复到达不重复聚合；
- [ ] 新 Detection Profile Version 可区分；
- [ ] Candidate 历史版本仍可查询。

### 76.3 时间区间

- [ ] 左闭右开区间正确；
- [ ] 重叠区间正确求并集；
- [ ] 相接区间正确处理；
- [ ] 正 Gap 不被静默填补；
- [ ] Candidate-supported Duration 不重复计时；
- [ ] Episode Envelope 与 Support Intervals 分开保存；
- [ ] 时间域不兼容时拒绝关联。

### 76.4 Negative / Unknown / Gap

- [ ] 有效 Not Candidate 可作为阴性证据；
- [ ] 低质量 Not Candidate 不作为有效阴性；
- [ ] Indeterminate 不作为阴性；
- [ ] Not Evaluable 不作为阴性；
- [ ] Tool Failure 不作为阴性；
- [ ] Missing Assessment 不作为阴性；
- [ ] StreamGap 不作为阴性；
- [ ] 一个与 Candidate Support 重叠的阴性窗口不自动拆分；
- [ ] Candidate Support 相接但中间窗口缺失时，不自动跨 Unknown Decision Gap 合并；
- [ ] Window Index / Stride 连续性检查正确；
- [ ] Negative Separation Policy 版本化；
- [ ] Gap Bridging Policy 版本化。

### 76.5 Merge / Split

- [ ] 重叠 Candidate 形成同一 Episode；
- [ ] 相接 Candidate 按 Profile 形成同一 Episode；
- [ ] 正 Gap 默认分开；
- [ ] 满足桥接策略的 Gap 可以合并；
- [ ] 有效阴性分隔可触发 Split；
- [ ] Late Candidate 可以触发 Merge；
- [ ] Late Negative Evidence 可以触发 Split；
- [ ] Candidate Retraction 可以触发 Split；
- [ ] Merge Survivor 规则确定性；
- [ ] Split Anchor 规则确定性；
- [ ] Merge / Split Lineage 可查询；
- [ ] 历史 Episode Version 不被覆盖。

## 77. 集成测试

### Test 1：连续重叠 Candidate

输入：`C1 [0,10)`、`C2 [5,15)`、`C3 [10,20)`。

预期：创建一个 EventEpisode；Candidate Membership = `{C1,C2,C3}`；Merged Support = `[0,20)`；Candidate-supported Duration = 20 秒；Candidate Count = 3；Unique Window Count = 3；不生成三个 Episode；Episode Duration 不自动填为 20 秒。

### Test 2：相接 Candidate

输入：`C1 [0,10)`、`C2 [10,20)`。

预期：默认可合并；Support Union = `[0,20)`；保留两个 Candidate；不把相接边界解释为精确 onset / termination。

### Test 3：正 Gap

输入：`C1 [0,10)`、`C2 [20,30)`。

预期：默认创建两个 Episode；不自动桥接 10 秒未知 Gap；建立 `possible_continuation` Relation；Gap 保留为 Unknown Interval。

### Test 4：一个阴性窗口与正向候选重叠

输入：`C1 [0,10)`、`N2 [5,15)`、`C3 [10,20)`。

预期：N2 被保留为有效阴性 Assessment；不因一个重叠阴性窗口自动 Split；记录 Positive / Negative Evidence Conflict；不将 N2 解释为临床终止证据。

### Test 5：有效阴性覆盖 Candidate Gap

输入：`C1 [0,10)`、`N2 [5,15)`、`N3 [10,20)`、`C4 [15,25)`。

预期：识别 C1 与 C4 之间的正 Gap；检查 N2 / N3 的质量和有效覆盖；若 Negative Separation Policy 未启用，不自动 Split；若 Policy 已验证并满足阈值，生成两个 Episode；保存 `separated_by_negative_evidence` Relation。

### Test 6：低质量窗口

输入：C1 Candidate、Q2 unusable、C3 Candidate。

预期：Q2 不作为阴性；不默认跨 Q2 合并；记录 Unusable Interval；如果创建两个 Episode，建立可能连续关系；不把 Q2 计入有效 AF 阴性时间。

### Test 7：StreamGap

输入：C1 Candidate、StreamGap、C2 Candidate。

预期：不跨 Gap 拼接连续 Episode；保留 Gap ID；两侧 Episode 可建立 `possible_continuation`；不将 Gap 视为事件结束的确定证据。

### Test 8：物理文件边界但 Stream 连续

输入：File A 中有 Candidate C1，文件边界连续性已验证，File B 中有 Candidate C2。

预期：物理文件边界不自动拆分 Episode；同一逻辑 Stream 且时间连续时可正常关联；SourceSpan 仍分别保留。

### Test 9：迟到 Candidate 触发 Merge

输入：Existing E1 = `{C1}`、E2 = `{C3}`，迟到 C2 填补时间连接。

预期：重建受影响 Candidate Timeline；检查 Compatibility / Gap / Negative Policy；满足 Merge 条件时合并；按确定性 Survivor Policy 选择 Event ID；追加 Episode Version；旧 Episode 保留 Superseded Version；写入 Merge Relation；通知 Lifecycle / Tracker。

### Test 10：迟到阴性证据触发 Split

输入：Existing E1 = `{C1,C2,C3,C4}`，迟到有效阴性证据分隔 C2 和 C3。

预期：重建受影响时间线；检查 Negative Separation Policy；满足条件时 Split；原 Anchor 所在 Component 保留原 Event ID；其他 Component 生成新 Event ID；保存 Split Lineage；不删除旧 Episode Version。

### Test 11：Candidate Retraction

输入：Existing E1 = `{C1,C2,C3}`，C2 被 Supersede / Retract。

预期：C2 不再进入当前有效 Candidate 集合；重建 E1；如果 C1、C3 不再满足聚合条件，触发 Split；旧 E1 Version 保留；新 Membership 和关系正确。

### Test 12：同一 Candidate 重复输入

输入同一个 Candidate 两次。

预期：不重复创建 Episode、不重复计数、不重复写入 Membership、不重复发送 Outbox，Checkpoint 正确推进。

### Test 13：Profile Version 变化

输入 C1 使用 Detection Profile V1，C2 使用 Detection Profile V2，未配置 Compatibility Group。

预期：不自动合并；分别建立 Episode 或隔离等待兼容策略；记录 Profile Boundary；不把版本差异隐藏在同一个 Episode 中。

### Test 14：As-of Aggregation

输入 Candidate Event Time = 10:00，Availability Time = 10:05；Knowledge Cutoff A = 10:03，B = 10:06。

预期：Cutoff A 不可见该 Candidate；Cutoff B 可以使用该 Candidate；两个 As-of 结果分别保存；历史结果不被覆盖。

### Test 15：Watermark 稳定性

输入 Episode 最新 Candidate End = 10:00，Event-time Watermark 逐步推进，Allowed Lateness 按 Profile 配置。

预期：Watermark 未越过稳定范围时 Episode 保持 Open；越过聚合稳定范围后可标记 Aggregation Status = stable；不自动将 Lifecycle Status 改为 Closed；迟到 Candidate 仍可触发新 Version。

### Test 16：Ground Truth 隔离

输入 Runtime Repository 中存在 Candidate / Assessment，Evaluation Store 中存在专家 Annotation。

预期：Aggregator 只能访问 Runtime Evidence；不允许读取 Annotation；Evaluation Pipeline 在聚合结束后进行匹配。

### Test 17：Candidate 支持区间相接，但中间窗口缺失

输入：

```text
W1 index=0 [0,10) -> C1 Candidate
W2 index=1 [5,15) -> Assessment Missing
W3 index=2 [10,20) -> C3 Candidate
```

预期：虽然 C1 和 C3 的 Support Interval 相接，但 Unknown Decision Gap 阻止默认合并；分别形成 Provisional Episode；建立 `possible_continuation` Relation；不将 W2 当作阴性；当 W2 的 Assessment 后续到达时触发 Reconciliation。

## 78. End-to-end Replay 验收

至少选择一条经过数据审计的 IRIDIA-AF 记录：

```text
IRIDIA-AF HDF5
      |
      v
Dataset Adapter
      |
      v
Signal Window & Streaming
      +--> SignalWindow
      +--> StreamGap
      |
      v
ECG Processing Pipeline
      +--> QualityAssessment
      +--> ECGObservation
      |
      v
State Repository
      |
      v
Event Detection
      +--> DetectionAssessment
      +--> EventCandidate
      |
      v
State Repository
      |
      v
Event Aggregator
      +--> Candidate Timeline
      +--> EventEpisode
      +--> Merge / Split Relations
      |
      v
State Repository
      |
      v
Event Lifecycle
      |
      v
Health State Tracker
      |
      v
PatientStateSnapshot
```

验收要求：

- [ ] Candidate 可回溯到 Source Window；
- [ ] Episode 可回溯到全部 Candidate；
- [ ] 重叠 Candidate 不重复计时；
- [ ] Episode Envelope 与 Support Intervals 分开保存；
- [ ] Gap 不被静默填补；
- [ ] 阴性和不可分析区间正确区分；
- [ ] 物理文件连续边界不造成不必要 Split；
- [ ] Candidate 更正能够触发 Reconciliation；
- [ ] Merge / Split 具有完整版本和关系；
- [ ] Watermark 不被误解为临床终止；
- [ ] Runtime 不读取 Ground Truth；
- [ ] 中断后可恢复 Aggregation Job；
- [ ] 相同输入和 Profile 重放得到一致 Episode 结构；
- [ ] Tracker 读取的是已提交 Episode Version；
- [ ] AF burden 不使用未经验证的 Candidate Support Duration。

---

# 第二十二部分：V1 实施顺序

## 79. Step 1：固定 Aggregation Contract

先定义 `AggregationContext`、`EffectiveCandidate`、`WindowEvidenceTimelineItem`、`EventAggregationProfile`、`EpisodeInternalInterval`、`EventEpisodeDraft`、`EventEpisode`、`CandidateEpisodeRelation`、`EpisodeReconciliationEvent`、`EventAggregationJob` 和 `EventAggregationCheckpoint`。先完成 Schema Validation，不急于优化算法。

## 80. Step 2：实现 Candidate Revision Resolver

完成 Candidate 历史版本查询、Supersedes / Retraction 解析、As-of Candidate View、Candidate 幂等和有效 Candidate 集合构建。

## 81. Step 3：实现 Scope / Profile Compatibility

完成 Patient / MonitoringContext、Record / Stream、Time Domain、Lead、Detection Profile Compatibility、Aggregation Profile Version 和 Stream Segment 兼容性。

## 82. Step 4：实现最小区间聚合

V1 第一版只实现 Candidate 时间排序、重叠区间合并、相接区间合并、正 Gap 分离、Support Interval Union、Candidate-supported Duration 和单 Candidate Provisional Episode。先建立可复现基线，不急于增加复杂的 Gap Bridging。

## 83. Step 5：实现 Gap / Negative Evidence

完成 DetectionAssessment Timeline、有效 Not Candidate 识别、Indeterminate / Not Evaluable 分离、StreamGap、Unusable Interval、Processing Failure、Negative Separation Policy 和 Positive / Negative Conflict。

## 84. Step 6：实现 Episode Version / Merge / Split

完成 Event ID、Event Version、Anchor Candidate、Merge Survivor Policy、Split Identity Policy、Candidate Membership、Merge / Split Lineage、Repository Transaction 和 Outbox。

## 85. Step 7：实现 Watermark / Late Data

完成 Event-time Watermark、Availability Time、Knowledge Cutoff、Allowed Lateness、Late Candidate、Late Negative Evidence、Reconciliation 和 Recovery。

## 86. Step 8：与 Event Lifecycle 联调

完成 Episode Created、Episode Updated、Episode Merged、Episode Split、Episode Reconciliation Required、Lifecycle State Machine、Event Closed / Interrupted / Censored 的职责接口，以及 Tracker / Rule Engine 通知。

## 87. Step 9：完成 Evaluation

完成 Episode-level Matching、Episode Sensitivity / Precision / F1、False Episodes per Hour、Fragmentation、Merging Error、Boundary Metrics 限制、Late-data Reconciliation 和 Replay Determinism。

---

# 第二十三部分：V1 不做的事情

| 暂不实现 | 原因 |
|---|---|
| 在 Aggregator 内重新运行 AF 分类器 | 属于 ECG Processing / Event Detection |
| 用 Candidate 数量直接计算 Episode Duration | 重叠窗口会重复计时 |
| 将 Support Envelope 当作精确 AF onset / termination | 窗口级证据无法提供精确边界 |
| 一个阴性窗口自动拆分 Episode | 相邻窗口重叠，证据可能冲突 |
| 将 Indeterminate 当成阴性 | 不确定不等于没有事件 |
| 将 Not Evaluable 当成阴性 | 无法判断不等于阴性 |
| 将 StreamGap 当成阴性 | 缺失信号没有生理结论 |
| 未验证就启用长 Gap Bridging | 容易错误合并多个事件 |
| 自动跨 Lead 合并 | V1 单导联主路径 |
| 自动跨 Patient / MonitoringContext 合并 | 身份和监测范围不同 |
| 自动跨不兼容 Detection Profile 合并 | 检测语义可能不同 |
| 每个 Candidate 都调用 LLM | 非必要、成本高且不确定 |
| Aggregator 直接关闭 Episode | 属于 Event Lifecycle |
| Aggregator 直接触发 Alert | 属于 Rule Engine |
| 直接计算临床 AF burden | 需要经过验证的 Episode Duration |
| Runtime 读取 ReferenceAnnotation | 防止 Ground Truth Leakage |
| V1 引入 Kafka / Redis / 分布式集群 | 单机 Offline Replay 不需要 |

---

# 第二十四部分：待确认事项

| 待确认事项 | 当前建议 | 确认方式 |
|---|---|---|
| V1 Lead | Lead I 为初始候选 | 数据审计 |
| Primary Detector | 先使用一个稳定版本 | Event Detection Benchmark |
| Candidate Gap Bridging | V1 默认关闭 | Validation Set / Event-level Evaluation |
| Negative Separation Duration | 暂不设固定数值 | 阴性覆盖率和事件级误差实验 |
| Minimum Consecutive Negative Windows | 暂不设固定数值 | 窗口重叠下的消融实验 |
| `usable_with_caution` 的阴性资格 | 由 Profile 决定，默认保守 | Quality-stratified Evaluation |
| Unknown Gap Bridging | V1 默认关闭 | 迟到 / 丢包仿真 |
| Detection Profile Compatibility | 默认严格版本匹配 | Detector 版本对照实验 |
| 单 Candidate 是否形成 Episode | 建议形成 Provisional Episode | 下游 Lifecycle 联调 |
| Episode Boundary | Candidate Support Envelope | 样本级定位工具验证 |
| Episode Duration | V1 默认不估计 | Boundary Method 验证 |
| Merge Survivor | 稳定 Event ID 字典序 | Repository 幂等测试 |
| Split Anchor | 保留原 Anchor 所在 Component 的 ID | Split Replay 测试 |
| Event Lifecycle Status | 由下一份文档定义 | Event Lifecycle 设计 |
| Watermark / Allowed Lateness | Replay Profile 配置 | 迟到数据实验 |
| AF Burden | V1 不报告临床精确值 | Episode Boundary 验证 |

---

# 第二十五部分：与已有文档的对齐与必要修订

## 88. 对 Event Detection 的对齐

已有 `V1_Event_Detection_Design.md` 已定义 Window-level EventCandidate、DetectionAssessment、Candidate Support Interval、Candidate Revision / Supersedes、Quality Gate，以及 Event Detection 不负责 Episode 合并。Aggregator 直接消费这些输出。

建议联调时确认：

1. Candidate 是否始终包含 Source Window ID；
2. Candidate 的 Event Time 与 Availability Time 是否完整；
3. Candidate 是否有 Detector / Detection Profile Version；
4. Candidate Supersedes / Retraction 关系是否可查询；
5. 每个目标 Window 是否有最终 Assessment；
6. Assessment 是否能区分有效阴性与不可评估；
7. StreamGap 是否能通过 Stream / Time Domain 查询；
8. Candidate 时间语义是否明确为 Window Support Interval。

## 89. 对 Signal Window & Streaming 的对齐

已有 `V1_Signal_Window_and_Streaming_Design.md` 已定义 10 秒窗口、5 秒步长、左闭右开区间、物理文件边界不自动产生新 Stream 或 Event、StreamGap、不跨 Gap 生成完整模型输入窗口、Gap 不补零不静默拼接，以及乱序和迟到数据进入显式修订流程。Aggregator 必须复用这些定义，不重新发明第二套时间轴或 Gap 语义。

## 90. 对 Patient State Schema 的对齐

已有 `V1_Patient_State_Schema_Design.md` 已定义 Candidate 与 Episode 分离、Event Summary 只保存摘要和引用、Candidate Count 与 Episode Count 分开、AF burden 保存分子分母和统计定义，以及 Patient State 不重新实现 Event Lifecycle。

Aggregator 必须保证 Candidate 数量不等于 Episode 数量；Episode Version 数量不等于 Episode 数量；Support Duration 不等于临床 AF Duration；Event Summary 只读取最新有效 Episode；AF burden 不使用未经验证的 Candidate Support Duration。

## 91. 对 State Repository 的对齐

已有 `V1_State_Repository_Design.md` 已定义 `event_episode_heads`、`event_episode_versions`、Episode ID 稳定、Episode Version 不可覆盖、Snapshot 引用 Episode Version、Merge / Split 使用明确关系，以及 Repository 不决定 Merge / Split 策略。

建议补充：

1. Candidate-Episode Membership Version；
2. `aggregation_status`；
3. `candidate_support_intervals`；
4. `merged_support_intervals`；
5. `internal_intervals`；
6. `continuity_status`；
7. `anchor_candidate_id`；
8. `merged_from_event_ids`；
9. `split_from_event_id`；
10. Aggregation Job / Checkpoint；
11. Merge / Split / Possible Continuation Relation；
12. Episode Reconciliation Outbox Event。

这些是对已有 Repository 的领域字段和关系扩展，不需要引入新的数据库产品。

## 92. 对 Health State Tracker 的对齐

Health State Tracker 只读取已持久化的 EventEpisode Version。Tracker 不应自己合并 Candidate、判断 Gap Bridging、拆分 Episode、决定 Episode Boundary，或将 Candidate Support Duration 解释为 AF burden。如果 Episode 被 Merge / Split / Supersede，Tracker 应根据新的 Episode Version 和关系更新 State Snapshot。

---

# 第二十六部分：最终设计结论

ECG Agent V1 的 Event Aggregator 采用：

**Repository Evidence → Candidate Revision Resolution → Scope / Time / Profile Validation → Window Evidence Timeline → Candidate Temporal Association → Gap / Negative Evidence Analysis → Episode Reconciliation → Versioned EventEpisode → Lifecycle / Tracker Notification**

必须遵守以下原则：

1. Event Aggregator 是跨窗口事件组织模块，不是第二个 AF Detector。
2. EventCandidate 是窗口级候选证据，EventEpisode 是跨窗口组织后的事件实例。
3. V1 以 MonitoringContext-level 为主要聚合 Scope。
4. 10 秒窗口、5 秒步长的重叠 Candidate 必须按时间区间并集处理，不能按 Candidate 数量重复计时。
5. Candidate Support Envelope 不等于真实 AF onset / termination。
6. Episode 必须保留原始 Candidate Support Intervals 和内部 Gap。
7. Candidate-supported Duration 与临床 Episode Duration 必须分开。
8. 有效 `not_candidate` 可以作为阴性证据，但必须通过质量和工具状态检查。
9. `indeterminate`、`not_evaluable`、`failed`、Missing 和 StreamGap 都不能当成阴性。
10. 一个与正向 Candidate Support 重叠的阴性窗口不能自动拆分 Episode。
11. V1 默认只合并重叠或相接的 Candidate Support Interval，不跨未知 Gap 自动桥接。
12. Gap Bridging 和 Negative Separation 必须通过验证集确定，不能写死未经验证的临床阈值。
13. 物理文件边界不自动创建新 Episode；逻辑 Stream 连续性才是依据。
14. Candidate Revision 必须先解析，再进入聚合。
15. Episode ID 稳定，所有变化通过新 Version 保存。
16. Merge / Split 必须保留完整 Lineage。
17. Event Aggregator 管理 Candidate Membership 和 Episode Evidence；Event Lifecycle 管理生命周期状态。
18. Watermark 只能说明当前聚合结果是否暂时稳定，不能证明临床事件已经终止。
19. 迟到和更正证据触发 Reconciliation，不覆盖历史 Episode Version。
20. Health State Tracker 只消费已提交 Episode，不重新执行事件聚合。
21. V1 不使用未经验证的 Candidate Support Duration 计算临床 AF burden。
22. Runtime 不读取 Ground Truth。
23. 所有聚合规则、Gap Policy、Profile Compatibility 和 Boundary Method 必须版本化。
24. 相同输入、相同 Profile 和相同 Knowledge Cutoff 必须得到确定性聚合结果。

**本模块最终目标：** 将长程 ECG 监测中连续产生的窗口级 EventCandidate，组织成可追溯、可重放、支持迟到数据修订和事件结构重建的 EventEpisode，为 Event Lifecycle、Rule Engine 和 Agent 的事件级决策提供可靠输入。

---

# 参考依据

## A. ECG Agent 项目已有设计

1. `V1_Event_Detection_Design.md`
   - Window-level Candidate；
   - DetectionAssessment；
   - Candidate Support Interval；
   - Candidate Revision / Supersedes；
   - Quality Gate；
   - 正向、阴性、不确定和不可评估结果分离。

2. `V1_Signal_Window_and_Streaming_Design.md`
   - 10 秒窗口、5 秒步长；
   - 左闭右开区间；
   - StreamGap；
   - 不跨 Gap 生成完整模型窗口；
   - 物理文件边界不自动产生新 Stream / Event；
   - 迟到数据进入显式修订流程。

3. `V1_Data_Schema_and_Adapter_Design.md`
   - EventCandidate；
   - EventEpisode；
   - ReferenceAnnotation；
   - Runtime / Evaluation 隔离；
   - Candidate、Episode、Alert 分离。

4. `V1_Patient_State_Schema_Design.md`
   - Candidate / Episode / State 分离；
   - EventSummary；
   - Candidate Count / Episode Count；
   - AF Burden 分子、分母和定义；
   - Event Lifecycle 不由 Patient State 重复实现。

5. `V1_State_Repository_Design.md`
   - Append-first；
   - `event_episode_heads`；
   - `event_episode_versions`；
   - 稳定 Event ID；
   - 不可变 Episode Version；
   - Merge / Split Relation；
   - Transactional Outbox；
   - Idempotency；
   - As-of Query。

6. `V1_Health_State_Tracker_Design.md`
   - Event Aggregator 与 Tracker 职责分离；
   - Tracker 读取 Candidate / Episode；
   - Candidate Count 与 Episode Count 分开；
   - 迟到证据触发新 Snapshot Version。

## B. 设计状态说明

本文档是 ECG Agent V1 的工程设计基线。以下参数仍需通过数据审计、Validation Set、Event-level Evaluation 和 Replay 实验确定：Candidate Gap Bridging、Negative Separation Duration、Minimum Consecutive Negative Windows、Detection Profile Compatibility、Allowed Lateness、Episode Boundary Method 和 Episode Duration Method。

本文档不声称窗口级 Candidate 聚合已经达到临床 AF Episode 边界检测性能，也不将 Candidate Support Envelope 解释为真实发作边界。

**文档状态：V1.0 工程设计基线，待与 Event Detection、State Repository 和 Event Lifecycle 联调。**

**下一步建议：** 设计 `V1_Event_Lifecycle_Design.md`，明确 EventEpisode 从候选、活动、中断、关闭到删失的状态机，以及迟到证据对已关闭事件的重开和修订规则。
