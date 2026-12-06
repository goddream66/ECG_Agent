# ECG Agent V1：IRIDIA-AF 端到端实验补充设计与验收规范

**文件名：** `V1_IRIDIA_AF_End_to_End_Experiment_Addendum.md`  
**文档版本：** V1.1 Addendum  
**日期：** 2026-12-02  
**状态：** 工程补充规范；待数据文件级审计与代码验收  
**适用范围：** ECG Agent V1、IRIDIA-AF 单导联 AF Episode 端到端实验

**本文件不是对原四份 V1.0 文档的替换。** 它补充并统一原文档中尚未完全固定的时间、索引、窗口、回放、事件聚合和评价契约。若原文档与本补充规范在 V1 AF Episode 实验的实现语义上存在冲突，以本补充规范为准；需要变更时，应同步升级相关 Profile 版本。

---

# 0. 文档目的与决策摘要

## 0.1 为什么需要本补充规范

现有四份 V1.0 文档已经定义了初始使用场景、数据模型、SignalWindow、Offline Replay、单导联 ECG Processing Pipeline 和基础评价方向。但要把它们变成**可复现的 AF Episode 端到端实验验收规范**，仍需固定以下问题：

1. **证据何时可用：** 窗口的生理时间结束，不代表系统已经拥有足够的右侧上下文，也不代表工具结果已经产生；
2. **重叠窗口怎样成为事件：** 10 秒窗口、5 秒步长会产生有意重叠，不能把窗口数、窗口时长之和直接当作 AF Episode 时长；
3. **跨文件和跨 Gap 怎样保持时间连续性：** 文件边界不等于事件边界，数据缺失也不能被默认为事件连续；
4. **数据集标注怎样进入 Canonical Schema：** 原始文件索引、逻辑流索引、窗口局部索引和模型派生索引必须严格区分；
5. **事件怎样计分：** 必须定义预测事件与参考事件的一对一匹配、边界误差、检测延迟、AF burden、覆盖率和误告警率；
6. **处理路径怎样独立失败：** 原生单导联 QRS/RR/HR 路径与 ECGFounder 模型路径不应互相阻塞；
7. **回放怎样可靠恢复：** Window 持久化、下游发布和 Checkpoint 推进必须有明确提交边界。

## 0.2 V1 本轮固定的工程基线

| 项目 | V1 基线 |
|---|---|
| 主数据集 | IRIDIA-AF v1.0.1 |
| 开发辅助 | MIT-BIH AFDB |
| 质量专项 | Noise Holter Database v1.0.0 |
| V1 运行导联 | 单导联；初始默认 Lead I，需经数据审计确认 |
| IRIDIA-AF 原始采样率 | 200 Hz |
| 基础分析窗口 | 10 s |
| 基础窗口步长 | 5 s |
| 窗口区间语义 | 左闭右开 `[start, end)` |
| 窗口重叠 | 允许且预期；相邻窗口重叠 5 s |
| 窗口网格 | 按确定性 Grid Anchor 生成，不随输入 Chunk 到达方式漂移 |
| 跨文件 | 文件边界不自动切断 Stream 或 Event |
| 跨 Gap | 不允许窗口跨越不可用 Gap；默认不自动桥接未知区间 |
| Replay | 支持有界前视的 Bounded-lookahead Replay |
| `filtfilt` | 结果依赖未来上下文；必须记录右侧上下文长度和可用时间 |
| Event Aggregation | 先映射到时间单元，再融合重叠窗口证据 |
| AF Episode | Candidate、Episode、Alert 分离 |
| AF burden | 运行时与 Benchmark 采用明确且不同的分母语义 |
| Event matching | 一对一匹配；匹配阈值由验证集选择并冻结 |
| Ground Truth | 仅供训练 / Evaluation 使用，不进入 Runtime Agent 输入 |

## 0.3 本文件的交付边界

本文档完成的是**数据和算法接口的规范化**，不是实际数据文件审计报告，也不是代码已经通过验收的声明。

本轮没有下载完整 IRIDIA-AF、AFDB 或 Noise Holter 数据集进行逐文件校验；也没有修改现有代码。数据文件级审计、模型权重 SHA256 和实际 Replay 故障注入仍是待完成的工程工作。

---

# 第一部分：四份原文档的补充关系

## 1. 补充内容与原文档对应关系

| 原文档 | 需要补充的核心内容 | 本文档章节 |
|---|---|---|
| `V1_Use_Case_and_Dataset_Selection.md` | IRIDIA-AF / AFDB / Noise Holter 字段映射、例外清单、标签隔离、任务与评价边界 | §2、§3、§4、§12 |
| `V1_Data_Schema_and_Adapter_Design.md` | 索引命名、SourceSpan、window_id、Evidence Span 与 Processing Context Span、Runtime 白名单 | §5、§6 |
| `V1_Signal_Window_and_Streaming_Design.md` | 重叠窗口、Grid Anchor、尾窗、Gap、SourceSpan 修正、Replay 时间、提交边界和恢复 | §5、§6、§7、§8 |
| `V1_ECG_Processing_Pipeline_Design.md` | 两条独立处理路径、ECGFounder 预处理锁定、模型权重与输出语义、部分成功 | §9 |
| 跨文档新增规范 | AF Episode 聚合、AF burden、事件匹配、边界误差、检测延迟和手算样例 | §10、§11、§12 |

## 2. 与 Patient State Schema 的同步要求

虽然本补充规范针对上述四份文档，但 AF burden 的定义会影响 `V1_Patient_State_Schema_Design.md`：

- Runtime State 保存系统当前可分析时长、AF 支持时长和系统自身的 AF burden；
- Benchmark 评价使用独立于被测模型质量门控结果的固定评价时间掩码；
- 不得让模型通过拒绝分析困难窗口来缩小 Benchmark 分母、虚高 AF burden 或虚高事件指标；
- `EventSummary`、`BurdenMetric` 和 `DataCoverageSummary` 必须保留本文 §11 的分子、分母、覆盖率和计算版本。

---

# 第二部分：数据集字段映射与例外清单

## 3. IRIDIA-AF：记录、文件与 AF 标注映射

### 3.1 需要读取的记录元数据

IRIDIA-AF 的公开元数据和参考实现中包含以下关键字段：

| 源字段 | Canonical 字段 | 说明 |
|---|---|---|
| `patient_id` | `source_patient_id` | 数据集内匿名患者 ID |
| `record_id` | `source_record_id` | 一次 Holter 记录的 ID |
| `record_n_files` | `source_file_count` | 记录拆分的 HDF5 文件数量 |
| `record_n_seconds` | `record_duration_seconds` | 记录时长 |
| `record_n_samples` | `record_sample_count` | 记录逻辑样本总数 |
| `record_start_time` | `source_record_start_time` | 数据集提供的记录开始时间 |
| `record_end_time` | `source_record_end_time` | 数据集提供的记录结束时间 |
| `record_timedelta` | `source_record_relative_order` | 同一患者多次记录的相对时间信息 |
| HDF5 文件名中的 `ecg_XX` | `source_file_index` | 文件序号，必须与 Annotation 中 file index 对齐 |

**禁止事项：** 不得把数据集中经过随机时间偏移的日期解释成真实临床日历时间。患者纵向排序应使用匿名患者 ID、记录相对顺序和样本索引。

### 3.2 HDF5 波形读取

公开参考实现展示了以下数据组织方式：

- ECG 文件名形如 `record_000_ecg_00.h5`、`record_000_ecg_01.h5`；
- RR 文件名形如 `record_000_rr_00.h5`；
- ECG HDF5 中保存波形数组；
- RR HDF5 中可读取 `rr` 数组；
- ECG AF 标注和 RR AF 标注分别使用 `ecg_labels.csv`、`rr_labels.csv`；
- 记录文件数量应与 `record_n_files` 对照。

Adapter 要求：

1. 使用元数据清单建立 `source_file_index -> source_file_id -> file_path` 映射；
2. 读取 HDF5 时必须校验 Dataset Key、数组形状、数据类型、导联维度和样本数；
3. 不应仅因为参考代码使用 `list(h5.keys())[0]` 就假设所有文件永远只有一个 Dataset；
4. 保存原始文件 SHA256、HDF5 Dataset Key、形状、采样率和导联顺序；
5. 不把 RR 数组当作原始 ECG 样本索引；
6. ECG 波形和 RR 序列建立各自的索引空间。

### 3.3 AF onset / termination 字段

IRIDIA-AF 的 ECG AF 标注每行至少涉及：

| 源字段 | 含义 | Canonical 字段 |
|---|---|---|
| `start_datetime` | AF onset 时间 | `source_annotation_start_time` |
| `start_file_index` | AF onset 所在文件 | `source_annotation_start_file_index` |
| `start_qrs_index` | AF onset 对应的第一个 AF QRS 位置 | `source_annotation_start_qrs_index` |
| `end_datetime` | AF termination 时间 | `source_annotation_end_time` |
| `end_file_index` | AF termination 所在文件 | `source_annotation_end_file_index` |
| `end_qrs_index` | AF termination 对应的第一个 NSR QRS 位置 | `source_annotation_end_qrs_index` |
| `af_duration` | 数据集提供的 AF 时长 | `source_annotation_af_duration_seconds` |
| `nsr_before_duration` | 本次 AF 前的 NSR 时长 | `source_annotation_nsr_before_seconds` |

关键语义：

- onset 锚点是**第一个 AF beat 的 QRS**；
- termination 锚点是**AF 结束后第一个 NSR beat 的 QRS**；
- AF 区间按右开区间表达：`[start_qrs, end_qrs)`；
- `end_qrs_index` 指向第一个 NSR beat，不应把这个 beat 纳入 AF；
- `af_duration` 是来源字段，应保留原值并与样本索引换算结果交叉检查；
- 不得把 RR Annotation 的 `start_rr_index` / `end_rr_index` 直接当作 ECG 样本索引。

### 3.4 跨文件 Episode 的逻辑索引构造

为每个连续逻辑 Stream 建立文件前缀偏移：

```python
file_prefix_samples[0] = 0

for i in range(1, file_count):
    file_prefix_samples[i] = (
        file_prefix_samples[i - 1] + file_sample_count[i - 1]
    )
```

在文件连续性已通过审计、且 `qrs_index` 已确认是文件内样本位置的前提下：

```python
start_stream_sample = (
    file_prefix_samples[start_file_index]
    + normalized_start_qrs_index
)

end_stream_sample = (
    file_prefix_samples[end_file_index]
    + normalized_end_qrs_index
)
```

得到：

```python
reference_af_interval = [
    start_stream_sample,
    end_stream_sample
)
```

其中 `normalized_*` 只负责把源索引转换成 Canonical 的 0-based 样本坐标；原始字段必须另行保留。

**索引校验必须先于转换：**

- `start_file_index`、`end_file_index` 在合法文件范围内；
- `start_file_index <= end_file_index`；
- QRS 位置在对应文件的合法样本范围内；
- `start_stream_sample < end_stream_sample`；
- 文件前缀偏移与真实文件长度一致；
- `af_duration` 与样本时间差在数据集精度和标注误差允许范围内；
- 如果文件缺失、截断或存在时间 Gap，不能仅通过数组拼接伪造连续时间。

### 3.5 跨文件 SourceSpan 构造

若事件从文件 A 跨到文件 B：

```text
File A:
  start_qrs_index -> end_of_file

File B:
  beginning_of_file -> end_qrs_index
```

若中间还有文件 C，则还需要：

```text
File C:
  beginning_of_file -> end_of_file
```

所有区间都采用左闭右开语义。

如果文件之间存在真实采样 Gap、丢失文件或无法确认的时间断点：

- 仍保留来源文件和源索引；
- SourceSpan 不得把 Gap 伪装成有效波形；
- 记录 `continuity_status=unknown_or_discontinuous`；
- 参考 Episode 可以保留原始标注的事件身份，但必须标记其可观察性；
- 该事件是否进入严格 Event-level Benchmark，按 §11 的 Censoring 规则处理。

### 3.6 校准数据处理

论文描述记录最初 30 秒为设备校准阶段。IRIDIA-AF 采样率为 200 Hz，因此逻辑记录开头对应 6,000 个样本。

V1 规定：

1. 保留原始样本 `[0, 6000)`；
2. 标记为 `segment_role=calibration`；
3. 不把校准段作为正常 ECG 分析窗口；
4. 从逻辑记录开始处排除一次，而不是不加判断地对每个 24 小时文件都删除 6,000 个样本；
5. 在切窗之前建立原始样本坐标与有效分析 Stream 坐标的映射；
6. 任何索引变换都不能覆盖原始 `source_file_sample_index`。

**参考代码注意事项：** 公开 IRIDIA-AF 辅助代码中的 `clean_front` 实现会对读取到的每个 ECG 文件执行 `ecg[6000:]`。这与论文描述的“record 开头 30 秒”并不等价。V1 Adapter 应按逻辑记录语义独立实现，并在文件级审计后确认实际数据情况，不能直接照搬该选项。

### 3.7 IRIDIA-AF 参考实现的已知注意事项

公开参考代码中跨文件 ECG 标签生成逻辑出现：

```python
if row.end_file_index - row.end_file_index > 1:
```

该条件恒为 False，疑似本应使用 `end_file_index - start_file_index`。

V1 不应依赖该辅助函数完成跨多个中间文件的标签填充。必须依据论文字段定义和本文 §3.4 独立实现，并使用手算样例验收。

### 3.8 IRIDIA-AF Adapter 输出

```python
class IRIDIARecordManifest:
    dataset_name: str
    dataset_version: str

    source_patient_id: str
    source_record_id: str

    source_file_ids: list[str]
    source_file_count: int
    source_file_lengths: list[int]

    source_file_index_base: int
    source_qrs_index_base: int
    source_qrs_index_semantics: str
    # sample_position / qrs_ordinal / to_be_verified

    source_sampling_rate_hz: int
    source_lead_names: list[str]

    logical_record_sample_count: int
    logical_record_duration_seconds: float

    calibration_source_interval: tuple[int, int]

    metadata_sha256: str
    waveform_asset_sha256: list[str]

    annotation_asset_id: str
    annotation_schema_version: str
```

```python
class IRIDIAAFReferenceEpisode:
    reference_episode_id: str

    source_patient_id: str
    source_record_id: str

    source_start_file_index: int
    source_start_qrs_index: int

    source_end_file_index: int
    source_end_qrs_index: int

    start_stream_sample: int
    end_stream_sample: int

    interval_semantics: str  # left_closed_right_open

    source_af_duration_seconds: float | None
    computed_af_duration_seconds: float

    continuity_status: str
    annotation_provenance: str
```

## 4. AFDB：开发辅助数据集例外

### 4.1 波形可用性

AFDB 共 25 条记录，其中：

- 23 条记录有 ECG 波形文件；
- `00735` 和 `03665` 没有 `.dat` 波形文件；
- 这两条记录只有节律 `.atr` 和未经审核的心搏 `.qrs` 文件。

因此：

- `00735`、`03665` 不得进入原始 ECG、QRS、HR 或模型推理实验；
- 可以用于 Annotation Adapter 的格式解析测试；
- 必须在 Dataset Manifest 中标记 `waveform_available=false`；
- 不得把 `.atr` 或 `.qrs` 生成的标签误认为原始 ECG 输入。

### 4.2 `.atr`、`.qrs` 与 `.qrsc` 的区别

| 文件 | 含义 | V1 用途 |
|---|---|---|
| `.atr` | 人工节律标注 | AF / AFL / J / N 节律参考标签 |
| `.qrs` | 自动 QRS 检测结果，未人工修正 | 评价算法面对实际 QRS 检测误差的鲁棒性 |
| `.qrsc` | 部分记录可用的人工修正 QRS 标注 | 分离 QRS 检测误差，辅助研究节律本身 |
| `.qrs-` | 历史版本或已知未对齐文件 | 不作为默认输入，必须单独标记 |

具体实验必须在 Manifest 中固定使用哪一种 QRS 来源。

- 端到端算法评价：优先使用系统自身检测的 QRS；若要使用数据集 QRS，必须声明其用途；
- 分离 QRS 检测误差的分析：可使用 `.qrsc`，但不能把该实验表述成完整端到端检测；
- `.atr` 作为节律 Ground Truth，不应进入 Runtime 推理路径；
- `.qrs` / `.qrsc` 不提供 AF 标签替代品。

### 4.3 已知损坏与特殊记录

| 记录 | 已知情况 | V1 处理 |
|---|---|---|
| `04043` | 存在被 0 值替代的 10.24 秒缺失块 | 标记已知损坏区间，不当作正常 ECG |
| `08405` | 存在被 0 值替代的 10.24 秒缺失块 | 同上 |
| `08434` | 存在被 0 值替代的 10.24 秒缺失块 | 同上 |
| `07859` | 原始 `.qrs-` 与 ECG 未对齐，发现开头缺少 2,569 个样本 | 使用重新对齐的 `.qrs` 或经人工审核的 `.qrsc`，保存 Annotation Variant |

零值替代段不得被解释为真实平直 ECG，也不能无提示地进入 HR、RR 或 AF 事件统计。

### 4.4 AFDB 节律标签解析

`.atr` 节律标注包含：

- `AFIB`：房颤；
- `AFL`：房扑；
- `J`：房室交界性节律；
- `N`：其他节律类别。

V1 AF-only Benchmark 中：

- `AFIB` 才作为 AF 阳性；
- `AFL`、`J` 不得自动并入 AF；
- 其他节律应作为独立类别或非 AF 参考状态；
- 不能把 `.atr` 中所有非 AFIB 区间直接命名为 Normal Sinus Rhythm。

### 4.5 AFDB Manifest

每条记录至少保存：

```python
class AFDBRecordManifest:
    record_id: str

    waveform_available: bool
    atr_available: bool
    qrs_available: bool
    qrsc_available: bool
    qrs_dash_available: bool

    signal_sampling_rate_hz: int | None
    signal_lead_count: int | None

    known_corrupt_intervals: list[dict]

    selected_qrs_variant: str | None
    selected_rhythm_annotation_variant: str

    source_file_checksums: dict
```

## 5. Noise Holter：质量评价专用适配

### 5.1 片段类型与采样条件

Noise Holter v1.0.0 包含 6,255 个片段：

- 4,405 个变长片段；
- 1,850 个固定 5 秒片段；
- 258 位受试者；
- 采样率依设备为 200 Hz 或 256 Hz；
- 片段可能为单导联或双导联；
- 质量标签为 `Clean`、`N1`、`N2`。

质量标签含义：

| 标签 | 功能语义 | V1 解释 |
|---|---|---|
| `Clean` | 信号清晰 | 可进行 ECG 分析 |
| `N1` | 存在噪声但 QRS 仍可识别 | 可能适合部分分析，需按任务单独判定 |
| `N2` | 严重噪声，QRS 不可可靠识别 | 不应强行生成确定性节律结论 |

`NOISE` 描述噪声来源，不应与 `CLASS` 的可分析性等级混为一谈。

### 5.2 `.hea` 标签读取规则

Noise Holter 的 `.hea` 注释区可能包含：

```text
CLASS:<Quality> | NOISE:<Noise_Type> | EVENTS:<Pathologies>
```

其中：

- `CLASS`：质量参考标签；
- `NOISE`：噪声类型；
- `EVENTS`：临床事件标签。

具体时间上下文还可能存在于 `.atr` 的 WFDB `aux_note` 字段。

这些字段属于 Evaluation Ground Truth，不得暴露给 Runtime Agent。

### 5.3 单导联 / 双导联处理

每个片段的导联数量依标注上下文而定：

- 若两路导联具有相同质量和临床事件标注，片段可能包含两路信号；
- 若只有一路导联满足相应标注，片段可能只包含一路信号。

V1 的单导联质量实验要求：

1. 每个实际导联作为独立输入；
2. 不做双导联融合；
3. 如果同一片段包含两路导联，应保留它们属于同一原始片段的关系；
4. 同一受试者的片段必须位于同一数据划分；
5. 不能把同一受试者不同导联随机拆进训练集和测试集。

### 5.4 5 秒片段与变长片段分开评价

**固定 5 秒组：**

- 保留原始 5 秒输入；
- 200 Hz 对应 1,000 个样本；
- 256 Hz 对应 1,280 个样本；
- 不得为了适配 10 秒模型而静默补零；
- 如果模型固定要求 10 秒，应单独训练或定义 5 秒质量 Profile，不能把补零后的输入当作原始 10 秒数据。

**变长组：**

- 优先按原始片段长度输入支持变长的质量模型；
- 若模型只支持固定长度，应采用独立、版本化的切片与片段级聚合协议；
- 所有切片必须继承同一原始片段 ID 和受试者 ID；
- 不得把切片当作独立患者样本；
- 不得在不同数据划分中出现同一原始片段的相邻切片；
- 片段级预测的聚合方法必须在验证集上确定。

建议至少分开报告：

- Primary / variable-length subset；
- Secondary / fixed-5-second subset；
- 单导联与双导联来源分布；
- 不同采样率设备子组。

### 5.5 Runtime / Evaluation 标签隔离白名单

Runtime Adapter 只允许输出：

```python
class NoiseHolterRuntimeRecord:
    source_record_id: str
    source_segment_id: str

    sampling_rate_hz: int
    signal_lead_names: list[str]
    signal_lead_count: int

    signal_units: list[str]
    signal_adc_gain: list[float]

    signal_duration_samples: int
    signal_duration_seconds: float

    waveform_asset_ref: str
    source_manifest_ref: str
```

Runtime Adapter 不得输出：

- `.hea` 注释中的 `CLASS`；
- `.hea` 注释中的 `NOISE`；
- `.hea` 注释中的 `EVENTS`；
- `.atr` 中的临床事件和 `aux_note`；
- `.qrs` 中自动检测器输出的 QRS 位置；
- Evaluation 标注文件路径或标签数组。

Evaluation Adapter 可单独读取上述字段。`.atr` 提供官方逐搏、节律和信号质量参考。`.qrs` 用于自动检峰对照。 [官方 ANNOTATORS](https://physionet.org/content/noise-holter-database/1.0.0/ANNOTATORS)

标注对象示例

```python
class NoiseHolterEvaluationLabel:
    source_segment_id: str
    source_subject_id: str

    quality_class: str
    noise_type: str | None
    clinical_event_tags: list[str]

    annotation_source: str
    annotation_version: str
```

**运行时与评价时必须使用不同对象类型和不同读取入口。** 不应仅依赖“开发人员记得不读取标签”的约定。

---

# 第三部分：Canonical 索引、SourceSpan 与 Window Identity

## 6. 统一索引命名

原始文档中 `sample_index`、`source_sample_start`、`stream_sample_start` 和 `window_local_index` 容易混淆。V1 统一采用下表。

| 字段名 | 坐标系 | 含义 | 典型用途 |
|---|---|---|---|
| `source_file_sample_index` | 原始文件 | 文件内原始样本位置 | HDF5 / WFDB 原始定位 |
| `source_file_sample_start` | 原始文件 | 文件内区间起点，包含 | SourceSpan |
| `source_file_sample_end` | 原始文件 | 文件内区间终点，不包含 | SourceSpan |
| `stream_sample_index` | 逻辑 Stream | 拼接后的逻辑样本位置 | 跨文件时间线 |
| `stream_sample_start` | 逻辑 Stream | 对象在 Stream 中的起点，包含 | SignalWindow / Chunk |
| `stream_sample_end` | 逻辑 Stream | 对象在 Stream 中的终点，不包含 | SignalWindow / Chunk |
| `window_local_sample_index` | 窗口 | 窗口内局部样本位置 | Window 内 QRS / 事件锚点 |
| `window_local_sample_start` | 窗口 | 窗口局部区间起点 | Window 内裁剪 |
| `window_local_sample_end` | 窗口 | 窗口局部区间终点，不包含 | Window 内裁剪 |
| `model_sample_index` | 派生模型输入 | 重采样 / 变换后的模型样本位置 | ECGFounder 输入与输出映射 |
| `source_annotation_qrs_index` | 数据集标注 | 原始标注文件提供的 QRS 索引 | Ground Truth |
| `stream_rpeak_sample_index` | 逻辑 Stream | 检测器输出映射回原始 Stream 的 R 峰位置 | RR / HR / Event Evidence |

所有样本区间统一采用左闭右开 `[start, end)`。

### 6.1 不同索引空间不能直接相加

以下操作均禁止：

- 将 `source_file_sample_index` 直接加到 `window_local_sample_index`；
- 将 200 Hz 的 `stream_sample_index` 直接当成 500 Hz 的 `model_sample_index`；
- 将 RR 序列索引直接当成 ECG 样本索引；
- 将 QRS ordinal index 当作 ECG sample index，除非数据集字段定义和文件级审计已确认；
- 将不同文件的 file-local index 直接比较大小来推断时间先后。

所有转换必须经过显式映射函数，并保存映射版本。

### 6.2 重采样索引映射

如果模型需要从 200 Hz 转为 500 Hz：

- 采样率比例为 `up=5, down=2`；
- 必须使用固定的 resampling 实现和版本；
- 必须保存 resampling filter、相位、起始锚点和边界策略；
- 输出 `model_sample_index` 必须能映射回原始 `stream_sample_index`；
- 不得仅用浮点秒数近似回算原始索引；
- 任何模型输出的时间区间都必须映射回原始 ECG 时间轴。

建议保存：

```python
class SampleRateMapping:
    source_sampling_rate_hz: int
    model_sampling_rate_hz: int

    resample_up: int
    resample_down: int

    source_origin_stream_sample: int
    model_origin_sample: int

    resampler_name: str
    resampler_version: str
    boundary_policy: str
```

## 7. SourceSpan 的统一结构

### 7.1 SourceSpan Schema

```python
class SourceSpan:
    source_asset_id: str
    source_file_id: str
    source_file_index: int

    source_file_sample_start: int
    source_file_sample_end: int

    stream_sample_start: int
    stream_sample_end: int

    window_local_sample_start: int | None
    window_local_sample_end: int | None

    mapping_version: str
```

约束：

```python
source_file_sample_end > source_file_sample_start
stream_sample_end > stream_sample_start

(
    source_file_sample_end - source_file_sample_start
) == (
    stream_sample_end - stream_sample_start
)
```

对同一个 SignalWindow 的多个 SourceSpan：

- 按 `stream_sample_start` 排序；
- 不允许覆盖相同的逻辑样本；
- 如果窗口跨文件且文件连续，SourceSpan 的逻辑区间必须首尾相接；
- SourceSpan 覆盖的总样本数必须等于 SignalWindow 的原始样本数；
- 若存在 Gap，则不能用一个连续 SourceSpan 伪造缺失样本。

### 7.2 修正 SourceSpan 示例

假设：

- 原始采样率为 200 Hz；
- SignalWindow 逻辑范围为 `[1,999,000, 2,001,000)`；
- 窗口总长度为 2,000 个样本；
- 文件 A 在逻辑 Stream 中结束于 2,000,000；
- 文件 B 从逻辑 Stream 的 2,000,000 开始。

正确 SourceSpan：

| 来源文件 | 文件内区间 | 逻辑 Stream 区间 | 样本数 |
|---|---|---|---:|
| File A | `[1,999,000, 2,000,000)` | `[1,999,000, 2,000,000)` | 1,000 |
| File B | `[0, 1,000)` | `[2,000,000, 2,001,000)` | 1,000 |
| 合计 | — | `[1,999,000, 2,001,000)` | **2,000** |

验收：

```python
assert sum(span.length for span in source_spans) == 2000
assert window.stream_sample_end - window.stream_sample_start == 2000
```

任何示例中若逻辑窗口长度为 2,000，但 SourceSpan 加起来是 3,000，均属于 Schema / 映射错误。

## 8. Evidence Span 与 Processing Context Span 分离

一个 Observation 的证据指向范围，与预处理实际读取的原始数据范围，不一定相同。

### 8.1 两类 Span

**Evidence Span**

表示 Observation / Event 所声称覆盖的目标时间范围。

例如：

```text
evidence_span = [window_start, window_end)
```

**Processing Context Span**

表示为生成该 Observation 实际读取的原始波形范围，包括滤波所需的左侧和右侧 Guard Context。

例如：

```text
processing_context_span = [
    window_start - left_guard,
    window_end + right_guard
)
```

### 8.2 Canonical 字段

```python
class ProcessingProvenance:
    evidence_source_spans: list[SourceSpan]
    processing_context_source_spans: list[SourceSpan]

    left_guard_samples: int
    right_guard_samples: int

    preprocessing_profile_id: str
    preprocessing_profile_version: str

    input_sample_rate_hz: int
    output_sample_rate_hz: int | None

    context_complete: bool
    context_truncated_reason: str | None
```

规则：

- `evidence_source_spans` 不能被 Guard Context 扩大；
- `processing_context_source_spans` 必须包含实际读取的上下文；
- 若预处理依赖的 Guard Context 尚未到达，不能提前发布完整 Observation；
- 若上下文跨越 Gap，不能把 Gap 当作正常波形补齐后继续声称证据完整；
- 模型输出时间必须映射到 Evidence Span，而不是直接映射到 Context Span。

---

# 第四部分：SignalWindow 与重叠切窗

## 9. 窗口网格与重叠语义

### 9.1 V1 基础窗口参数

对于 IRIDIA-AF 原始 200 Hz Stream：

| 参数 | 秒 | 样本 |
|---|---:|---:|
| Window Duration | 10 s | 2,000 |
| Window Stride | 5 s | 1,000 |
| Overlap | 5 s | 1,000 |
| 相邻窗口重叠比例 | 50% | 50% |

窗口序列：

```text
W0 = [0, 2000)
W1 = [1000, 3000)
W2 = [2000, 4000)
W3 = [3000, 5000)
...
```

**窗口重叠是分析设计，不是重复数据错误。**

必须区分：

- Chunk overlap：同一原始样本被重复传入，属于输入去重问题；
- Window overlap：不同分析窗口有意共享原始样本，属于正常切窗行为。

不能因为窗口与上一窗口重叠就拒绝新窗口。

### 9.2 Grid Anchor

窗口网格必须由固定锚点决定：

```python
window_start(k) = grid_anchor_sample + k * stride_samples
window_end(k) = window_start(k) + window_samples
```

默认规则：

1. `grid_anchor_sample` 对每个逻辑 Stream / Segment 明确保存；
2. 不能按每次输入 Chunk 的起点重新开始切窗；
3. 不能因某个窗口处理较慢而移动后续窗口；
4. 不能按上一个窗口实际到达时间来决定下一个窗口位置；
5. 每个窗口的 `grid_index` 唯一且可复现。

### 9.3 断流后是否重新对齐

V1 采用以下规则：

**情况 A：已知长度的 Gap，且逻辑 Stream 时间轴仍连续可映射**

- 保留原逻辑 Stream 坐标；
- 保留原始 Grid Anchor；
- 跳过所有与 Gap 相交的窗口；
- Gap 之后的窗口仍按原网格对齐；
- 不生成跨 Gap 窗口。

**情况 B：时间轴重置、来源切换或无法建立连续映射**

- 创建新的 `stream_segment_id`；
- 新 Segment 从自己的首个可用样本建立 Grid Anchor；
- 不允许跨 Segment 生成窗口；
- 保留前后 Segment 的时间关系和 Gap 元数据。

### 9.4 尾窗处理

对每个连续 Segment：

- 只生成完整覆盖 `window_samples` 的 AF 分析窗口；
- 不能为了补齐长度而静默填充正常波形；
- Segment 尾部不足一个完整窗口的样本数必须记账；
- 尾部不完整区间默认不进入 AF Event Detection；
- 如需质量诊断，可另建 `partial_window`，但不得混入标准 AF 事件指标。

建议字段：

```python
class SegmentTail:
    segment_id: str

    segment_end_stream_sample: int
    last_full_window_end_sample: int

    tail_start_stream_sample: int
    tail_end_stream_sample: int

    tail_remainder_samples: int
    tail_disposition: str
    # recorded_not_analyzed / partial_quality_only
```

### 9.5 SignalWindow Identity

统一生成规则：

```python
window_identity = {
    "schema_version": "1.1",
    "dataset_namespace": dataset_namespace,
    "dataset_version": dataset_version,
    "source_record_id": source_record_id,
    "source_manifest_sha256": source_manifest_sha256,
    "stream_id": stream_id,
    "stream_segment_id": stream_segment_id,
    "lead_id": lead_id,
    "window_profile_id": window_profile_id,
    "window_profile_version": window_profile_version,
    "grid_index": grid_index,
    "stream_sample_start": stream_sample_start,
    "stream_sample_end": stream_sample_end
}

window_id = sha256(canonical_json(window_identity))
```

规则：

- `window_profile_id` 和 `window_profile_version` 必须参与身份生成；
- `stream_segment_id` 必须参与身份生成；
- `lead_id` 必须参与身份生成；
- `replay_run_id` 不进入数据语义身份，可作为运行实例维度单独保存；
- `model_id` 和 `preprocessing_profile_version` 不进入原始 SignalWindow ID；
- 模型输入身份另设 `model_window_id`。

```python
model_window_id = sha256(canonical_json({
    "window_id": window_id,
    "model_id": model_id,
    "model_version": model_version,
    "preprocessing_profile_id": preprocessing_profile_id,
    "preprocessing_profile_version": preprocessing_profile_version,
    "model_input_spec_version": model_input_spec_version
}))
```

这样同一个原始窗口在不同模型版本下仍具有同一 `window_id`，但模型派生输入有独立身份。

### 9.6 Window Profile

```yaml
window_profile_id: iridia_af_10s_5s_singlelead
version: "1.0"

source_sampling_rate_hz: 200
window_duration_seconds: 10
window_stride_seconds: 5

window_samples: 2000
stride_samples: 1000

interval_semantics: left_closed_right_open

grid_anchor_policy: logical_stream_or_segment_start
cross_file_policy: allow_if_contiguous
cross_gap_policy: reject_window
tail_policy: record_remainder_without_af_inference

lead_policy: single_lead
initial_lead: Lead I
```

---

# 第五部分：Replay 时间与证据可用性

## 10. Replay 时间模型

### 10.1 必须区分的时间

| 字段 | 含义 |
|---|---|
| `event_time_start` | 证据对应的生理时间起点 |
| `event_time_end` | 证据对应的生理时间终点 |
| `window_end_event_time` | 窗口核心范围的结束时间 |
| `required_input_end_event_time` | 预处理真正需要的最右侧输入时间 |
| `evidence_available_event_time` | 最后一份依赖样本在生理时间轴上的位置 |
| `sample_arrived_replay_time` | 最后依赖样本在 Replay 虚拟时钟中到达的时间 |
| `processing_started_at` | 工具开始处理的系统时间 |
| `processing_completed_at` | 工具处理完成的系统时间 |
| `evidence_available_at` | 结果可被下游读取的系统时间 |
| `first_detection_available_at` | 系统首次产生检测结论的时间 |
| `episode_confirmed_available_at` | Episode 满足确认条件的时间 |
| `termination_decision_available_at` | 系统认为事件终止的时间 |
| `posthoc_onset_estimate` | 事后回看所有证据得到的 onset 估计 |
| `posthoc_termination_estimate` | 事后回看所有证据得到的 termination 估计 |

不能把 `window_end_event_time` 直接当作 `evidence_available_at`。

### 10.2 为什么 `filtfilt` 不能直接当作实时处理

ECGFounder 官方预处理示例中的滤波使用 `filtfilt`，它通过前向和反向滤波实现零相位处理。反向滤波会使用窗口右侧的未来样本。

因此：

- 若在完整长记录上运行 `filtfilt`，早期窗口的结果可能依赖其后大量数据；
- 这种结果属于 retrospective / offline 分析；
- 不能直接用其生成时间计算在线检测延迟；
- 不能在 Replay 的某个历史时点把未来样本产生的结果暴露给 Agent。

### 10.3 两种处理语义必须分开

**A. Retrospective Offline Reference**

- 完整记录可用；
- 可按完整连续记录进行滤波；
- 用于离线算法比较和事后分析；
- 不用于宣称实时检测延迟；
- 输出标记 `processing_temporal_mode=retrospective`。

**B. Bounded-lookahead Replay**

- 只允许读取当前 Replay Watermark 之前已到达的数据；
- 设定固定左、右 Guard Context；
- 对核心窗口外的上下文只用于预处理，不扩张 Evidence Span；
- 右侧 Guard 到达并完成处理后才发布结果；
- 输出标记 `processing_temporal_mode=bounded_lookahead`；
- 必须与完整记录滤波结果比较，评估有限 Guard 对边界信号的影响。

### 10.4 Bounded-lookahead 可用时间

假设：

- 核心窗口为 `[s, e)`；
- 左 Guard 为 `G_L`；
- 右 Guard 为 `G_R`；
- 采样率为 `f_s`；
- 所有样本按 Replay 时间顺序释放。

则：

```python
required_input_start = s - G_L
required_input_end = e + G_R
```

其中 `required_input_end` 是右开边界，发布前必须确保样本区间：

```text
[required_input_start, required_input_end)
```

所需数据已经到达，且预处理成功。

对于 Replay 速度 `v`：

```python
virtual_arrival_time(sample_index) = (
    replay_virtual_start
    + (sample_index - replay_origin_sample) / (fs * v)
)
```

```python
evidence_available_at = max(
    required_right_context_arrival_time,
    processing_completed_at
)
```

实现时还应保存：

- `left_guard_samples`；
- `right_guard_samples`；
- `required_input_end_sample`；
- `required_input_end_event_time`；
- `required_input_end_replay_time`；
- `processing_completed_at`；
- `evidence_available_at`。

右 Guard 的具体样本数不是在本文中凭空固定的参数。它必须通过有限上下文滤波与完整记录滤波的误差实验确定，再冻结到 Preprocessing Profile。

### 10.5 Replay Watermark 与 Agent 可见性

Replay Engine 维护单调递增的：

```python
visible_until_stream_sample
```

任何 Runtime Tool 只能读取：

```python
sample_index < visible_until_stream_sample
```

的样本。

任何 Observation / Event 只有在：

```python
evidence_available_at <= current_replay_time
```

时才能进入 Agent Context。

即使完整 HDF5 文件已经在磁盘上，也不能因为“文件已经下载”就让 Replay 中的 Agent 访问尚未释放的未来样本。

### 10.6 首次检测与事后边界分离

至少保存：

```python
class EventTiming:
    estimated_onset_event_time: float | None
    estimated_termination_event_time: float | None

    first_detection_available_at: str | None
    episode_confirmed_available_at: str | None
    termination_decision_available_at: str | None

    posthoc_onset_estimate: float | None
    posthoc_termination_estimate: float | None

    detection_latency_seconds: float | None
    processing_wall_latency_ms: float | None
```

定义：

```python
detection_latency_seconds = (
    first_detection_event_equivalent_time - reference_onset_event_time
)
```

`processing_wall_latency_ms` 单独反映工具计算耗时，不与事件时间延迟混为一谈。

### 10.7 防止未来信息泄漏的验收

同一个窗口至少进行两次测试：

1. 输入完整 Guard Context；
2. 截断右侧 Guard，直到所需样本真正到达之前。

预期：

- 第二次运行在右 Guard 到达前不能发布依赖该 Guard 的 Observation；
- Agent 查询工具在对应 Watermark 前不能读取右侧样本；
- 结果 `evidence_available_at` 不得早于所需右侧样本到达时间；
- 使用完整文件进行 retrospective 处理的结果不能混入 Bounded-lookahead 延迟统计。

---

# 第六部分：Replay 持久化、发布与 Checkpoint

## 11. Window 提交边界

### 11.1 需要区分的状态

| 状态 | 含义 |
|---|---|
| `window_created` | Window 元数据已在内存中形成 |
| `payload_staged` | Window 波形 Payload 已写入不可变存储并完成校验 |
| `window_committed` | Window 元数据、Payload 引用、Outbox 事件和 Checkpoint 已完成持久化提交 |
| `event_published` | Outbox Publisher 已把事件发送到下游 |
| `downstream_processed` | 下游消费者已处理该 Window |
| `downstream_committed` | 下游结果已持久化且可恢复 |

### 11.2 推荐提交流程

```text
Source Chunk
    |
    v
Validate & Assemble
    |
    v
Generate Window
    |
    v
Write Immutable Payload
    |
    v
Verify Payload Checksum
    |
    v
Database Transaction
    +-- Insert Window Metadata
    +-- Insert Provenance / SourceSpan
    +-- Insert Outbox Event
    +-- Insert Unique Idempotency Key
    +-- Advance Checkpoint Cursor
    |
    v
Commit
    |
    v
Outbox Publisher
    |
    v
Downstream Consumer
    |
    v
Idempotent Processing
```

### 11.3 Checkpoint 何时推进

**Checkpoint 推进点是 `window_committed`，不是“内存中已处理”，也不是“消息已发布”。**

原因：

- 如果 Window 已持久化但消息尚未发布，Outbox 可以在恢复后继续发布；
- 如果消息已发布但 Publisher 尚未记录发送状态，可能重复发布；
- 重复发布由稳定 `window_id` 和下游幂等处理解决；
- Checkpoint 不应因为 Broker 暂时不可用而阻塞已经可靠持久化的 Window。

推荐将以下内容在同一个数据库事务中提交：

- Window Metadata；
- Payload URI / checksum；
- SourceSpan / Provenance；
- Outbox Event；
- 唯一键；
- `last_committed_window_seq`；
- `next_window_start_sample`。

如果 Payload 使用对象存储，先写入不可变对象并校验 checksum，再提交数据库事务。数据库事务失败产生的孤儿 Payload 可由清理任务回收。

### 11.4 长程去重

不要在 Checkpoint 中保存不断增长的：

```python
processed_window_ids: list[str]
```

应使用：

- 稳定 `window_id`；
- 数据库唯一约束；
- Replay Run 的提交游标；
- 下游消费者的 Idempotency Key；
- 必要时使用 `(replay_run_id, window_id)` 作为运行级唯一键。

### 11.5 Checkpoint Schema

```python
class ReplayCheckpoint:
    replay_run_id: str

    dataset_namespace: str
    source_record_id: str
    source_manifest_sha256: str

    stream_id: str
    stream_segment_id: str

    grid_anchor_sample: int
    next_window_start_sample: int
    last_committed_window_seq: int

    visible_until_stream_sample: int

    assembler_state_ref: str | None
    left_context_buffer_ref: str | None
    pending_right_context_ref: str | None

    window_profile_id: str
    window_profile_version: str

    preprocessing_profile_id: str
    preprocessing_profile_version: str

    replay_speed: float
    replay_virtual_time: str

    checkpoint_version: str
    committed_at: str
```

### 11.6 崩溃恢复测试矩阵

| 崩溃位置 | 预期恢复行为 | 是否允许重复 |
|---|---|---|
| Payload 写入前 | 从上一个 Checkpoint 重新读取样本 | 不应产生已提交 Window |
| Payload 写入后、DB 事务前 | 可重新处理；孤儿 Payload 可清理 | 可出现孤儿 Payload，不得出现重复逻辑 Window |
| DB Commit 后、发布前 | Outbox 恢复后重新发布 | 允许消息延迟 |
| 发布后、记录已发布状态前 | Publisher 可重复发送 | 允许重复消息，下游必须幂等 |
| 下游收到消息、持久化前 | 重新消费 | 允许重复投递 |
| 下游结果持久化后、消费确认前 | 再次消费返回幂等结果 | 不得重复累积统计 |
| Checkpoint 恢复后 | 从 `next_window_start_sample` 继续生成 | 不得漏窗或错位 |

---

# 第七部分：ECG Processing Pipeline 补充

## 12. 两条可独立失败的单导联处理路径

### 12.1 设计原则

V1 的 ECG Processing Pipeline 应从共同的原始输入与基础质量评估之后，拆分为两条可独立失败的路径：

- **Path A：原生单导联信号分析**，负责 R Peak、RR、HR 等；
- **Path B：模型专用预处理与节律分析**，负责 ECGFounder 输入和 AF Rhythm Output。

两条路径可以共享原始波形和部分 Raw Quality Assessment，但不能共享一个会把所有分析能力一起关闭的单一模型质量门控。

### 12.2 调度图

```text
Raw Single-lead ECG Window
             |
             v
     Raw Signal Validation
             |
             v
   Shared Raw Quality Assessment
             |
       +-----+------------------------+
       |                              |
       v                              v
PATH A: Native ECG Path        PATH B: Model Path
       |                              |
QRS-specific Quality Gate      ECGFounder Preprocessing
       |                              |
R-peak Detection                Model-input Quality Gate
       |                              |
RR Interval Extraction          ECGFounder Backbone
       |                              |
RR Validation                   AF-specific Classification Head
       |                              |
HR / RR Observation              Rhythm Observation
       |                              |
       +--------------+---------------+
                      |
                      v
            Processing Result Aggregator
                      |
                      v
            Patient State / Event Detector
```

### 12.3 Path A：原生单导联路径

```text
Native ECG
  -> Raw Quality Assessment
  -> QRS Quality Gate
  -> R-peak Detection
  -> R-peak Validation
  -> RR Extraction
  -> RR Quality / Artifact Handling
  -> HR Observation
  -> RR Observation
```

要求：

- 尽量保留原始 200 Hz 采样坐标；
- 不因 ECGFounder 预处理失败而丢弃有效 R Peak / RR / HR；
- 每个 R Peak 必须保存原始 Stream 样本索引；
- RR 由相邻有效 R Peak 的时间差计算；
- 伪差、漏检、重复检出和不合理 RR 必须有独立质量标记；
- RR 清洗结果与原始 RR 结果分开保存；
- 不能把清洗后的 RR 当作原始观测。

### 12.4 Path B：模型路径

```text
Native ECG
  -> Single-lead Selection
  -> Model-specific Resampling (if required)
  -> ECGFounder Preprocessing
  -> Model-input Quality Gate
  -> ECGFounder Backbone
  -> AF-specific Classification Head
  -> Rhythm Observation
```

要求：

- 模型路径必须使用自己的 Preprocessing Profile；
- 不得把 Path A 的 RR 清洗策略隐式混入模型输入；
- 模型质量门控失败只影响模型路径；
- 模型失败不能删除 Path A 的有效 HR / RR；
- 任何模型输出必须声明 `score_semantics`；
- 未经校准的 score 不得命名为概率；
- 预训练模型的 embedding / backbone 输出不能直接命名为 AF diagnosis。

### 12.5 部分成功状态

```python
class ECGProcessingRunResult:
    run_id: str
    window_id: str

    raw_quality_status: str

    native_path_status: str
    # success / partial_success / failed / skipped

    model_path_status: str
    # success / partial_success / failed / skipped

    hr_observation_ids: list[str]
    rr_observation_ids: list[str]
    rhythm_observation_ids: list[str]

    processing_status: str
    # success / partial_success / failed

    failure_reasons: list[str]
    provenance: dict
```

例如：

- Path A 成功，Path B 失败：总体 `partial_success`，保留 HR / RR；
- Path A 失败，Path B 成功：总体 `partial_success`，保留 Rhythm；
- 两条路径均失败：总体 `failed`；
- Raw Quality 判定完全不可分析：按 Profile 跳过对应路径，并记录 `skipped_due_to_quality`。

---

# 第八部分：ECGFounder 单导联预处理与模型锁定

## 13. ECGFounder 预处理基线

### 13.1 官方单导联示例的可复用部分

ECGFounder 官方 `dataset.py` 中的 `LVEF_1lead_cls_Dataset`：

- 从 12 导联输入中选择 `Lead I`；
- 将数据整理成 `[channels, time]`；
- 调用 `filter_bandpass(data, 500)`；
- 之后执行 Z-score Normalization；
- 转成 Torch Tensor。

官方 `util.py` 的 `filter_bandpass` 包含：

1. 50 Hz Notch，`Q=30`；
2. 四阶 Butterworth 0.67–40 Hz Band-pass；
3. 两次滤波都使用 `filtfilt`；
4. 用约 0.4 秒的 Median Filter 估计 Baseline；
5. 从滤波结果中减去 Baseline。

### 13.2 必须注意的适配边界

官方 `LVEF_1lead_cls_Dataset` 示例不是一个完整的 IRIDIA-AF 200 Hz Streaming Adapter：

- 它的滤波调用使用 `fs=500`；
- 该单导联分类 Dataset 没有显式完成 IRIDIA-AF 的 200 Hz 到 500 Hz 重采样；
- 它也没有在该类中明确保证输入恰好为 10 秒 / 5,000 点；
- 不能把 `filter_bandpass(data, 500)` 直接用于未经重采样的 200 Hz 波形；
- 不能因为其他 Dataset 类出现 `self.fs=5000` 就认定单导联类自动完成了长度和采样率标准化。

因此 V1 必须把“Lead I 选择、采样率转换、滤波、Z-score、模型输入长度”作为独立、显式、可测试的 Preprocessing Profile。

### 13.3 V1 模型输入 Profile

如果选定的 1-lead 权重和模型配置要求 500 Hz、10 秒输入，则：

| 项目 | 要求 |
|---|---|
| Source Lead | Lead I |
| Source Sampling Rate | IRIDIA-AF 原始 200 Hz |
| Model Sampling Rate | 500 Hz |
| Model Duration | 10 s |
| Model Samples | 5,000 |
| Tensor Layout | `[batch, channels=1, time=5000]` |
| Filter | ECGFounder 对应版本的 50 Hz notch + 0.67–40 Hz band-pass + median baseline removal |
| Normalization | Z-score；均值和标准差计算范围必须固定 |
| Context | 保存左 / 右 Guard Context |
| Output Mapping | Model Sample 映射回原始 Stream Sample |

注意：上表中的 500 Hz / 5,000 点是**待选权重的模型输入契约**。在完成权重与代码核对之前，不能把它宣称为所有 ECGFounder 权重都必需的唯一输入形状。

### 13.4 ECGFounder Preprocessing Profile

```yaml
preprocessing_profile_id: ecgfounder_1lead_iridia_v1
version: "1.0"

source_lead: Lead I

source_sampling_rate_hz: 200
model_sampling_rate_hz: 500

window_duration_seconds: 10
model_input_samples: 5000

filter:
  notch:
    enabled: true
    frequency_hz: 50
    quality_factor: 30
    implementation: scipy.signal.filtfilt

  bandpass:
    enabled: true
    order: 4
    low_cutoff_hz: 0.67
    high_cutoff_hz: 40
    implementation: scipy.signal.filtfilt

  baseline:
    method: median_filter_subtraction
    kernel_seconds: 0.4
    kernel_rounding: odd_integer

normalization:
  method: z_score
  epsilon: 1.0e-8
  scope: per_window_per_lead

temporal_mode: bounded_lookahead
left_guard_samples: null
right_guard_samples: null

resampler:
  name: null
  version: null
  up: 5
  down: 2
  boundary_policy: null
```

Guard Context、Resampler 实现和模型输入形状在实际权重确定后冻结，不允许在不同实验中静默变更。

## 14. ECGFounder 代码、权重与输出语义锁定

### 14.1 代码版本

当前审查的官方仓库为：

`https://github.com/PKUDigitalHealth/ECGFounder`

本轮检查时记录的仓库最新 Commit 候选：

```text
04edac702b61c91face519774ddcc0cd712fef23
```

V1 实验必须将代码固定到具体 Commit，不得只记录 `master`。

至少保存：

- Git repository URL；
- Commit SHA；
- `dataset.py` 文件 SHA；
- `util.py` 文件 SHA；
- `finetune_model.py` 文件 SHA；
- `net1d.py` 文件 SHA；
- Python / PyTorch / SciPy 版本；
- 运行环境锁文件；
- 本地修改补丁及其 SHA256。

### 14.2 权重锁定

Hugging Face 模型仓库提供 1-lead 与 12-lead 权重。V1 单导联实验应使用经过确认的 1-lead 权重，不得误载入 12-lead 权重。

模型权重尚未在本轮下载和校验，因此 SHA256 必须留待真实下载后填写，不得猜测或用文件名代替校验值。

```yaml
model_artifact:
  model_name: ECGFounder
  checkpoint_name: 1_lead_ECGFounder.pth
  checkpoint_source: https://huggingface.co/PKUDigitalHealth/ECGFounder

  checkpoint_revision: null
  checkpoint_sha256: null
  checkpoint_file_size_bytes: null

  architecture_commit: 04edac702b61c91face519774ddcc0cd712fef23

  input_channels: 1
  input_sampling_rate_hz: null
  input_duration_seconds: null
  input_samples: null

  classification_head:
    task: AF
    trained_checkpoint_sha256: null
    class_mapping: null
    output_semantics: null
    calibration_method: null
```

### 14.3 预训练 Backbone 不等于 AF 分类器

官方 `ft_1lead_ECGFounder` 构造 `Net1D(in_channels=1, n_classes=...)`，加载预训练权重时排除原有 `dense.*` 参数，并重新初始化 `dense` 分类层。

因此：

- 预训练 Backbone 可以作为下游表示学习基础；
- 重新初始化后的分类头必须通过 AF 下游训练获得；
- 训练标签、类别顺序和损失函数必须记录；
- 模型输出维度不能仅根据 `n_classes` 推断类别含义；
- 必须保存 `class_mapping`；
- 必须确认输出是 logits、softmax probability、sigmoid probability 还是 embedding；
- 必须在验证集完成阈值选择和概率校准（如果需要）；
- 没有完成 AF 下游训练与验证前，不能把 ECGFounder 输出称为 AF 检测结果。

### 14.4 模型输出契约

```python
class RhythmModelOutput:
    model_id: str
    model_version: str

    checkpoint_sha256: str
    preprocessing_profile_id: str
    preprocessing_profile_version: str

    model_window_id: str

    raw_output: list[float]
    output_shape: list[int]

    class_mapping: dict

    score_semantics: str
    # logit / uncalibrated_score / calibrated_probability / embedding

    predicted_label: str | None
    calibrated_probability: float | None

    evidence_interval_start: float
    evidence_interval_end: float

    evidence_available_at: str

    model_quality_status: str
    uncertainty: dict | None
```

---

# 第九部分：AF Episode 聚合协议

## 15. Window-level Output 与 Episode-level Event 的区别

每个 SignalWindow 的 Rhythm Model Output 只是窗口级证据。

```text
SignalWindow
   |
   v
RhythmObservation
   |
   v
AF Candidate Evidence
   |
   v
Temporal Evidence Fusion
   |
   v
Event Aggregator
   |
   v
AF EventEpisode
```

不能把：

- 阳性窗口数当作 Episode 数；
- 阳性窗口时长之和当作 AF duration；
- 一个窗口级 AF score 当作完整 Episode；
- 第一个阳性窗口的开始时间直接称为精确 AF onset；
- 最后一个阳性窗口的结束时间直接称为精确 AF termination。

## 16. 重叠窗口的时间融合

### 16.1 采用 Stride-sized Temporal Cells

V1 基础窗口为 10 秒，步长为 5 秒。因此将连续时间划分为 5 秒 Temporal Cell：

```text
C0 = [0, 5)
C1 = [5, 10)
C2 = [10, 15)
C3 = [15, 20)
...
```

每个 10 秒窗口覆盖两个相邻 Cell。

例如：

```text
W0 = [0, 10)
W1 = [5, 15)

C0 = [0, 5)    covered by W0
C1 = [5, 10)   covered by W0 and W1
C2 = [10, 15)  covered by W1
```

### 16.2 Cell 证据聚合

对每个 Temporal Cell：

1. 找到完整覆盖该 Cell 的 RhythmObservation；
2. 排除尚未到达 Replay Watermark 的结果；
3. 排除质量不允许分析的结果；
4. 按 Score Semantics 选择融合方式；
5. 产生 `positive`、`negative`、`indeterminate` 或 `unobservable` 状态。

若分数经过验证集校准为概率：

```python
cell_score = mean(calibrated_probabilities)
cell_state = threshold(cell_score, theta_cell)
```

若分数未经校准：

- 先使用验证集冻结的 score threshold 转换为窗口级正 / 负判断；
- 对可用窗口进行投票；
- 正票多于负票时为 positive；
- 负票多于正票时为 negative；
- 票数相等时为 indeterminate；
- 无有效窗口时为 unobservable。

**重叠窗口的投票是时间证据融合，不代表独立样本。** 不得把重叠窗口当作相互独立的观测计算置信区间或重复累计时长。

### 16.3 手算示例：两个阳性窗口

```text
W0 = [0, 10)  AF positive
W1 = [5, 15)  AF positive
```

Temporal Cells：

| Cell | 覆盖窗口 | 结果 |
|---|---|---|
| `[0,5)` | W0 | Positive |
| `[5,10)` | W0、W1 | Positive |
| `[10,15)` | W1 | Positive |

最终时间并集：

```text
[0,10) union [5,15) = [0,15)
```

因此：

- AF support duration = 15 秒；
- 不是 20 秒；
- 不应把两个 10 秒窗口的 duration 相加；
- 事件边界仍只是窗口证据支持的粗粒度边界。

## 17. Episode Start / Continue / End

### 17.1 状态机

```text
NO_EVENT
   |
   | positive cells satisfy start condition
   v
CANDIDATE
   |
   | confirmation condition satisfied
   v
ACTIVE
   |
   | known negative / indeterminate / unobservable
   v
PENDING_END or INTERRUPTED
   |
   | end condition satisfied
   v
RESOLVED
```

具体状态名称可以与原 Event Lifecycle Schema 对齐，但以下语义必须保留：

- `candidate`：证据尚未满足 Episode 确认条件；
- `active`：当前有持续阳性证据；
- `resolved`：观察到足够的结束证据；
- `interrupted_by_unobservable_gap`：数据缺失或质量不可分析，不能确认事件是否继续；
- `right_censored_at_record_end`：记录结束时事件仍未观察到终止；
- `left_censored_at_record_start`：记录开始时事件已经处于活动状态。

### 17.2 可配置参数

```yaml
event_aggregation_profile_id: iridia_af_episode_v1
version: "1.0"

temporal_cell_seconds: 5

score_threshold: null
score_semantics: null

start_confirm_cells: null
end_confirm_cells: null

max_bridge_known_negative_seconds: 0
max_bridge_indeterminate_seconds: 0
max_bridge_unobservable_seconds: 0

minimum_episode_duration_seconds: null

match_iou_threshold: null
onset_tolerance_seconds: null
termination_tolerance_seconds: null
```

除基础窗口与 Cell 时长外，其余阈值均需要在验证集上选择后冻结。

### 17.3 Known Negative Gap 与 Unobservable Gap 必须分开

**Known Negative Gap**

- 信号存在；
- 质量满足分析条件；
- 工具明确给出非 AF 证据。

它可以按配置允许短时桥接，但桥接区间必须单独保存，不能计入 AF-positive duration。

**Unobservable Gap**

- 原始数据缺失；
- Stream Gap；
- 信号质量不允许分析；
- 处理上下文不足；
- 工具输出不可用。

V1 默认：

```yaml
max_bridge_unobservable_seconds: 0
```

不允许仅因为 Gap 很短就自动认为 AF 持续。

遇到 Unobservable Gap：

- 当前 Episode 结束可观测部分；
- 标记 `interrupted_by_unobservable_gap`；
- 后续重新出现 AF 证据时创建新的可观测 Episode Fragment；
- 用 `possible_continuation_of` 关联前后片段；
- 不把未知区间纳入 AF duration；
- 不宣称该区间内 AF 连续或终止。

### 17.4 Episode 的时间与持续时间字段

```python
class AFEventEpisode:
    event_id: str
    patient_id: str
    monitoring_context_id: str

    event_type: str  # AF

    estimated_onset_time: float | None
    estimated_termination_time: float | None

    observed_support_intervals: list[tuple[float, float]]
    bridged_known_negative_intervals: list[tuple[float, float]]
    unobservable_intervals: list[tuple[float, float]]

    episode_span_duration_seconds: float | None
    af_supported_duration_seconds: float

    lifecycle_status: str
    continuity_status: str

    first_detection_available_at: str | None
    episode_confirmed_available_at: str | None
    termination_decision_available_at: str | None

    possible_continuation_of: list[str]

    source_candidate_ids: list[str]
    source_observation_ids: list[str]
    source_window_ids: list[str]

    aggregation_profile_id: str
    aggregation_profile_version: str
```

其中：

- `episode_span_duration_seconds` = 估计结束时间 - 估计起始时间；
- `af_supported_duration_seconds` = 所有 AF-positive support interval 的时间并集长度；
- 两者可以不同；
- Known Negative Bridge 不计入 AF-supported duration；
- Unobservable Interval 不计入 AF-supported duration；
- Episode 在记录末端仍活动时，不得把记录结束时间冒充 AF 生理终止时间。

### 17.5 记录结束时未终止的事件

如果 Replay 到达记录尾部时 Episode 仍为 Active：

```text
lifecycle_status = right_censored_at_record_end
estimated_termination_time = null
observed_until_time = record_end_time
```

系统可以报告：

- 事件至少持续到最后一个可观测阳性 Cell；
- 已观测 AF-supported duration；
- 记录结束时未观察到 termination。

不得把记录尾部自动作为 AF termination，也不得用该事件计算精确完整的 AF episode duration。

---

# 第十部分：AF Episode Evaluation Protocol

## 18. 评价输入与时间范围

评价输入必须分成三套对象：

1. **Reference Episode Set：** 数据集提供的 AF 参考事件；
2. **Predicted Episode Set：** 系统 Event Aggregator 生成的事件；
3. **Benchmark Evaluation Mask：** 与被测模型预测无关、事先冻结的可评价时间掩码。

### 18.1 Benchmark Mask 不能由被测模型自己决定

如果把被测模型自己的 Quality Gate 输出直接作为评价分母，模型可能通过拒绝困难窗口缩小分母，从而人为提高指标。

因此：

- Runtime AF burden 可以使用系统自身的 analysis-eligible time；
- Benchmark AF burden 必须使用独立冻结的 `benchmark_evaluable_mask`；
- 该 Mask 应由原始数据可用性、已知损坏区间和独立质量审查规则构建；
- 在 IRIDIA-AF 没有完整逐窗质量 Ground Truth 的情况下，至少应排除确定的数据缺失和损坏区间，并明确该 Mask 的局限；
- 模型自身的质量拒绝时长应另行报告为 `system_abstained_duration`；
- 模型拒绝分析不能自动把参考 AF 时间从 Benchmark 中删掉。

### 18.2 时间并集原则

所有时间时长都按区间并集计算：

```python
duration(union(intervals))
```

禁止：

```python
sum(window_duration for window in overlapping_windows)
```

对重复、重叠、乱序或多来源窗口，应先映射到统一 Stream 时间轴并去重，再计算时长。

## 19. Event 一对一匹配

### 19.1 IoU 定义

对于预测 Episode \(P_i\) 和参考 Episode \(G_j\)：

\[
IoU(P_i,G_j)=
\frac{|P_i\cap G_j|}{|P_i\cup G_j|}
\]

所有区间均采用左闭右开语义。

### 19.2 匹配规则

1. 在同一 Patient / Monitoring Context / Benchmark 时间范围内建立预测与参考 Episode 的二分图；
2. 只有满足 `IoU >= tau_match` 的预测-参考配对才是候选匹配；
3. 使用最大基数一对一匹配；
4. 在最大基数相同的情况下，最大化匹配总 IoU；
5. 一个预测 Episode 最多匹配一个参考 Episode；
6. 一个参考 Episode 最多匹配一个预测 Episode；
7. 未匹配预测为 FP；
8. 未匹配参考为 FN；
9. 阈值 `tau_match` 只能在验证集选择并冻结。

不能用“一个预测事件与多个参考事件都有重叠”来把多个参考事件全部算作 TP。

### 19.3 事件级指标

\[
Sensitivity_{event}=\frac{TP}{TP+FN}
\]

\[
PPV_{event}=\frac{TP}{TP+FP}
\]

\[
F1_{event}=
2\cdot
\frac{PPV_{event}\cdot Sensitivity_{event}}
{PPV_{event}+Sensitivity_{event}}
\]

另外报告：

- Reference Episode Count；
- Predicted Episode Count；
- Matched Episode Count；
- Split Event Count；
- Merged Event Count；
- Duplicate Event Rate；
- False Alerts per Evaluable Hour。

## 20. 边界误差与检测延迟

### 20.1 Onset Error

对匹配 Episode：

\[
OnsetError_i =
t^{pred}_{onset,i} - t^{ref}_{onset,i}
\]

报告：

- Mean Absolute Onset Error；
- Median Absolute Onset Error；
- Signed Onset Bias；
- 绝对误差分布和分位数。

### 20.2 Termination Error

\[
TerminationError_i =
t^{pred}_{end,i} - t^{ref}_{end,i}
\]

同样报告 Mean / Median Absolute Error、Signed Bias 和分位数。

右删失或左删失事件不应伪造不存在的边界。只对可观察且可匹配的边界计算对应误差。

### 20.3 Detection Latency

```python
detection_latency_seconds = (
    first_detection_event_equivalent_time
    - reference_onset_event_time
)
```

至少报告：

- Median Detection Latency；
- P90 Detection Latency；
- P95 Detection Latency；
- First Detection Latency；
- Episode Confirmation Latency；
- Processing Wall Latency。

Detection Latency 必须包含：

- Window Duration；
- Window Stride；
- Guard Context；
- Model Processing；
- Event Confirmation。

不能用 `posthoc_onset_estimate` 代替 `first_detection_available_at` 计算延迟。

## 21. AF Burden 与 Coverage

### 21.1 Runtime AF Burden

在真实运行时，系统可以按自己的质量策略计算：

\[
T_{system-valid} =
\left|
\bigcup analysis\_eligible\_intervals
\right|
\]

\[
T_{AF-support} =
\left|
\bigcup AF\_positive\_support\_intervals
\cap system\_valid
\right|
\]

\[
AFBurden_{runtime} =
\frac{T_{AF-support}}{T_{system-valid}}
\]

同时报告：

\[
Coverage_{runtime} =
\frac{T_{system-valid}}{T_{elapsed}}
\]

分母未知时，AF burden 必须返回 null / not estimable，不得补造。

### 21.2 Benchmark AF Burden

Benchmark 使用独立固定的评价掩码：

\[
T_{benchmark} =
\left|
\bigcup benchmark\_evaluable\_intervals
\right|
\]

\[
T^{ref}_{AF} =
\left|
\bigcup reference\_AF\_intervals
\cap benchmark\_mask
\right|
\]

\[
T^{pred}_{AF} =
\left|
\bigcup predicted\_AF\_support\_intervals
\cap benchmark\_mask
\right|
\]

\[
AFBurden_{ref} =
\frac{T^{ref}_{AF}}{T_{benchmark}}
\]

\[
AFBurden_{pred} =
\frac{T^{pred}_{AF}}{T_{benchmark}}
\]

\[
AFBurdenError =
|AFBurden_{pred}-AFBurden_{ref}|
\]

同时报告：

\[
SystemCoverage =
\frac{
|system\_analysis\_eligible\cap benchmark\_mask|
}{
T_{benchmark}
}
\]

在 Benchmark Mask 内，被测系统拒绝分析的时间不能从分母中静默删除。必须同时报告系统覆盖率，以暴露模型通过 Abstention 避开困难时间段的情况。

### 21.3 Elapsed-time AF Burden

如果需要报告：

\[
AFBurden_{elapsed} =
\frac{T_{AF-support}}{T_{elapsed}}
\]

则必须明确：

- 这是基于整个监测时间的统计；
- 若有不可观测区间，可能只是 AF burden 的下界或不完整估计；
- 不得将其与 Valid-time AF burden 混为同一个指标；
- 低覆盖率下应标记 `lower_bound` 或 `not_estimable`。

### 21.4 运行时和评价时的分母不能混淆

| 目的 | 分母 |
|---|---|
| Runtime Patient State | 系统自身 analysis-eligible time |
| Benchmark AF Burden | 固定 benchmark evaluable time |
| Monitoring Coverage | 可评价时长 / 预期监测时长 |
| False Alerts per Hour | 固定 benchmark evaluable hours |
| Censored Event Analysis | 仅使用可观测的时间投影，并单独报告 |

## 22. Duration-based Metrics

除 Event-level 指标外，还应报告基于时间并集的指标。

在固定 Benchmark Mask 上：

\[
DurationSensitivity =
\frac{
|P_{AF}\cap G_{AF}\cap M|
}{
|G_{AF}\cap M|
}
\]

\[
DurationPPV =
\frac{
|P_{AF}\cap G_{AF}\cap M|
}{
|P_{AF}\cap M|
}
\]

其中：

- \(P_{AF}\) 为预测 AF-positive 支持区间；
- \(G_{AF}\) 为参考 AF 区间；
- \(M\) 为固定 Benchmark Mask。

Duration-based Metrics 不等于 Event-level Sensitivity / PPV。二者必须分开报告。

## 23. 低质量、缺失和 Censoring 的评价规则

### 23.1 参考 Episode 穿过 Unobservable Gap

若一个参考 Episode 穿过已知缺失或不可评价区间：

- 保存原始参考 Episode ID；
- 生成它在 Benchmark Mask 上的可观测投影；
- 标记 `reference_episode_observability=partial`；
- 不把未知区间当作 AF-positive 或 AF-negative；
- 严格 Event-level Boundary Benchmark 中，将该 Episode 标记为 censored，并单独报告；
- Duration-based Benchmark 只在固定可评价区间上比较。

### 23.2 预测 Episode 穿过 Unobservable Gap

- 不允许预测系统无证据地宣称 Gap 内 AF 持续；
- Event Aggregator 默认将 Gap 两侧作为不同的可观测 Fragment；
- 可通过 `possible_continuation_of` 保留潜在连续关系；
- 不把未知区间计入 AF-supported duration；
- 对应的参考事件如果跨 Gap，则按 Censored 规则评价。

### 23.3 Quality Abstention

如果模型质量门控拒绝一个 Benchmark Mask 内的窗口：

- 记录 `system_abstained_duration`；
- 不从固定 Benchmark Mask 中删除；
- 不将拒绝窗口自动标成 Normal；
- 报告 System Coverage；
- 在 AF Duration / Burden 评价中，不能静默缩小分母。

---

# 第十一部分：四个必须通过的手算样例

## 24. 样例 A：跨 24 小时文件边界

假设：

- 200 Hz；
- File 0 长度为 17,280,000 samples（24 小时）；
- AF onset 在 File 0 的 sample 17,279,000；
- AF termination 在 File 1 的 sample 2,000；
- File 1 与 File 0 连续；
- termination sample 指向第一个 NSR QRS，按右开边界处理。

则：

```text
start_stream_sample = 17,279,000
end_stream_sample   = 17,280,000 + 2,000
                    = 17,282,000

AF samples = 3,000
AF duration = 3,000 / 200 = 15 seconds
```

SourceSpan：

| File | File-local interval | Sample Count |
|---|---|---:|
| File 0 | `[17,279,000, 17,280,000)` | 1,000 |
| File 1 | `[0, 2,000)` | 2,000 |
| Total | `[17,279,000, 17,282,000)` | 3,000 |

预期：

- Event ID 只有一个；
- File boundary 不关闭 Event；
- Episode Duration = 15 s；
- 不能在 File 0 结束时创建一个假 termination；
- 下游查询应能从一个 Episode 回溯两个 SourceSpan。

## 25. 样例 B：跨不可观测 Gap

假设参考 AF Episode：

```text
Reference AF = [100, 160)
```

其中：

```text
Unobservable Gap = [120, 130)
```

系统默认不桥接 Unobservable Gap。

预测可观测支持：

```text
Predicted Fragment A = [100, 120)
Predicted Fragment B = [130, 160)
```

预期：

- 不声称 `[120,130)` 内 AF 连续；
- Fragment A 与 Fragment B 默认是两个可观测 Event Fragment；
- Fragment B 可记录 `possible_continuation_of=Fragment A`；
- Fragment A 的 AF-supported duration = 20 s；
- Fragment B 的 AF-supported duration = 30 s；
- 两段合计的可观测 AF-supported duration = 50 s；
- 不可观测的 10 s 不计入 AF duration；
- 原始参考 Episode 在严格事件边界评价中标记 Censored；
- Duration-based 评价只在可观测区间比较；
- Coverage 单独报告。

## 26. 样例 C：一次参考事件被预测拆成两次

假设：

```text
Reference:
G1 = [100, 200)

Predictions:
P1 = [100, 145)
P2 = [155, 200)
```

为了手算，假设本例临时使用：

```text
tau_match = 0.30
```

则：

```text
IoU(P1, G1) = 45 / 100 = 0.45
IoU(P2, G1) = 45 / 100 = 0.45
```

两个预测都达到匹配门槛，但一对一匹配只能选一个。

结果：

- TP = 1；
- FP = 1；
- FN = 0；
- Event Sensitivity = 1.0；
- Event PPV = 0.5；
- Event F1 = 0.667；
- Split Event Count = 1。

不能把 P1、P2 都计为 TP。

## 27. 样例 D：两个参考事件被预测合并

假设：

```text
References:
G1 = [100, 140)
G2 = [160, 200)

Prediction:
P1 = [100, 200)
```

为了手算，仍使用示例阈值：

```text
tau_match = 0.30
```

则：

```text
IoU(P1, G1) = 40 / 100 = 0.40
IoU(P1, G2) = 40 / 100 = 0.40
```

一个预测只能匹配一个参考事件。

结果：

- TP = 1；
- FP = 0；
- FN = 1；
- Event Sensitivity = 0.5；
- Event PPV = 1.0；
- Event F1 = 0.667；
- Merge Event Count = 1。

**注意：** 本例的 `tau_match=0.30` 只用于展示匹配算法。真实 V1 阈值必须在验证集上选择并冻结。

---

# 第十二部分：阈值、数据划分与统计报告

## 28. 阈值选择与冻结

所有影响 Episode 数量、边界和告警的阈值都必须集中配置：

- 模型 score threshold；
- Cell positive threshold；
- Start confirmation cells；
- End confirmation cells；
- Known Negative Bridge Duration；
- Indeterminate Bridge Duration；
- Minimum Episode Duration；
- Event Match IoU Threshold；
- Onset / Termination Tolerance；
- Quality Gate Threshold。

规则：

1. 按患者级划分 Train / Validation / Test；
2. 在 Validation 上选择模型阈值和 Event Aggregation 参数；
3. 保存完整参数、验证集清单和选择准则；
4. 冻结 `event_aggregation_profile_id` 与版本；
5. Test 只运行冻结后的配置；
6. 若根据 Test 结果修改参数，必须定义新实验版本，不得继续把同一 Test 结果当作独立最终评价。

建议预先定义阈值选择目标，例如：

- 最大化 Event F1；
- 或在满足最低 Event Sensitivity 的条件下最小化 False Alerts per Hour；
- 或在满足可接受 Detection Latency 的条件下最大化 Event PPV。

具体目标应根据研究问题和专家意见预注册，不在本文中假设临床阈值。

## 29. 患者级数据划分

- IRIDIA-AF 同一 `patient_id` 的所有记录必须位于同一个 Split；
- 同一记录的所有窗口必须位于同一个 Split；
- Noise Holter 同一受试者的所有片段和导联必须位于同一个 Split；
- AFDB 作为独立辅助数据或外部验证，不应未经说明混入 IRIDIA-AF 随机划分；
- 所有 Split 保存版本化 Manifest；
- 置信区间 Bootstrap 应以患者为抽样单位，而不是把高度相关的窗口当作独立患者样本。

## 30. V1 必须报告的指标

| 层级 | 指标 | 说明 |
|---|---|---|
| 数据接入 | Record / File / Sample Count Accuracy | 与来源元数据核对 |
| 数据接入 | SourceSpan Mapping Correctness | 跨文件样本映射正确性 |
| Streaming | Window Generation Correctness | 窗口起止、步长和重叠 |
| Streaming | Duplicate / Missing Window Rate | 去重和漏窗 |
| Replay | Checkpoint Recovery Correctness | 崩溃恢复 |
| Replay | Evidence Availability Correctness | 证据可用时间不早于依赖样本 |
| 信号质量 | Quality Classification | Clean / N1 / N2 或相应类别 |
| 信号质量 | Abstention Rate / Coverage | 拒绝率与覆盖率 |
| 窗口检测 | Window Sensitivity / PPV | 辅助指标，不替代事件级 |
| 事件检测 | Event Sensitivity | 一对一匹配 |
| 事件检测 | Event PPV | 一对一匹配 |
| 事件检测 | Event F1 | 事件级综合 |
| 事件边界 | Onset MAE / Median AE | 匹配事件 |
| 事件边界 | Termination MAE / Median AE | 匹配事件 |
| 事件延迟 | First Detection Latency | 首次可用检测 |
| 事件延迟 | Confirmation Latency | Episode 确认 |
| 事件管理 | Split / Merge / Duplicate Rate | 事件生命周期 |
| 纵向统计 | AF Duration Error | 时间并集 |
| 纵向统计 | AF Burden Absolute Error | 固定 Benchmark 分母 |
| 纵向统计 | Duration Sensitivity / PPV | 时间级 |
| 纵向统计 | Coverage | 有效数据覆盖率 |
| 误告警 | False Alerts per Evaluable Hour | 使用固定 Benchmark 时间 |
| 系统可靠性 | Partial Success / Recovery | 两条 Pipeline 独立失败与恢复 |
| Agent | Evidence Provenance Completeness | 报告证据来源完整性 |
| Agent | Temporal Consistency | 不使用未来信息 |
| Agent | Unsupported Claim Rate | 无证据结论比例 |

---

# 第十三部分：端到端验收用例

## 31. P0：真实跨文件记录验收

这是 V1 进入 AF 模型实验前的第一项集成验收。

```text
IRIDIA-AF HDF5
    |
    v
Record Manifest
    |
    v
File Index Mapping
    |
    v
Logical Stream
    |
    v
SourceSpan
    |
    v
10s Window / 5s Stride
    |
    v
Window Persistence
    |
    v
Replay Checkpoint
    |
    v
Crash & Resume
```

验收：

- [ ] 选择至少一条真实跨 24 小时文件的记录；
- [ ] 文件长度与 `record_n_files`、`record_n_samples` 一致；
- [ ] `start_file_index` / `end_file_index` 能映射到正确文件；
- [ ] `start_qrs_index` / `end_qrs_index` 能映射到正确 Stream Sample；
- [ ] 生成的跨文件 SourceSpan 总样本数正确；
- [ ] 10 秒窗口、5 秒步长正常生成；
- [ ] 相邻窗口重叠 50%；
- [ ] Window Receiver 不拒绝合法重叠窗口；
- [ ] 文件边界不导致 Grid 重新对齐；
- [ ] Window ID 稳定且可重复计算；
- [ ] Checkpoint 崩溃恢复后不漏窗、不重复累计。

## 32. P0：重叠窗口验收

- [ ] 对连续 10 秒 / 5 秒窗口生成固定 Window Grid；
- [ ] 相邻窗口起点差为 5 秒；
- [ ] 相邻窗口重叠 5 秒；
- [ ] 同一原始样本允许被多个 Window 引用；
- [ ] 重复提交相同 Window ID 不重复持久化；
- [ ] 不同 Window ID 即使共享 50% 样本也不能互相去重；
- [ ] 尾窗不完整时明确记账；
- [ ] Gap 不被补成正常样本；
- [ ] 跨 Gap Window 被拒绝或标记不可分析。

## 33. P0：Replay 证据可用时间验收

- [ ] `window_end_event_time` 与 `evidence_available_at` 分离；
- [ ] `required_input_end_sample` 正确；
- [ ] 右 Guard 未到达前不能发布依赖该 Guard 的结果；
- [ ] Agent 无法读取 Watermark 之后的波形；
- [ ] Replay 速度改变时 Event Time 不变；
- [ ] 1x 与加速 Replay 的事件起止时间一致；
- [ ] 加速 Replay 的墙钟处理时间单独记录；
- [ ] Retrospective 输出不进入实时延迟统计；
- [ ] Detection Latency 使用首次可用检测时间，而不是事后 onset。

## 34. P0：Event Aggregator 验收

- [ ] 两个重叠阳性窗口的时间并集正确；
- [ ] 重叠窗口不重复累计 AF duration；
- [ ] Window-level Candidate 与 Episode 分离；
- [ ] 多个连续阳性 Cell 能形成一个 Episode；
- [ ] 短暂已知阴性间隔按 Profile 决定是否桥接；
- [ ] 已知阴性桥接时不把桥接时长计入 AF-supported duration；
- [ ] Unobservable Gap 默认不桥接；
- [ ] 跨文件连续事件保持同一 Event ID；
- [ ] 记录结束时未终止事件标记 Right Censored；
- [ ] Episode 更新保留历史版本与来源。

## 35. P0：Evaluation 验收

- [ ] Reference Episode 使用正确右开边界；
- [ ] Prediction Episode 使用统一时间轴；
- [ ] 预测与参考进行一对一匹配；
- [ ] Split Event 不能被重复计为多个 TP；
- [ ] Merge Event 不能同时匹配多个参考事件；
- [ ] Onset / Termination Error 只对匹配且可观察边界计算；
- [ ] Detection Latency 使用 Evidence Availability；
- [ ] AF burden 使用固定 Benchmark Mask；
- [ ] Coverage 与 AF burden 同时报告；
- [ ] Censored Episode 单独统计；
- [ ] False Alerts per Hour 使用固定评价时长；
- [ ] Threshold Profile 在测试集运行前冻结。

## 36. P1：Pipeline 独立失败验收

- [ ] Path A 成功、Path B 失败时 HR / RR 仍保留；
- [ ] Path B 成功、Path A 失败时 Rhythm 仍保留；
- [ ] 单条路径失败不导致另一条路径重复运行；
- [ ] Processing Run 明确记录 `partial_success`；
- [ ] 模型预处理失败能追溯到具体 Profile / Guard / Resampling；
- [ ] 模型输出含权重 SHA256、模型版本和 score semantics；
- [ ] Ground Truth 标签不进入 Runtime Pipeline。

---

# 第十四部分：建议的实施顺序

## 37. 第一阶段：先修正窗口重叠语义

当前原型若拒绝与上一窗口重叠的窗口，必须先调整：

- Window Receiver；
- Window Identity；
- Checkpoint；
- Window Persistence；
- State Update；
- Event Aggregator 的时间去重。

在重叠窗口验收通过前，不应进入正式 AF Episode 实验。

## 38. 第二阶段：完成跨文件数据映射

先选一条真实 IRIDIA-AF 记录，完成：

- HDF5 Manifest；
- `record_n_files`；
- File Index；
- SourceSpan；
- AF Annotation；
- Calibration Mapping；
- 跨文件 Window。

重点检查：

- 一个 Window 跨两个文件；
- 一个 AF Episode 跨两个文件；
- 一个 AF Episode 跨三个文件；
- 文件末尾和下一个文件开头的时间是否连续。

## 39. 第三阶段：Replay 提交与恢复

实现：

- Payload 不可变存储；
- Window Metadata；
- Transactional Outbox；
- Stable Idempotency Key；
- Checkpoint Cursor；
- 崩溃注入与恢复测试。

## 40. 第四阶段：固定证据可用时间

完成：

- `filtfilt` 有界上下文策略；
- 左右 Guard Context；
- Replay Watermark；
- `evidence_available_at`；
- 首次检测时间；
- Agent As-of 查询。

## 41. 第五阶段：接入 ECG Processing Pipeline

先实现 Path A 和 Path B 的独立接口：

- Path A 原生 QRS / RR / HR；
- Path B ECGFounder preprocessing / AF head；
- Raw Quality Assessment；
- Model-specific Quality Gate；
- Partial Success；
- Provenance。

模型权重和输出语义锁定后，再开展 AF 模型训练和验证。

## 42. 第六阶段：Event Aggregation 与 Evaluation

按本文：

- Temporal Cell Fusion；
- Event Lifecycle；
- Known Negative / Unobservable Gap；
- Censoring；
- One-to-one Matching；
- AF burden；
- Detection Latency；
- Threshold Freeze。

完成手算样例和自动化测试后，再开展全量 Replay。

---

# 第十五部分：待完成审计清单

## 43. 数据文件级审计

| 项目 | 当前状态 |
|---|---|
| IRIDIA-AF 全量文件清单 | 待执行 |
| 每条记录的 HDF5 Dataset Key / Shape | 待执行 |
| 每个 HDF5 文件真实样本数 | 待执行 |
| `record_n_files` 与实际文件数量 | 待执行 |
| 校准段实际分布 | 待执行 |
| `start_qrs_index` / `end_qrs_index` 基数与单位 | 待执行 |
| 跨文件 Episode 映射 | 待执行 |
| `af_duration` 与索引换算一致性 | 待执行 |
| AFDB 例外记录文件清单 | 待执行 |
| AFDB 零值缺失块的精确位置 | 待执行 |
| AFDB 07859 Annotation Variant | 待执行 |
| Noise Holter 片段长度、采样率和导联分布 | 待执行 |
| Noise Holter `.hea` 注释白名单测试 | 待执行 |

## 44. 模型与处理 Profile 审计

| 项目 | 当前状态 |
|---|---|
| ECGFounder Commit SHA | 已记录候选 |
| ECGFounder `dataset.py` / `util.py` / `net1d.py` 文件 SHA | 待纳入实验 Manifest |
| 1-lead 权重下载 | 待执行 |
| 1-lead 权重 SHA256 | 待执行 |
| 模型输入采样率与长度 | 待确认 |
| 200 Hz 到模型采样率重采样实现 | 待锁定 |
| `filtfilt` 左 / 右 Guard | 待实验确定 |
| 有界上下文与完整记录滤波误差 | 待执行 |
| AF-specific Classification Head | 待训练 |
| AF Class Mapping | 待确认 |
| Score Calibration | 待验证 |
| Threshold Profile | 待验证集冻结 |

---

# 第十六部分：最终工程决策

本补充规范将 V1 AF Episode 实验固定为以下链路：

```text
Dataset Manifest
    |
    v
Runtime / Evaluation Data Separation
    |
    v
Canonical Sample Index Mapping
    |
    v
Logical Stream + SourceSpan
    |
    v
10s Window / 5s Stride
    |
    v
Bounded-lookahead Replay
    |
    v
Evidence Availability Control
    |
    v
Independent ECG Processing Paths
    |                         |
    v                         v
R-peak / RR / HR          ECGFounder / AF Head
    |                         |
    +------------+------------+
                 |
                 v
         Rhythm / AF Candidate
                 |
                 v
       Temporal Cell Aggregation
                 |
                 v
           AF EventEpisode
                 |
                 v
       Patient State / Event Store
                 |
                 v
      One-to-one Event Evaluation
                 |
                 v
  Latency / Boundary / Burden / Coverage
```

核心决策：

1. 所有时间区间采用左闭右开语义。
2. 原始文件索引、逻辑 Stream 索引、窗口局部索引和模型派生索引严格分离。
3. SourceSpan 的样本数必须与逻辑窗口长度一致。
4. 10 秒窗口、5 秒步长是有意重叠，不得拒绝或重复计时。
5. Window Grid 由固定 Anchor 决定，不能随 Chunk 到达漂移。
6. 尾窗、Gap、乱序、重复和跨文件都必须有显式状态。
7. `filtfilt` 的未来上下文必须进入 Evidence Availability 计算。
8. Agent 只能读取 Replay Watermark 之前已可用的证据。
9. Window 持久化、Outbox 发布和 Checkpoint 推进必须有明确提交边界。
10. 原生 QRS/RR/HR 与 ECGFounder 模型路径必须可以独立失败。
11. ECGFounder 预处理、代码、权重、模型输出和 AF 分类头必须分别锁定。
12. 重叠窗口先转成时间 Cell，再形成 Episode。
13. 已知阴性 Gap 与不可观测 Gap 分开处理。
14. 记录结束时未终止的 Episode 必须标记 Censored。
15. Event Evaluation 使用一对一匹配，不能把一个事件拆分或合并造成的错误隐藏掉。
16. Runtime AF burden 与 Benchmark AF burden 的分母分开定义。
17. Benchmark Mask 必须独立于被测模型自身的质量拒绝结果。
18. 所有阈值必须在验证集选择并在测试前冻结。
19. 置信区间按患者级抽样，不能将重叠窗口当作独立样本。
20. 本文档完成不等于已完成数据文件级审计或代码验收。

**第一项实际工程验收应当是：选择一条真实的 IRIDIA-AF 跨文件记录，完成 HDF5 接入 → SourceSpan 映射 → 10 秒 / 5 秒重叠切窗 → Window 持久化 → Replay Checkpoint 崩溃恢复。** 这一链路通过后，再接入 ECGFounder AF 模型与完整 Event Evaluation。

---

# 参考资料

## A. IRIDIA-AF

1. Gilon C, Grégoire JM, Mathieu M, Carlier S, Bersini H. *IRIDIA-AF, a large paroxysmal atrial fibrillation long-term electrocardiogram monitoring database*. Scientific Data, 2023.  
   https://www.nature.com/articles/s41597-023-02621-1
2. IRIDIA-AF v1.0.1 Dataset. Zenodo.  
   https://zenodo.org/records/8405941
3. IRIDIA-AF Official Repository.  
   https://github.com/cedricgilon/iridia-af
4. IRIDIA-AF `record.py` reference implementation.  
   https://github.com/cedricgilon/iridia-af/blob/main/iridia_af/record.py

## B. AFDB

5. MIT-BIH Atrial Fibrillation Database v1.0.0. PhysioNet.  
   https://physionet.org/content/afdb/1.0.0/

## C. Noise Holter

6. Fleury Q, Dubois R, Christophle-Boulard S, Extramiana F, Maison-Blanche P. *Noise Holter Database: a multi-device, multi-arrhythmia real-world clinical ECG signal quality benchmark*. PhysioNet v1.0.0, 2026.  
   https://physionet.org/content/noise-holter-database/1.0.0/

## D. ECGFounder

7. ECGFounder Official Repository.  
   https://github.com/PKUDigitalHealth/ECGFounder
8. ECGFounder `dataset.py`.  
   https://github.com/PKUDigitalHealth/ECGFounder/blob/master/dataset.py
9. ECGFounder `util.py`.  
   https://github.com/PKUDigitalHealth/ECGFounder/blob/master/util.py
10. ECGFounder `finetune_model.py`.  
    https://github.com/PKUDigitalHealth/ECGFounder/blob/master/finetune_model.py
11. ECGFounder Pretrained Weights.  
    https://huggingface.co/PKUDigitalHealth/ECGFounder

---

**文档状态：V1.1 Addendum，工程补充规范。**  
下一步不应继续增加抽象模块，而应先用一条真实跨文件 IRIDIA-AF 记录完成 §31 的 P0 验收，并据此修正现有 Window Receiver、SourceSpan、Replay Checkpoint 和 Event Aggregator 实现。
