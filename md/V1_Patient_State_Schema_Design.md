# ECG Agent V1：Patient State Schema 设计

**文件名：** `V1_Patient_State_Schema_Design.md`  
**文档版本：** V1.0  
**日期：** 2026-12-02  
**状态：** V1 工程设计基线（待与 State Repository 联调）  
**所属阶段：** 第一阶段——基础数据与患者状态

**上游文档：**
- `ECG_Agent_General_Longitudinal_Monitoring_V1.0.md`
- `V1_Use_Case_and_Dataset_Selection.md`
- `V1_Data_Schema_and_Adapter_Design.md`
- `V1_Signal_Window_and_Streaming_Design.md`
- `V1_ECG_Processing_Pipeline_Design.md`

---

# 0. 文档目的与核心决策

## 0.1 文档目的

本文档定义 ECG Agent V1 的 Patient State Schema：系统如何把持续产生的 SignalWindow、QualityAssessment、ECGObservation 和 EventEpisode 等结构化数据，组织为可持续更新、可追溯、可查询的患者纵向状态。

本模块解决：

1. 如何区分原始信号、单次工具观察、跨窗口事件和患者状态；
2. 如何描述患者当前状态、近期状态、长期基线和趋势；
3. 如何将患者状态与具体 Monitoring Context 关联；
4. 如何处理 Observation 迟到、重复、乱序和质量不足；
5. 如何保证当前状态可以从历史证据重新构建；
6. 如何避免把模型分数、候选事件或缺失数据误写成确定的临床事实；
7. 如何为后续 Health State Tracker、Event Aggregator、Rule Engine 和 Agent Core 提供稳定的数据契约。

本文档只定义**状态对象、字段、关系、时间语义、更新约束和验收标准**。

数据库选型、表结构、索引、事务、缓存、备份、查询 API 和恢复机制属于下一份 `V1_State_Repository_Design.md`，本文档不提前决定这些实现细节。

## 0.2 V1 场景约束

V1 首个验证场景仍然是：**基于 IRIDIA-AF 长程 Holter ECG 的单导联纵向监测与 AF Episode 事件驱动分析。**

- ECG Processing Pipeline 每次只处理一个明确指定的导联；
- Lead I 是初始默认候选，最终需通过数据审计确认；
- 不做双导联融合；
- 主数据以 ECG 为先，不假设具备完整药物、症状、实验室检查或治疗结局数据；
- 通过 Offline Replay 模拟连续数据到达；
- AF Episode 是 V1 的第一个事件类型，不代表 ECG Agent 的最终任务范围；
- 专家 AF 标注只进入 Evaluation / Ground Truth，不进入 Runtime Patient State；
- 当前状态必须反映系统当时已经获得的证据，而不是离线数据集最终提供的全部标签。

## 0.3 核心设计决策

| 设计项 | V1 决策 |
|---|---|
| 状态粒度 | Patient-level 与 MonitoringContext-level 两级 |
| 状态本质 | 从 Observation、Event 和质量记录派生的版本化状态视图 |
| 历史记录 | Observation、Event 和 State Snapshot 保留历史，不只保存最新值 |
| 当前状态 | 由最新可用且有效的证据派生，不等于最后写入的任意一条记录 |
| 时间尺度 | Short / Medium / Long 三层；窗口长度由 Monitoring Profile 配置 |
| Baseline | 独立版本化对象；不等同于人群正常值或临床诊断阈值 |
| Trend | 按配置时间桶生成的趋势摘要，必须保留覆盖率和缺失情况 |
| Event | EventCandidate、EventEpisode、Alert 分离；State 只保存摘要和引用 |
| AF burden | 保存分子、分母、时间范围和计算定义，不能只保存一个百分比 |
| Quality | 质量状态与生理状态分离；低质量不能被解释为正常 |
| Uncertainty | 原样保留工具不确定性；未校准分数不能写成概率 |
| 时间语义 | 区分 event time、availability time 和 snapshot generation time |
| 标签隔离 | Ground Truth 不得进入 Runtime State |
| 更新方式 | 追加式证据 + 可重建的版本化 State Snapshot |
| 工具依赖 | Patient State 只依赖 Canonical Schema，不依赖某个具体算法库或模型 |

## 0.4 本文档与前后模块的边界

```text
Signal Window & Streaming
        |
        v
ECG Processing Pipeline
        |
        +--> QualityAssessment
        +--> ECGObservation
        |
        v
Event Detection / Event Aggregator
        |
        +--> EventCandidate
        +--> EventEpisode
        |
        v
Patient State Schema          <-- 本文档
        |
        +--> Current State
        +--> Short / Medium / Long State
        +--> Baseline Profile
        +--> Trend Snapshot
        +--> Event / Alert Summary References
        |
        v
State Repository              <-- 下一份文档
        |
        +--> Persist / Query / Timeline
        +--> Versioning / Recovery
```

边界原则：

- ECG Processing Pipeline 产生窗口级观察，不直接维护患者长期状态；
- Event Aggregator 负责把多个候选观察组织成 EventEpisode；
- Patient State 定义患者状态如何表达，不负责实现事件检测算法；
- State Repository 负责持久化、检索和恢复，不重新解释临床含义；
- Planner 读取患者状态并规划任务，不直接修改底层原始 Observation。

---

# 第一部分：概念模型与设计原则

## 1. Patient State 的定义

Patient State 是某个患者在指定时间范围和指定知识截止时点下，由系统已获得的结构化证据计算得到的**纵向状态视图**。

它不是原始 ECG、单次模型输出、单个 AF Candidate、单个 EventEpisode、LLM 自然语言总结、完整电子病历或最终临床诊断。

它应当能够回答：

- 最近一次可用的 ECG 数据是什么时候？
- 最近一次信号质量如何？
- 最近一次有效 HR 测量是多少？
- 最近一次节律分析给出了什么结果？
- 最近一段时间是否存在 AF 候选或活动中的 AF Episode？
- 指定时间范围内有多少个已聚合 Episode？
- 事件持续时间和 AF burden 是如何计算的？
- 患者近期 ECG 指标相对个人基线发生了什么变化？
- 哪些时间段数据缺失或质量不足？
- 当前状态由哪些 Observation、Event 和配置版本支持？

## 2. Patient State 与相关对象的区别

| 对象 | 表达内容 | 时间范围 | 原始证据 |
|---|---|---|---|
| SignalWindow | 固定分析窗口的原始信号引用 | 秒级 | 波形引用和 SourceSpan |
| QualityAssessment | 信号范围在某处理阶段的质量 | 窗口或区间 | 质量指标和来源 |
| ECGObservation | 工具产生的结构化观察 | 窗口或测量区间 | 来源窗口和工具来源 |
| EventCandidate | 检测器提出的候选异常事件 | 可跨窗口 | 候选证据引用 |
| EventEpisode | 聚合器管理的事件实例及生命周期 | 分钟至小时或更长 | Candidate / Observation 引用 |
| PatientStateSnapshot | 指定时点患者状态的版本化视图 | 多时间尺度 | 引用证据，不复制原始波形 |
| BaselineProfile | 患者个人历史参考分布或范围 | 配置定义的参考期 | 纳入计算的 Observation |
| TrendSnapshot | 时间桶内的趋势统计 | 分钟、小时或天等 | 统计来源和覆盖率 |
| AlertRecord | 规则或工作流产生的告警 | 告警生命周期 | 触发依据和处理状态 |
| AgentTaskMemory | 单次 Agent 任务的临时上下文 | 单次任务 | 执行 Trace，不作为患者事实源 |

### 2.1 Observation 不等于 State

一个 `HeartRateObservation` 表示某个窗口的 HR 测量；多个 HR Observation 可以形成短期 HR Summary；多个时间桶的 Summary 可以形成长期 HR Trend。Trend 与 Baseline 比较后，可以形成“相对个人基线偏离”的派生状态。这些结果都不能覆盖原始 HR Observation。

### 2.2 Event 不等于 State

`RhythmObservation` 可以给出 AF 候选；Event Detector 可能生成 `EventCandidate`；Event Aggregator 根据多个窗口结果形成 `EventEpisode`；Patient State 保存活动事件引用、历史事件摘要和统计量，但不负责重新决定 Episode 的起止时间。

### 2.3 State 不等于 Agent Memory

对话历史、Planner 临时推理过程和工具调用上下文不能作为患者事实的唯一来源。Agent 可以缓存读取到的 Snapshot，但患者长期状态必须由结构化 State Store 和时间线支持。

## 3. 设计原则

### 3.1 Evidence-first

所有状态字段必须能追溯到 Observation、Event、QualityAssessment、BaselineProfile、TrendSnapshot，或明确标记为来源未知 / 尚未计算。不能只存 LLM 生成的结论字符串。

### 3.2 Append-first，Snapshot 可重建

- Observation 原则上追加保存；
- Event 生命周期变更保留版本或状态历史；
- State Snapshot 是特定时点的物化视图；
- Snapshot 不应成为唯一事实来源；
- 发现迟到数据或纠错时，应能重建受影响的状态版本；
- 不通过覆盖旧值来掩盖历史状态。

### 3.3 不确定性显式表达

工具未运行、工具失败、信号质量不足、模型拒绝判断、模型分数未校准、当前窗口没有数据、数据尚未到达和结果相互冲突，是不同情况，不能统一压缩成“正常”。

### 3.4 多时间尺度，但不写死窗口

Short / Medium / Long 是概念层级，不是固定的 10 秒、5 分钟或 24 小时。具体参数由 Monitoring Profile 定义，包括窗口长度、聚合周期、滑动步长、趋势桶长度、基线参考期、最小有效覆盖率和基线更新策略。

### 3.5 Patient 与 Monitoring Context 分层

一个患者可以拥有多个 Monitoring Context，例如不同时间的 Holter 监测、不同设备记录或未来的间歇式 ECG。Patient-level State 可以汇总患者范围信息；MonitoringContext-level State 只描述指定监测上下文。

V1 数据集实验中，不同 Dataset Namespace 下的相同原始编号不能自动视为同一患者。

### 3.6 质量状态与生理状态分离

“没有检测到 AF”与“没有足够质量的信号判断 AF”是不同状态。

- 生理状态字段不能代替质量字段；
- `unknown` 不能转换成 `normal`；
- `analysis_unavailable` 不能转换成 `non_AF`；
- 低质量时间段不能被无提示地当作无 AF 时间段；
- AF burden 的分母必须明确是否排除无效数据区间。

---

# 第二部分：状态层级与对象关系

## 4. 两级 State Scope

### 4.1 Patient-level State

标识为 `patient_id`，用于汇总一个内部患者身份下的跨 Monitoring Context 状态。V1 的实际数据可能只有有限监测上下文，因此不能假设存在完整长期临床病史。

### 4.2 MonitoringContext-level State

标识为 `patient_id + monitoring_context_id`，用于表示某一次具体监测任务中的状态。V1 的 AF Episode 数量、持续时间、AF burden 和数据覆盖率优先在 MonitoringContext 级别计算。

### 4.3 Scope 约束

- Observation 必须有 `patient_id`；
- 与具体监测记录相关的 Observation 应有 `monitoring_context_id`；
- EventEpisode 必须关联其来源 Monitoring Context；
- MonitoringContext State 不得自动合并其他上下文数据；
- Patient-level Summary 必须记录聚合的 Monitoring Context 范围；
- 不同 Dataset Namespace 下的患者不能仅凭原始编号合并。

## 5. 状态对象关系

```text
PatientRef
    |
    +---- MonitoringContext A
    |         +---- SignalWindow(s)
    |         |       +---- QualityAssessment(s)
    |         |       +---- ECGObservation(s)
    |         +---- EventCandidate(s)
    |         +---- EventEpisode(s)
    |         +---- MonitoringContextStateSnapshot(s)
    |         +---- BaselineProfile(s)
    |         +---- TrendSnapshot(s)
    |
    +---- MonitoringContext B
    |         +---- ...
    |
    +---- PatientStateSnapshot(s)
```

## 6. State Snapshot 的组成

```text
PatientStateSnapshot
    +---- Identity & Scope
    +---- Snapshot Time & Version
    +---- Monitoring Status
    +---- Current Signal State
    +---- Current Physiological State
    +---- Short-term State
    +---- Medium-term State
    +---- Long-term State
    +---- Baseline Reference
    +---- Trend References
    +---- Event Summary
    +---- Alert Summary
    +---- Data Coverage Summary
    +---- Evidence & Provenance
```

不要求系统刚启动时每个字段都有值。缺失字段必须有明确的 `not_available`、`not_computed` 或 `insufficient_data` 语义，而不是伪造默认值。

---

# 第三部分：PatientStateSnapshot Schema

## 7. 顶层 Schema

### 7.1 字段定义

| 字段 | 类型 | 必需 | 说明 |
|---|---|---:|---|
| `snapshot_id` | string | 是 | Snapshot 唯一 ID |
| `patient_id` | string | 是 | 内部患者 ID |
| `monitoring_context_id` | string/null | 否 | Patient-level Snapshot 可为空 |
| `scope_type` | enum | 是 | `patient` / `monitoring_context` |
| `state_version` | integer/string | 是 | 同一 Scope 内的状态版本 |
| `schema_version` | string | 是 | State Schema 版本 |
| `profile_id` / `profile_version` | string | 是 | Monitoring Profile 及版本 |
| `snapshot_status` | enum | 是 | `complete` / `partial` / `stale` / `rebuilding` |
| `generated_at` | datetime | 是 | Snapshot 生成时间 |
| `as_of_event_time` | datetime/number/null | 是 | 生理事件时间的知识截止点 |
| `as_of_availability_time` | datetime | 是 | 生成 Snapshot 时可用证据的截止时间 |
| `event_time_watermark` | datetime/number/null | 否 | 已处理到的事件时间水位 |
| `availability_time_watermark` | datetime | 否 | 已处理到的可用时间水位 |
| `monitoring_status` | object | 是 | 当前监测任务状态 |
| `current_signal_state` | object | 是 | 最近信号接入和质量状态 |
| `current_physiological_state` | object | 是 | 最近有效生理观察 |
| `short_term_state` | object | 是 | 短期状态 |
| `medium_term_state` | object | 是 | 中期状态 |
| `long_term_state` | object | 是 | 长期状态 |
| `baseline_profile_ref` | string/null | 否 | 当前 BaselineProfile ID |
| `trend_snapshot_refs` | array | 是 | TrendSnapshot ID |
| `event_summary` | object | 是 | Event / Episode 汇总 |
| `alert_summary` | object | 是 | Alert 引用和状态摘要 |
| `data_coverage` | object | 是 | 数据完整性和质量覆盖率 |
| `unresolved_items` | array | 是 | 尚未解决的问题 |
| `source_refs` | object | 是 | 产生状态的证据引用 |
| `provenance` | object | 是 | 生成过程来源链 |
| `created_by` | string | 是 | Tracker / Rebuilder 等生成方 |

### 7.2 顶层示例

```json
{
  "snapshot_id": "state-snapshot-000123",
  "patient_id": "patient-internal-001",
  "monitoring_context_id": "monitoring-001",
  "scope_type": "monitoring_context",
  "state_version": 23,
  "schema_version": "1.0",
  "profile_id": "iridia_af_singlelead_monitoring",
  "profile_version": "1.0",
  "snapshot_status": "partial",
  "generated_at": "2026-12-02T10:30:15Z",
  "as_of_event_time": "2026-12-02T10:30:00Z",
  "as_of_availability_time": "2026-12-02T10:30:15Z",
  "event_time_watermark": "2026-12-02T10:29:50Z",
  "availability_time_watermark": "2026-12-02T10:30:10Z",
  "monitoring_status": {},
  "current_signal_state": {},
  "current_physiological_state": {},
  "short_term_state": {},
  "medium_term_state": {},
  "long_term_state": {},
  "baseline_profile_ref": "baseline-001",
  "trend_snapshot_refs": ["trend-001", "trend-002"],
  "event_summary": {},
  "alert_summary": {},
  "data_coverage": {},
  "unresolved_items": [],
  "source_refs": {},
  "provenance": {},
  "created_by": "health_state_tracker"
}
```

示例仅说明结构，不代表真实患者结果。

---

# 第四部分：当前信号状态与当前生理状态

## 8. CurrentSignalState

`CurrentSignalState` 表示系统最近收到和处理的信号数据情况，不等同于患者最新的生理状态。

```python
class CurrentSignalState:
    latest_window_id: str | None

    latest_event_time_start: str | None
    latest_event_time_end: str | None
    latest_availability_time: str | None

    selected_lead: str | None
    sampling_rate_hz: float | None

    continuity_status: str
    completeness_status: str

    raw_quality_status: str
    processed_quality_status: str | None

    processing_status: str
    processing_run_id: str | None

    quality_assessment_ids: list[str]
    source_window_ids: list[str]

    last_successful_processing_time: str | None
    last_data_received_time: str | None
```

关键语义：

- `latest_window_id` 指最新到达或处理的窗口，不保证质量合格；
- `latest_event_time_end` 表示生理时间轴位置；
- `latest_availability_time` 表示该窗口或结果何时可供系统使用；
- 原始质量和处理后质量分开保存；
- `processing_status` 允许 `success`、`partial_success`、`failed`、`rejected`、`not_run`；
- 最近一次处理失败不能删除上一次成功的生理测量；
- 最新窗口质量差时，CurrentPhysiologicalState 可以继续引用更早的有效观察，但必须暴露两者时间差。

## 9. CurrentPhysiologicalState

表示当前可用证据支持的最近一次生理测量与节律观察。

```python
class CurrentPhysiologicalState:
    state_status: str
    # available / partially_available / unknown

    latest_hr: dict | None
    latest_rhythm: dict | None
    latest_rr_summary: dict | None

    last_valid_observation_time: str | None
    last_valid_availability_time: str | None

    observation_freshness_seconds: float | None

    source_observation_ids: list[str]
    quality_assessment_ids: list[str]

    limitations: list[str]
```

### 9.1 Latest HR

```python
class CurrentHR:
    value_bpm: float
    measurement_time_start: str
    measurement_time_end: str
    observation_id: str
    source_window_id: str
    quality_status: str
    uncertainty: dict | None
```

### 9.2 Latest Rhythm

```python
class CurrentRhythm:
    label: str
    # AF_suspected / non_AF_or_other / indeterminate / analysis_unavailable

    score: float | None
    score_semantics: str | None
    # probability / uncalibrated_score / logit / other

    measurement_time_start: str | None
    measurement_time_end: str | None

    observation_id: str
    source_window_id: str

    quality_status: str
    uncertainty: dict | None
```

### 9.3 不能采用“最后写入覆盖”

CurrentPhysiologicalState 的选择规则必须考虑生理时间、可用时间、质量状态、工具执行状态、观察有效性和任务时间范围。

较早窗口的高质量 HR Observation 可能比最新低质量窗口更适合作为 `latest_hr`。同时必须保留最新信号窗口、最新成功测量、最新有效测量、两者时间差和未能测量的原因。

---

# 第五部分：Short / Medium / Long State

## 10. 多时间尺度设计

V1 使用三个时间尺度：

- **Short-term State：** 当前及近期状态；
- **Medium-term State：** 近期聚合统计和异常频率；
- **Long-term State：** 患者个人基线和较长期变化。

具体窗口长度由 Monitoring Profile 定义，不在 Schema 中写死。

```yaml
state_profile:
  profile_id: iridia_af_singlelead_monitoring
  version: "1.0"
  short_term:
    enabled: true
    lookback_duration: configurable
    aggregation_interval: configurable
  medium_term:
    enabled: true
    lookback_duration: configurable
    aggregation_interval: configurable
  long_term:
    enabled: true
    lookback_duration: configurable
    aggregation_interval: configurable
  baseline:
    reference_duration: configurable
    update_policy: configurable
  trend:
    bucket_duration: configurable
```

## 11. 通用 StateWindowSummary

```python
class StateWindowSummary:
    timescale: str
    # short_term / medium_term / long_term

    window_start_time: str
    window_end_time: str
    generated_at: str

    summary_status: str
    # complete / partial / insufficient_data / unavailable

    heart_rate_summary: dict | None
    rr_summary: dict | None
    rhythm_summary: dict | None
    event_summary: dict | None
    quality_summary: dict | None
    coverage_summary: dict | None

    source_observation_ids: list[str]
    source_event_ids: list[str]

    aggregation_profile_id: str
    aggregation_profile_version: str
    provenance: dict
```

## 12. Short-term State

目标：反映最近一段时间内可用 ECG 的即时状态，为当前状态查询、新窗口滚动更新、Event Detector、Rule Engine 和 Agent 事件上下文提供基础信息。

V1 字段：

- `latest_hr`：最近有效 HR；
- `recent_hr_mean` / `recent_hr_median`：短期 HR 均值和中位数；
- `recent_hr_min` / `recent_hr_max`：短期 HR 范围；
- `latest_rhythm`：最近有效 RhythmObservation；
- `af_candidate_count`：短期 AF 候选数量，按明确去重规则计算；
- `active_event_ids`：当前活动 EventEpisode 引用；
- `recent_rr_summary`：最近 RR 统计；
- `signal_quality_status`：短期信号质量摘要；
- `valid_data_coverage`：短期有效数据覆盖；
- `last_valid_observation_time`：最近有效观察时间。

限制：

- 不把单个 10 秒窗口解释为长期状态；
- 不因一次 AF Candidate 就认定存在完整 AF Episode；
- 不因短期无 AF Candidate 就认定患者长期没有 AF；
- 短期统计必须报告有效 Observation 数量；
- 数据不足时返回 `insufficient_data`。

## 13. Medium-term State

目标：描述近期监测周期内的变化和异常频率。

V1 字段：

- HR 均值、中位数、分位数和范围；
- 有效 RR 的汇总统计；
- AF Candidate 数量；
- EventEpisode 数量；
- EventEpisode 总持续时间；
- AF burden 及其分子、分母；
- 可用数据覆盖率；
- 低质量窗口比例；
- 数据 Gap 数量与总时长；
- 事件发生频率或按时间桶分布。

限制：

- 所有统计必须标明时间范围；
- 不允许把低质量区间默认视为无事件；
- Candidate 与 Episode 分开计数；
- 事件合并策略变化时记录 Aggregator Profile 版本；
- 统计结果必须回溯到 Observation / Event ID。

## 14. Long-term State

目标：保存患者较长监测周期内的稳定参考、变化方向和历史摘要。

V1 字段：

- 当前有效 BaselineProfile 引用；
- 长期 HR 分布摘要；
- 长期 RR / 节律摘要；
- 长期 AF Episode 计数；
- 累计 AF Episode duration；
- 按明确分母定义计算的 AF burden；
- 长期有效数据覆盖率；
- 趋势快照引用；
- 基线版本变化记录；
- 尚未解决的数据质量问题。

限制：

- Long-term State 不等同于完整临床病史；
- IRIDIA-AF 记录时长有限，不应伪装成多年健康趋势；
- 不同 Monitoring Context 不能未经定义就合并统计；
- 不同数据集患者编号不能直接合并；
- Baseline 更新不能自动覆盖历史版本。

# 第六部分：Baseline Profile

## 15. Baseline 的定义

BaselineProfile 表示从患者自身历史有效数据中计算得到的参考状态。

它不是人群正常值、临床诊断阈值、疾病风险阈值、默认初始化数值，也不是对患者既往健康状态的临床确认。

V1 主要将 Baseline 用于纵向比较，例如当前 HR 与个人历史 HR 分布比较、近期 HR 变化与个人参考区间比较、当前节律观察与历史节律记录比较、当前事件频率与既往监测区间比较。

## 16. BaselineProfile Schema

```python
class BaselineProfile:
    baseline_profile_id: str

    patient_id: str
    monitoring_context_id: str | None

    baseline_scope: str
    # patient / monitoring_context

    baseline_version: int

    status: str
    # initializing / provisional / active / stale / retired

    reference_period_start: str
    reference_period_end: str

    generated_at: str
    valid_from: str
    valid_until: str | None

    metric_profiles: dict

    inclusion_policy_id: str
    inclusion_policy_version: str

    excluded_observation_ids: list[str]
    included_observation_ids: list[str]

    quality_summary: dict
    coverage_summary: dict

    provenance: dict
```

## 17. V1 Baseline Metric

| 指标 | 参考内容 | 说明 |
|---|---|---|
| HR | mean / median / quantiles / range | 需要足够数量的有效 HR Observation |
| RR | median / quantiles / variability summary | 必须保留有效 RR 的筛选口径 |
| Rhythm | 历史类别分布与观察覆盖率 | 类别分布不等于诊断概率 |
| AF Episode | 历史事件频率和持续时间 | 仅根据 EventEpisode 统计 |
| Signal Quality | 质量状态分布 | 用于理解记录的可分析程度 |

每项指标应包含：

```python
class BaselineMetric:
    metric_code: str
    unit: str | None
    value_summary: dict

    sample_count: int
    valid_duration_seconds: float | None

    reference_period_start: str
    reference_period_end: str

    source_observation_ids: list[str]
    source_event_ids: list[str]

    quality_status: str
    uncertainty: dict | None
```

## 18. Baseline 初始化与更新原则

### 18.1 初始化

当有效数据不足时，状态为 `initializing`。满足配置要求后可进入 `provisional`；经过数据覆盖率、样本数量和质量条件验证后，才可进入 `active`。

具体条件由 Baseline Profile 定义，不在 Schema 中硬编码。

### 18.2 更新

- 生成新版本，不覆盖旧版本；
- 保存纳入和排除的 Observation；
- 记录更新原因；
- 记录使用的 Monitoring Profile；
- 记录数据质量和覆盖率；
- 保留新旧 Baseline 的生效时间；
- 不把所有最新窗口无条件纳入 Baseline。

### 18.3 避免异常污染基线

Baseline 更新策略必须能排除或单独处理低质量窗口、不完整窗口、工具运行失败、未解决的节律异常候选、活动 EventEpisode 期间（是否排除由 Profile 明确配置）、明显的数据分布变化，以及未经确认的工具版本或处理 Profile 变更。

不能为了维持 Baseline 更新而把所有新数据都当作稳定参考数据。

### 18.4 V1 数据集限制

IRIDIA-AF 主要用于长程 AF 监测任务，不提供完整临床健康史。因此，V1 的 Baseline 应明确命名为 ECG-derived baseline 或 monitoring baseline，不应表述为患者完整临床基线。

---

# 第七部分：Trend Snapshot

## 19. Trend 的定义

TrendSnapshot 表示指定时间桶或滚动时间范围内的指标变化摘要。

Trend 用于回答：

- HR 是否发生持续变化？
- AF Candidate 是否在某段时间内变得更频繁？
- AF Episode 的持续时间是否发生变化？
- 有效 ECG 数据覆盖率是否下降？
- 低质量信号是否集中出现在某些时间段？

Trend 是聚合结果，不替代原始 Observation。

## 20. TrendSnapshot Schema

```python
class TrendSnapshot:
    trend_snapshot_id: str

    patient_id: str
    monitoring_context_id: str | None

    metric_code: str
    metric_unit: str | None

    bucket_start_time: str
    bucket_end_time: str

    aggregation_method: str
    aggregation_profile_id: str
    aggregation_profile_version: str

    value_summary: dict | None

    sample_count: int
    valid_duration_seconds: float | None
    expected_duration_seconds: float | None
    coverage_ratio: float | None

    missing_duration_seconds: float | None
    unusable_duration_seconds: float | None

    quality_status: str
    trend_status: str
    # available / insufficient_data / unavailable

    source_observation_ids: list[str]
    source_event_ids: list[str]

    generated_at: str
    provenance: dict
```

## 21. V1 Trend 指标

| Trend | 聚合对象 | 推荐摘要 |
|---|---|---|
| HR Trend | HR Observation | mean、median、min、max、quantiles |
| RR Trend | RR Observation | median、quantiles、valid interval count |
| Rhythm Trend | RhythmObservation | 类别计数、候选频率、indeterminate 比例 |
| AF Event Trend | EventEpisode | Episode count、duration、frequency |
| AF Burden Trend | EventEpisode + valid monitoring time | numerator、denominator、burden |
| Signal Quality Trend | QualityAssessment | usable / caution / unusable 比例 |
| Coverage Trend | SignalWindow / Stream metadata | 有效时长、缺失时长、Gap 数量 |

## 22. Trend 的完整性要求

每个 Trend 必须记录时间桶起止时间、指标单位、聚合方法、有效样本数量、有效数据时长、预期数据时长（若可计算）、覆盖率、缺失时长、不可用时长、质量状态、来源 Observation / Event 和聚合 Profile 版本。

不能只存一个平均值而不说明它基于多少数据。

## 23. 趋势方向与统计显著性的边界

V1 可以保存描述性变化，例如上升、下降、相对稳定、数据不足而无法判断。但不应仅凭简单斜率生成“病情恶化”等临床结论。

如果未来引入趋势显著性检验或异常变化检测，应将其作为独立分析 Observation，记录算法和不确定性。

---

# 第八部分：Event / AF Summary 与 Alert Summary

## 24. Event Summary

Patient State 只保存 Event 摘要和引用，不重新实现 Event Lifecycle。

```python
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

### 24.1 Candidate 与 Episode 分开

- `candidate_event_count`：候选事件数量；
- `aggregated_episode_count`：已聚合 Episode 数量；
- `active_event_ids`：当前尚未关闭的 Episode；
- `recent_event_ids`：指定时间范围内最近的 Episode；
- 不允许把 Candidate 数量直接写成 Episode 数量；
- 不允许把模型输出的 AF 窗口数直接写成 AF Episode 数量。

## 25. AF Burden

AF burden 必须是有定义的统计对象，不能只存一个百分比。

```python
class BurdenMetric:
    metric_code: str
    value: float | None
    unit: str
    # fraction / percent

    numerator_seconds: float | None
    denominator_seconds: float | None

    denominator_definition: str
    # valid_monitoring_duration / elapsed_monitoring_duration / configured_eligible_duration

    period_start_time: str
    period_end_time: str

    included_event_ids: list[str]
    excluded_intervals: list[dict]

    coverage_ratio: float | None
    quality_status: str

    calculation_method: str
    calculation_version: str

    uncertainty: dict | None
```

### 25.1 分子

分子通常来自指定时间范围内符合统计规则的 AF EventEpisode 持续时间。必须明确使用哪些 Episode、Episode 是否已确认或关闭、活动中的 Episode 如何计入、跨时间桶 Episode 如何分配时长、重叠 Episode 如何去重，以及 Episode 时间边界是否经过修订。

### 25.2 分母

分母定义必须在 Monitoring Profile 或统计配置中明确。可评估的口径包括 elapsed monitoring duration、valid monitoring duration 或其他预先定义的 eligible monitoring duration。

不能在不同实验或不同患者之间无说明地切换分母。

### 25.3 质量不足区间

如果某段 ECG 不可分析，必须记录不可用时长、记录其是否进入分母、在 AF burden 中暴露 coverage；不得静默假设该区间没有 AF。

## 26. Alert Summary

Event 与 Alert 是不同实体。Event 描述检测到的事件；Alert 描述系统根据规则或工作流产生的告警及其处理状态。

```python
class AlertSummary:
    active_alert_ids: list[str]
    recent_alert_ids: list[str]

    active_alert_count: int
    unresolved_alert_count: int

    latest_alert_time: str | None
    latest_alert_status: str | None

    source_event_ids: list[str]
    updated_at: str
```

V1 数据集实验可以先保存告警对象的引用和状态，不要求真实通知患者或临床人员。

---

# 第九部分：Monitoring Status 与 Data Coverage

## 27. MonitoringStatus

```python
class MonitoringStatus:
    status: str
    # not_started / replaying / active / paused /
    # interrupted / completed / failed

    monitoring_context_id: str

    start_time: str | None
    end_time: str | None

    last_data_received_time: str | None
    last_successful_processing_time: str | None

    current_stream_status: str
    # available / delayed / gap_detected / unavailable

    replay_run_id: str | None
    replay_speed: float | None

    status_reason: str | None
    updated_at: str
```

### 27.1 V1 Offline Replay 语义

V1 的 `replaying` 表示数据正在被离线回放处理，不代表已连接真实可穿戴设备、已实现设备级实时采集、已满足临床实时告警延迟或已验证真实网络中断恢复。

Replay 时间和原始生理时间必须分别保存。

## 28. DataCoverageSummary

```python
class DataCoverageSummary:
    period_start_time: str
    period_end_time: str

    expected_duration_seconds: float | None
    received_duration_seconds: float
    valid_duration_seconds: float
    unusable_duration_seconds: float

    missing_duration_seconds: float | None

    coverage_ratio: float | None
    valid_coverage_ratio: float | None

    total_window_count: int
    valid_window_count: int
    caution_window_count: int
    rejected_window_count: int
    failed_window_count: int

    gap_count: int
    total_gap_duration_seconds: float | None

    duplicate_window_count: int
    out_of_order_window_count: int

    quality_assessment_ids: list[str]

    calculation_profile_id: str
    calculation_profile_version: str
```

### 28.1 Coverage 计算原则

- 预期时长未知时，相关覆盖率返回 null；
- 有效时长不能大于实际可用时长；
- Gap 不能被当成有效 ECG 时长；
- 重复窗口不能重复累计时长；
- Overlapping Window 需要按时间区间去重；
- `usable_with_caution` 是否计入有效时长由 Profile 定义；
- 原始覆盖率和质量合格覆盖率可以分开统计。

### 28.2 为什么 Coverage 是患者状态的一部分

长程 ECG 中，观察到的事件数量不仅与患者真实状态有关，也受数据可用性影响。例如两次监测都记录到 3 个 AF Episode，但一次有 95% 有效覆盖率，另一次只有 40%，两者的可解释程度不同。因此，事件数量、持续时间和 AF burden 应与 Coverage 一起呈现。

# 第十部分：Unresolved Items 与状态可用性

## 29. UnresolvedItem

当数据不足、结果冲突或状态无法可靠更新时，系统应显式记录未解决问题。

```python
class UnresolvedItem:
    unresolved_item_id: str

    item_type: str
    # data_gap / quality_issue / tool_failure /
    # observation_conflict / event_conflict /
    # baseline_not_ready / insufficient_coverage

    severity: str | None

    description: str
    affected_time_start: str | None
    affected_time_end: str | None

    related_observation_ids: list[str]
    related_event_ids: list[str]
    related_window_ids: list[str]

    status: str
    # open / acknowledged / resolved

    created_at: str
    resolved_at: str | None
    resolution_ref: str | None
```

## 30. State Availability Status

| 状态 | 语义 |
|---|---|
| `available` | 有足够有效证据生成结果 |
| `partial` | 部分字段可用，部分字段缺失 |
| `insufficient_data` | 数据数量或覆盖率不足 |
| `unavailable` | 当前没有可用结果 |
| `stale` | 结果存在，但已超过配置的新鲜度范围 |
| `conflicted` | 多个来源存在未解决冲突 |

不要用 0、空字符串或默认正常值代替以上状态。

---

# 第十一部分：时间语义与一致性

## 31. 必须区分的时间

| 时间字段 | 含义 | 主要用途 |
|---|---|---|
| `event_time_start` | 生理事件开始时间 | 纵向生理时间轴 |
| `event_time_end` | 生理事件结束时间 | 纵向生理时间轴 |
| `availability_time` | 结果何时可供系统使用 | 避免未来信息泄漏 |
| `generated_at` | Snapshot 生成时间 | 状态版本审计 |
| `created_at` | 数据对象创建时间 | 系统记录审计 |
| `updated_at` | 对象最近更新时间 | 生命周期管理 |
| `valid_from` | Baseline / Profile 开始生效时间 | 版本管理 |
| `valid_until` | Baseline / Profile 失效时间 | 版本管理 |

如果数据集只提供相对时间偏移，应保留相对时间，不得伪造真实日历时间。

## 32. As-of State

Patient State 必须支持 As-of 查询语义：

> 在某一个知识截止时间点，系统当时已经知道什么？

例如，某个 10:00 的 ECG 窗口在 10:05 才处理完成：

- `event_time` 对应 10:00；
- `availability_time` 对应 10:05；
- 10:03 生成的 Snapshot 不应包含该 Observation；
- 10:06 生成的 Snapshot 可以包含该 Observation。

这能避免用后来获得的证据反向支持此前的决策。

## 33. 迟到数据与乱序数据

如果较早的 ECG Observation 在较晚时间才到达：

1. 不得直接把它当作最新生理状态；
2. 根据 `event_time` 将它放入正确的历史位置；
3. 根据 `availability_time` 保留其真实可用时点；
4. 标记受影响的 Trend / State 区间；
5. 重算受影响的聚合结果；
6. 生成新的 State Snapshot 版本；
7. 不覆盖之前已经生成的历史 Snapshot。

## 34. 重复数据与幂等性

相同 Observation 重复到达时，不应重复累计 HR 统计、AF Candidate 数量或 Episode duration；不应重复生成同一窗口的 State Update。应通过稳定对象 ID、来源 ID 或处理 Run ID 进行去重。

---

# 第十二部分：State Update Contract

## 35. 状态更新的输入

| 输入 | 产生模块 | 影响范围 |
|---|---|---|
| 新 SignalWindow | Streaming | Monitoring Status / Coverage |
| QualityAssessment | ECG Processing | Signal Quality / Coverage |
| ECGObservation | ECG Processing | Current / Short / Medium State |
| EventCandidate | Event Detection | Candidate Summary |
| EventEpisode | Event Aggregator | Event Summary / AF Burden |
| AlertRecord | Rule Engine / Alert Lifecycle | Alert Summary |
| HumanReviewRecord | Review Workflow | Review-related State / Event Status |
| Scheduled Aggregation | State Tracker | Medium / Long / Trend / Baseline |

Ground Truth Annotation 不属于 Runtime State Update 输入。

## 36. State Update 流程

```text
Incoming Structured Object
        |
        v
1. Validate Schema & Identity
        |
        v
2. Check Scope & Monitoring Context
        |
        v
3. Check Duplicate / Version
        |
        v
4. Validate Time Semantics
        |
        v
5. Append Evidence Reference
        |
        v
6. Update Current State
        |
        v
7. Update Short / Medium Summaries
        |
        v
8. Update Event / Alert Summary
        |
        v
9. Update Coverage / Unresolved Items
        |
        v
10. Recalculate Trend / Baseline if Triggered
        |
        v
11. Create New State Snapshot Version
        |
        v
12. Emit State Updated Event
```

这是逻辑更新契约，不意味着所有步骤必须在同一个同步函数中执行。后续 State Repository 文档再定义事务和任务编排方式。

## 37. State Update 规则

### 37.1 输入校验

- `patient_id` 必须存在；
- `monitoring_context_id` 必须属于该患者；
- Observation 必须有时间范围和来源；
- Event 必须有明确事件身份和生命周期状态；
- QualityAssessment 必须有 target；
- Schema Version 必须可识别；
- 未知工具输出不能未经适配直接写入 State。

### 37.2 当前状态更新

- 最新窗口状态根据时间语义更新；
- 最新有效测量根据有效性和质量选择；
- 新的失败记录不能覆盖最近成功测量；
- 过期数据不能覆盖更晚的有效状态；
- 所有状态更新保留来源引用。

### 37.3 滚动统计更新

- 根据 Profile 计算短、中期统计；
- 统计结果包含样本数和覆盖率；
- 重复窗口不重复计数；
- 迟到数据触发受影响时间桶重算；
- 统计定义或 Profile 变化时生成新版本。

### 37.4 Baseline 更新

- 只有满足 Baseline Inclusion Policy 的数据才能进入基线；
- 每次更新创建新版本；
- 不覆盖旧版本；
- 保存纳入与排除的 Observation；
- 对活动事件、低质量和分布漂移设置明确策略。

### 37.5 Event / Alert 更新

- Event Summary 根据 EventEpisode 更新；
- Alert Summary 根据 AlertRecord 更新；
- Event 关闭不等于 Alert 已关闭；
- Alert 关闭不等于原始 Event 不存在；
- Human Review 结果应保留审核来源和时间；
- 状态对象只保存引用和聚合，不覆盖 Event / Alert 原始生命周期记录。

---

# 第十三部分：来源追溯与证据关系

## 38. SourceRefs

```python
class StateSourceRefs:
    signal_window_ids: list[str]
    quality_assessment_ids: list[str]
    observation_ids: list[str]

    event_candidate_ids: list[str]
    event_episode_ids: list[str]
    alert_ids: list[str]

    baseline_profile_ids: list[str]
    trend_snapshot_ids: list[str]

    human_review_ids: list[str]
```

顶层 Snapshot 可以只保存本次状态生成直接使用的来源集合；具体每个指标仍应保留自己的来源 ID。

## 39. Provenance

```python
class StateProvenance:
    tracker_name: str
    tracker_version: str

    schema_version: str

    monitoring_profile_id: str
    monitoring_profile_version: str

    aggregation_profile_id: str | None
    aggregation_profile_version: str | None

    baseline_profile_id: str | None
    baseline_profile_version: str | None

    event_aggregation_profile_id: str | None
    event_aggregation_profile_version: str | None

    input_object_ids: list[str]

    update_reason: str
    # new_observation / new_event / scheduled_refresh /
    # late_arrival_rebuild / correction / recovery

    created_at: str
```

## 40. Evidence Trace 示例

例如 Agent 回答“过去 24 小时内共有 3 次已聚合 AF Episode”，系统必须能够追溯：

```text
Agent Answer
    |
    v
PatientStateSnapshot
    |
    v
EventSummary
    |
    +---- EventEpisode A
    +---- EventEpisode B
    +---- EventEpisode C
             |
             +---- EventCandidate(s)
             +---- RhythmObservation(s)
             +---- QualityAssessment(s)
             +---- SignalWindow(s)
             +---- Raw ECG SourceSpan(s)
```

如果某个 Episode 的时间边界后来被修订，State Snapshot 应产生新版本，不能让旧回答失去其当时的证据依据。

---

# 第十四部分：V1 最小状态实例

## 41. V1 必须实现的字段

### 41.1 Identity

- `patient_id`
- `monitoring_context_id`
- `scope_type`

### 41.2 Current Signal

- 最近窗口 ID 和时间；
- 当前处理状态；
- Lead I（经过审计确认后）；
- 原始质量状态；
- 处理后质量状态；
- 最近成功处理时间。

### 41.3 Current Physiology

- 最近有效 HR；
- 最近有效 RhythmObservation；
- 最近有效 RR Summary；
- 来源 Observation ID；
- 对应质量状态；
- 数据新鲜度。

### 41.4 Short / Medium State

- HR 基础统计；
- AF Candidate 数量；
- EventEpisode 数量；
- 活动 Episode 引用；
- 有效数据覆盖率；
- 低质量窗口数量和比例。

### 41.5 Long-term State

- BaselineProfile 引用；
- TrendSnapshot 引用；
- 累计 Episode 数量；
- Episode 总持续时间；
- AF burden（分子、分母和定义齐全时）。

### 41.6 Data Quality & Trace

- Gap 数量与时长；
- 低质量区间；
- Unresolved Items；
- 来源 Observation / Event ID；
- Tracker / Profile 版本；
- State Snapshot 版本。

## 42. V1 暂不纳入的患者状态字段

由于当前 IRIDIA-AF 任务没有足够临床上下文，不在 V1 默认状态中假设以下数据存在：

- 药物名称、剂量和用药依从性；
- 症状日记；
- 血压、血氧、体温；
- 实验室检查；
- 超声心动图；
- 运动康复训练记录；
- 医生诊断；
- 治疗干预与临床结局；
- 住院或急诊记录。

未来增加这些数据时，应通过独立 Clinical Context Schema 扩展，不应把空字段伪装成已接入能力。

---

# 第十五部分：示例状态快照

## 43. 结构示例

以下 JSON 仅用于展示字段组织方式，不是真实患者结果。

```json
{
  "snapshot_id": "snapshot-001",
  "patient_id": "patient-001",
  "monitoring_context_id": "monitoring-001",
  "scope_type": "monitoring_context",
  "state_version": 12,
  "schema_version": "1.0",
  "profile_id": "iridia_af_singlelead_monitoring",
  "profile_version": "1.0",
  "snapshot_status": "partial",
  "generated_at": "2026-12-02T10:30:15Z",
  "as_of_event_time": "2026-12-02T10:30:00Z",
  "as_of_availability_time": "2026-12-02T10:30:15Z",

  "monitoring_status": {
    "status": "replaying",
    "monitoring_context_id": "monitoring-001",
    "start_time": "2026-12-01T08:00:00Z",
    "end_time": null,
    "last_data_received_time": "2026-12-02T10:30:00Z",
    "last_successful_processing_time": "2026-12-02T10:30:10Z",
    "current_stream_status": "available",
    "replay_run_id": "replay-001",
    "replay_speed": 1.0
  },

  "current_signal_state": {
    "latest_window_id": "window-1200",
    "latest_event_time_start": "2026-12-02T10:29:50Z",
    "latest_event_time_end": "2026-12-02T10:30:00Z",
    "latest_availability_time": "2026-12-02T10:30:10Z",
    "selected_lead": "Lead I",
    "sampling_rate_hz": 200,
    "continuity_status": "continuous",
    "completeness_status": "complete",
    "raw_quality_status": "usable",
    "processed_quality_status": "usable",
    "processing_status": "success",
    "processing_run_id": "processing-1200",
    "quality_assessment_ids": [
      "quality-1200-raw",
      "quality-1200-processed"
    ],
    "source_window_ids": ["window-1200"]
  },

  "current_physiological_state": {
    "state_status": "available",
    "latest_hr": {
      "value_bpm": 78.0,
      "measurement_time_start": "2026-12-02T10:29:50Z",
      "measurement_time_end": "2026-12-02T10:30:00Z",
      "observation_id": "obs-hr-1200",
      "source_window_id": "window-1200",
      "quality_status": "usable"
    },
    "latest_rhythm": {
      "label": "AF_suspected",
      "score": 0.82,
      "score_semantics": "uncalibrated_score",
      "observation_id": "obs-rhythm-1200",
      "source_window_id": "window-1200",
      "quality_status": "usable"
    },
    "latest_rr_summary": {
      "observation_id": "obs-rr-1200",
      "valid_interval_count": 8
    },
    "last_valid_observation_time": "2026-12-02T10:30:00Z",
    "last_valid_availability_time": "2026-12-02T10:30:10Z",
    "observation_freshness_seconds": 15,
    "source_observation_ids": [
      "obs-hr-1200",
      "obs-rhythm-1200",
      "obs-rr-1200"
    ],
    "limitations": [
      "Rhythm score is not calibrated probability",
      "Window-level AF candidate is not an EventEpisode"
    ]
  },

  "short_term_state": {
    "timescale": "short_term",
    "window_start_time": "2026-12-02T10:20:00Z",
    "window_end_time": "2026-12-02T10:30:00Z",
    "summary_status": "partial",
    "heart_rate_summary": {
      "mean_bpm": 76.4,
      "median_bpm": 77.0,
      "sample_count": 8
    },
    "rhythm_summary": {
      "af_candidate_count": 2,
      "indeterminate_count": 1
    },
    "event_summary": {
      "active_event_ids": []
    },
    "quality_summary": {
      "usable_window_count": 8,
      "caution_window_count": 1,
      "unusable_window_count": 1
    },
    "coverage_summary": {
      "valid_coverage_ratio": 0.8
    },
    "source_observation_ids": [
      "obs-hr-1192",
      "obs-hr-1200",
      "obs-rhythm-1192",
      "obs-rhythm-1200"
    ],
    "source_event_ids": [],
    "aggregation_profile_id": "short-state-v1",
    "aggregation_profile_version": "1.0"
  },

  "medium_term_state": {
    "timescale": "medium_term",
    "window_start_time": "2026-12-02T06:30:00Z",
    "window_end_time": "2026-12-02T10:30:00Z",
    "summary_status": "partial",
    "heart_rate_summary": {
      "mean_bpm": 74.2,
      "median_bpm": 73.0,
      "sample_count": 180
    },
    "event_summary": {
      "aggregated_episode_count": 2,
      "total_episode_duration_seconds": 430
    },
    "quality_summary": {
      "usable_window_ratio": 0.91
    },
    "coverage_summary": {
      "valid_coverage_ratio": 0.88
    },
    "source_event_ids": ["episode-001", "episode-002"],
    "aggregation_profile_id": "medium-state-v1",
    "aggregation_profile_version": "1.0"
  },

  "long_term_state": {
    "timescale": "long_term",
    "window_start_time": "2026-12-01T08:00:00Z",
    "window_end_time": "2026-12-02T10:30:00Z",
    "summary_status": "partial",
    "heart_rate_summary": {
      "mean_bpm": 72.8,
      "median_bpm": 72.0,
      "sample_count": 900
    },
    "event_summary": {
      "aggregated_episode_count": 5,
      "total_episode_duration_seconds": 1250
    },
    "coverage_summary": {
      "valid_coverage_ratio": 0.86
    },
    "source_event_ids": [
      "episode-001",
      "episode-002",
      "episode-003",
      "episode-004",
      "episode-005"
    ],
    "aggregation_profile_id": "long-state-v1",
    "aggregation_profile_version": "1.0"
  },

  "baseline_profile_ref": "baseline-001",
  "trend_snapshot_refs": [
    "trend-hr-001",
    "trend-af-burden-001",
    "trend-quality-001"
  ],

  "event_summary": {
    "active_event_ids": [],
    "recent_event_ids": ["episode-005", "episode-004"],
    "candidate_event_count": 35,
    "aggregated_episode_count": 5,
    "total_episode_duration_seconds": 1250,
    "af_burden": {
      "metric_code": "af_burden",
      "value": null,
      "unit": "fraction",
      "numerator_seconds": 1250,
      "denominator_seconds": null,
      "denominator_definition": "not_finalized",
      "period_start_time": "2026-12-01T08:00:00Z",
      "period_end_time": "2026-12-02T10:30:00Z",
      "included_event_ids": [
        "episode-001",
        "episode-002",
        "episode-003",
        "episode-004",
        "episode-005"
      ],
      "coverage_ratio": 0.86,
      "quality_status": "partial",
      "calculation_version": "0.1"
    }
  },

  "alert_summary": {
    "active_alert_ids": [],
    "recent_alert_ids": [],
    "active_alert_count": 0,
    "unresolved_alert_count": 0
  },

  "data_coverage": {
    "period_start_time": "2026-12-01T08:00:00Z",
    "period_end_time": "2026-12-02T10:30:00Z",
    "expected_duration_seconds": null,
    "received_duration_seconds": 95400,
    "valid_duration_seconds": 82000,
    "unusable_duration_seconds": 5000,
    "missing_duration_seconds": null,
    "coverage_ratio": null,
    "valid_coverage_ratio": null,
    "total_window_count": 900,
    "valid_window_count": 810,
    "caution_window_count": 50,
    "rejected_window_count": 40,
    "failed_window_count": 0,
    "gap_count": 2,
    "total_gap_duration_seconds": null,
    "duplicate_window_count": 0,
    "out_of_order_window_count": 1,
    "calculation_profile_id": "coverage-v1",
    "calculation_profile_version": "1.0"
  },

  "unresolved_items": [],
  "source_refs": {},
  "provenance": {
    "tracker_name": "health_state_tracker",
    "tracker_version": "0.1.0",
    "schema_version": "1.0",
    "monitoring_profile_id": "iridia_af_singlelead_monitoring",
    "monitoring_profile_version": "1.0",
    "input_object_ids": [],
    "update_reason": "new_observation",
    "created_at": "2026-12-02T10:30:15Z"
  },
  "created_by": "health_state_tracker"
}
```

**示例提醒：** 数值只用于展示字段组织方式。真实系统必须校验时间区间、覆盖率、样本数和事件统计的一致性。`null` 分母表示 AF burden 尚不能计算，不能根据事件时长自行补出百分比。

---

# 第十六部分：与 Health State Tracker 的接口

## 44. Tracker 的职责边界

Health State Tracker 负责接收新 Observation / Event / Quality，判断其影响哪些状态字段，更新短期和中期聚合，按配置触发趋势计算，按策略更新 Baseline，生成新的 PatientStateSnapshot，并记录更新原因和输入来源。

Health State Tracker 不负责：

- 直接读取原始数据集格式；
- 实现 R 峰检测；
- 决定 AF Candidate 的检测算法；
- 合并 EventEpisode；
- 生成 Agent 自然语言诊断；
- 修改 Ground Truth；
- 直接操作某个数据库产品的底层表。

## 45. 建议接口

```python
class HealthStateTracker:
    def on_observation(self, observation):
        ...

    def on_quality_assessment(self, quality_assessment):
        ...

    def on_event_candidate(self, event_candidate):
        ...

    def on_event_update(self, event_episode):
        ...

    def on_alert_update(self, alert_record):
        ...

    def refresh_timescale_state(self, patient_id, monitoring_context_id):
        ...

    def refresh_baseline(self, patient_id, monitoring_context_id):
        ...

    def refresh_trends(self, patient_id, monitoring_context_id, time_range):
        ...

    def build_snapshot(self, patient_id, monitoring_context_id=None, as_of=None):
        ...
```

以上是逻辑接口草案，具体持久化调用由 State Repository 提供。

## 46. StateUpdateResult

```python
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

---

# 第十七部分：数据隔离与安全边界

## 47. Ground Truth 隔离

IRIDIA-AF 专家 AF onset / termination 标注用于 Evaluation。

运行时：

- State Tracker 不读取参考标注；
- Patient State 不保存由 Ground Truth 直接提供的 AF Episode；
- 不允许使用专家事件边界初始化 Runtime Event；
- 不允许在 Agent Query Context 中直接暴露测试集标签；
- 若单独测试状态更新或报告生成时使用 Oracle 事件，必须标记为 Oracle-triggered Workflow Test。

从 Ground Truth 生成的评价结果可以保存在独立 Evaluation Store，但不能与 Runtime State 混用。

## 48. 患者身份隔离

- 使用内部稳定 `patient_id`；
- 保留 `source_patient_id` 和 `source_namespace`；
- 不同 Dataset Namespace 默认相互隔离；
- 不根据相同编号自动合并患者；
- Patient-level State 的跨 Monitoring Context 聚合必须明确允许范围。

## 49. 临床安全边界

Patient State 是研究原型中的结构化监测上下文，不是独立诊断系统。

V1 不允许 State Snapshot 自动触发开药、停药、修改治疗方案、直接向患者提供未经审核的诊断、将研究用 AF Candidate 当作确诊 AF，或以缺失数据推断患者没有异常。

如果未来引入临床工作流，必须增加独立权限、人工审核、告警升级和审计机制。

---

# 第十八部分：测试与验收

## 50. Schema 单元测试

- [ ] Snapshot 必须有稳定 ID；
- [ ] Patient-level 和 MonitoringContext-level Scope 能正确区分；
- [ ] Schema Version 必须存在；
- [ ] 必需字段不能被静默省略；
- [ ] 未计算字段允许明确为空；
- [ ] 状态枚举只能取允许值；
- [ ] 不允许将 `unknown` 自动映射为 `normal`；
- [ ] 每个 Summary 都能记录来源 ID；
- [ ] AF burden 必须保存分子、分母和分母定义；
- [ ] Baseline 与 Trend 必须保存 Profile Version。

## 51. 时间语义测试

- [ ] Event Time 与 Availability Time 分开保存；
- [ ] Snapshot 只能读取知识截止时间之前可用的证据；
- [ ] 迟到 Observation 不覆盖较新的生理状态；
- [ ] 迟到 Observation 能触发受影响趋势重算；
- [ ] 相对时间数据不会被伪造成真实日历时间；
- [ ] Replay Time 不会覆盖原始 Event Time。

## 52. 状态更新测试

### Test 1：正常窗口更新

输入：一个完整 SignalWindow、可用 QualityAssessment、HR / RR / Rhythm Observation。

预期：

- CurrentSignalState 更新；
- CurrentPhysiologicalState 更新；
- Short-term State 更新；
- Observation 来源完整；
- Snapshot Version 增加。

### Test 2：低质量窗口

输入：新窗口质量为 `unusable`，上一个窗口存在有效 HR 和 Rhythm Observation。

预期：

- CurrentSignalState 反映最新窗口低质量；
- CurrentPhysiologicalState 不被空值或默认正常值覆盖；
- 最近有效观察仍可查询；
- 新增质量问题记录；
- State Snapshot 标记相应限制。

### Test 3：迟到 Observation

输入：当前状态已处理到 10:30；一个 event_time 为 10:10、availability_time 为 10:35 的 Observation。

预期：

- 10:30 的历史 Snapshot 不被改写；
- 10:35 之后的新 Snapshot 可以纳入该 Observation；
- 10:10 对应的趋势桶被重算；
- Current State 不错误回退到 10:10。

### Test 4：重复 Observation

输入：同一个 Observation ID 被重复提交。

预期：

- 不重复计数；
- 不重复累计时长；
- 不重复创建 State Update；
- 返回 `no_change` 或明确的幂等结果。

### Test 5：AF Candidate 与 Episode 分离

输入：多个 AF Candidate，Event Aggregator 尚未生成 Episode。

预期：

- Candidate Count 更新；
- Aggregated Episode Count 不增加；
- AF burden 不根据 Candidate 数量计算。

### Test 6：EventEpisode 更新

输入：EventEpisode 从 active 变为 closed，事件持续时间发生修订。

预期：

- Event Summary 更新；
- 历史 Snapshot 保留；
- 新 Snapshot 使用新 Episode 版本；
- AF burden 重新计算；
- 统计结果记录新的 Aggregator Version。

### Test 7：Baseline 更新

输入：新的高质量 Observation，满足 Baseline Inclusion Policy。

预期：

- 生成新 Baseline Version；
- 保存纳入和排除的 Observation；
- 旧 Baseline 仍可查询；
- 当前 State 指向新版本。

### Test 8：覆盖率与 AF Burden

输入：已知有效监测时长、已知无效区间、已知 EventEpisode 时间范围。

预期：

- 分子与分母按配置计算；
- 无效区间处理规则明确；
- 覆盖率和 AF burden 一起返回；
- 分母未知时 AF burden 为 null，而不是估算值。

## 53. 集成验收

使用 IRIDIA-AF 单导联 Offline Replay：

- [ ] 可以从第一条有效窗口开始建立 State；
- [ ] 每个处理窗口都可以更新 State；
- [ ] State 支持短、中、长期三个时间尺度；
- [ ] 可以生成 BaselineProfile；
- [ ] 可以生成 TrendSnapshot；
- [ ] 可以引用 EventEpisode；
- [ ] 可以查询 AF Candidate 与 Episode 的不同统计；
- [ ] 可以查询数据覆盖率；
- [ ] 可以处理 Gap、重复窗口和乱序窗口；
- [ ] 可以按 As-of 时间重建历史 State；
- [ ] 可以恢复最后一个已提交 Snapshot；
- [ ] Reactive 与 Proactive 可以读取相同 State Scope；
- [ ] Ground Truth 没有进入 Runtime State；
- [ ] 所有状态字段都可追溯到来源对象或明确缺失原因。

---

# 第十九部分：代码组织建议

## 54. 推荐目录

```text
ecg-agent/
│
├── agent/
│   ├── state/
│   │   ├── __init__.py
│   │   ├── state_schema.py
│   │   ├── state_enums.py
│   │   ├── state_validator.py
│   │   ├── state_builder.py
│   │   ├── state_profiles.py
│   │   ├── current_state.py
│   │   ├── timescale_state.py
│   │   ├── baseline.py
│   │   ├── trends.py
│   │   ├── event_summary.py
│   │   ├── coverage.py
│   │   └── provenance.py
│   │
│   ├── trackers/
│   │   └── health_state_tracker.py
│   │
│   ├── repositories/
│   │   └── state_repository.py
│   │
│   └── data/
│       └── schemas/
│           ├── ecg_observation.py
│           ├── event_episode.py
│           ├── quality_assessment.py
│           └── patient_state.py
│
├── configs/
│   └── state_profiles/
│       ├── iridia_af_state_v1.yaml
│       ├── short_state_v1.yaml
│       ├── medium_state_v1.yaml
│       ├── long_state_v1.yaml
│       └── baseline_v1.yaml
│
└── tests/
    ├── unit/
    │   └── state/
    └── integration/
        └── test_state_tracking_replay.py
```

该目录为模块边界建议，不要求在当前阶段一次性创建所有文件。

---

# 第二十部分：实施顺序

## 55. Step 1：固定 State Schema

完成 PatientStateSnapshot、CurrentSignalState、CurrentPhysiologicalState、StateWindowSummary、BaselineProfile、TrendSnapshot、EventSummary、AlertSummary、DataCoverageSummary、UnresolvedItem 和 Provenance。

## 56. Step 2：定义 Monitoring Profile

明确 Short / Medium / Long 的时间范围、聚合周期、趋势桶长度、Baseline 参考期、Baseline 纳入条件、数据覆盖率口径、AF burden 分母定义和低质量区间统计策略。所有配置均应版本化。

## 57. Step 3：实现 State Validator

验证身份与 Scope、字段类型、时间范围、Observation / Event 引用、Summary 数量与时长、AF burden 分子分母、Profile Version 和 Provenance。

## 58. Step 4：实现最小 State Builder

先从已生成 Observation 构建 Current State、Short-term State、Data Coverage 和基础 Event Summary。不必一开始就实现复杂的 Baseline 漂移检测或统计显著性分析。

## 59. Step 5：接入 Event Summary

Event Aggregator 完成后，再将 EventCandidate、EventEpisode、Episode Lifecycle 和 AF burden 接入 State。

## 60. Step 6：接入 State Repository

下一份文档明确 State Snapshot 如何持久化、Observation 如何追加、当前状态如何查询、时间线如何查询、如何处理版本、如何进行事务和幂等、如何从检查点恢复，以及如何重建历史状态。

---

# 第二十一部分：待确认事项

| 待确认事项 | 当前建议 | 确认方式 |
|---|---|---|
| Patient-level State 的跨监测聚合 | V1 先以 MonitoringContext-level 为主 | 检查数据集身份与监测上下文关系 |
| Short / Medium / Long 时间长度 | 不写死 | Monitoring Profile 实验 |
| HR 聚合口径 | mean / median / quantiles 分开保存 | 与 HR Observation 定义保持一致 |
| RR 汇总与校正策略 | 保存原始与校正结果 | 工具选型后确定 |
| AF Candidate 去重规则 | 由 Event Detection 配置定义 | Event Aggregator 设计 |
| EventEpisode 确认状态 | 使用 Event Lifecycle 状态 | 后续 Event Lifecycle 文档 |
| AF burden 分母 | 由 Monitoring Profile 明确 | Benchmark 定义 |
| 低质量区间是否进入 AF burden 分母 | 显式配置，不默认 | Coverage / Benchmark 实验 |
| Baseline 初始化条件 | 先建立 provisional 状态 | 数据量与质量分析 |
| Baseline 是否排除 AF Episode | 作为可配置策略 | 任务定义与专家审核 |
| 趋势异常判断 | V1 先做描述性统计 | 后续 Rule Engine |
| Alert 数据模型 | 只保留引用和摘要 | Event Lifecycle / Workflow 设计 |
| 数据集相对时间与真实时间映射 | 保留原始时间语义 | 数据集元数据审计 |

---

# 第二十二部分：最终设计结论

ECG Agent V1 的 Patient State 采用：

**Observation / Quality / Event → Current State → Short / Medium / Long State → Baseline / Trend → Versioned PatientStateSnapshot**

核心原则：

1. Patient State 是纵向结构化状态视图，不是原始 ECG、单次模型输出或 LLM 对话记忆。
2. Patient-level 与 MonitoringContext-level State 分开，V1 优先使用 MonitoringContext-level 统计。
3. CurrentSignalState 与 CurrentPhysiologicalState 分开，最新数据到达不代表最新数据有效。
4. Short / Medium / Long 是多时间尺度状态层级，具体时间长度由 Monitoring Profile 决定。
5. Baseline 是患者个人历史参考，不等于人群正常值或临床诊断阈值。
6. Trend 必须保存有效样本数、覆盖率、时间范围和来源。
7. AF Candidate、EventEpisode 和 Alert 分开管理；Patient State 只保存摘要和引用。
8. AF burden 必须同时保存分子、分母、分母定义、覆盖率和计算版本。
9. 数据质量不足、工具失败、结果不确定和数据缺失必须显式表达，不能默认正常。
10. Event Time 与 Availability Time 分开，支持 As-of State 和迟到数据重算。
11. Snapshot 版本化，历史状态可追溯、可重建。
12. Ground Truth 只属于 Evaluation，不得进入 Runtime Patient State。
13. Patient State Schema 不绑定具体数据库，底层持久化与查询由 State Repository 实现。

**本模块最终目标：** 为 ECG Agent 建立可信、可解释、可版本化的患者纵向状态表示，使后续主动监测和 Agent 推理能够读取同一份患者上下文，而不依赖对话历史或临时内存。

---

# 参考依据

## A. ECG Agent 项目已有设计

1. `ECG_Agent_General_Longitudinal_Monitoring_V1.0.md`
   - 患者长期记忆与对话历史分离；
   - Short / Medium / Long 多时间尺度；
   - Episode Log、Baseline Profile、Trend Buffer、Alert Memory；
   - State Repository 与持久化要求；
   - Proactive / Reactive 共享患者状态。

2. `V1_Use_Case_and_Dataset_Selection.md`
   - IRIDIA-AF 作为 V1 主验证场景；
   - Longitudinal State Tracking；
   - AF Event Detection and Lifecycle Management；
   - Longitudinal Patient Query；
   - Ground Truth 与 Runtime 隔离。

3. `V1_Data_Schema_and_Adapter_Design.md`
   - PatientRef、MonitoringContext、SignalWindow、QualityAssessment、ECGObservation、EventCandidate、EventEpisode 等 Canonical Entity；
   - Observation 与 Event 的边界；
   - SourceSpan、DataProvenance 和 Annotation 隔离。

4. `V1_Signal_Window_and_Streaming_Design.md`
   - Stream 时间轴、窗口时间和来源映射；
   - Offline Replay；
   - Gap、乱序、重复数据处理；
   - Event Time 与系统处理时间的区分。

5. `V1_ECG_Processing_Pipeline_Design.md`
   - 单导联 ECG Processing；
   - QualityAssessment；
   - RPeak / RR / HR；
   - RhythmObservation / AF Candidate；
   - 工具输出的结构化和来源追溯。

## B. 设计参考

本文件沿用 ECG Agent 总体设计中对 VitalAgent 多时间尺度状态管理和 PatientContext 的参考思路，但将其拆分为明确的 Canonical Schema、版本化 Snapshot、Baseline、Trend、Event Reference 和 Coverage 对象。这里定义的是 ECG Agent V1 的工程设计，不代表 VitalAgent 原实现已经包含本文件中的全部字段或机制。

---

**文档状态：V1.0 工程设计基线，待与 State Repository 联调。**

下一步应整理 `V1_State_Repository_Design.md`，明确如何将本文件定义的 PatientStateSnapshot、BaselineProfile、TrendSnapshot 和 Observation / Event 引用持久化、查询、版本化和恢复。
