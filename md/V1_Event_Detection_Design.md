# ECG Agent V1：Event Detection 设计

**文件名：** `V1_Event_Detection_Design.md`\
**文档版本：** V1.0\
**日期：** 2026-12-02\
**状态：** V1 工程设计基线（待与 ECG Processing Pipeline、State
Repository、Event Aggregator 联调）\
**所属阶段：** 第二阶段------主动监测机制

**上游文档：** - `V1_Data_Schema_and_Adapter_Design.md` -
`V1_Signal_Window_and_Streaming_Design.md` -
`V1_ECG_Processing_Pipeline_Design.md` -
`V1_Patient_State_Schema_Design.md` - `V1_State_Repository_Design.md` -
`V1_Health_State_Tracker_Design.md`

**下游模块：** - `V1_Event_Aggregator_Design.md` -
`V1_Event_Lifecycle_Design.md` - `V1_Rule_Engine_Design.md` -
`V1_LLM_Judge_Gate_Design.md` - Agent Planner / Reactive Query /
Proactive Workflow

------------------------------------------------------------------------

# 0. 文档目的与核心决策

## 0.1 文档目的

ECG Processing Pipeline 已经负责从 SignalWindow
中提取结构化信号证据，包括 QualityAssessment、R-Peak / RR / HR
测量，以及窗口级 RhythmObservation 和 AF 候选分数。

Patient State Schema 已经区分 EventCandidate 与 EventEpisode；State
Repository 已经为 EventCandidate 预留 Evidence 持久化能力；Health State
Tracker 负责读取 EventCandidate 和 EventEpisode 并更新
PatientStateSnapshot。

本文档定义 **Event Detection 如何把窗口级 ECG 证据转换成结构化、可追溯的
EventCandidate**。

Event Detection 负责：

1.  监听 Repository 中新增或更正的 ECGObservation、QualityAssessment 和
    SignalWindow；
2.  按 Patient / MonitoringContext Scope 组织同一窗口的证据；
3.  校验输入对象、时间语义、导联、质量状态和处理状态；
4.  根据版本化 Detection Profile
    判断某个窗口是否存在值得进一步跟踪的事件候选；
5.  明确区分 Candidate、Not Candidate、Indeterminate 和 Not Evaluable；
6.  对每个已评估窗口保存 DetectionAssessment；
7.  对符合条件的窗口生成 EventCandidate；
8.  保存候选所依据的
    Observation、QualityAssessment、SignalWindow、工具版本和阈值配置；
9.  处理重复输入、迟到输入、证据更正、重新处理和 Profile 变更；
10. 将 EventCandidate 提交给 Event Aggregator，供其跨窗口关联并形成
    EventEpisode。

本文档定义**检测边界、输入契约、质量门控、证据组合、候选生成规则、对象
Schema、执行流程、Repository 接口、异常处理和验收标准**。

本文档不负责：

-   读取 IRIDIA-AF 原始 HDF5 文件；
-   生成 SignalWindow；
-   执行滤波、重采样、R 峰检测、RR / HR 计算；
-   重新训练或实现 ECG Foundation Model；
-   将跨窗口 Candidate 合并为 EventEpisode；
-   决定 Episode 的 onset / termination；
-   管理 EventEpisode 的 active / closed / interrupted 生命周期；
-   计算 AF burden；
-   决定是否触发临床告警；
-   决定是否需要向患者或医护人员发送通知；
-   生成诊断、风险分层或治疗建议。

## 0.2 V1 场景约束

V1 首个验证场景为：

**基于 IRIDIA-AF 长程 Holter ECG 的单导联 AF 候选事件检测与 Offline
Replay。**

遵循已有上游设计：

-   IRIDIA-AF 是首个验证数据集；
-   原始记录保留数据集真实导联和采样率信息；
-   V1 只选择一个明确导联进入处理链路；
-   Lead I 是初始候选导联，最终以数据审计结果为准；
-   Streaming 的初始窗口配置为 10 秒窗口、5 秒步长；
-   ECGFounder-compatible 模型输入路径为单导联、500 Hz、10 秒、5,000
    点；
-   原始质量和预处理后质量分阶段保存；
-   R 峰、RR、HR 是 P0 基础测量；
-   RhythmObservation 提供窗口级节律类别、AF 候选或模型分数；
-   AF 专家标注只进入 Evaluation / Ground Truth，不进入 Runtime；
-   V1 只启用 `atrial_fibrillation` 一种 Event Type；
-   V1 不假设已接入症状、药物、血压、血氧、实验室检查或治疗结局。

## 0.3 核心设计决策

  设计项                V1 决策
  --------------------- ----------------------------------------------------------
  模块定位              Window Evidence → EventCandidate
  首个事件类型          `atrial_fibrillation`
  主要 Scope            MonitoringContext-level
  输入来源              State Repository 中已持久化的结构化对象
  候选粒度              每个目标 SignalWindow 独立评估
  初始窗口              10 秒窗口、5 秒步长
  主要证据              ECG Processing Pipeline 产生的 RhythmObservation
  辅助证据              RR / HR、QualityAssessment、SignalWindow 完整性
  质量门控              先判断可分析性，再判断事件候选
  RR irregularity       只能作为辅助证据，不能单独确诊或触发 AF Candidate
  分数语义              保留 probability / uncalibrated_score / logit 等原始语义
  阈值                  由版本化 Detection Profile 配置，通过验证实验确定
  多工具冲突            默认进入 `indeterminate`，不静默平均分数
  候选时间              默认使用 SignalWindow 的支持区间，不冒充 Episode 起止
  重叠窗口              各窗口独立产生 Candidate，由 Aggregator 负责跨窗口关联
  DetectionAssessment   每个已评估窗口均保存结果，包括未触发和不可评估
  EventCandidate        只为符合候选条件的窗口生成
  EventEpisode          由 Event Aggregator 创建
  Patient State         不作为 V1 检测必需输入，避免循环依赖
  LLM                   不进入逐窗口检测必经路径
  Ground Truth          Runtime 严格不可访问
  可复现性              输入、Profile、Detector、时间截止点固定后结果确定
  迟到 / 更正           新增检测结果版本，不覆盖历史证据

## 0.4 Event Detection 在整体架构中的位置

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
              v
       Event Detection                 <-- 本文档
              |
              +--> Input / Scope Validation
              +--> Window Evidence Assembler
              +--> Quality Gate
              +--> Detector Adapter
              +--> Decision Policy
              +--> DetectionAssessment
              +--> EventCandidate
              |
              v
       State Repository
              |
              v
       Event Aggregator
              |
              v
       EventEpisode
              |
              +----------------------+
              |                      |
              v                      v
       Health State Tracker      Event Lifecycle
              |                      |
              v                      v
       PatientStateSnapshot       Rule Engine
                                     |
                                     v
                               LLM Judge Gate
                                     |
                                     v
                                Agent Planner
```

Event Detection 与 Health State Tracker 是不同的投影消费者：

-   Event Detection 读取窗口级证据，产生 EventCandidate；
-   Health State Tracker 读取 EventCandidate /
    EventEpisode，更新患者状态；
-   Event Aggregator 读取 Candidate，形成 Episode；
-   Rule Engine 读取 Episode 和 Patient State，判断是否满足规则。

Event Detection 不应等待 Patient State
更新后才处理新窗口，也不应反向修改 Patient State。

## 0.5 与上游模块的职责边界

  -----------------------------------------------------------------------------------------
  模块              输入              输出                   核心职责
  ----------------- ----------------- ---------------------- ------------------------------
  Signal Window &   SignalChunk /     SignalWindow / Gap /   窗口和时间轴管理
  Streaming         Stream            Replay Cursor          

  ECG Processing    SignalWindow      QualityAssessment /    信号处理和窗口级观察
  Pipeline                            ECGObservation         

  Event Detection   已持久化 Window / DetectionAssessment /  判断窗口是否形成候选
                    Quality /         EventCandidate         
                    Observation                              

  Event Aggregator  EventCandidate    EventEpisode Version   跨窗口关联和 Episode 形成

  Event Lifecycle   EventEpisode /    EventEpisode Version   管理 Episode 状态和边界变化
                    新证据                                   

  Health State      Candidate /       PatientStateSnapshot   更新纵向状态
  Tracker           Episode /                                
                    Observation                              

  Rule Engine       Episode / Patient Trigger Decision /     规则判断
                    State / Rules     Alert Request          

  LLM Judge Gate    指定待复核证据    Review Result          对指定不确定情况进行受控复核

  Agent Planner     Task / State /    Plan / Tool Calls      规划后续任务
                    Evidence                                 
  -----------------------------------------------------------------------------------------

------------------------------------------------------------------------

# 第一部分：概念定义与检测边界

## 1. Event Detection 的定义

Event Detection 是一个基于结构化 ECG 证据的**候选事件识别模块**。

它的输入是一个或多个已经持久化的窗口级证据对象，输出是：

1.  `DetectionAssessment`：记录该窗口针对某个 Event Type 的检测结论；
2.  `EventCandidate`：当窗口满足候选生成条件时，产生一个候选事件对象。

Event Detection
的目标不是证明患者已经发生某个临床事件，而是从连续监测数据中识别值得进入后续事件组织、复核或规则判断的证据片段。

## 2. 四个容易混淆的概念

  --------------------------------------------------------------------------------
  概念                    回答的问题                       V1 负责模块
  ----------------------- -------------------------------- -----------------------
  Rhythm Classification   这个窗口呈现什么节律特征？       ECG Processing Pipeline

  Event Detection         这个窗口是否形成一个事件候选？   Event Detection

  Event Aggregation       多个 Candidate                   Event Aggregator
                          是否属于同一次事件？             

  Event Lifecycle         这个 Episode 当前处于什么状态？  Event Lifecycle
  --------------------------------------------------------------------------------

### 2.1 Rhythm Classification

例如，RhythmObservation 可能给出：

``` json
{
  "observation_type": "rhythm",
  "code": "af_candidate",
  "value": {
    "rhythm_label": "AF_suspected",
    "score": 0.82,
    "calibrated_probability": null
  },
  "uncertainty": {
    "status": "uncalibrated_score"
  }
}
```

这只是某个窗口的模型或工具输出。分数 `0.82` 不能因为数值在 0 到 1
之间就被解释为 82% 概率。

### 2.2 Event Detection

Event Detection 结合：

-   RhythmObservation；
-   Observation 的来源窗口；
-   QualityAssessment；
-   窗口完整性；
-   Detector Profile；
-   工具运行状态；
-   可选的 RR / HR 辅助证据；

判断该窗口是否应生成 AF EventCandidate。

### 2.3 Event Aggregation

相邻窗口的候选可能重叠，也可能被 Gap、低质量窗口或不同检测结果隔开。

Event Aggregator 才负责决定：

-   哪些 Candidate 属于同一 Episode；
-   Episode 是否继续；
-   Episode 是否可以关闭；
-   Episode 的时间边界如何修订；
-   两个 Episode 是否应合并；
-   一个 Episode 是否应拆分。

### 2.4 Event Candidate 不等于临床诊断

EventCandidate 只代表：

> 在某个时间范围内，系统获得了符合指定检测策略的 AF 候选证据。

它不代表：

-   已经确诊 AF；
-   AF Episode 已经开始；
-   AF Episode 已经结束；
-   候选时间范围等于真实发作边界；
-   需要立即告警；
-   患者需要改变治疗。

## 3. V1 候选粒度：每个窗口独立评估

### 3.1 为什么采用 Window-level Candidate

当前 Streaming 的初始配置为：

``` text
Window Duration = 10 seconds
Window Step     = 5 seconds
```

因此：

``` text
W1 = [00:00, 00:10)
W2 = [00:05, 00:15)
W3 = [00:10, 00:20)
W4 = [00:15, 00:25)
```

窗口之间存在重叠。

V1 采用以下策略：

-   每个 Window 独立构建证据包；
-   每个 Window 独立执行质量门控；
-   每个 Window 独立生成 DetectionAssessment；
-   满足候选条件的 Window 生成一个 EventCandidate；
-   不在 Event Detection 内合并 W1、W2、W3 的 Candidate；
-   Event Aggregator 根据 Candidate 的时间、证据和质量情况形成 Episode。

### 3.2 候选时间范围

默认：

``` text
Candidate Support Interval = SignalWindow Event Time Interval
```

例如，W2 的 Candidate 时间范围为 `[00:05, 00:15)`。

这表示该窗口支持这一段时间内存在候选证据，不代表 AF 真正从 00:05
开始，也不代表在 00:15 结束。

如果未来某个 Detector 能够提供可靠的样本级局部定位，可以增加
`localized_support_intervals`，但必须保留原始 Window Support
Interval，并记录定位算法和验证状态。

### 3.3 重叠 Candidate 不在本模块去重合并

W1 和 W2 都产生 Candidate 时：

-   两个 Candidate 都保留；
-   两者共享的时间区间不会在 Event Detection 中被解释为两个独立临床
    Episode；
-   Candidate 数量是检测器输出数量，不是 AF Episode 数量；
-   Episode Count 只能由 Event Aggregator 产生。

------------------------------------------------------------------------

# 第二部分：输入数据与 Evidence Bundle

## 4. 输入对象

Event Detection 只消费 Repository 已经持久化的结构化对象。

  ---------------------------------------------------------------------------------------------
  输入对象                         必需程度                用途
  -------------------------------- ----------------------- ------------------------------------
  SignalWindow                     必需                    识别窗口身份、时间、导联、样本范围

  QualityAssessment（Raw）         Profile 要求            原始信号质量门控

  QualityAssessment（Processed）   Profile 要求            模型输入质量门控

  RhythmObservation                AF 检测的主要证据       提供窗口级节律结果

  RRIntervalObservation            辅助证据                描述 RR 序列和质量

  MeasurementObservation（HR）     辅助证据                提供窗口级心率信息

  ToolExecutionResult / Processing 推荐                    确认工具是否成功、是否部分成功
  Trace                                                    

  MonitoringContext Metadata       必需                    Scope、导联、时间域和监测范围

  Detection Profile                必需                    检测策略、质量和阈值配置
  ---------------------------------------------------------------------------------------------

## 5. 输入来源约束

### 5.1 不允许直接读取原始 Ground Truth

Event Detection Runtime 不允许读取：

-   专家 AF 起止时间；
-   ReferenceAnnotation；
-   Evaluation Label；
-   测试集事件边界；
-   根据 Ground Truth 预先生成的候选列表。

Ground Truth 只由独立 Evaluation Pipeline 使用。

### 5.2 不允许绕过 ECG Processing Pipeline

V1 Event Detection 不直接对每个 SignalWindow 再执行一次滤波、R 峰检测或
AF 分类。

这些工作属于 ECG Processing Pipeline。

Event Detection 可以通过 Detector Adapter
调用专门的窗口级判定器，但必须满足：

-   输入和输出遵循统一 Schema；
-   不重复执行已有处理；
-   不改变原始 Observation；
-   保留工具版本和参数；
-   其职责仍然是窗口级候选决策，而不是 Episode 聚合。

### 5.3 不把 PatientState 作为 V1 必需输入

V1 不要求 Event Detection 读取 BaselineProfile 或 PatientStateSnapshot
来决定是否生成 AF Candidate。

原因：

1.  Event Detection 应能在 Patient State 尚未更新时处理新窗口；
2.  避免 Event Detection 与 Health State Tracker 形成循环依赖；
3.  避免患者近期检测结果反过来无约束地改变候选阈值；
4.  保证相同窗口和相同 Detection Profile 的结果可复现。

未来如引入个体化检测策略，必须建立独立、版本化的 Personalization
Policy，并单独验证其效果。

## 6. Window Evidence Bundle

Event Detection 不应把不同时间、不同来源的 Observation 随意拼在一起。

先构建统一的 `WindowEvidenceBundle`：

``` python
class WindowEvidenceBundle:
    bundle_id: str

    patient_id: str
    monitoring_context_id: str

    record_id: str
    stream_id: str
    window_id: str

    event_time_start: dict
    event_time_end: dict
    availability_time: dict
    time_domain_id: str

    selected_lead: str
    sampling_rate_hz: float
    sample_start: int
    sample_end: int

    raw_quality_assessment_ids: list[str]
    processed_quality_assessment_ids: list[str]

    rhythm_observation_ids: list[str]
    rr_observation_ids: list[str]
    hr_observation_ids: list[str]

    processing_run_ids: list[str]

    knowledge_cutoff: dict
    provenance: dict
```

### 6.1 证据关联规则

优先使用稳定对象引用：

-   `source_window_ids`；
-   `source_spans`；
-   `record_id`；
-   `stream_id`；
-   `monitoring_context_id`。

不能只根据"两个对象时间差不多"就认为它们来自同一个窗口。

### 6.2 多个 RhythmObservation

同一个 Window 可能有多个模型或工具产生的 RhythmObservation。

必须通过 Detection Profile 明确：

-   哪个 Detector 是 Primary；
-   哪些 Detector 是 Secondary；
-   是否允许多个工具共同决策；
-   不同工具结果冲突时如何处理；
-   是否需要等待指定工具完成。

不允许在没有配置的情况下，对多个模型分数直接求平均。

### 6.3 部分输入

如果同一窗口的 HR、RR 和 RhythmObservation 不是同时到达：

-   每次新增证据都可以触发重新评估；
-   尚未满足 Profile 必需输入时，结果为 `not_evaluable` 或
    `indeterminate`；
-   后续证据到达后生成新的 DetectionAssessment；
-   不覆盖先前的评估历史；
-   不把缺失的工具结果解释为阴性。

------------------------------------------------------------------------

# 第三部分：质量门控与输入资格

## 7. 为什么必须先做 Quality Gate

Event Detection 的第一个问题不是"有没有 AF"，而是：

**当前窗口是否具备支持这项检测的可用证据？**

低质量信号、输入不完整、导联不匹配或模型运行失败时，检测器没有足够依据产生可靠判断。

因此流程必须是：

``` text
Input Validation
      |
      v
Quality Gate
      |
      +---- Not Eligible ----> Not Evaluable
      |
      v
Evidence Assessment
      |
      v
Candidate Decision
```

不能先得到模型分数，再无视质量问题直接生成 Candidate。

## 8. 质量状态处理

上游 QualityAssessment 已定义：

-   `usable`
-   `usable_with_caution`
-   `unusable`
-   `unknown`

V1 采用以下配置化策略：

  -----------------------------------------------------------------------
  Quality Status                      默认处理原则
  ----------------------------------- -----------------------------------
  `usable`                            可以进入后续检测

  `usable_with_caution`               是否允许检测由 Detection Profile
                                      决定；必须保留限制

  `unusable`                          不进入常规 AF 候选判定

  `unknown`                           默认不视为 usable；除非 Profile
                                      明确允许受限路径
  -----------------------------------------------------------------------

### 8.1 Raw 与 Processed Quality 分开

Event Detection 必须知道：

-   Raw Signal Quality；
-   Processed Signal Quality；
-   Model Input Quality（如果存在）。

不能因为 Processed Signal Quality 较好，就删除 Raw Signal Quality
的问题。

不能因为某个工具可以在较差信号上运行，就将该窗口统一标记为高质量。

### 8.2 质量门控不等于事件阴性

如果窗口质量为 `unusable`：

``` text
DetectionAssessment = not_evaluable
```

而不是：

``` text
DetectionAssessment = not_candidate
```

这两个状态必须区分。

-   `not_candidate`：满足检测资格，执行了检测，但没有达到候选条件；
-   `not_evaluable`：没有足够可用证据执行有效判断。

### 8.3 质量门控的来源

每个 Assessment 必须记录：

-   使用的 QualityAssessment IDs；
-   质量阶段；
-   质量状态；
-   允许或拒绝原因；
-   Quality Policy ID / Version；
-   是否存在 Caution；
-   对检测结果的限制。

## 9. 其他输入资格检查

### 9.1 Scope

-   Patient ID 必须匹配；
-   MonitoringContext ID 必须匹配；
-   Record / Stream 必须属于该 MonitoringContext；
-   Dataset Namespace 必须明确；
-   不同患者的 Observation 不能进入同一个 Bundle。

### 9.2 Lead

-   输入导联必须与当前 Monitoring Profile 一致；
-   不支持的导联应拒绝或标记为 Not Evaluable；
-   不得把双导联或多导联结果伪装成单导联结果；
-   不允许在没有明确定义的情况下融合两个导联的分数。

### 9.3 时间

-   Event Time Start 不晚于 Event Time End；
-   Availability Time 不晚于本次 Knowledge Cutoff；
-   所有时间必须属于可比较的 Time Domain；
-   相对时间不能伪装为 UTC；
-   样本索引与采样率必须一致；
-   不允许跨越未知长度 Gap 拼接成一个完整窗口。

### 9.4 Processing Status

以下情况不能作为有效 AF 阴性结果：

-   `failed`
-   `timeout`
-   `rejected`
-   `not_run`
-   `partial_success` 且缺少主要 Rhythm Observation

### 9.5 Schema 和来源

-   Schema Version 必须受支持；
-   Observation 必须有稳定 ID；
-   Source Window 必须可查询；
-   QualityAssessment 必须指向对应窗口或处理阶段；
-   Tool / Model / Processing Profile Version 必须可追溯。

------------------------------------------------------------------------

# 第四部分：V1 AF Detection 策略

## 10. V1 采用分层证据策略

V1 不把单一模型分数直接等同于事件。

采用以下证据分层：

  ----------------------------------------------------------------------------
  证据层                  证据内容                  V1 用途
  ----------------------- ------------------------- --------------------------
  Primary Rhythm Evidence RhythmObservation         AF Candidate 的主要依据
                          的类别或模型输出          

  Supporting Beat         RR Interval、R-Peak、HR   支持、质疑或描述候选
  Evidence                统计                      

  Signal Quality Evidence Raw / Processed           判断是否具备分析资格
                          QualityAssessment         

  Context / Integrity     Window                    判断候选是否可解释
  Evidence                完整性、Gap、Lead、Time   
                          Domain                    

  Secondary Model         其他节律工具输出          只有显式配置后才参与组合
  Evidence                                          
  ----------------------------------------------------------------------------

**V1 默认要求存在可用的 Primary Rhythm Evidence。RR irregularity
不单独生成 AF Candidate。**

## 11. Primary Rhythm Evidence

### 11.1 输入标签

沿用上游 `CurrentRhythm` 语义：

-   `AF_suspected`
-   `non_AF_or_other`
-   `indeterminate`
-   `analysis_unavailable`

Event Detection 不重新训练分类器，也不改变模型原始输出。

### 11.2 Label-driven Mode

如果 RhythmObservation 已经包含经过 Tool Adapter 规范化的
`rhythm_label`：

-   `AF_suspected`：进入候选策略判断；
-   `non_AF_or_other`：通常输出 `not_candidate`；
-   `indeterminate`：输出 `indeterminate`；
-   `analysis_unavailable`：输出 `not_evaluable`。

是否还需要分数阈值，由 Detection Profile 明确决定。

### 11.3 Score-driven Mode

如果模型只提供 score，没有提供规范化 label：

-   必须读取 `score_semantics`；
-   必须读取对应 Model / Tool Version；
-   必须使用与该模型输出语义匹配的阈值；
-   阈值必须来自明确的验证实验；
-   未校准分数只能称为 score；
-   不得将 raw score 自动转成 calibrated probability；
-   未配置有效阈值时输出 `indeterminate` 或 `not_evaluable`。

Label-driven 与 Score-driven 必须在 Profile
中明确选择，不能在不同窗口中隐式切换。

## 12. RR / HR Supporting Evidence

RR / HR 可以提供以下信息：

-   RR Interval 序列；
-   RR 变异程度；
-   R-Peak 检测有效性；
-   HR Summary；
-   RR 数据覆盖率；
-   RR 测量是否受到漏检、误检或质量问题影响。

### 12.1 RR irregularity 的角色

RR irregularity 可以作为 AF 候选的辅助证据，但不能独立证明 AF。

原因包括：

-   RR 不规则并非 AF 特异性证据；
-   其他节律和信号伪差也可能产生不规则 RR；
-   R-Peak 漏检或误检会改变 RR 序列；
-   RR 清理策略可能移除真实异常间隔；
-   单导联条件下部分形态信息不可见。

因此 V1 规则为：

1.  Primary Rhythm Evidence 是 AF Candidate 的主要入口；
2.  RR irregularity 只能作为 supporting evidence；
3.  RR irregularity 单独出现时，不生成 AF Candidate；
4.  RR 与 Rhythm 结果冲突时，记录 Conflict；
5.  不能用清理后的 RR 结果覆盖原始 RR；
6.  每项 RR 统计必须保留其输入有效性和处理策略。

### 12.2 HR 的角色

HR 是上下文和辅助测量，不是 AF 的独立判据。

-   HR 正常不排除 AF；
-   HR 偏快不证明 AF；
-   HR 偏慢不证明其他节律事件；
-   HR 缺失不自动否定 RhythmObservation；
-   HR 与 Rhythm 的冲突必须保留为证据差异。

## 13. 多工具结果冲突

同一窗口可能出现：

-   Model A：AF_suspected；
-   Model B：non_AF_or_other；
-   RR：明显不规则；
-   Quality：usable_with_caution。

V1 默认处理：

-   不直接平均两个模型的分数；
-   不选择分数更高的模型作为最终结论；
-   不允许 RR irregularity 自动覆盖 Rhythm 分类；
-   生成 `indeterminate` Assessment；
-   保存所有 Primary / Secondary Evidence；
-   根据配置决定是否将其加入后续复核队列。

只有当 Ensemble Policy 已经明确：

-   参与模型；
-   模型权重；
-   分数语义；
-   校准方式；
-   缺失模型处理；
-   冲突处理；
-   验证数据；

才允许采用多模型组合策略。

V1 不要求先构建复杂 Ensemble。

------------------------------------------------------------------------

# 第五部分：Detection Profile

## 14. Detection Profile 的作用

检测阈值、质量要求、主模型和证据组合规则不能散落在代码中。

V1 使用版本化 `EventDetectionProfile`。

``` yaml
event_detection_profile:
  profile_id: "iridia_af_singlelead_af_detection"
  version: "1.0"

  scope:
    primary: "monitoring_context"
    event_type: "atrial_fibrillation"

  target:
    granularity: "signal_window"
    window_profile_id: "<required>"
    selected_lead: "<validated_lead>"

  primary_detector:
    detector_id: "<required>"
    detector_version: "<required>"
    decision_mode: "label_driven"
    accepted_candidate_labels:
      - "AF_suspected"

  score_policy:
    enabled: false
    score_semantics: null
    candidate_threshold: null
    indeterminate_band: null
    calibration_profile_id: null

  quality_policy:
    required_stages:
      - "raw_signal"
      - "processed_signal"
    usable: "eligible"
    usable_with_caution: "configurable"
    unusable: "not_evaluable"
    unknown: "not_evaluable"

  supporting_evidence:
    rr_irregularity: "supporting_only"
    heart_rate: "context_only"
    secondary_model: "disabled"

  conflict_policy:
    primary_secondary_conflict: "indeterminate"
    rhythm_rr_conflict: "record_conflict"
    missing_primary_rhythm: "not_evaluable"

  temporal_policy:
    candidate_interval: "source_window_interval"
    interval_convention: "half_open"
    bridge_gaps: false
    infer_episode_boundary: false

  idempotency:
    duplicate_input: "ignore"
    changed_profile: "new_detection_version"
    corrected_observation: "reassess"

  output:
    persist_detection_assessment: true
    persist_event_candidate: "candidate_only"
    include_provenance: true
```

`<required>` 是配置占位符。Profile Validator
必须在运行前检查必需字段，不能使用静默默认值。

## 15. Profile 版本管理

以下变更必须生成新的 Profile Version：

-   Primary Detector 变化；
-   Model / Tool Version 变化；
-   Label-driven 与 Score-driven 模式变化；
-   候选阈值变化；
-   质量门控变化；
-   RR / HR Supporting Evidence 规则变化；
-   多模型组合策略变化；
-   Candidate 时间范围定义变化；
-   Gap / Incomplete Window 策略变化。

新旧 Profile 产生的 Candidate 必须能够区分。

不允许把不同检测配置下的 Candidate 当成完全相同的实验结果。

------------------------------------------------------------------------

# 第六部分：DetectionAssessment

## 16. 为什么需要 DetectionAssessment

如果系统只保存 EventCandidate，就会丢失：

-   哪些窗口被检测过；
-   哪些窗口没有达到候选条件；
-   哪些窗口因为低质量被跳过；
-   哪些窗口因为工具失败而不可评估；
-   哪些窗口存在模型冲突；
-   当前检测覆盖率是多少；
-   某个事件没有被发现，是因为模型判断阴性，还是根本没有完成检测。

因此，V1 建议为每个已评估窗口保存 `DetectionAssessment`。

它是检测过程的审计记录，不等同于患者临床事实。

## 17. DetectionAssessment Schema

``` python
class DetectionAssessment:
    assessment_id: str
    schema_version: str

    patient_id: str
    monitoring_context_id: str

    record_id: str
    stream_id: str
    window_id: str

    event_type: str
    # atrial_fibrillation

    assessment_status: str
    # candidate
    # not_candidate
    # indeterminate
    # not_evaluable
    # failed

    reason_codes: list[str]

    event_time_start: dict
    event_time_end: dict
    availability_time: dict
    time_domain_id: str

    primary_observation_ids: list[str]
    supporting_observation_ids: list[str]
    conflicting_observation_ids: list[str]
    quality_assessment_ids: list[str]

    quality_gate_status: str
    # passed / passed_with_caution / blocked

    detector_id: str
    detector_version: str
    detection_profile_id: str
    detection_profile_version: str

    score: float | None
    score_semantics: str | None
    applied_threshold: float | None

    candidate_id: str | None

    knowledge_cutoff: dict
    generated_at: str

    provenance: dict
```

### 17.1 Assessment Status 语义

  状态              含义                                   是否生成 Candidate
  ----------------- ------------------------------------ --------------------
  `candidate`       满足候选生成条件                                       是
  `not_candidate`   有效完成检测，但未达到候选条件                         否
  `indeterminate`   有证据但不能可靠决定                                   否
  `not_evaluable`   质量、输入或工具状态不满足检测条件                     否
  `failed`          检测执行异常                                           否

### 17.2 `not_candidate` 不等于"确认无 AF"

`not_candidate` 只表示：

> 当前窗口在指定 Detector 和 Profile 下没有形成 AF 候选。

它不表示：

-   患者不存在 AF；
-   整个监测期间不存在 AF；
-   当前窗口绝对没有 AF；
-   模型具有 100% 阴性判断能力。

### 17.3 `indeterminate` 与 `not_evaluable` 的区别

-   `indeterminate`：有可用证据，但证据本身不支持稳定决策；
-   `not_evaluable`：缺少合格输入或工具未能完成有效分析。

两者在 Evaluation 和下游复核策略中必须分别统计。

------------------------------------------------------------------------

# 第七部分：EventCandidate Schema

## 18. EventCandidate 的定义

EventCandidate 是 Event Detection
对一个目标时间窗口生成的不可直接视为临床 Episode 的候选对象。

V1 的 AF Candidate 默认对应一个 SignalWindow 的支持时间范围。

## 19. EventCandidate 字段

``` python
class EventCandidate:
    candidate_id: str
    schema_version: str

    patient_id: str
    monitoring_context_id: str

    record_id: str
    stream_id: str

    event_type: str
    # atrial_fibrillation

    candidate_granularity: str
    # window_level

    event_time_start: dict
    event_time_end: dict
    time_domain_id: str

    temporal_semantics: str
    # window_support / sample_localized_support

    availability_time: dict
    generated_at: str

    source_window_ids: list[str]
    source_observation_ids: list[str]
    primary_observation_ids: list[str]
    supporting_observation_ids: list[str]
    quality_assessment_ids: list[str]

    candidate_score: float | None
    score_semantics: str | None
    calibrated_probability: float | None

    detector_id: str
    detector_version: str
    detection_profile_id: str
    detection_profile_version: str

    candidate_basis: str
    # normalized_rhythm_label / validated_score_threshold / explicit_ensemble

    uncertainty: dict
    limitations: list[str]

    assessment_id: str
    provenance: dict
```

### 19.1 Candidate 的最小字段要求

任何 Candidate 至少必须回答：

-   属于哪个 Patient / MonitoringContext？
-   对应哪条 Record / Stream？
-   对应哪个 SignalWindow？
-   候选 Event Type 是什么？
-   候选支持的 Event Time 范围是什么？
-   该结果何时可供系统使用？
-   哪些 Observation 支持该候选？
-   使用了哪些 QualityAssessment？
-   使用哪个 Detector / Profile？
-   分数的语义是什么？
-   哪些限制或不确定性仍然存在？

### 19.2 Candidate 不保存的内容

EventCandidate 不应保存：

-   未经验证的 AF Episode onset；
-   未经验证的 AF Episode termination；
-   最终 Episode Duration；
-   最终 AF burden；
-   Alert Status；
-   治疗建议；
-   LLM 自然语言诊断结论。

这些属于后续模块。

## 20. Candidate 时间语义

### 20.1 默认 Window Support Interval

如果 Detector 只输出窗口级结果：

``` text
event_time_start = SignalWindow.event_time_start
event_time_end   = SignalWindow.event_time_end
temporal_semantics = "window_support"
```

不允许将整个窗口的时间边界写成模型估计的精确发作起止时间。

### 20.2 Sample-localized Support

如果未来 Detector 能输出样本级定位：

``` python
class LocalizedSupportInterval:
    sample_start: int
    sample_end: int

    offset_start_s: float
    offset_end_s: float

    localization_method: str
    localization_version: str

    validation_status: str
```

要求：

-   保留对应 SignalWindow；
-   保留原始样本索引；
-   保留时间域；
-   记录定位方法；
-   不覆盖 Window Support Interval；
-   不直接把局部支持区间当成 Episode Boundary。

### 20.3 时间区间约定

统一采用半开区间：

``` text
[start, end)
```

这样相邻窗口和相邻 Candidate
的边界不会因为端点重复而多计一个采样点或时间单位。

如果上游对象使用其他区间约定，必须在 Adapter 层显式转换并记录。

## 21. Candidate ID 与幂等

建议使用稳定逻辑身份：

``` text
candidate_id = hash(
    patient_id,
    monitoring_context_id,
    event_type,
    source_window_id,
    detection_profile_id,
    detection_profile_version,
    primary_observation_ids,
    detector_version
)
```

要求：

-   相同输入和配置重复运行时不重复创建 Candidate；
-   Detector Version 变化时可以产生新 Candidate；
-   Profile Version 变化时可以产生新 Candidate；
-   Observation 被更正时重新评估；
-   新结果通过 `supersedes` Relation 关联旧结果；
-   旧 Candidate 保留，不原地修改；
-   Event Aggregator 只消费当前适用的 Candidate Revision。

Candidate ID 的具体 Hash 规范由 Canonical ID 工具统一实现。

------------------------------------------------------------------------

# 第八部分：候选生成算法

## 22. V1 Candidate Generation Pipeline

``` text
1. Read Repository Changes
          |
          v
2. Resolve Patient / MonitoringContext Scope
          |
          v
3. Build WindowEvidenceBundle
          |
          v
4. Validate Time / Lead / Schema / Provenance
          |
          v
5. Apply Quality Gate
          |
          +---- Blocked ----> not_evaluable
          |
          v
6. Select Primary Rhythm Evidence
          |
          v
7. Read Supporting RR / HR Evidence
          |
          v
8. Apply Detection Profile
          |
          +---- Candidate ----> Build EventCandidate
          |
          +---- Not Candidate -> Assessment only
          |
          +---- Indeterminate -> Assessment only
          |
          +---- Failed -------> Failure Assessment
          |
          v
9. Validate Candidate / Assessment
          |
          v
10. Idempotent Repository Commit
          |
          v
11. Emit Candidate Available Event
          |
          v
12. Event Aggregator
```

## 23. 逐步算法

### Step 1：读取新证据

从 Repository Change Feed 或待处理 Detection Job 读取：

-   SignalWindow；
-   QualityAssessment；
-   ECGObservation；
-   对应 Processing Run；
-   当前 Knowledge Cutoff。

只读取 Availability Time 不晚于本次 Knowledge Cutoff 的对象。

### Step 2：解析 Scope

确认：

-   Patient ID；
-   MonitoringContext ID；
-   Record ID；
-   Stream ID；
-   Dataset Namespace；
-   Lead；
-   Time Domain。

不允许跨患者、跨监测上下文或跨不兼容时间域拼接证据。

### Step 3：组装 WindowEvidenceBundle

根据 Source Window ID 和 SourceSpan 关联：

-   Primary RhythmObservation；
-   RR Observation；
-   HR Observation；
-   Raw QualityAssessment；
-   Processed QualityAssessment。

缺失必需证据时，记录缺失原因。

### Step 4：执行 Input Validation

检查：

-   Schema Version；
-   Window 完整性；
-   导联兼容性；
-   采样率和样本索引；
-   Event Time；
-   Availability Time；
-   Tool Execution Status；
-   Evidence Provenance。

### Step 5：执行 Quality Gate

按 Detection Profile 决定：

-   允许检测；
-   允许受限检测；
-   不允许检测。

Quality Gate 未通过时，不调用常规 AF 候选决策路径。

### Step 6：选择 Primary Rhythm Evidence

根据 Profile 选择 Primary RhythmObservation。

如果：

-   Primary Observation 缺失：`not_evaluable`；
-   Primary Observation 不可用：`not_evaluable`；
-   Primary Observation 为 indeterminate：`indeterminate`；
-   Primary Observation 为 AF_suspected：进入候选策略；
-   Primary Observation 为 non_AF_or_other：通常 `not_candidate`。

### Step 7：读取辅助证据

读取 RR / HR：

-   检查是否有效；
-   检查来源窗口；
-   检查是否有足够有效 Interval；
-   检查原始和清理后的 RR 是否分开保存；
-   记录辅助证据与 Primary Rhythm 的一致性或冲突。

辅助证据不能在没有显式规则的情况下覆盖 Primary Rhythm。

### Step 8：执行 Decision Policy

根据 Profile：

-   Label-driven：根据规范化标签和质量策略决策；
-   Score-driven：根据明确的分数语义和验证阈值决策；
-   Ensemble：仅在显式配置并验证后使用。

输出唯一的 Assessment Status。

### Step 9：生成 Candidate

仅当 `assessment_status == candidate` 时创建 EventCandidate。

Candidate 默认时间范围等于 SignalWindow 支持范围。

### Step 10：验证和持久化

检查：

-   Candidate Scope；
-   Event Type；
-   时间范围；
-   Source Window；
-   Source Observation；
-   QualityAssessment；
-   Score Semantics；
-   Profile Version；
-   Provenance；
-   Idempotency Key。

将 DetectionAssessment 与 Candidate 作为同一检测事务的相关输出提交。

### Step 11：通知下游

Repository Commit 成功后，通过 Outbox 通知 Event Aggregator。

不允许在 Candidate 尚未持久化时先通知下游。

------------------------------------------------------------------------

# 第九部分：多窗口与连续数据处理

## 24. Overlapping Windows

10 秒窗口、5 秒步长意味着相邻窗口有 5 秒重叠。

例如：

``` text
W1 [00:00, 00:10)
W2 [00:05, 00:15)
W3 [00:10, 00:20)
```

如果三个窗口均形成 Candidate：

``` text
C1 supports [00:00, 00:10)
C2 supports [00:05, 00:15)
C3 supports [00:10, 00:20)
```

V1 规则：

-   保留 C1、C2、C3；
-   不将它们直接计为三个 Episode；
-   不在 Event Detection 中求 Candidate 时间并集后替代原始对象；
-   不在 Event Detection 中删除重叠 Candidate；
-   Event Aggregator 负责跨窗口关联和时间区间处理。

## 25. Gap 与不连续信号

如果两个 Candidate 中间存在：

-   Signal Gap；
-   Unknown Duration；
-   不可分析窗口；
-   缺少 Observation；
-   导联或采样率变化；
-   MonitoringContext 边界；

Event Detection 不得自行把两侧证据拼成连续时间区间。

应保留各自 Candidate 和中间的不可分析信息。

Event Aggregator 再根据其 Gap Policy 决定 Episode
是继续、分段、interrupted、censored 或关闭。

## 26. 乱序与迟到数据

例如：

``` text
已处理 Event Time = 10:30

新到 Observation:
  Event Time = 10:10
  Availability Time = 10:35
```

Event Detection 必须：

1.  保留其 Event Time = 10:10；
2.  记录 Availability Time = 10:35；
3.  对应窗口重新评估；
4.  如产生新的 Candidate，创建新证据对象；
5.  如旧 Assessment / Candidate 被修正，通过 Supersedes 关系关联；
6.  通知 Event Aggregator 重新检查受影响范围；
7.  不修改过去已经提交的检测记录。

## 27. 候选检测与事件边界分离

V1 Event Detection 只负责窗口支持范围。

不负责：

-   从前一个阴性窗口推断精确 AF onset；
-   从后一个阴性窗口推断精确 AF termination；
-   将低质量区间插值为连续 AF；
-   根据 RR 恢复情况自行关闭 Episode；
-   对 Gap 两端进行事件桥接。

这些属于 Event Aggregator / Event Lifecycle 的职责。

------------------------------------------------------------------------

# 第十部分：执行架构与内部组件

## 28. Event Detection 内部组件

``` text
Event Detection Worker
        |
        v
1. Change Reader
        |
        v
2. Scope / Time Resolver
        |
        v
3. Window Evidence Assembler
        |
        v
4. Input Validator
        |
        v
5. Quality Gate
        |
        v
6. Detector Registry / Adapter
        |
        v
7. Evidence Decision Policy
        |
        v
8. Candidate Builder
        |
        v
9. Assessment / Candidate Validator
        |
        v
10. Idempotent Repository Commit
        |
        v
11. Outbox Notification
```

  ----------------------------------------------------------------------------------
  组件                    核心职责                           输出
  ----------------------- ---------------------------------- -----------------------
  Change Reader           读取新 Evidence / Job              Change Batch

  Scope / Time Resolver   确定 Patient、Context 和时间域     Resolved Scope

  Evidence Assembler      组织同一 Window 的证据             WindowEvidenceBundle

  Input Validator         校验 Schema、来源、时间和导联      Validated Bundle

  Quality Gate            判断检测资格                       Quality Gate Result

  Detector Registry       选择版本化 Detector                Detector Adapter

  Decision Policy         根据标签、分数和冲突作出候选判断   DetectionDecision

  Candidate Builder       构建 Candidate                     EventCandidate

  Validator               检查 Assessment / Candidate        Validation Report

  Repository Committer    幂等提交                           Commit Result

  Outbox Publisher        通知 Aggregator                    Candidate Available
  ----------------------------------------------------------------------------------

## 29. Detector Adapter

V1 不提前锁定某一个 Python 包、R-Peak 算法或 ECG 模型。

Detector Adapter 负责把已有 RhythmObservation
转换为标准化决策输入，或在明确配置时调用指定窗口级检测工具。

``` python
class EventDetectorAdapter(Protocol):
    detector_id: str
    detector_version: str

    def validate_bundle(
        self,
        bundle: WindowEvidenceBundle,
        profile: EventDetectionProfile,
    ) -> ValidationReport:
        ...

    def assess(
        self,
        bundle: WindowEvidenceBundle,
        profile: EventDetectionProfile,
    ) -> DetectorOutput:
        ...

    def export_provenance(self) -> dict:
        ...
```

### 29.1 DetectorOutput

``` python
class DetectorOutput:
    status: str
    # success / partial_success / rejected / failed

    event_type: str

    normalized_label: str | None
    raw_score: float | None
    score_semantics: str | None

    supporting_observation_ids: list[str]
    conflicting_observation_ids: list[str]

    uncertainty: dict
    reason_codes: list[str]

    detector_id: str
    detector_version: str
    provenance: dict
```

### 29.2 Adapter 约束

-   不原地修改 Observation；
-   不删除原始分数；
-   不将 score 伪装成 probability；
-   不吞掉工具错误；
-   不在没有配置的情况下切换模型；
-   不访问 Ground Truth；
-   输出必须可序列化；
-   所有版本和参数必须可追溯。

## 30. Event Detection Worker

``` python
class EventDetectionWorker:
    def run_job(self, job_id: str) -> EventDetectionRunResult:
        ...

    def process_window(
        self,
        bundle: WindowEvidenceBundle,
        profile: EventDetectionProfile,
        knowledge_cutoff: dict,
    ) -> EventDetectionResult:
        ...

    def persist_result(
        self,
        result: EventDetectionResult,
    ) -> CommitResult:
        ...
```

V1 使用 Repository Job + 单机 Worker 即可，不需要 Kafka、Redis
或分布式事件平台。

------------------------------------------------------------------------

# 第十一部分：与 State Repository 的接口

## 31. Repository 现有能力

已有 `V1_State_Repository_Design.md` 已定义：

-   Evidence Envelope；
-   `evidence_objects`；
-   `change_seq`；
-   `evidence_relations`；
-   `event_candidate` Evidence 类型；
-   Transactional Outbox；
-   EventEpisode 独立版本表；
-   As-of Query；
-   Idempotency；
-   Replay / Checkpoint。

Event Detection 应复用这些能力，而不是自行建立第二套 Evidence Store。

## 32. 建议补充的 Repository API

``` python
class EventDetectionRepository(Protocol):

    # Jobs / Changes
    def claim_event_detection_jobs(self, worker_id, limit): ...
    def get_event_detection_job(self, job_id): ...
    def list_detection_changes(
        self,
        scope,
        after_change_seq: int,
        through_change_seq: int,
    ): ...

    # Input Evidence
    def get_signal_window(self, window_id): ...
    def get_quality_assessments(self, window_id): ...
    def get_observations(self, window_id): ...
    def get_evidence(self, object_id): ...

    # Detection Results
    def append_detection_assessment(self, assessment): ...
    def append_event_candidate(self, candidate): ...
    def query_detection_assessments(self, query): ...
    def query_event_candidates(self, query): ...

    # Relations
    def append_evidence_relation(self, relation): ...

    # Commit / Recovery
    def commit_detection_result(self, request): ...
    def get_event_detection_checkpoint(self, scope): ...
    def advance_event_detection_checkpoint(self, request): ...
```

## 33. DetectionAssessment 的 Repository 存储

现有 State Repository Evidence Type 列表中已经包含
`event_candidate`，但尚未明确列出 `detection_assessment`。

建议增加：

``` text
event_detection_assessment
```

原因：

-   保留未触发 Candidate 的检测记录；
-   区分阴性、不可评估和不确定；
-   计算检测覆盖率；
-   支持检测结果重建；
-   解释漏检究竟来自模型、质量门控还是工具失败；
-   支持后续 LLM Judge Gate 对特定 Assessment 发起受控复核。

DetectionAssessment 属于检测过程证据，不是 EventEpisode。

## 34. Candidate / Assessment 的原子提交

建议 `commit_detection_result()` 在同一事务内：

1.  写入 DetectionAssessment；
2.  如有 Candidate，写入 EventCandidate；
3.  写入 Candidate 与 Observation 的 Evidence Relation；
4.  写入 Supersedes Relation（如适用）；
5.  更新 Event Detection Checkpoint；
6.  插入 Outbox Event；
7.  标记 Job 完成。

如果没有 Candidate：

-   仍保存 DetectionAssessment；
-   正确推进 Checkpoint；
-   不创建空 Candidate；
-   不通知 Event Aggregator 处理不存在的 Candidate。

如果事务失败：

-   不推进 Checkpoint；
-   不发送 Outbox；
-   Job 可以重试；
-   依靠幂等 ID 避免重复创建。

## 35. 与 Event Aggregator 的接口

Event Detection 提交成功后，下游收到：

``` python
class CandidateAvailableEvent:
    event_id: str

    patient_id: str
    monitoring_context_id: str

    candidate_id: str
    candidate_version: int | None

    event_type: str

    event_time_start: dict
    event_time_end: dict
    availability_time: dict
    time_domain_id: str

    source_window_ids: list[str]

    detection_profile_id: str
    detection_profile_version: str

    created_at: str
```

该通知只表示有新 Candidate 可消费，不表示 Episode 已经成立。

------------------------------------------------------------------------

# 第十二部分：触发、任务和检查点

## 36. Detection Trigger

以下情况可以触发检测：

  Trigger                    处理
  -------------------------- ------------------------
  新 RhythmObservation       主要触发
  新 QualityAssessment       重新检查检测资格
  新 RR Observation          更新辅助证据并按需重评
  新 HR Observation          更新辅助证据并按需重评
  Window Completed           检查必需输入是否齐全
  Observation Corrected      重新评估对应 Window
  Observation Superseded     重新评估对应 Window
  Detector Profile Changed   按新 Profile 重新检测
  Detector Version Changed   按新版本重新检测
  Late Arrival               重评受影响 Window
  Manual Rebuild             指定范围重建

## 37. EventDetectionJob

建议定义：

``` python
class EventDetectionJob:
    job_id: str

    scope_type: str
    scope_id: str

    target_window_ids: list[str]
    target_change_seq: int

    event_types: list[str]

    detection_profile_id: str
    detection_profile_version: str

    knowledge_cutoff: dict

    trigger_type: str
    # new_observation
    # quality_updated
    # late_arrival
    # profile_changed
    # manual_rebuild
    # recovery

    status: str
    # pending / running / completed / failed

    retry_count: int
    created_at: str
```

### 37.1 Job 合并

允许将同一个 MonitoringContext 中多个待处理 Window 合并成批量 Job。

但必须：

-   保留全部 Window ID；
-   保留目标 Change Sequence；
-   保留 Knowledge Cutoff；
-   不跨 MonitoringContext；
-   不把不同 Profile Version 的结果混成一次检测；
-   不因 Job 合并而丢失单窗口 Assessment。

## 38. Checkpoint

建议每个 Scope 和 Detection Profile 维护独立的 Detection Checkpoint：

``` python
class EventDetectionCheckpoint:
    scope_type: str
    scope_id: str

    detection_profile_id: str
    detection_profile_version: str

    last_applied_change_seq: int

    last_processed_event_time: dict | None
    last_processed_availability_time: dict | None

    updated_at: str
```

Checkpoint 的语义：

-   `change_seq` 表示 Repository 变更处理进度；
-   `event_time` 表示已评估的生理时间进度；
-   `availability_time` 表示已知证据的知识时间进度。

三者不能混为一个时间戳。

------------------------------------------------------------------------

# 第十三部分：As-of、迟到数据和更正

## 39. Knowledge Cutoff

Event Detection 必须显式指定：

``` python
class DetectionKnowledgeCutoff:
    availability_time: dict
    time_domain_id: str
```

只允许使用：

``` text
evidence.availability_time <= knowledge_cutoff.availability_time
```

例如：

``` text
Observation Event Time       = 10:00
Observation Availability     = 10:05

Detection Knowledge Cutoff   = 10:03
```

该 Observation 不得出现在 10:03 的检测结果中。

在 Knowledge Cutoff = 10:06 时，可以使用它重新评估。

## 40. 迟到 Observation

迟到 Observation 到达后：

1.  找到其来源 Window；
2.  检查对应 Assessment 是否已经存在；
3.  判断新证据是否改变 Bundle；
4.  按原 Profile 或指定新 Profile 重新评估；
5.  生成新 Assessment；
6.  如符合条件，生成新 Candidate；
7.  如旧 Candidate 不再成立，创建 Supersedes / Retraction 关系；
8.  通知 Event Aggregator 重新处理受影响时间范围；
9.  保留旧版本和旧 Snapshot。

## 41. 更正与撤回

例如：

-   原 RhythmObservation = AF_suspected；
-   更正后的 RhythmObservation = non_AF_or_other。

Event Detection 不应删除原 Candidate。

应当：

-   保存新的 Observation Version；
-   重新生成 DetectionAssessment；
-   如果候选条件不再成立，输出新的非候选 Assessment；
-   将旧 Candidate 标记为被新评估结果 Supersede；
-   通知 Event Aggregator；
-   由 Event Aggregator / Event Lifecycle 决定已有 Episode 如何修订。

Event Detection 不直接关闭或删除 Episode。

------------------------------------------------------------------------

# 第十四部分：异常处理与安全约束

## 42. 错误分类

  -----------------------------------------------------------------------
  错误                                行为
  ----------------------------------- -----------------------------------
  `scope_mismatch`                    拒绝输入

  `schema_validation_error`           隔离输入

  `unsupported_lead`                  Not Evaluable

  `time_domain_mismatch`              不进行跨域比较

  `incomplete_window`                 Not Evaluable 或按 Profile 受限处理

  `quality_rejected`                  Not Evaluable

  `quality_unknown`                   默认 Not Evaluable

  `missing_primary_rhythm`            Not Evaluable

  `model_indeterminate`               Indeterminate

  `model_conflict`                    Indeterminate

  `uncalibrated_score`                只按明确的 raw-score policy
                                      使用，否则 Indeterminate

  `tool_timeout`                      Failed / Not Evaluable

  `repository_unavailable`            保留 Job，重试

  `duplicate_input`                   幂等忽略

  `late_arrival`                      重新评估

  `profile_missing`                   停止检测

  `ground_truth_leakage`              拒绝处理并记录严重错误
  -----------------------------------------------------------------------

## 43. 不确定性处理

必须保留：

-   模型分数；
-   分数语义；
-   是否校准；
-   输入质量；
-   工具执行状态；
-   多工具冲突；
-   缺失证据；
-   时间定位精度；
-   Detector 限制。

不允许：

-   把未校准分数写成概率；
-   把不确定结果强行二分类；
-   把工具失败解释为阴性；
-   把低质量窗口解释为无 AF；
-   把 Candidate 解释为 Episode；
-   把 Candidate 直接转成 Alert。

## 44. LLM 的边界

V1 Event Detection 不调用 LLM 对每个窗口进行自由判断。

原因：

-   每 5 秒可能出现一个新窗口；
-   逐窗口调用 LLM 会增加成本和延迟；
-   生成式结论不适合作为唯一、确定的窗口级证据；
-   相同输入不一定能保证完全相同输出；
-   难以直接形成稳定的候选阈值和可重复检测指标。

后续 `LLM Judge Gate` 可以接收：

-   Indeterminate Assessment；
-   多模型冲突；
-   质量边界情况；
-   高价值但证据不完整的候选；
-   Rule Engine 指定需要复核的事件。

但 LLM Judge Gate 不得覆盖原始
Observation，也不得把自己的自然语言结论伪装成 EventCandidate
的原始检测分数。

------------------------------------------------------------------------

# 第十五部分：Evaluation 与实验设计

## 45. 评价必须分层

Event Detection 的评价不能只报告窗口级 AUROC。

至少区分：

1.  Window-level Candidate Detection；
2.  Detection Coverage / Abstention；
3.  Candidate False Alarm Burden；
4.  Candidate Latency；
5.  Quality-stratified Performance；
6.  Event-level Detection（由 Event Aggregator 联合评价）。

## 46. Window-level 指标

  指标                   目的
  ---------------------- ------------------------------------
  Sensitivity / Recall   参考 AF 窗口被候选覆盖的比例
  Specificity            参考非 AF 窗口未产生候选的比例
  Precision / PPV        产生的候选中与参考标签匹配的比例
  F1                     Precision 与 Recall 的综合
  AUROC                  分数区分能力
  AUPRC                  类别不平衡下的候选检出能力
  Calibration            仅当输出具有可校准概率语义时报告
  Abstention Rate        Indeterminate / Not Evaluable 比例
  Selective Risk         在不同覆盖率下保留样本的错误风险

### 46.1 不能忽略 Abstention

如果模型只在高质量窗口输出
Candidate，低质量窗口全部拒绝，那么仅报告已评估窗口的 Accuracy
可能高估系统表现。

必须同时报告：

-   总窗口数；
-   已评估窗口数；
-   Not Evaluable 数量；
-   Indeterminate 数量；
-   Candidate 数量；
-   Not Candidate 数量；
-   有效覆盖率；
-   各质量层级下的性能。

## 47. Candidate-level 指标

  指标                              目的
  --------------------------------- ---------------------------------
  False Candidates per Hour         单位监测时长的错误候选数量
  Candidate Density                 候选数量 / 有效监测时长
  Candidate Duration Distribution   候选支持窗口的时长分布
  Candidate Evidence Completeness   候选是否具备完整来源和质量信息
  Duplicate Candidate Rate          重复输入导致的重复候选比例
  Candidate Latency                 证据可用到 Candidate 提交的耗时

Candidate 数量不等于 Episode 数量。

## 48. Event-level 指标

以下指标必须在 Event Aggregator 接入后评价：

-   Episode Sensitivity；
-   Episode Precision；
-   Event-level F1；
-   False Episodes per Hour；
-   Episode Onset Error；
-   Episode Termination Error；
-   Episode Duration Error；
-   AF Burden Error；
-   Episode Fragmentation；
-   Episode Merging Error；
-   Time-to-Detection。

这些指标不能只由 Window-level Event Detection 单独承担。

## 49. Ground Truth Evaluation 隔离

Evaluation Pipeline 可以使用 ReferenceAnnotation：

``` text
Runtime:
ECG -> Observation -> DetectionAssessment -> EventCandidate

Evaluation:
ReferenceAnnotation -------------------+
                                        |
EventCandidate / Assessment -----------+--> Metrics
```

规则：

-   Runtime 不查询 Annotation Store；
-   Evaluation 负责时间区间匹配；
-   窗口级标签通过明确的区间重叠规则生成；
-   重叠阈值和边界容差必须写入 Evaluation Protocol；
-   不同实验必须使用同一匹配规则；
-   不得在看到测试结果后反复调整阈值并继续把该测试集称为独立测试集。

## 50. 数据划分

-   优先按 Patient / Record 级别划分；
-   同一长程 Record 的重叠窗口不能跨训练、验证和测试集合；
-   先划分 Record，再生成重叠窗口；
-   同一记录不同时间段不得因为窗口切分而产生数据泄漏；
-   如数据集患者数量不足以支持标准 Patient-level
    Split，必须如实说明限制；
-   阈值选择只能使用训练 / 验证数据；
-   测试集用于最终锁定后的评价。

## 51. 质量分层评价

至少分别报告：

-   Raw Quality = usable；
-   Raw Quality = usable_with_caution；
-   Processed Quality = usable；
-   Processed Quality = usable_with_caution；
-   Quality Unknown；
-   Incomplete Window；
-   Tool Failure；
-   不同导联（如果后续扩展）；
-   不同记录 / 患者。

不能只在高质量数据上报告总体指标，而不说明系统在真实监测中的拒绝率和覆盖率。

------------------------------------------------------------------------

# 第十六部分：测试与验收

## 52. 单元测试

### 52.1 Scope / Input Validation

-   [ ] Patient ID 匹配；
-   [ ] MonitoringContext ID 匹配；
-   [ ] Record / Stream 匹配；
-   [ ] 导联符合 Profile；
-   [ ] Time Domain 一致；
-   [ ] Event Time 合法；
-   [ ] Availability Time 不晚于 Knowledge Cutoff；
-   [ ] Source Window 可查询；
-   [ ] Schema Version 受支持；
-   [ ] Ground Truth 不可访问。

### 52.2 Quality Gate

-   [ ] `usable` 可以进入检测；
-   [ ] `usable_with_caution` 按 Profile 处理；
-   [ ] `unusable` 输出 Not Evaluable；
-   [ ] `unknown` 不默认视为 usable；
-   [ ] Raw / Processed Quality 分开处理；
-   [ ] 质量拒绝不输出 Not Candidate；
-   [ ] QualityAssessment IDs 保留。

### 52.3 Evidence Decision

-   [ ] AF_suspected 按 Profile 产生候选；
-   [ ] non_AF_or_other 按 Profile 输出 Not Candidate；
-   [ ] indeterminate 不强行二分类；
-   [ ] analysis_unavailable 输出 Not Evaluable；
-   [ ] RR irregularity 单独不能生成 AF Candidate；
-   [ ] HR 单独不能生成 AF Candidate；
-   [ ] 多模型冲突默认 Indeterminate；
-   [ ] 未校准 score 不写成 Probability；
-   [ ] 阈值与 Profile Version 一致。

### 52.4 Candidate Schema

-   [ ] Candidate 有稳定 ID；
-   [ ] Candidate 有 Event Type；
-   [ ] Candidate 有 Window Support Interval；
-   [ ] Candidate 有 Source Window ID；
-   [ ] Candidate 有 Primary Observation ID；
-   [ ] Candidate 有 QualityAssessment ID；
-   [ ] Candidate 有 Detector / Profile Version；
-   [ ] Candidate 有 Score Semantics；
-   [ ] Candidate 有 Uncertainty / Limitations；
-   [ ] Candidate 不包含 Episode onset / termination 的伪精确结论。

### 52.5 Idempotency / Revision

-   [ ] 同一输入重复运行不重复生成 Candidate；
-   [ ] 新 Profile 产生可区分的新结果；
-   [ ] 新 Detector Version 产生可区分的新结果；
-   [ ] Observation 更正触发重新评估；
-   [ ] 旧 Candidate 不被删除；
-   [ ] Supersedes Relation 正确；
-   [ ] Event Aggregator 能识别当前适用的 Candidate Revision。

## 53. 集成测试

### Test 1：正常 AF 候选窗口

输入：

-   完整 SignalWindow；
-   Raw Quality = usable；
-   Processed Quality = usable；
-   RhythmObservation = AF_suspected；
-   所需工具执行成功。

预期：

-   DetectionAssessment = candidate；
-   生成一个 EventCandidate；
-   Candidate 时间等于 Window Support Interval；
-   SourceRefs 完整；
-   Candidate 提交成功后通知 Aggregator。

### Test 2：正常非 AF 窗口

输入：

-   完整 SignalWindow；
-   质量满足要求；
-   RhythmObservation = non_AF_or_other。

预期：

-   DetectionAssessment = not_candidate；
-   不生成 EventCandidate；
-   保留 Assessment；
-   不将结果解释为整段监测期无 AF。

### Test 3：低质量窗口

输入：

-   RhythmObservation 有 AF 候选分数；
-   Raw Quality = unusable。

预期：

-   DetectionAssessment = not_evaluable；
-   不生成常规 AF Candidate；
-   保存质量原因；
-   不把该窗口视为阴性窗口。

### Test 4：RR 不规则但无 Primary AF Evidence

输入：

-   RR irregularity 较明显；
-   RhythmObservation 缺失或为 non_AF_or_other；
-   质量可用。

预期：

-   不仅凭 RR irregularity 生成 AF Candidate；
-   保存 RR Supporting Evidence；
-   根据 Profile 输出 not_evaluable、not_candidate 或 indeterminate；
-   不输出 AF Episode。

### Test 5：多模型冲突

输入：

-   Model A = AF_suspected；
-   Model B = non_AF_or_other；
-   未启用 Ensemble Policy。

预期：

-   DetectionAssessment = indeterminate；
-   不平均模型分数；
-   保存冲突 Observation IDs；
-   不生成 Candidate，除非另有明确配置的决策策略。

### Test 6：重叠窗口连续候选

输入：

``` text
W1 = [0, 10)
W2 = [5, 15)
W3 = [10, 20)
```

三个窗口均满足候选条件。

预期：

-   生成 C1、C2、C3；
-   Candidate 时间范围分别对应各自 Window；
-   不在 Event Detection 中合并；
-   Event Aggregator 接收三个 Candidate。

### Test 7：Gap 分隔候选

输入：

``` text
W1 Candidate
Unknown / Unusable Gap
W2 Candidate
```

预期：

-   W1、W2 Candidate 分别保存；
-   Event Detection 不跨 Gap 合并；
-   Gap 信息可供 Aggregator 使用。

### Test 8：迟到 Observation

输入：

-   已处理 Event Time = 10:30；
-   新 Observation Event Time = 10:10；
-   Availability Time = 10:35。

预期：

-   按 10:10 对应 Window 重新评估；
-   新结果的 Knowledge Time 不早于 10:35；
-   旧 Assessment 保留；
-   新 Candidate / Supersedes Relation 正确；
-   Aggregator 获得更新通知。

### Test 9：重复输入

输入相同 Observation 和相同 Profile 两次。

预期：

-   只产生一份逻辑 DetectionAssessment；
-   只产生一份逻辑 EventCandidate；
-   不重复通知 Aggregator；
-   Checkpoint 正确推进。

### Test 10：As-of

输入：

-   Observation Event Time = 10:00；
-   Availability Time = 10:05；
-   两个 Knowledge Cutoff：10:03、10:06。

预期：

-   10:03 检测结果不包含该 Observation；
-   10:06 可以使用该 Observation；
-   两个结果都保留其 Knowledge Cutoff。

### Test 11：Ground Truth 隔离

输入：

-   Runtime Repository 中存在普通 Observation；
-   Evaluation Store 中存在专家 AF Annotation。

预期：

-   Event Detection 只能访问 Runtime Evidence；
-   不允许通过 ID、文件路径或缓存读取 Annotation；
-   Evaluation Pipeline 可以在检测结束后匹配预测和参考标注。

### Test 12：部分工具失败

输入：

-   QualityAssessment 成功；
-   HR / RR 成功；
-   Rhythm Detector Timeout。

预期：

-   DetectionAssessment = not_evaluable 或 failed；
-   不生成 AF 阴性结论；
-   不影响已成功保存的 HR / RR Observation；
-   保存 Tool Failure Trace。

## 54. IRIDIA-AF End-to-end Replay 验收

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
      v
ECG Processing Pipeline
      |
      +--> SignalWindow
      +--> Raw / Processed Quality
      +--> RPeak / RR / HR
      +--> RhythmObservation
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
Event Aggregator
      |
      v
EventEpisode
      |
      v
Health State Tracker
      |
      v
PatientStateSnapshot
```

验收要求：

-   [ ] 单导联路径与 Profile 一致；
-   [ ] 每个窗口的证据关联正确；
-   [ ] 低质量窗口正确门控；
-   [ ] 候选结果能回溯到 Observation 和 Window；
-   [ ] Candidate 时间语义正确；
-   [ ] 重叠窗口 Candidate 不被误认为多个 Episode；
-   [ ] RR 不规则不会单独产生 AF Candidate；
-   [ ] 迟到 / 更正证据可以重评；
-   [ ] Runtime 不读取 Ground Truth；
-   [ ] 重启后可恢复 Detection Job；
-   [ ] 相同输入和配置产生一致结果；
-   [ ] Candidate 持久化成功后才通知 Aggregator；
-   [ ] 端到端结果可被 Evaluation Pipeline 评价。

------------------------------------------------------------------------

# 第十七部分：V1 实施顺序

## 55. Step 1：固定 Event Detection Contract

先定义：

-   `WindowEvidenceBundle`
-   `DetectionAssessment`
-   `EventCandidate`
-   `EventDetectionProfile`
-   `DetectorOutput`
-   `DetectionDecision`
-   `EventDetectionJob`
-   `EventDetectionCheckpoint`
-   `CandidateAvailableEvent`

先完成类型、字段和 Schema Validation，不急于引入多个模型。

## 56. Step 2：实现 Repository Evidence Reader

完成：

-   按 Window ID 查询证据；
-   按 Scope 查询；
-   按 Change Sequence 读取新证据；
-   As-of 过滤；
-   QualityAssessment 查询；
-   Observation 查询；
-   证据关联和缺失检测。

## 57. Step 3：实现 Quality Gate

完成：

-   Raw Quality；
-   Processed Quality；
-   `usable`；
-   `usable_with_caution`；
-   `unusable`；
-   `unknown`；
-   Incomplete Window；
-   Tool Failure；
-   Lead / Time Domain Validation。

## 58. Step 4：实现最小 AF Decision Policy

V1 先只接入一个 Primary Rhythm Detector：

-   Label-driven Decision；
-   Score-driven Decision（待验证后启用）；
-   Indeterminate；
-   Not Evaluable；
-   Not Candidate；
-   Conflict Handling。

RR / HR 暂时只作为辅助证据，不单独触发 AF Candidate。

## 59. Step 5：实现 DetectionAssessment 和 EventCandidate

完成：

-   Assessment 全状态持久化；
-   Candidate Schema；
-   Candidate ID；
-   Idempotency；
-   Provenance；
-   Supersedes Relation；
-   Repository Commit。

## 60. Step 6：实现 Event Aggregator 接口

完成：

-   Candidate Available Outbox Event；
-   Candidate Query API；
-   当前适用 Candidate Revision 查询；
-   Late Arrival 通知；
-   Profile Version 区分；
-   Evidence Relation。

## 61. Step 7：完成 Evaluation

完成：

-   Window-level Reference Matching；
-   Sensitivity / Specificity / Precision / Recall；
-   Abstention / Coverage；
-   False Candidates per Hour；
-   Candidate Latency；
-   Quality-stratified Evaluation；
-   Patient / Record-level Split。

## 62. Step 8：Replay / Recovery

完成：

-   正常 Replay；
-   乱序输入；
-   重复输入；
-   低质量窗口；
-   多模型冲突；
-   迟到 Observation；
-   Observation 更正；
-   Detector Profile 变更；
-   Stop / Restart；
-   Rebuild；
-   与 uninterrupted Replay 比较。

------------------------------------------------------------------------

# 第十八部分：V1 不做的事情

  -----------------------------------------------------------------------
  暂不实现                            原因
  ----------------------------------- -----------------------------------
  Event Detection 内合并多个          属于 Event Aggregator
  Candidate                           

  Event Detection 内确定 Episode      缺乏跨窗口生命周期依据
  onset / termination                 

  RR irregularity 单独诊断 AF         RR 不规则并非 AF 特异性证据

  HR 阈值直接判断 AF                  HR 不能独立确认 AF

  每个窗口调用 LLM                    成本、延迟和确定性不合适

  复杂多模型 Ensemble                 先建立单一 Primary Detector
                                      Baseline

  自动动态修改阈值                    避免检测策略漂移和结果不可复现

  读取 Patient Ground Truth           防止标签泄漏

  自动生成临床 Alert                  属于 Rule Engine / Alert Workflow

  自动给出治疗建议                    当前数据和安全机制不足

  自动跨 MonitoringContext 合并       身份与时间范围依据不足

  多导联融合                          V1 单导联约束

  其他心律失常 Event Type             V1 先完成 AF 候选链路

  直接计算 AF burden                  属于 Episode / State Aggregation

  直接修改 Patient State              属于 Health State Tracker
  -----------------------------------------------------------------------

------------------------------------------------------------------------

# 第十九部分：待确认事项

  -----------------------------------------------------------------------
  待确认事项              当前建议                确认方式
  ----------------------- ----------------------- -----------------------
  V1 最终使用哪个导联     Lead I 为初始候选       IRIDIA-AF 数据审计

  Primary Rhythm Detector 先选一个可复现工具      单导联 Benchmark

  Label-driven 还是       优先使用规范化 Rhythm   检查 Pipeline 输出
  Score-driven            Label                   

  Candidate Threshold     不预设数值              Validation Set 调参

  Score Calibration       未校准时不报告概率      独立校准实验

  `usable_with_caution`   Profile 配置            Quality-stratified
  是否允许检测                                    Evaluation

  RR 支持规则             只作为 Supporting       对照实验
                          Evidence                

  多模型冲突              默认 Indeterminate      专门冲突测试

  Candidate 时间粒度      Window Support Interval 与 Aggregator 联调

  Sample-level            V1 暂不要求             后续定位工具验证
  Localization                                    

  Candidate ID 规则       Scope + Window +        Repository 联调
                          Profile + Detector +    
                          Input Version           

  DetectionAssessment     建议入库                Repository Schema 修订
  是否入 Evidence Store                           

  Detection Job 粒度      Scope 内按 Window       Replay 性能测试
                          批处理                  

  Event Aggregator Gap    本文档不决定            下一份文档
  Policy                                          

  Candidate 是否触发 LLM  V1 不默认触发           后续 Judge Gate 设计
  Judge Gate                                      
  -----------------------------------------------------------------------

------------------------------------------------------------------------

# 第二十部分：与前后文档的对齐与必要修订

## 63. 对 ECG Processing Pipeline 的对齐

已有 Pipeline 已定义：

-   SignalWindow 输入；
-   Raw / Processed QualityAssessment；
-   R-Peak / RR / HR；
-   Window-level RhythmObservation；
-   AF Candidate Score；
-   Tool Execution Result；
-   Observation Normalization；
-   Provenance。

Event Detection 应直接消费这些结构化输出。

建议 Pipeline 联调时确认：

1.  RhythmObservation 的 `label` 和 `score_semantics` 字段；
2.  是否存在明确的 `analysis_unavailable`；
3.  Observation 与 SignalWindow 的 Source Reference 是否完整；
4.  Raw / Processed QualityAssessment 是否分别保存；
5.  RR 原始值与清理值是否分开；
6.  Observation 是否记录 Availability Time；
7.  工具失败是否保留 Execution Trace；
8.  多模型输出是否有明确的 Detector Identity。

## 64. 对 Data Schema 的对齐

已有 Data Schema 已区分：

-   SignalWindow；
-   QualityAssessment；
-   ECGObservation；
-   EventCandidate；
-   EventEpisode；
-   ReferenceAnnotation。

Event Detection 需要在此基础上明确：

-   DetectionAssessment Schema；
-   Candidate Granularity；
-   Candidate Time Semantics；
-   Candidate Score Semantics；
-   Candidate Provenance；
-   Candidate Revision / Supersedes Relation。

建议将 `DetectionAssessment` 作为新的 Evidence Object Type 加入 Schema
Registry 和 Repository。

## 65. 对 Patient State Schema 的对齐

Patient State Schema 已规定：

-   `af_candidate_count`；
-   EventCandidate 与 EventEpisode 分开；
-   Candidate 不等于完整 AF Episode；
-   Event Summary 主要引用 EventEpisode；
-   Ground Truth 不进入 Runtime。

Event Detection 必须保证：

-   Candidate Count 只统计 Candidate；
-   Episode Count 只统计 Episode；
-   Candidate 不直接更新 AF burden；
-   Candidate 不直接更新 Active Event IDs；
-   Event Aggregator 产生 Episode 后，Health State Tracker
    再更新相应状态。

## 66. 对 State Repository 的对齐

已有 Repository 已定义：

-   Evidence Envelope；
-   Evidence Object；
-   `event_candidate` 类型；
-   Evidence Relation；
-   Change Sequence；
-   Transactional Outbox；
-   EventEpisode Version；
-   Idempotency；
-   As-of Query。

建议补充：

1.  `event_detection_assessment` Evidence Type；
2.  `event_detection_jobs`；
3.  `event_detection_checkpoints`；
4.  `append_detection_assessment()`；
5.  `append_event_candidate()`；
6.  `commit_detection_result()`；
7.  `query_detection_assessments()`；
8.  `query_event_candidates()`。

这些是为了让检测结果可审计、可恢复、可重建，不需要引入新的数据库产品。

## 67. 对 Health State Tracker 的对齐

Health State Tracker 只消费 Event Detection 已经持久化的
EventCandidate。

Tracker 不应：

-   自己运行 AF Detector；
-   自己重新判定 Candidate 是否有效；
-   自己合并 Candidate；
-   自己修订 Episode 边界。

如果 Candidate 被新 Assessment Supersede，Tracker 应通过 Event
Aggregator 更新后的 Event / Candidate
状态投影来反映变化，而不是自行实现检测逻辑。

------------------------------------------------------------------------

# 第二十一部分：最终设计结论

ECG Agent V1 的 Event Detection 采用：

**Repository Evidence → Window Evidence Bundle → Scope / Time / Quality
Validation → Primary Rhythm Assessment + Supporting Evidence → Detection
Decision → DetectionAssessment / EventCandidate → Atomic Repository
Commit → Event Aggregator**

必须遵守以下原则：

1.  Event Detection 是窗口级候选识别模块，不是简单的 AF 分类器。
2.  ECG Processing Pipeline 负责信号处理和窗口级
    RhythmObservation；Event Detection 消费其结构化结果。
3.  V1 只启用 AF Event Type，其他事件类型保留扩展接口。
4.  V1 采用每个 SignalWindow 独立评估的 Candidate Granularity。
5.  10 秒窗口、5 秒步长下的重叠 Candidate 不在本模块合并。
6.  Primary Rhythm Evidence 是 AF Candidate 的主要依据。
7.  RR irregularity 和 HR 只能作为辅助证据，不能单独生成 AF Candidate。
8.  Quality Gate 必须先于候选判断。
9.  `not_candidate`、`indeterminate`、`not_evaluable` 和 `failed`
    必须明确区分。
10. 未校准模型分数不能伪装成概率。
11. 多模型冲突默认进入 Indeterminate，不直接平均分数。
12. EventCandidate 默认保存 Window Support Interval，不伪装成 Episode
    onset / termination。
13. 每个已评估窗口都应有 DetectionAssessment，以支持审计和覆盖率统计。
14. Candidate、Episode 和 Alert 是三个不同层级的对象。
15. Event Aggregator 负责跨窗口关联，Event Lifecycle 负责 Episode
    生命周期。
16. Event Detection 不直接更新 Patient State。
17. Event Detection 不直接触发临床告警。
18. Runtime 不读取 Ground Truth。
19. 所有检测规则、阈值、质量策略和工具版本必须版本化。
20. 迟到和更正证据产生新 Assessment / Candidate
    Revision，不覆盖历史记录。
21. V1 优先完成单一 Primary Detector 的可复现基线，再评估复杂 Ensemble
    或 LLM 复核。

**本模块最终目标：** 将连续 ECG
监测产生的窗口级节律证据转化为可审计、可重放、具有明确时间支持范围和不确定性语义的
EventCandidate，为后续 Event Aggregator 形成可靠的 EventEpisode
提供输入。

------------------------------------------------------------------------

# 参考依据

## A. ECG Agent 项目已有设计

1.  `V1_ECG_Processing_Pipeline_Design.md`
    -   单导联 ECG 处理路径；
    -   10 秒窗口、5 秒步长；
    -   ECGFounder-compatible 预处理；
    -   Raw / Processed QualityAssessment；
    -   R-Peak / RR / HR；
    -   Window-level RhythmObservation / AF Candidate Score；
    -   工具失败、部分成功和不确定性；
    -   Window-level AF 结果不等同于 EventEpisode。
2.  `V1_Data_Schema_and_Adapter_Design.md`
    -   SignalWindow；
    -   QualityAssessment；
    -   ECGObservation；
    -   EventCandidate；
    -   EventEpisode；
    -   ReferenceAnnotation；
    -   Ground Truth 与 Runtime 隔离；
    -   EventCandidate 由 Event Detector 产生，EventEpisode 由 Event
        Aggregator 产生。
3.  `V1_Patient_State_Schema_Design.md`
    -   Patient-level / MonitoringContext-level Scope；
    -   Candidate 与 Episode 分离；
    -   AF Candidate Count；
    -   Event Summary；
    -   Event Time / Availability Time；
    -   Evidence-first 和不确定性显式表达。
4.  `V1_State_Repository_Design.md`
    -   Evidence Envelope；
    -   Append-first；
    -   EventCandidate Evidence；
    -   Evidence Relation；
    -   Change Sequence；
    -   Transactional Outbox；
    -   Idempotency；
    -   EventEpisode Version。
5.  `V1_Health_State_Tracker_Design.md`
    -   Event Detection 与 State Tracker 的职责分离；
    -   Tracker 消费 Candidate / Episode；
    -   Candidate Count 与 Episode Count 分开；
    -   Runtime Ground Truth 隔离；
    -   迟到数据和版本化状态更新。

## B. 设计边界说明

本文档是 ECG Agent V1 的工程设计基线。最终 Lead、Primary Rhythm
Detector、候选阈值、质量门控、Score Calibration 和 Evaluation
匹配规则仍需通过数据审计、验证集实验和 Benchmark Protocol 确定。

本文档不声称某个现有模型已经达到临床 AF
检测性能，也不把模型输出的窗口级候选解释为临床确诊或完整事件。

**文档状态：V1.0 工程设计基线，待与 ECG Processing Pipeline、State
Repository 和 Event Aggregator 联调。**

**下一步建议：** 设计 `V1_Event_Aggregator_Design.md`，明确多个
EventCandidate 如何跨窗口关联为 EventEpisode，以及如何处理
Gap、迟到候选、事件拆分 / 合并和 Episode 边界修订。
