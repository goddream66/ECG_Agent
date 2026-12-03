# ECG Agent V1：统一数据模型与数据接入层设计

**文件名：** `V1_Data_Schema_and_Adapter_Design.md`\
**文档版本：** V1.0\
**日期：** 2026-12-02\
**状态：** V1 工程设计基线\
**上游文档：**\
- `ECG Agent 通用长期纵向监测框架与工程实现方案 V1.0` -
`V1_Use_Case_and_Dataset_Selection.md`

------------------------------------------------------------------------

## 0. 文档目的与核心决策

本文档定义 ECG Agent V1 的统一数据模型（Data
Schema）、数据接入适配层（Data
Adapter）、标准化规则、数据来源追溯和原始信号存储接口。

本模块位于 Data Plane 的入口，是 Streaming / Windowing、Signal
Processing、Patient State & Memory、Proactive Engine、Reactive Engine 和
Evaluation 的共同基础。

### 0.1 核心目标

不同数据集和未来不同设备的数据，在进入 Agent
核心处理链路前，必须转换为稳定、可验证、可追溯的内部数据契约。

本模块解决五个问题：

1.  **接入隔离：** 各数据集的 HDF5、WFDB 或其他文件格式由独立 Adapter
    处理。
2.  **结构统一：** 下游模块不直接依赖某个数据集的原始字段命名。
3.  **时间可追溯：** 能够从 Observation、Event 或 Report
    回溯到原始记录、样本索引和 ECG 波形。
4.  **来源可审计：** 保留数据集版本、文件来源、Adapter
    版本、处理工具版本和数据转换记录。
5.  **标签隔离：** 参考标注（Ground Truth）与 Agent
    运行时数据分离，防止标签泄漏。

### 0.2 V1 核心设计决策

  ----------------------------------------------------------------------------------------------------
  设计项                              V1 决策
  ----------------------------------- ----------------------------------------------------------------
  Schema 技术                         Pydantic v2，核心对象显式定义类型和约束

  数据接入                            Dataset-specific Adapter + Canonical Normalizer

  原始信号                            保留原始文件，结构化数据库只保存引用和元数据

  统一波形接口                        统一元数据、样本轴、导联轴和数据引用，不强行统一采样率或导联数

  波形数组方向                        规范化读取接口采用 `[n_samples, n_leads]`

  样本区间                            统一使用左闭右开区间 `[start, end)`

  时间语义                            同时保留样本索引、记录相对时间和可用时的带时区时间戳

  患者 ID                             内部 ID；来源患者 ID 必须带数据集命名空间

  监测上下文                          每条逻辑监测记录对应独立 `monitoring_context_id`

  文件边界                            物理文件分段不自动等于新的监测上下文或新事件

  Ground Truth                        独立 Annotation Adapter / Evaluation Store，不进入 Agent Runtime

  数据存储                            V1 采用 Raw File Store + SQLite Metadata / State Store
                                      的分离方式

  窗口策略                            Window 长度、步长由 Monitoring Profile 配置，不写入 Adapter 常量
  ----------------------------------------------------------------------------------------------------

### 0.3 不属于本模块的职责

本模块只负责数据读取、结构化、标准化和来源管理，不负责：

-   ECG 滤波、R 峰检测、HR / HRV 计算；
-   AF 分类或其他节律诊断；
-   Event 合并、告警去重和事件生命周期决策；
-   Patient Baseline / Trend 的计算策略；
-   Agent Planner 的工具选择；
-   临床阈值或治疗规则；
-   决定某个 ECG Window 是否触发告警。

这些能力由 Signal Processing、Patient State、Proactive Engine 和 Agent
Core 完成。

------------------------------------------------------------------------

## 1. 在 ECG Agent 总体架构中的位置

### 1.1 模块位置

``` text
External ECG Sources
  |-- IRIDIA-AF (HDF5)
  |-- MIT-BIH AFDB (WFDB)
  |-- MIT-BIH NSRDB (WFDB)
  |-- Noise Holter
  |-- Future Device / API / File
          |
          v
+-------------------------------+
| Dataset / Device Adapter      |
| - Format-specific parsing     |
| - Metadata extraction         |
| - Signal chunk reading        |
| - Source provenance           |
+-------------------------------+
          |
          v
+-------------------------------+
| Canonical Normalizer          |
| - ID namespacing              |
| - Time normalization          |
| - Lead / unit metadata        |
| - Schema validation           |
| - Source-span mapping         |
+-------------------------------+
          |
          +------------------------------+
          |                              |
          v                              v
+----------------------+       +-------------------------+
| Raw Signal Repository|       | Canonical Metadata Store|
| Immutable ECG files |       | Records / Streams / IDs |
+----------------------+       +-------------------------+
          |                              |
          +---------------+--------------+
                          |
                          v
                Streaming / Windowing
                          |
                          v
                Signal Processing
                          |
                          v
             Observation / State / Event
```

Ground Truth 采用独立旁路：

``` text
Dataset Annotation Files
          |
          v
Annotation Adapter
          |
          v
Reference Annotation Store
          |
          v
Evaluation / Benchmark ONLY
```

### 1.2 设计原则

-   Agent Runtime 只读取原始波形及运行时产生的结构化结果。
-   Evaluation 可以读取参考标注，但参考标注不能进入正常 Agent
    的上下文、工具参数或患者状态。
-   Adapter 只理解数据格式和元数据，不包含临床判断逻辑。
-   Normalizer 统一数据契约，不擅自修补缺失信息。
-   原始数据不可变；任何预处理结果都作为新的派生资产保存，并记录转换来源。
-   下游模块只依赖 Canonical Schema，不直接 import 某个 Dataset
    Adapter。

------------------------------------------------------------------------

## 2. 核心实体与数据关系

### 2.1 实体总览

V1 定义以下核心实体：

  -----------------------------------------------------------------------------------------------------
  实体                    含义                                 创建方            主要消费者
  ----------------------- ------------------------------------ ----------------- ----------------------
  `DatasetSource`         数据集来源及版本信息                 Dataset Registry  Ingestion、Audit
                                                               / Adapter         

  `IngestionRun`          一次数据导入执行记录                 Ingestion         Audit、Recovery
                                                               Pipeline          

  `PatientRef`            数据集内的匿名患者身份映射           Normalizer        Patient State、Memory

  `MonitoringContext`     一次逻辑监测记录或 Holter 监测上下文 Adapter /         Streaming、Tracker
                                                               Normalizer        

  `ECGRecord`             一条逻辑 ECG 记录                    Adapter /         Signal Repository
                                                               Normalizer        

  `SourceAsset`           原始物理文件或数据资产               Adapter           Raw Signal Repository

  `ECGStream`             一组同步导联构成的连续 ECG 数据流    Adapter /         Streaming
                                                               Normalizer        

  `SignalChunk`           Adapter 顺序读取的原始信号片段       Adapter           Ingestion / Replay

  `SignalWindow`          Window Processor 生成的标准分析窗口  Window Processor  QC、Signal Processing

  `QualityAssessment`     某个信号范围在某处理阶段的质量评估   Quality Tool      Signal
                                                                                 Processing、Verifier

  `ECGObservation`        由专业工具产生的结构化观察结果       Signal Tool /     Tracker、Agent
                                                               Model Adapter     

  `ReferenceAnnotation`   数据集专家标注或参考标签             Annotation        Evaluation Only
                                                               Adapter           

  `EventCandidate`        检测器产生的候选事件                 Event Detector    Proactive Engine

  `EventEpisode`          跨窗口聚合后的事件实例               Event Aggregator  Patient State、Agent

  `DataProvenance`        数据对象的来源与处理链               Adapter / Tool    Verifier、Audit
  -----------------------------------------------------------------------------------------------------

### 2.2 实体关系

``` text
DatasetSource
    |
    +---- IngestionRun
    |
    +---- SourceAsset(s)
                |
                v
PatientRef
    |
    +---- MonitoringContext(s)
                |
                +---- ECGRecord(s)
                |       |
                |       +---- ECGStream(s)
                |                |
                |                +---- SignalChunk(s)
                |                |
                |                +---- SignalWindow(s)
                |                         |
                |                         +---- QualityAssessment(s)
                |                         |
                |                         +---- ECGObservation(s)
                |
                +---- EventEpisode(s)
                         |
                         +---- Evidence References

ReferenceAnnotation Store (isolated)
    |
    +---- ReferenceAnnotation(s)
             |
             +---- references SourceAsset / ECGRecord / sample interval
```

### 2.3 重要关系约束

1.  一个 `PatientRef` 可以关联多个 `MonitoringContext`。
2.  一个 `MonitoringContext` 表示一次逻辑监测，不等于某个物理文件。
3.  一个逻辑 `ECGRecord` 可以由多个 `SourceAsset` 组成，例如 IRIDIA-AF
    的 24 小时文件分段。
4.  一个 `ECGStream` 表示一组同步采集的导联；多导联 ECG
    不应被拆成互不相关的患者记录。
5.  一个 `SignalWindow` 可以跨越物理文件边界，因此需要支持多个
    `SourceSpan`。
6.  一个 `ECGObservation`
    必须能回溯到产生它的窗口、样本区间或原始数据引用。
7.  `ReferenceAnnotation` 与 `ECGObservation` 是不同实体，不能混用。
8.  `EventCandidate`、`EventEpisode` 和 `Alert`
    不应合并为一个对象；本模块只定义其基础引用契约，具体生命周期在
    Proactive Engine 中设计。

------------------------------------------------------------------------

## 3. 身份标识与命名空间

### 3.1 为什么不能直接使用原始 patient_id

不同数据集可能使用相同的患者编号。例如 AFDB 的记录编号与 IRIDIA-AF
的匿名患者编号没有跨数据集身份对应关系。

因此，不能直接把原始数据集中的 `patient_id`
当作全系统唯一患者身份，也不能仅凭姓名、年龄或其他弱信息自动合并患者。

### 3.2 V1 ID 规则

建议使用内部稳定 ID，并保留来源 ID：

  字段                      说明                    示例
  ------------------------- ----------------------- --------------------
  `patient_id`              ECG Agent 内部患者 ID   UUID
  `source_patient_id`       原始数据集患者 ID       数据集原始编号
  `source_namespace`        数据集命名空间          `iridia_af_v1_0_1`
  `monitoring_context_id`   一次逻辑监测上下文 ID   UUID
  `record_id`               内部逻辑 ECG 记录 ID    UUID
  `source_record_id`        数据集原始记录 ID       原始 record name
  `source_asset_id`         原始文件资产 ID         UUID
  `stream_id`               连续信号流 ID           UUID
  `window_id`               标准分析窗口 ID         UUID 或可复现 ID
  `observation_id`          结构化观察结果 ID       UUID
  `event_id`                聚合事件 ID             UUID

`patient_id`
的生成应具备幂等性：同一数据集版本中同一来源患者重复导入时，应映射到同一个内部患者
ID。可以使用 UUID5 或等价的确定性命名空间机制。

### 3.3 跨数据集患者合并

V1 不进行跨数据集患者身份匹配。

例如： - IRIDIA-AF 的 `patient_001`； - AFDB 的 `record_04015`； - NSRDB
的 `16265`；

它们属于不同来源命名空间，不能因为编号相同或相似而合并。

未来真实临床部署中，如需将多个设备或医疗系统的数据关联到同一患者，应通过经过授权、验证的
Patient Identity Mapping 完成，而不是由 Adapter 推断。

------------------------------------------------------------------------

## 4. 时间与样本索引规范

时间语义是长期 ECG Agent
最容易出现隐蔽错误的部分之一。所有窗口、观察和事件必须能够回到原始样本位置。

### 4.1 必须区分的时间字段

  字段                                    含义
  --------------------------------------- --------------------------------------------
  `record_start_time`                     原始记录开始时间；可能不存在或经过时间偏移
  `sample_start` / `sample_end`           原始或逻辑流中的样本区间
  `offset_start_s` / `offset_end_s`       相对记录起点的时间偏移
  `event_time_start` / `event_time_end`   生理事件发生的时间范围
  `acquisition_time`                      设备实际采集时间
  `ingestion_time`                        数据进入 Agent 系统的时间
  `availability_time`                     数据对某次决策变为可用的时间
  `processing_time`                       工具或算法处理时间
  `created_at`                            系统对象创建时间

不能用 `ingestion_time` 代替生理事件发生时间，也不能用 Agent
处理完成时间代替 ECG 采集时间。

### 4.2 时间语义枚举

每条记录必须声明时间语义：

-   `absolute`：可信的绝对时间，包含时区或明确 UTC 语义；
-   `shifted`：数据集对日期/时间做过偏移，但记录内部顺序和相对间隔可用；
-   `relative`：只有相对记录起点的时间；
-   `unknown`：时间来源或语义无法确认。

IRIDIA-AF 的时间偏移应按 `shifted`
处理。保留数据提供的时间值和记录顺序，但不能把它解释成患者真实日历日期。

### 4.3 样本索引约定

统一采用左闭右开区间：

``` text
sample_start <= sample_index < sample_end
```

例如 `[1000, 3000)` 表示 2,000 个样本。

优点： - `sample_count = sample_end - sample_start`； -
相邻窗口可以无歧义地首尾相接； - Python slicing 可以直接使用； -
文件边界和窗口边界更容易验证。

### 4.4 从样本索引换算相对时间

若采样率恒定为 (f_s)，则：

\[ t\_{`\mathrm{offset}`{=tex}} =
`\frac{\mathrm{sample\_index}}{f_s}`{=tex} \]

窗口的相对时间范围为：

\[ t\_{`\mathrm{start}`{=tex}} = `\frac{s_{\mathrm{start}}}{f_s}`{=tex},
`\qquad`{=tex} t\_{`\mathrm{end}`{=tex}} =
`\frac{s_{\mathrm{end}}}{f_s}`{=tex} \]

当存在采样率变化、丢样或时间戳不连续时，不能简单使用单一公式跨越整个记录；必须拆分为不同连续
Segment 或明确记录 Gap。

### 4.5 跨文件边界

物理文件边界不应自动创建新 `MonitoringContext`、新 `ECGStream` 或新
`EventEpisode`。

建议： - 为连续的逻辑记录维护统一的 `stream_id`； - 每个物理文件保留独立
`source_asset_id`； - 通过 `SourceSpan`
记录窗口中每一段样本来自哪个物理文件； -
如果相邻文件的样本连续且元数据一致，允许 Window Processor
跨文件生成窗口； - 如果样本缺失或时间不连续，显式创建
Gap，不允许静默拼接。

------------------------------------------------------------------------

## 5. 原始数据与标准信号对象

### 5.1 DatasetSource

描述数据集本身，不存储波形：

``` json
{
  "dataset_id": "iridia_af",
  "dataset_name": "IRIDIA-AF",
  "dataset_version": "1.0.1",
  "source_url": "https://zenodo.org/records/8405941",
  "license": "recorded_from_dataset_metadata",
  "adapter_name": "iridia_af_adapter",
  "adapter_version": "0.1.0",
  "schema_version": "1.0"
}
```

许可字段必须从数据集实际许可信息中读取，不应由 Adapter 猜测或默认填充。

### 5.2 SourceAsset

表示一个原始物理文件或可定位的数据资产。

核心字段： - `source_asset_id` - `dataset_id` - `dataset_version` -
`source_file_name` - `source_relative_path` - `file_format` -
`file_size_bytes` - `checksum` - `storage_uri` - `source_record_id` -
`created_at`

原始文件应视为不可变资产。若文件重新下载或内容发生变化，应生成新的
checksum 和资产版本，不覆盖旧的审计记录。

### 5.3 PatientRef

``` json
{
  "patient_id": "internal-stable-id",
  "source_namespace": "iridia_af_v1_0_1",
  "source_patient_id": "source-subject-id",
  "identity_scope": "dataset_local",
  "created_at": "2026-12-02T09:00:00Z",
  "schema_version": "1.0"
}
```

`source_patient_id` 是来源系统中的匿名 ID，不代表真实身份。V1
不收集或推断真实身份信息。

### 5.4 MonitoringContext

表示一次逻辑监测任务或一次 Holter 记录：

``` json
{
  "monitoring_context_id": "monitoring-context-id",
  "patient_id": "internal-stable-id",
  "context_type": "long_term_holter",
  "source_namespace": "iridia_af_v1_0_1",
  "source_record_id": "source-record-id",
  "record_start_time": null,
  "time_semantics": "shifted",
  "expected_duration_s": null,
  "status": "completed",
  "schema_version": "1.0"
}
```

`expected_duration_s`
可以为空；不能根据文件数量推断未被数据源确认的精确持续时间。

### 5.5 ECGRecord

表示一条逻辑 ECG 记录，可能对应多个物理文件。

核心字段：

  字段                               类型 / 说明
  ---------------------------------- --------------------------------
  `record_id`                        内部逻辑记录 ID
  `patient_id`                       内部患者 ID
  `monitoring_context_id`            所属监测上下文
  `dataset_id` / `dataset_version`   数据集来源
  `source_record_id`                 原始记录编号
  `source_asset_ids`                 组成记录的物理文件 ID
  `sampling_rate_hz`                 采样率；变化时需拆分 Segment
  `lead_names`                       原始导联名称
  `n_leads`                          导联数
  `sample_count`                     逻辑记录样本数；未知时允许为空
  `signal_unit`                      信号物理单位或 `unknown`
  `time_semantics`                   时间语义
  `record_start_time`                可用时记录起始时间
  `source_metadata`                  原始数据集元数据
  `provenance`                       来源和适配信息

### 5.6 ECGStream

表示一个连续采集流。对于同步双导联 ECG，通常是一个包含两个导联通道的
Stream，而不是两个独立患者流。

核心字段： - `stream_id` - `record_id` - `patient_id` - `lead_names` -
`sampling_rate_hz` - `signal_unit` - `stream_start_sample` -
`stream_end_sample`（可为空） - `continuity_status` - `schema_version`

如果采样率、导联配置或时间连续性发生变化，应创建新的 Segment 或
Stream，并保留与原记录的关联。

### 5.7 SourceSpan

`SourceSpan` 用于描述一段逻辑样本来自哪个物理文件：

``` json
{
  "source_asset_id": "asset-001",
  "source_sample_start": 850000,
  "source_sample_end": 852000,
  "stream_sample_start": 1720000,
  "stream_sample_end": 1722000
}
```

一个 `SignalWindow` 可以关联一个或多个
`SourceSpan`。这使跨文件窗口仍能追溯到原始文件和样本位置。

### 5.8 SignalChunk

`SignalChunk` 是 Adapter 读取层的标准输出，尚未应用窗口策略。

核心字段： - `chunk_id` - `record_id` - `stream_id` - `source_spans` -
`stream_sample_start` - `stream_sample_end` - `sampling_rate_hz` -
`lead_names` - `signal_unit` - `payload_ref` 或短生命周期内存数组 -
`payload_shape` - `payload_dtype` - `ingestion_run_id` - `provenance`

SignalChunk 允许按块读取大文件，避免把整段 19--95 小时 ECG
一次性载入内存。

### 5.9 SignalWindow

SignalWindow 由 Window Processor 创建，而不是由 Dataset Adapter 创建。

``` json
{
  "window_id": "window-unique-id",
  "patient_id": "internal-stable-id",
  "monitoring_context_id": "monitoring-context-id",
  "record_id": "record-id",
  "stream_id": "stream-id",
  "window_index": 123,
  "sample_start": 246000,
  "sample_end": 248000,
  "offset_start_s": 1230.0,
  "offset_end_s": 1240.0,
  "window_start_time": null,
  "window_end_time": null,
  "time_semantics": "shifted",
  "sampling_rate_hz": 200,
  "lead_names": ["Lead I", "Lead II"],
  "n_leads": 2,
  "signal_unit": "source_defined",
  "payload_ref": "raw-signal://record-id/window-123",
  "payload_shape": [2000, 2],
  "payload_dtype": "float32",
  "source_spans": [],
  "window_profile_id": "profile-id",
  "window_profile_version": "1.0",
  "schema_version": "1.0"
}
```

说明： - `payload_shape` 规范为 `[n_samples, n_leads]`； -
波形大数组不直接嵌入 JSON 或数据库记录； - `sample_start` / `sample_end`
是逻辑 Stream 样本索引； - `source_spans` 负责映射回物理文件； -
`window_profile_id` 用于复现实验； - `window_start_time` /
`window_end_time` 仅在时间语义允许时填写； - `signal_unit`
必须明确，未知单位不得伪装成 mV。

------------------------------------------------------------------------

## 6. 单位、导联与波形标准化

### 6.1 导联信息

必须保留原始导联名称及顺序，例如： - `Lead I` - `Lead II` - `V1`--`V6` -
`I`, `II`, `III`, `aVR`, `aVL`, `aVF`

不允许： - 将双导联 ECG 补齐或伪装成 12 导联； -
将未知导联自动映射成标准导联； - 丢弃原始导联顺序； -
把不同导联的信号在没有定义的情况下混合。

如某工具要求特定导联，应由 Tool Adapter 检查兼容性并明确拒绝不适用输入。

### 6.2 单位与 ADC 校准

不同数据源可能提供数字采样值、物理量或不同单位。

V1 要求： - 保留原始数据表示和来源单位； - 如数据集提供 ADC
gain、baseline、digital resolution 等校准信息，必须保存； -
只有在单位和校准信息足够明确时才进行物理单位转换； - 转换后记录
`source_unit`、`target_unit`、转换参数和转换版本； - 单位未知时标记
`unknown`，不允许假设为 mV 或 µV； -
对单位敏感的工具必须拒绝或显式降级处理未知单位输入。

本模块不强制所有数据在存储时统一转换为同一个单位。统一单位转换策略由后续
Signal Processing 设计确定。

### 6.3 采样率

-   原始 `sampling_rate_hz` 必须保留；
-   不同数据集可以保留不同采样率；
-   Adapter 不负责静默重采样；
-   如某个模型或工具要求固定采样率，由独立预处理步骤执行；
-   预处理结果必须生成新的派生信号资产，并记录重采样前后采样率、算法和版本。

------------------------------------------------------------------------

## 7. 质量评估与结构化 Observation

### 7.1 QualityAssessment

质量评估必须是独立对象，不能只在 SignalWindow 上写一个可被覆盖的
`quality_status`。

``` json
{
  "quality_assessment_id": "quality-001",
  "target_type": "signal_window",
  "target_id": "window-unique-id",
  "assessment_stage": "raw_signal",
  "quality_status": "usable_with_caution",
  "issues": ["motion_artifact"],
  "usable_intervals": [
    {"sample_start": 0, "sample_end": 1600}
  ],
  "analysis_allowed": true,
  "tool_name": "ecg_quality_assessor",
  "tool_version": "0.1.0",
  "created_at": "2026-12-02T09:00:00Z",
  "provenance": {}
}
```

建议的通用质量状态： - `usable` - `usable_with_caution` - `unusable` -
`unknown`

这些是数据可分析性状态，不代表临床严重程度。

同一窗口可有多个质量评估，例如： - 原始信号质量； - 预处理后质量； -
模型输入质量。

不能用后续某个阶段的质量评估覆盖原始信号质量。

### 7.2 ECGObservation

Observation 表示专业工具已经计算或识别出的结构化结果，不是原始
ECG，也不是 Agent 的自然语言结论。

公共字段建议：

  -----------------------------------------------------------------------
  字段                                说明
  ----------------------------------- -----------------------------------
  `observation_id`                    唯一 ID

  `patient_id`                        患者 ID

  `monitoring_context_id`             监测上下文

  `record_id` / `stream_id`           数据流来源

  `observation_type`                  measurement / rhythm / morphology /
                                      model_output

  `code`                              结构化指标或类别名称

  `value`                             数值、类别或结构化结果

  `unit`                              单位；类别型结果可为空

  `event_time_start` /                观察对应的生理时间范围
  `event_time_end`                    

  `availability_time`                 该结果可供后续决策使用的时间

  `source_window_ids`                 来源窗口

  `source_spans`                      精确原始样本来源

  `quality_assessment_ids`            相关质量评估

  `tool_name` / `tool_version`        产生结果的工具及版本

  `model_name` / `model_version`      模型输出时记录

  `uncertainty`                       工具提供时记录，不自行伪造

  `provenance`                        来源链

  `schema_version`                    Schema 版本
  -----------------------------------------------------------------------

### 7.3 Observation 类型建议

V1 至少区分：

1.  `MeasurementObservation`：HR、RR interval、PR、QRS、QT/QTc
    等数值测量；
2.  `RhythmObservation`：节律类别、置信信息和对应时间区间；
3.  `QualityObservation`：信号质量结果；
4.  `MorphologyObservation`：波形形态相关结果；
5.  `ModelObservation`：ECG-FM、ECG-R1 或其他模型的输出。

不同类型可以共享公共字段，但应保留类型专属
Schema，避免把所有结果塞入一个无约束 JSON 字段。

### 7.4 工具输出与 Agent 结论分离

例如： - `RhythmObservation`：某工具输出 `AF` 候选及时间范围； -
`EventEpisode`：Event Aggregator 根据多个候选观察形成的事件； -
`AgentReport`：Agent 基于事件、历史状态和工具证据生成的报告。

这三者不能混为一谈。工具输出不是临床诊断，Agent
报告也不能覆盖原始工具输出。

------------------------------------------------------------------------

## 8. Ground Truth Annotation 隔离设计

### 8.1 为什么需要独立 Annotation Store

IRIDIA-AF、AFDB 等数据集可能提供专家节律标注或 AF
事件起止时间。这些信息是 Benchmark 的评价依据，但如果 Agent
在运行过程中直接读取这些标签，再评价 Agent
是否检测到事件，就会发生标签泄漏。

### 8.2 ReferenceAnnotation

``` json
{
  "annotation_id": "annotation-001",
  "dataset_id": "iridia_af",
  "dataset_version": "1.0.1",
  "source_record_id": "source-record-id",
  "annotation_type": "rhythm_episode",
  "label": "AF",
  "sample_start": 120000,
  "sample_end": 180000,
  "offset_start_s": 600.0,
  "offset_end_s": 900.0,
  "annotation_source": "dataset_reference_annotation",
  "verification_status": "expert_reviewed",
  "annotation_version": "source-defined",
  "schema_version": "1.0"
}
```

上例仅说明字段结构，具体标注字段、标签命名和时间精度必须以数据集真实文件为准。

### 8.3 严格隔离规则

-   Annotation Adapter 与普通 Dataset Adapter 分开；
-   Reference Annotation 存储在 Evaluation / Ground Truth 命名空间；
-   Agent Runtime 的 Repository 和 Tool Registry 不注册 Ground Truth
    查询工具；
-   Agent Prompt、Patient State、Observation Store 不写入参考标签；
-   Benchmark 评价代码可以将预测结果与 Reference Annotation 匹配；
-   若使用专家标注直接触发 Agent 任务来测试报告生成，必须标记为
    Oracle-triggered Test，不能与端到端检测成绩混报。

------------------------------------------------------------------------

## 9. Data Adapter 接口设计

### 9.1 Adapter 职责

Dataset Adapter 负责： - 识别数据集和文件格式； - 读取原始波形； -
读取采样率、导联名称、单位和记录长度； - 读取来源患者 ID、记录 ID 和文件
ID； - 解析物理文件与逻辑记录之间的关系； - 提取原始时间信息及其语义； -
生成标准化 `SourceAsset`、`ECGRecord` 元数据和 `SignalChunk`； -
记录文件校验和、Adapter 版本和导入批次。

Dataset Adapter 不负责： - 选择 ECG Window 长度； -
滤波、重采样或信号增强； - AF 检测、节律分类或临床风险判断； -
生成告警； - 创建 Agent Task； - 将 Ground Truth 作为运行时特征。

### 9.2 统一 Adapter Protocol

建议定义类似以下接口：

``` python
class DatasetAdapter(Protocol):
    def describe_source(self, source_uri: str) -> DatasetDescriptor:
        ...

    def list_records(self) -> Iterable[SourceRecordDescriptor]:
        ...

    def read_record_metadata(
        self, source_record_id: str
    ) -> SourceRecordMetadata:
        ...

    def iter_signal_chunks(
        self,
        source_record_id: str,
        chunk_samples: int,
    ) -> Iterator[SignalChunk]:
        ...

    def validate_record(
        self, source_record_id: str
    ) -> ValidationReport:
        ...
```

Annotation Adapter 使用独立接口：

``` python
class AnnotationAdapter(Protocol):
    def iter_reference_annotations(
        self,
        source_record_id: str,
    ) -> Iterator[ReferenceAnnotation]:
        ...
```

接口是工程设计示意，最终以项目 Pydantic Schema 和 Python 类型实现为准。

### 9.3 V1 Adapter 清单

  -----------------------------------------------------------------------------
  Adapter                 输入格式          负责数据集        优先级
  ----------------------- ----------------- ----------------- -----------------
  `IRIDIAAFAdapter`       HDF5              IRIDIA-AF         P0
                          及数据集元数据                      

  `WFDBAdapter`           WFDB record /     AFDB、NSRDB       P0
                          header /                            
                          annotation files                    

  `NoiseHolterAdapter`    Noise Holter      Noise Holter      P1
                          实际发布格式                        

  `LTSTDBAdapter`         WFDB              LTSTDB            P2，后续扩展

  `DeviceStreamAdapter`   设备 SDK / API /  未来真实设备      V1 不实现
                          WebSocket                           
  -----------------------------------------------------------------------------

优先级说明： - P0：完成 V1 核心数据链路必须实现； -
P1：完成质量专项评价时实现； - P2：后续新增 ST 事件类型时实现。

Noise Holter
的实际文件组织必须先检查数据集发布内容，再确定读取实现，不应仅凭数据集名称假设其一定采用某种文件格式。

### 9.4 多文件逻辑记录处理

以 IRIDIA-AF 为例，逻辑 Holter 记录可能由多个 24 小时文件构成。

Adapter 应输出： - 一个逻辑 `record_id`； - 一个或多个
`source_asset_id`； - 一个连续或分段的 `stream_id`； -
每个物理文件在逻辑 Stream 中的样本起止位置； -
文件之间是否连续的验证结果。

不能简单地把每个 24
小时文件当作独立患者，也不能默认所有文件之间完全连续。应依据记录元数据和样本索引验证。

------------------------------------------------------------------------

## 10. Canonical Normalization 与验证

### 10.1 标准化流程

``` text
Source Files
    |
    v
Adapter: Parse Source Format
    |
    v
Source Record Metadata + Signal Chunks
    |
    v
Structural Validation
    |
    v
Canonical Normalizer
    |-- Namespace IDs
    |-- Normalize Time Semantics
    |-- Preserve Lead / Unit Metadata
    |-- Map Source Spans
    |-- Attach Provenance
    |
    v
Canonical ECGRecord / ECGStream / SignalChunk
    |
    v
Raw Signal Repository + Metadata Repository
```

### 10.2 必须执行的验证

**文件级** - 文件是否存在且可读取； - 文件大小是否合理； - checksum
是否一致； - 格式是否受支持； - 文件是否与数据集清单匹配。

**记录级** - 患者 ID 和记录 ID 是否存在； - 采样率是否有效； -
导联数与导联名称数量是否一致； - 样本数是否与文件元数据一致； - 单位和
ADC 校准信息是否明确； - 时间信息是否符合声明的时间语义； -
组成逻辑记录的文件是否存在缺失或重叠。

**Chunk / Window 级** - 数组维度是否符合 `[n_samples, n_leads]`； -
样本索引是否单调； - 是否存在重复、缺失、乱序或越界； -
时间偏移是否与采样率相符； - 来源样本区间是否可以回溯到原始文件； -
窗口是否跨越 Gap； - 导联和采样率是否在窗口内保持一致。

### 10.3 错误处理

建议定义明确错误类型：

-   `UnsupportedFormatError`
-   `SourceFileNotFoundError`
-   `CorruptSourceFileError`
-   `MissingMetadataError`
-   `InvalidSignalShapeError`
-   `UnknownSamplingRateError`
-   `UnknownUnitError`
-   `LeadMetadataMismatchError`
-   `TimestampInconsistencyError`
-   `SampleIndexDiscontinuityError`
-   `AnnotationFormatError`

错误不能统一吞掉后继续运行。对于无法安全解释的单位、采样率或时间语义，应阻止相关处理步骤并产生可审计错误。

### 10.4 缺失数据处理原则

-   不允许静默补零；
-   不允许将缺失样本解释为正常 ECG；
-   不允许跨越未知长度 Gap 直接拼接波形；
-   不允许为了满足模型输入长度而无记录地裁剪或填充；
-   如下游工具要求填充或重采样，必须显式创建 Preprocessing Artifact
    并保留原始数据引用。

------------------------------------------------------------------------

## 11. 原始信号存储与元数据存储

### 11.1 存储分层

  --------------------------------------------------------------------------
  数据                    V1 存储位置             原因
  ----------------------- ----------------------- --------------------------
  原始 ECG 文件           本地文件系统 /          文件较大，保持原始格式
                          研究数据目录            

  规范化波形派生文件      文件存储                避免大数组进入关系数据库

  Dataset / Record 元数据 SQLite                  可查询、可审计

  SignalWindow 元数据     SQLite                  支持时间范围和患者检索

  Observation /           SQLite                  结构化查询
  QualityAssessment                               

  Event / State / Task    SQLite                  与现有 V1 Repository
                                                  设计一致

  Ground Truth Annotation 独立 Evaluation Store / 与 Runtime 隔离
                          SQLite 表               

  Agent Trace             SQLite / JSONL          可追溯工具调用和执行过程
  --------------------------------------------------------------------------

V1 使用 SQLite 是为了降低工程复杂度。未来更换 PostgreSQL 时，应通过
Repository Interface 完成，不应让业务逻辑直接依赖 SQL 查询。

### 11.2 RawSignalRepository 接口

``` python
class RawSignalRepository(Protocol):
    def register_asset(self, asset: SourceAsset) -> str:
        ...

    def get_asset(self, source_asset_id: str) -> SourceAsset:
        ...

    def read_samples(
        self,
        source_asset_id: str,
        sample_start: int,
        sample_end: int,
        leads: list[str] | None = None,
    ) -> SignalArray:
        ...

    def verify_checksum(self, source_asset_id: str) -> bool:
        ...
```

### 11.3 MetadataRepository 接口

``` python
class MetadataRepository(Protocol):
    def upsert_patient(self, patient: PatientRef) -> None:
        ...

    def upsert_monitoring_context(
        self, context: MonitoringContext
    ) -> None:
        ...

    def upsert_record(self, record: ECGRecord) -> None:
        ...

    def get_record(self, record_id: str) -> ECGRecord:
        ...

    def list_patient_records(
        self, patient_id: str
    ) -> list[ECGRecord]:
        ...
```

接口示意，不要求 V1 一开始就实现复杂分布式存储。

------------------------------------------------------------------------

## 12. 幂等性、版本和数据追溯

### 12.1 幂等导入

同一数据集文件可能被重复导入。系统应避免重复创建患者、记录、窗口和观察结果。

建议幂等键： -
SourceAsset：`dataset_id + dataset_version + relative_path + checksum`； -
PatientRef：`dataset_namespace + source_patient_id`； -
ECGRecord：`dataset_namespace + source_record_id`； -
SignalWindow：`stream_id + window_profile_version + sample_start + sample_end`； -
IngestionRun：独立运行 ID，并保存处理状态。

如果源文件 checksum
变化，不应覆盖旧数据；应记录新资产版本并明确是否需要重新处理派生对象。

### 12.2 Schema 版本

每个持久化核心对象都应包含： - `schema_version` - `created_at` -
`updated_at`（适用时） - `provenance`

Schema 升级应通过显式 Migration 完成。不能在读取历史 JSON
时静默改变字段含义。

### 12.3 DataProvenance

所有派生对象至少应能回答：

-   来自哪个数据集和版本？
-   来自哪条原始记录？
-   来自哪个文件和样本范围？
-   经过哪个 Adapter 和版本？
-   经过哪些预处理步骤？
-   由哪个工具或模型产生？
-   使用了哪个配置或 Profile 版本？
-   在什么时间完成处理？
-   是否经过质量门控？

建议统一 `provenance` 结构，而不是每个模块自行定义完全不同的来源字段。

------------------------------------------------------------------------

## 13. 推荐代码目录

建议在 VitalAgent 风格的模块拆分基础上，建立独立的数据层：

``` text
ecg_agent/
├── data/
│   ├── schemas/
│   │   ├── common.py
│   │   ├── identifiers.py
│   │   ├── temporal.py
│   │   ├── source.py
│   │   ├── patient.py
│   │   ├── record.py
│   │   ├── signal.py
│   │   ├── observation.py
│   │   ├── annotation.py
│   │   ├── event.py
│   │   └── provenance.py
│   │
│   ├── adapters/
│   │   ├── base.py
│   │   ├── iridia_af.py
│   │   ├── wfdb.py
│   │   └── noise_holter.py
│   │
│   ├── normalization/
│   │   ├── normalizer.py
│   │   ├── time_normalizer.py
│   │   ├── identity_mapper.py
│   │   └── source_span_mapper.py
│   │
│   ├── ingestion/
│   │   ├── pipeline.py
│   │   ├── validator.py
│   │   ├── manifest.py
│   │   └── run_store.py
│   │
│   └── storage/
│       ├── raw_signal_repository.py
│       ├── metadata_repository.py
│       └── sqlite/
│
├── streaming/
│   ├── window_processor.py
│   └── replay.py
│
└── evaluation/
    ├── annotations/
    │   ├── base.py
    │   ├── iridia_af_annotations.py
    │   └── wfdb_annotations.py
    └── ground_truth_store.py
```

目录可以随实现微调，但必须保持以下边界： - `data/adapters`
不包含信号分析和 Agent 逻辑； - `data/schemas` 不依赖具体数据集； -
`evaluation/annotations` 不被 Runtime 导入； -
`streaming/window_processor.py` 负责窗口化，不塞入 Dataset Adapter。

------------------------------------------------------------------------

## 14. V1 实施优先级

### P0：必须先完成

1.  Pydantic 核心 Schema；
2.  `PatientRef`、`MonitoringContext`、`ECGRecord`、`ECGStream`；
3.  `SourceAsset`、`SourceSpan`；
4.  `SignalChunk`；
5.  `SignalWindow`；
6.  `DataProvenance`；
7.  `IRIDIAAFAdapter`；
8.  `WFDBAdapter`（AFDB / NSRDB）；
9.  `CanonicalNormalizer`；
10. `RawSignalRepository` 和最小 `MetadataRepository`；
11. 数据完整性与幂等导入测试。

### P1：V1 质量专项评价需要

1.  `QualityAssessment` Schema；
2.  `NoiseHolterAdapter`；
3.  `ReferenceAnnotation` Schema；
4.  Annotation Adapter 与 Evaluation Store 隔离；
5.  质量标签读取和评估数据导出。

### P2：后续扩展

1.  LTSTDB Adapter；
2.  真实设备 Streaming Adapter；
3.  DICOM ECG / ECG image / report ingestion；
4.  多模态临床上下文 Adapter；
5.  跨数据源患者身份映射。

------------------------------------------------------------------------

## 15. 测试与验收标准

### 15.1 Schema 单元测试

-   [ ] 必填字段缺失时验证失败；
-   [ ] 不合法采样率和样本区间验证失败；
-   [ ] 导联数与 `lead_names` 数量不一致时验证失败；
-   [ ] `sample_end <= sample_start` 时验证失败；
-   [ ] 时间语义为 `absolute` 但时间戳不含明确时区时按规则拒绝或规范化；
-   [ ] 未知单位不会被默认转换成 mV；
-   [ ] `payload_shape` 与样本数、导联数一致；
-   [ ] Schema version 被持久化。

### 15.2 Adapter 测试

-   [ ] IRIDIA-AF HDF5 元数据可读取；
-   [ ] AFDB / NSRDB WFDB 记录可读取；
-   [ ] 采样率、导联名称、记录长度和单位保留正确；
-   [ ] 逻辑记录与物理文件关系可还原；
-   [ ] 不同文件之间的连续性经过验证；
-   [ ] 文件 checksum 和来源信息被保存；
-   [ ] Adapter 不执行 AF 分类或临床判断；
-   [ ] 重复导入不会重复创建相同逻辑对象。

### 15.3 时间与来源追溯测试

-   [ ] 任意 SignalWindow 可映射回一个或多个 SourceSpan；
-   [ ] 任意 Observation 可映射回来源窗口和样本区间；
-   [ ] 跨文件窗口可回溯到每个物理文件；
-   [ ] 样本索引与相对时间换算正确；
-   [ ] 时间偏移数据不会被误解释为真实日历时间；
-   [ ] Gap 不会被静默拼接；
-   [ ] 重放相同数据产生稳定的窗口身份或可核验的幂等结果。

### 15.4 Ground Truth 隔离测试

-   [ ] Agent Runtime 无法访问 Reference Annotation Store；
-   [ ] Patient State 中不存在直接复制的专家 AF 标签；
-   [ ] Annotation Adapter 只在 Evaluation 路径中被调用；
-   [ ] Benchmark 能独立读取标注并匹配 Agent 预测；
-   [ ] Oracle-triggered 测试与端到端事件检测测试分开统计。

### 15.5 模块验收标准

满足以下条件，认为 Data Schema & Adapter V1 达到可交付状态：

-   [ ] IRIDIA-AF 可通过 Adapter 转换为 Canonical ECGRecord / ECGStream
    / SignalChunk；
-   [ ] AFDB 和 NSRDB 可通过 WFDB Adapter 接入；
-   [ ] 原始文件与标准化对象之间存在可验证的来源映射；
-   [ ] 患者、监测上下文、记录和流的身份关系正确；
-   [ ] 多文件逻辑记录不会被错误拆成不同患者或不同事件；
-   [ ] 单位、导联、采样率和时间语义不会被静默丢失；
-   [ ] Annotation 与 Runtime 完成隔离；
-   [ ] 原始波形以引用方式访问，不进入 SQLite 大字段；
-   [ ] 核心 Schema 具备版本和迁移策略；
-   [ ] 关键数据契约有自动化测试。

------------------------------------------------------------------------

## 16. 尚待下游模块确定的事项

以下内容有意不在本模块写死：

  待确定事项                            负责模块
  ------------------------------------- ------------------------------------
  ECG Window 长度、步长和重叠策略       Streaming / Windowing Design
  回放速度、断点续传、乱序缓冲          Streaming / Replay Design
  原始与派生信号的具体预处理流程        Signal Processing Design
  AF 候选和 AF Episode 的合并规则       Proactive / Event Lifecycle Design
  HR、HRV 和 AF burden 的聚合时间尺度   Patient State & Memory Design
  Event / Alert 状态机                  Proactive Engine Design
  Observation 如何更新 Patient State    State Tracker Design
  哪些工具读取哪些 Schema               Tool Registry Design
  Agent 任务证据契约                    Agent Core / Evidence Design
  临床阈值和安全规则                    Clinical Rule / Safety Design

------------------------------------------------------------------------

## 17. 最终设计结论

ECG Agent V1 的 Data Schema & Adapter 层采用：

**Dataset-specific Adapter → Canonical Normalizer → Versioned Data
Schema → Raw Signal Repository / Metadata Repository**

并建立与 Runtime 隔离的：

**Annotation Adapter → Reference Annotation Store → Evaluation Only**

核心原则如下：

1.  不同数据集通过独立 Adapter 接入；
2.  下游模块只依赖统一 Schema，不依赖数据集原始格式；
3.  原始波形保持不可变并通过引用访问；
4.  患者、监测上下文、记录、流、窗口和样本区间具有清晰层级；
5.  时间语义、样本索引、导联、单位和采样率必须保留；
6.  跨文件边界通过 SourceSpan 映射，不错误切断连续事件；
7.  每个派生观察和事件都必须能够追溯到原始信号；
8.  Ground Truth 只服务 Evaluation，不进入 Agent Runtime；
9.  Windowing、信号分析、事件管理和临床判断不放进 Adapter；
10. 所有核心 Schema 版本化，并具备自动化验证。

**该模块完成后，ECG Agent 才拥有稳定的数据接口。后续
Streaming、Memory、Proactive Engine 和 Agent Core
可以围绕同一套数据契约独立开发和测试。**

------------------------------------------------------------------------

**文档状态：V1.0 工程设计基线。**\
若后续修改患者身份策略、时间语义、波形单位策略或核心实体关系，应更新
Schema 版本，并同步检查 Adapter、Streaming、Memory 和 Evaluation。
