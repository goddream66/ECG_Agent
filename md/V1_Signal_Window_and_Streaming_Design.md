# ECG Agent V1：Signal Window 与 Streaming 设计

**文件名：** `V1_Signal_Window_and_Streaming_Design.md`  
**文档版本：** V1.0  
**日期：** 2026-12-02  
**状态：** V1 工程详细设计基线（待实现与数据验证）  
**所属阶段：** 第一阶段——基础数据与患者状态  
**上游文档：**
- `ECG_Agent_General_Longitudinal_Monitoring_V1.0.md`
- `V1_Use_Case_and_Dataset_Selection.md`
- `V1_Data_Schema_and_Adapter_Design.md`

---

# 0. 文档目的与核心决策

## 0.1 文档目的

本文档定义 ECG Agent V1 的信号分块读取、连续数据流组装、时间连续性维护、Signal Window 生成和 Offline Replay 机制。

本模块承接 Dataset Adapter 与 Canonical Data Schema，向 ECG Processing Pipeline 提供稳定、可追溯、可重复读取的原始信号窗口。

本模块主要解决：

1. 长程 ECG 记录如何以有限内存分块读取；
2. 多个物理文件如何组织为一条逻辑 ECG Stream；
3. 如何识别文件边界、数据缺口、重复数据和乱序数据；
4. 如何按统一策略生成可复现的 Signal Window；
5. 如何保证每个窗口能够回溯到原始文件和原始样本索引；
6. 如何通过 Offline Replay 模拟连续数据到达；
7. 如何暂停、恢复和重复运行同一条 ECG 数据流；
8. 如何为 ECGFounder 单导联模型建立独立的 500 Hz 输入窗口，同时保留原始 ECG。

## 0.2 V1 的数据与场景前提

V1 首个验证场景为长程 Holter ECG 纵向监测与 AF Episode 事件驱动分析。

当前主数据集 IRIDIA-AF 的设计基线包括：

- 双导联 ECG：Lead I 和 Lead II；
- 采样率：200 Hz；
- 单条记录持续约 19–95 小时；
- 一条逻辑记录可能由多个物理文件构成；
- 部分事件可能跨越物理文件边界；
- 采用 Offline Replay 模拟连续数据到达。

这些信息来自 V1 数据集选择文档。实际接入时仍需以下载后的数据文件及其元数据审计结果为准。

## 0.3 核心设计决策

| 设计项 | V1 决策 |
|---|---|
| 原始信号 | 不可变保存，保留数据集原始采样率、导联、单位和样本索引 |
| 原始 Stream | 在逻辑记录层组装，不以物理文件作为 Stream 边界 |
| Chunk | 按需分块读取，默认目标长度 60 秒，可配置 |
| 原始 SignalWindow | 默认 10 秒窗口、5 秒步长，保留原始采样率和原始导联 |
| IRIDIA-AF 原始窗口 | 200 Hz 下每导联 2,000 点；双导联原始窗口形状为 `[2000, 2]` |
| ECGFounder 输入 | 每次只输入一个导联，禁止把双导联拼成一个单导联输入 |
| ECGFounder 目标采样率 | 500 Hz |
| ECGFounder 模型片段 | 10 秒，即每个单导联窗口 5,000 点 |
| 导联策略 | Lead I、Lead II 分别作为独立单导联输入；Lead I 为严格复现官方单导联数据适配器时的优先导联，其他导联须单独验证 |
| 重采样 | 仅在派生模型输入路径执行，不修改原始 Stream |
| 预处理 | 采用独立 ECGFounder 单导联预处理 Adapter，不放入 Dataset Adapter 或 Raw Stream |
| 数据缺口 | 不静默补零、不静默拼接；跨缺口窗口默认不可用于模型推理 |
| 文件边界 | 物理文件边界不自动产生新的 Stream 或 Event |
| Replay | V1 采用确定性 Offline Replay，不宣称已验证真实设备实时性能 |
| 幂等性 | 相同 Stream、Profile 版本和样本区间生成稳定窗口身份 |
| Ground Truth | 事件专家标注只进入 Evaluation，不进入 Runtime Stream 或 Window |

**重要：** 10 秒窗口和 5 秒步长是 ECG Agent V1 的工程起始配置，不是临床阈值，也不是已经验证的最优窗口策略。后续应通过事件级敏感度、边界误差、重复事件率和计算开销进行验证。

## 0.4 与现有 Data Schema 的关系

上游 Data Schema 已经定义：

- `ECGStream`
- `SignalChunk`
- `SignalWindow`
- `SourceSpan`
- `DataProvenance`

本文档不重复定义整个数据模型，而是进一步明确这些对象的生成机制、时间关系、处理状态和运行行为。

本模块必须遵循上游约定：

- 原始波形数组方向为 `[n_samples, n_leads]`；
- 样本区间采用左闭右开 `[start, end)`；
- `sample_start` 和 `sample_end` 使用逻辑 Stream 样本索引；
- `SourceSpan` 映射到物理文件样本区间；
- 原始采样率不因统一 Schema 而被静默修改；
- 一个 SignalWindow 可以对应多个 SourceSpan。

---

# 第一部分：总体架构

## 1. 模块在整体系统中的位置

### 1.1 数据流

```text
IRIDIA-AF / AFDB / NSRDB / Future Device
                 |
                 v
          Dataset Adapter
                 |
                 v
       Canonical Normalizer
                 |
                 v
         Raw Signal Store
                 |
                 v
          Chunk Reader
                 |
                 v
          Stream Assembler
                 |
          +------+------+
          |             |
          v             v
   Native Raw Stream   Stream Integrity
          |             |
          |       Gap / Duplicate /
          |       Ordering Detection
          |
          +------------------------------+
          |                              |
          v                              v
  Native SignalWindow          ECGFounder Single-Lead
  (native fs, original leads)   Preprocessing Adapter
                                         |
                                         v
                                500 Hz Derived Stream
                                         |
                                         v
                                Model Window Processor
                                         |
                                         v
                                ModelInputWindow
                                [1, 5000] per lead
                                         |
                                         v
                                ECGFounder Adapter
```

### 1.2 两条信号路径必须分开

V1 采用双视图设计：

**A. Native Raw Path**

保留原始采样率和原始导联，用于：

- 原始 ECG 查询；
- 信号质量分析；
- 传统 ECG 信号工具；
- RR、HR 等专业工具；
- 原始波形回看；
- 证据来源追溯；
- 后续其他模型的输入适配。

**B. ECGFounder Model Path**

从 Native Raw Path 派生，专门用于 ECGFounder 单导联模型：

- 单个导联独立处理；
- 重采样至 500 Hz；
- 使用 ECGFounder 官方单导联预处理方式；
- 形成 10 秒、5,000 点的模型输入；
- 每个模型窗口保留对应原始样本范围和导联信息。

两条路径共享同一条逻辑 ECG Stream 和同一时间轴，但不能共享被覆盖的波形数组。

### 1.3 为什么不能直接把原始数据全部转换成 ECGFounder 输入

主要有四个原因：

1. 500 Hz 是 ECGFounder 模型输入要求，不应成为所有 ECG 工具的强制采样率。
2. Z-score 归一化会改变信号幅值语义，不能替代原始波形。
3. 不同工具可能有不同的输入采样率、导联和滤波要求。
4. 原始波形是所有派生结果的证据来源，必须能够重新处理。

因此，预处理结果应作为独立的派生资产保存，并记录 Preprocessing Profile 和版本。

---

# 第二部分：Chunk 与 Stream 设计

## 2. Chunk Reader

### 2.1 职责

Chunk Reader 负责从 Raw Signal Repository 读取连续的原始 ECG 数据片段。

它只负责：

- 按指定样本区间读取数据；
- 控制单次读取的内存规模；
- 保留原始样本索引；
- 返回原始导联和采样率；
- 保留 SourceAsset 与 SourceSpan；
- 检测读取失败、文件损坏和数据长度不匹配。

它不负责：

- ECG 滤波；
- 重采样；
- Z-score；
- AF 检测；
- Event 合并；
- 患者状态更新；
- 临床判断。

### 2.2 Chunk 长度

V1 默认使用 60 秒作为目标读取块长度。

对于 IRIDIA-AF：

- 采样率：200 Hz；
- 每个 Chunk：12,000 个样本；
- 双导联、float32 时，纯波形数据约 96 KB。

60 秒是工程读取粒度，不是 ECG 分析窗口长度。

Chunk 长度可以根据存储格式、读取速度和内存占用调整。改变 Chunk 长度不应改变最终 SignalWindow 的样本边界和身份。

### 2.3 SignalChunk Schema

```python
class SignalChunk:
    chunk_id: str

    patient_id: str
    monitoring_context_id: str
    record_id: str
    stream_id: str

    source_asset_id: str
    source_file_name: str

    stream_sample_start: int
    stream_sample_end: int

    source_sample_start: int
    source_sample_end: int

    sampling_rate_hz: float
    lead_names: list[str]
    signal_unit: str

    payload_ref: str | None
    payload_shape: tuple[int, int]
    payload_dtype: str

    ingest_sequence: int
    ingestion_run_id: str

    checksum: str | None
    provenance: dict
```

约束：

- `stream_sample_end > stream_sample_start`；
- `source_sample_end > source_sample_start`；
- `payload_shape[0] == stream_sample_end - stream_sample_start`；
- `payload_shape[1] == len(lead_names)`；
- 波形时间轴必须与样本区间一致；
- 不同采样率的数据不能直接拼接为同一个 Stream Segment。

### 2.4 Chunk 身份

建议使用以下字段生成幂等键：

```text
chunk_id =
hash(
    stream_id,
    source_asset_id,
    source_sample_start,
    source_sample_end,
    adapter_version
)
```

重复读取同一文件的同一样本区间，不应产生新的逻辑 Chunk。

如果源文件内容发生变化，必须通过 checksum 和 SourceAsset 版本识别，不允许静默覆盖旧 Chunk。

---

## 3. Stream Assembler

### 3.1 职责

Stream Assembler 将一个或多个 SignalChunk 组织成连续的逻辑 ECGStream。

例如：

```text
Patient 001
    |
    +-- ECGRecord 001
           |
           +-- File 001: 0h - 24h
           |
           +-- File 002: 24h - 48h
           |
           +-- File 003: 48h - 72h
                    |
                    v
              Logical ECGStream
```

物理文件可以分段，但逻辑 Stream 应保持统一的样本时间轴。

### 3.2 Stream 连续性判断

文件之间是否连续，不能只根据文件名判断。

至少检查：

1. 患者 ID 是否相同；
2. 逻辑 Record ID 是否相同；
3. 导联配置是否兼容；
4. 采样率是否相同；
5. 原始样本索引是否连续；
6. 数据集提供的时间信息是否连续；
7. 文件是否存在重叠样本；
8. 是否存在缺失区间。

连续性判断结果：

| 状态 | 含义 | 处理方式 |
|---|---|---|
| `continuous` | 可以确认连续 | 允许拼接逻辑 Stream |
| `continuous_with_overlap` | 存在可识别的重叠 | 去重后建立连续 Stream |
| `gap_detected` | 存在样本缺口 | 保留 Gap，禁止跨缺口窗口 |
| `overlap_ambiguous` | 重叠无法可靠识别 | 标记异常，等待审计 |
| `metadata_conflict` | 采样率或导联信息冲突 | 分开 Stream Segment |
| `unknown` | 证据不足 | 不推断连续性 |

### 3.3 Stream Segment

当采样率、导联配置或连续性发生不可兼容变化时，创建新的 Stream Segment。

```python
class StreamSegment:
    segment_id: str
    stream_id: str

    start_sample: int
    end_sample: int | None

    sampling_rate_hz: float
    lead_names: list[str]

    continuity_status: str
    previous_segment_id: str | None
    next_segment_id: str | None

    start_reason: str
    provenance: dict
```

Stream Segment 仍属于同一逻辑 Record，不应自动创建新的 Patient 或 MonitoringContext。

### 3.4 SourceSpan 映射

一个逻辑 Stream 的一段样本可能来自多个物理文件。

例如：

```text
Logical samples: [1,000,000, 1,002,000)

Source File A:
    source samples [1,998,000, 2,000,000)

Source File B:
    source samples [0, 1,000)
```

如果这两段数据经过审计后确认连续，那么一个 SignalWindow 可以对应两个 SourceSpan。

禁止为了让窗口完整而静默跳过中间缺失样本。

---

# 第三部分：Signal Window 设计

## 4. Window Profile

### 4.1 Window Profile 的作用

Window Profile 定义如何把连续 Stream 切分成分析窗口。

Window Profile 必须配置化和版本化，不应把窗口长度、步长和导联策略散落在 Python 常量中。

### 4.2 V1 默认原始窗口配置

```yaml
window_profile:
  profile_id: iridia_af_native_monitoring
  version: "1.0"

  source_sampling_rate_hz: 200
  window_duration_seconds: 10
  stride_seconds: 5

  window_size_samples: 2000
  stride_samples: 1000

  output_layout: samples_leads
  interval_convention: left_closed_right_open

  allow_cross_asset_window: true
  allow_cross_gap_window: false

  incomplete_tail_policy: drop_and_record
  duplicate_policy: idempotent
  gap_policy: split_stream_segment

  preserve_original_leads: true
  preserve_original_units: true
```

上述配置只适用于当前 IRIDIA-AF 的 200 Hz 数据。

对于其他采样率，应由 Profile 计算样本数：

\[
N_{\text{window}} = T_{\text{window}}\times f_s
\]

\[
N_{\text{stride}} = T_{\text{stride}}\times f_s
\]

若结果不是整数，应由明确的采样率和时间换算策略处理，不能直接截断后忽略误差。

### 4.3 为什么 V1 采用 10 秒窗口、5 秒步长

10 秒窗口有利于与 ECGFounder 的 10 秒单导联输入对接，也可以为其他信号分析工具提供统一的初始时间范围。

5 秒步长形成 50% 重叠：

```text
Window 1: 0s  ---------------- 10s
Window 2:      5s  ---------------- 15s
Window 3:           10s ---------------- 20s
Window 4:                15s ---------------- 25s
```

其优势：

- 降低事件恰好落在窗口边界时被遗漏的风险；
- 保留事件发生前后的上下文；
- 支持后续 Event Aggregator 合并连续候选结果；
- 相比 1 秒级高频窗口，计算量更可控。

该参数需要通过 V1 事件级实验验证。

### 4.4 不直接照搬 NeuroECG 的 20 秒步长

NeuroECG 的患者级预后表征采用 10 秒片段、20 秒步长，目的是减少高度重复的片段，形成患者级表示。

ECG Agent V1 的首要任务不同：我们需要连续识别 AF Episode，并追踪事件的起始、持续和终止。

如果仍采用 10 秒窗口、20 秒步长，就会产生 10 秒没有窗口覆盖的区间。

因此：

- NeuroECG 的 20 秒步长可作为患者级表征任务的参考；
- ECG Agent 的主动事件监测默认采用 5 秒步长；
- 后续可以比较 2 秒、5 秒、10 秒步长对事件级性能和计算成本的影响。

---

## 5. SignalWindow Schema

### 5.1 原始 SignalWindow

原始 SignalWindow 仍然保留原始导联和采样率。

```python
class SignalWindow:
    window_id: str
    window_group_id: str

    patient_id: str
    monitoring_context_id: str
    record_id: str
    stream_id: str
    stream_segment_id: str

    window_index: int

    sample_start: int
    sample_end: int

    offset_start_s: float
    offset_end_s: float

    sampling_rate_hz: float
    lead_names: list[str]
    n_leads: int
    signal_unit: str

    payload_ref: str
    payload_shape: tuple[int, int]
    payload_dtype: str

    source_spans: list[dict]

    window_profile_id: str
    window_profile_version: str

    completeness_status: str
    continuity_status: str

    created_at: str
    provenance: dict
```

### 5.2 Window ID

建议使用稳定幂等键：

```text
window_id =
hash(
    stream_id,
    stream_segment_id,
    window_profile_id,
    window_profile_version,
    sample_start,
    sample_end
)
```

如果一个时间窗口需要针对不同导联单独生成模型输入，模型输入窗口使用独立 ID，但共享 `window_group_id`。

### 5.3 Window Group

Window Group 用于关联同一时间范围内的不同视图。

例如：

```text
Window Group 0001
    |
    +-- Native SignalWindow
    |      200 Hz
    |      Lead I + Lead II
    |
    +-- ECGFounder ModelInputWindow
    |      500 Hz
    |      Lead I
    |
    +-- ECGFounder ModelInputWindow
           500 Hz
           Lead II
```

它们对应同一段原始时间范围，但波形处理路径和输入要求不同。

---

# 第四部分：ECGFounder 单导联输入适配

## 6. ECGFounder Single-Lead Adapter

本节在 Streaming / Windowing 模块中定义接口和数据约束。完整滤波实现、参数单元测试和模型运行适配，属于下一份 `V1_ECG_Processing_Pipeline_Design.md` 的详细设计范围。

### 6.1 设计原则

ECGFounder 单导联输入必须满足：

1. 每次输入一个真实导联；
2. 不把 Lead I 和 Lead II 沿通道维度拼接；
3. 不将缺失导联复制成第二个真实导联；
4. 保留原始导联名称；
5. 保留原始波形引用和样本范围；
6. 所有预处理参数必须可追溯；
7. 预处理结果不能覆盖原始 ECG；
8. 同一模型版本必须使用一致的预处理配置。

### 6.2 官方 ECGFounder 单导联预处理参考

根据 ECGFounder 官方代码：

- `LVEF_1lead_cls_Dataset` 使用单个 Lead I；
- 单导联数据通过 `filter_bandpass(data, 500)`；
- 随后进行 Z-score normalization；
- 该 Dataset 实现按 500 Hz、10 秒输入组织数据；
- 官方 `filter_bandpass()` 包含 50 Hz 陷波、0.67–40 Hz 带通和中值滤波基线扣除。

因此，官方单导联输入参考流程为：

```text
Single Lead ECG
      |
      v
50 Hz Notch Filter
Q = 30
      |
      v
4th-order Butterworth
0.67 - 40 Hz
      |
      v
Zero-phase Filtering
(filtfilt)
      |
      v
Median Baseline Estimation
0.4 s kernel
      |
      v
Baseline Subtraction
      |
      v
10-second Window
      |
      v
Z-score Normalization
      |
      v
[1, 5000]
      |
      v
ECGFounder
```

具体滤波参数以官方仓库的 `util.py` 为准。模型使用的输入预处理应严格对应所选 checkpoint 的训练与验证约定。

### 6.3 IRIDIA-AF 的 200 Hz 到 500 Hz 适配

IRIDIA-AF 原始采样率为 200 Hz，而 ECGFounder 单导联输入采用 500 Hz。

因此增加重采样步骤：

```text
Native Single Lead
200 Hz
      |
      v
Polyphase Resampling
200 Hz -> 500 Hz
      |
      v
ECGFounder Official Filter
      |
      v
10-second Segmentation
5,000 samples
      |
      v
Per-window Z-score
      |
      v
ModelInputWindow
```

建议使用 Polyphase Resampling，保留明确的有理数采样率转换关系：

\[
500/200 = 5/2
\]

重采样后的样本索引不能替代原始样本索引。必须同时保存：

- 原始采样率；
- 目标采样率；
- 原始样本起止位置；
- 派生样本起止位置；
- 重采样算法和版本；
- 处理前后长度；
- 时间映射信息。

重采样仅生成派生信号，不修改 Raw Signal Store。

### 6.4 为什么预处理不能逐窗口独立执行

ECGFounder 官方滤波使用 `filtfilt`，属于前后向零相位滤波。

如果对每一个 10 秒窗口单独滤波，窗口边缘可能出现滤波瞬态和边界伪影。

因此 V1 的离线处理顺序建议是：

1. 按逻辑 Stream 读取连续原始信号；
2. 识别数据缺口并切分连续区间；
3. 对每个连续区间建立单导联派生信号；
4. 在连续派生信号上执行重采样与滤波；
5. 对处理后的连续信号生成 10 秒模型窗口；
6. 对每个模型窗口执行 Z-score；
7. 保存预处理配置和来源映射。

长程记录不必全部载入内存。可以采用带上下文保护区的分块处理：

- 读取一个核心处理块；
- 在核心块前后额外读取 Guard Context；
- 在扩展块上执行滤波；
- 丢弃边缘保护区，只保留核心块；
- 通过与整段离线参考结果对比，验证边界误差。

Guard Context 长度不应未经测试写死，应根据滤波器瞬态和允许误差确定。

### 6.5 Offline 与未来 Live 模式的区别

`filtfilt` 需要利用信号前后信息，不能直接视为严格实时的因果滤波器。

因此：

**V1 Offline Replay：**

- 可以使用 ECGFounder 官方零相位预处理流程；
- 使用带 Guard Context 的分块计算；
- 以整段离线参考结果验证分块处理误差。

**未来 Live Streaming：**

- 需要独立设计因果滤波器和跨 Chunk 滤波状态；
- 必须使用独立的预处理版本号；
- 不得宣称因果版本与官方零相位预处理完全等价；
- 必须重新验证模型性能和输出稳定性。

### 6.6 NeuroECG 预处理方案的处理

NeuroECG 论文及其实现采用另一套单导联适配方案：

- 0.5–40 Hz 带通滤波；
- Polyphase 重采样至 500 Hz；
- 中位数中心化；
- P95 绝对幅值鲁棒缩放；
- 截断到 [-5, 5]；
- 通过平坦信号 QC 过滤无效片段。

这套方案是针对其 I-CARE 床旁监测 ECG 数据构建的适配流程，并非 ECGFounder 官方 `filter_bandpass()` 的逐项复现。

V1 建议：

| 配置 | 用途 | V1 定位 |
|---|---|---|
| `ecgfounder_official_singlelead_v1` | 官方单导联模型输入兼容 | 默认 |
| `neuroecg_robust_singlelead_v1` | P95 鲁棒归一化对照 | 可选实验 |
| `native_raw_v1` | 原始波形 | 必须保留 |

两套预处理不应在同一次模型推理中混合使用。

### 6.7 Lead I 与 Lead II 的策略

IRIDIA-AF 有 Lead I 和 Lead II，而 ECGFounder 官方单导联 Dataset 示例选择 Lead I。

V1 采取以下策略：

- Lead I：作为严格复现官方单导联示例时的优先输入；
- Lead II：作为独立单导联输入进行兼容性和性能验证；
- 两个导联分别生成 ModelInputWindow；
- 不将两个导联堆叠成一个 ECGFounder 单导联输入；
- 不把一个导联复制成两个真实导联；
- 如果某一导联质量不合格，只拒绝该导联对应的模型窗口，不自动拒绝另一导联；
- 后续 Event / Evidence 模块可以在证据层面比较两个导联，但不能把两个模型输入混为一条原始信号。

如果后续使用经过 NeuroECG 数据适配训练的单导联 checkpoint，应记录 checkpoint 的训练导联策略和兼容性验证结果。

### 6.8 ModelInputWindow Schema

```python
class ModelInputWindow:
    model_window_id: str
    parent_window_group_id: str

    patient_id: str
    record_id: str
    stream_id: str

    source_lead_name: str
    source_lead_index: int

    source_sample_start: int
    source_sample_end: int
    source_sampling_rate_hz: float

    model_sample_start: int
    model_sample_end: int
    model_sampling_rate_hz: float

    model_input_duration_seconds: float
    model_input_shape: tuple[int, int]

    preprocessing_profile_id: str
    preprocessing_profile_version: str
    model_checkpoint_id: str | None

    payload_ref: str
    source_spans: list[dict]

    quality_assessment_ids: list[str]
    preprocessing_trace_id: str

    input_status: str
    provenance: dict
```

对于 ECGFounder V1：

```text
model_sampling_rate_hz = 500
model_input_duration_seconds = 10
model_input_shape = [5000, 1]
```

模型运行时再按模型 Adapter 的约定增加 Batch 维度。

---

# 第五部分：窗口完整性与异常数据

## 7. 数据缺口处理

### 7.1 Gap Detection

Gap Detector 负责识别：

- 样本索引不连续；
- 预期采样时间与实际时间不一致；
- Chunk 缺失；
- 物理文件之间存在缺失区间；
- 数据流中断；
- 设备或数据源重启造成的时间轴变化。

对于固定采样率：

\[
t_{\text{expected}} = \frac{\Delta n}{f_s}
\]

如果样本索引变化与时间戳变化不匹配，应产生 Gap 或 Metadata Conflict。

### 7.2 GapRecord

```python
class StreamGap:
    gap_id: str
    stream_id: str

    gap_start_sample: int | None
    gap_end_sample: int | None

    gap_start_time: str | None
    gap_end_time: str | None

    estimated_duration_seconds: float | None

    detection_reason: str
    severity: str

    previous_chunk_id: str | None
    next_chunk_id: str | None

    resolution_status: str
    provenance: dict
```

### 7.3 Gap 处理原则

V1 默认：

- 不用 0 填补真实缺失 ECG；
- 不把缺失区间视为正常 ECG；
- 不跨 Gap 生成可用于模型推理的完整窗口；
- 不把 Gap 两侧的样本拼成连续波形；
- 保留 Gap 的起止位置和长度；
- 允许后续专门的模型或工具对短缺失区间进行显式插补，但插补结果必须是新的派生资产，并标记为 imputed。

### 7.4 跨 Gap Window

如果一个 10 秒窗口包含缺失区间：

- 保存窗口的原始时间范围；
- 标记 `completeness_status = incomplete`；
- 保存缺失样本区间；
- 默认不生成可用的 ECGFounder ModelInputWindow；
- 不把部分窗口补零后直接送入 ECGFounder。

如果窗口跨越一个物理文件边界，但文件已被证明连续，则允许正常生成。

---

## 8. 重复数据与乱序数据

### 8.1 Duplicate Detection

重复数据可能来自：

- 文件重复导入；
- Replay 重复发送；
- 消息队列重复投递；
- 相邻物理文件重叠；
- 同一 Chunk 被重复读取。

检测依据：

- Stream ID；
- SourceAsset ID；
- 原始样本起止区间；
- Payload checksum；
- 采样率；
- 导联配置。

相同数据的重复到达应幂等处理。

如果两个文件的样本范围重叠，但波形值不一致，不得静默覆盖，应标记 `overlap_ambiguous`。

### 8.2 Out-of-order Handling

V1 Offline Replay 应按逻辑样本顺序发送数据。

未来真实 Streaming 可以增加 Reorder Buffer：

```text
Incoming Chunks
      |
      v
Reorder Buffer
      |
      v
Watermark Check
      |
      +---- Too Late / Invalid
      |
      v
Stream Assembler
      |
      v
Window Processor
```

只有当 Chunk 的顺序和连续性满足条件后，才提交给 Window Processor。

迟到数据如果影响已经生成的窗口，应进入显式修订流程，不允许静默改写历史结果。

---

# 第六部分：Offline Replay

## 9. Replay Engine

### 9.1 设计目的

Offline Replay 将公开长程 ECG 数据按照原始时间顺序逐块发送给系统，用于模拟持续数据到达。

它不是简单地将一个完整文件一次性读入内存，而是模拟：

- Chunk 到达；
- Stream 组装；
- Window 生成；
- 状态更新入口；
- 数据中断；
- 数据恢复；
- 重复数据；
- 乱序数据；
- Agent 事件触发入口。

### 9.2 Replay 模式

| 模式 | 说明 |
|---|---|
| `realtime_1x` | 按原始时间速度回放 |
| `accelerated` | 按配置倍率加速回放 |
| `max_throughput` | 不等待真实时间，尽快完成 |
| `step_by_step` | 每次发送一个 Chunk 或生成一个窗口后暂停 |

Replay 速度只影响程序运行节奏，不得改变原始 ECG 的事件时间、样本索引和窗口边界。

### 9.3 Replay 配置

```yaml
replay_profile:
  profile_id: iridia_af_offline_replay
  version: "1.0"

  mode: max_throughput
  chunk_duration_seconds: 60

  preserve_source_timestamps: true
  preserve_sample_indices: true

  deterministic_ordering: true
  enable_checkpoint: true
  checkpoint_interval_chunks: 10

  fault_injection:
    enabled: false
    duplicate_chunk_probability: 0.0
    out_of_order_probability: 0.0
    gap_injection_probability: 0.0
```

所有故障注入都应使用固定随机种子，并保存注入清单，以便实验复现。

### 9.4 Replay 流程

```text
Replay Start
     |
     v
Load Replay Manifest
     |
     v
Restore Checkpoint (if exists)
     |
     v
Read Next Chunk
     |
     v
Validate Chunk
     |
     v
Stream Assembler
     |
     v
Gap / Duplicate / Order Check
     |
     v
Window Processor
     |
     v
Persist Window Metadata
     |
     v
Publish Window Event
     |
     v
Update Checkpoint
     |
     +---- More Chunks? ---- Yes ----+
     |                               |
     No                              |
     |                               |
     v                               |
Replay Complete <-------------------+
```

### 9.5 Checkpoint

```python
class ReplayCheckpoint:
    replay_run_id: str
    record_id: str
    stream_id: str

    last_committed_chunk_id: str | None
    next_source_asset_id: str | None

    next_source_sample_index: int
    next_stream_sample_index: int

    window_processor_state: dict
    stream_assembler_state: dict
    preprocessing_state: dict | None

    processed_window_ids: list[str]

    window_profile_version: str
    preprocessing_profile_version: str | None

    checkpoint_time: str
```

Checkpoint 必须在窗口和相关元数据成功提交后更新。

如果程序在窗口生成中途退出，恢复后应能够重新计算未提交窗口，而不会重复写入已经提交的窗口。

### 9.6 恢复要求

恢复时：

1. 读取最近一个成功提交的 Checkpoint；
2. 检查 Replay Profile 和数据集版本；
3. 恢复 Chunk 游标；
4. 恢复 Stream 样本位置；
5. 恢复窗口索引；
6. 恢复预处理器需要的状态或 Guard Context；
7. 继续读取下一个未提交 Chunk；
8. 对已存在的窗口执行幂等检查。

如果 Window Profile 或 Preprocessing Profile 已发生变化，不应使用旧 Checkpoint 无提示地继续运行，应开启新的 Replay Run 或执行显式迁移。

---

# 第七部分：派生数据与持久化

## 10. 数据存储

### 10.1 存储分层

| 数据 | 存储位置 | 说明 |
|---|---|---|
| 原始 ECG | Raw Signal Store | 不可变 |
| 原始 Chunk | 文件引用 + Metadata Store | 不必复制波形 |
| 原始 SignalWindow | 派生波形文件 + SQLite 元数据 | 保存窗口来源 |
| ECGFounder 派生信号 | Derived Signal Store | 独立版本 |
| ModelInputWindow | Derived Signal Store + SQLite 元数据 | 每个导联独立 |
| StreamGap | SQLite | 记录缺失 |
| ReplayCheckpoint | SQLite / 文件 | 支持恢复 |
| Replay Trace | SQLite / 日志 | 审计与复现 |

### 10.2 原始与派生资产的关系

```text
SourceAsset
    |
    v
Raw ECGStream
    |
    +----------------------+
    |                      |
    v                      v
Native SignalWindow   ECGFounder Preprocessor
                           |
                           v
                     Derived ECGStream
                           |
                           v
                     ModelInputWindow
```

每个派生对象必须能够回溯到：

- 原始 SourceAsset；
- 原始样本范围；
- 原始导联；
- 原始采样率；
- Preprocessing Profile；
- 软件版本；
- 参数版本；
- 生成时间；
- 处理状态。

### 10.3 不允许的做法

- 不覆盖原始 ECG；
- 不将模型归一化结果写回原始 ECG 文件；
- 不在 SQLite 中保存大规模完整波形 BLOB；
- 不因模型需要 500 Hz 而修改 Canonical ECGRecord 的原始采样率；
- 不把 Lead I 和 Lead II 归一化后混成一个单导联；
- 不将缺失样本静默填零；
- 不在数据流中读取 ReferenceAnnotation。

---

# 第八部分：配置与代码组织

## 11. 配置结构

建议新增：

```text
configs/
├── streaming_profiles/
│   ├── iridia_af_native.yaml
│   ├── afdb_native.yaml
│   └── offline_replay.yaml
│
├── window_profiles/
│   ├── iridia_af_monitoring_v1.yaml
│   └── ecgfounder_singlelead_v1.yaml
│
└── preprocessing_profiles/
    ├── ecgfounder_official_singlelead_v1.yaml
    └── neuroecg_robust_singlelead_v1.yaml
```

ECGFounder Profile 示例：

```yaml
preprocessing_profile:
  profile_id: ecgfounder_official_singlelead_v1
  version: "1.0"

  input:
    channels: 1
    target_sampling_rate_hz: 500
    segment_duration_seconds: 10
    expected_samples: 5000

  resampling:
    enabled: true
    method: polyphase
    source_rate_from_record_metadata: true

  filtering:
    powerline_notch_hz: 50
    notch_q: 30
    bandpass_low_hz: 0.67
    bandpass_high_hz: 40
    butterworth_order: 4
    zero_phase: true

  baseline:
    method: median_filter
    kernel_duration_seconds: 0.4

  normalization:
    method: zscore
    scope: per_model_window
    epsilon: 1.0e-8

  channel_policy:
    one_lead_per_input: true
    preserve_source_lead_name: true
```

配置值用于定义模型输入兼容性。若选用不同 ECGFounder checkpoint，应再次核对其官方训练与验证预处理要求。

## 12. 推荐代码目录

```text
ecg-agent/
│
├── agent/
│   ├── data/
│   │   ├── adapters/
│   │   ├── repositories/
│   │   └── streaming/
│   │       ├── __init__.py
│   │       ├── chunk_reader.py
│   │       ├── stream_assembler.py
│   │       ├── stream_segment.py
│   │       ├── gap_detector.py
│   │       ├── duplicate_detector.py
│   │       ├── reorder_buffer.py
│   │       └── source_span_mapper.py
│   │
│   ├── streaming/
│   │   ├── __init__.py
│   │   ├── window_processor.py
│   │   ├── window_profiles.py
│   │   ├── window_store.py
│   │   ├── window_manifest.py
│   │   ├── replay_engine.py
│   │   └── checkpoint.py
│   │
│   ├── encoder/
│   │   ├── preprocessing/
│   │   │   ├── base.py
│   │   │   ├── resampler.py
│   │   │   ├── ecgfounder_singlelead.py
│   │   │   ├── neuroecg_robust.py
│   │   │   └── preprocessing_trace.py
│   │   └── ecg_model_runtime.py
│   │
│   └── data/
│       └── schemas/
│           ├── signal_chunk.py
│           ├── signal_window.py
│           ├── model_input_window.py
│           ├── stream_gap.py
│           └── replay_checkpoint.py
│
├── configs/
│   ├── streaming_profiles/
│   ├── window_profiles/
│   └── preprocessing_profiles/
│
├── scripts/
│   └── replay/
│       ├── replay_record.py
│       ├── validate_windows.py
│       └── inspect_stream_gaps.py
│
└── tests/
    ├── unit/
    │   ├── streaming/
    │   ├── windowing/
    │   └── preprocessing/
    ├── integration/
    │   ├── test_iridia_replay.py
    │   ├── test_cross_file_windows.py
    │   └── test_ecgfounder_input.py
    └── fixtures/
```

---

# 第九部分：接口设计

## 13. 核心接口

### 13.1 ChunkReader

```python
class ChunkReader:
    def iter_chunks(
        self,
        record_id: str,
        chunk_duration_seconds: float = 60.0,
    ):
        ...

    def read_sample_range(
        self,
        stream_id: str,
        start_sample: int,
        end_sample: int,
    ):
        ...
```

### 13.2 StreamAssembler

```python
class StreamAssembler:
    def add_chunk(self, chunk):
        ...

    def validate_continuity(self, chunk):
        ...

    def detect_overlap(self, chunk):
        ...

    def detect_gap(self, chunk):
        ...

    def get_stream_state(self, stream_id):
        ...

    def export_checkpoint(self, stream_id):
        ...
```

### 13.3 WindowProcessor

```python
class WindowProcessor:
    def process_chunk(self, chunk):
        ...

    def generate_windows(self, stream_id):
        ...

    def restore_context(self, checkpoint):
        ...

    def get_window_by_id(self, window_id):
        ...
```

### 13.4 ECGFounderPreprocessor

```python
class ECGFounderSingleLeadPreprocessor:
    def resample(self, signal, source_fs, target_fs=500):
        ...

    def filter_continuous_signal(self, signal, fs=500):
        ...

    def normalize_window(self, window):
        ...

    def build_model_input_window(self, signal_window, lead_name):
        ...

    def export_trace(self):
        ...
```

### 13.5 ReplayEngine

```python
class ReplayEngine:
    def start(self, record_id, replay_profile):
        ...

    def pause(self, replay_run_id):
        ...

    def resume(self, replay_run_id):
        ...

    def step(self, replay_run_id):
        ...

    def restore(self, replay_run_id):
        ...

    def stop(self, replay_run_id):
        ...
```

---

# 第十部分：测试与评价

## 14. 单元测试

### 14.1 Chunk Reader

- [ ] 能正确读取指定样本区间；
- [ ] Chunk 样本数与元数据一致；
- [ ] Chunk 不会错误改变导联顺序；
- [ ] 原始采样率和单位保持不变；
- [ ] 文件损坏时返回明确错误；
- [ ] 重复读取相同样本区间生成相同逻辑身份。

### 14.2 Stream Assembler

- [ ] 同一逻辑记录的连续文件能够正确组装；
- [ ] 文件边界不自动产生新 Stream；
- [ ] 跨文件 SourceSpan 映射正确；
- [ ] 采样率变化会创建新的 Stream Segment；
- [ ] 导联变化会创建新的 Stream Segment 或明确拒绝；
- [ ] 缺口被识别；
- [ ] 重叠数据被识别；
- [ ] 波形冲突不会被静默覆盖。

### 14.3 Window Processor

- [ ] 200 Hz 下 10 秒窗口包含 2,000 个样本；
- [ ] 200 Hz 下 5 秒步长对应 1,000 个样本；
- [ ] 左闭右开样本边界正确；
- [ ] 窗口之间重叠关系正确；
- [ ] 跨物理文件但连续的窗口能够正常生成；
- [ ] 跨 Gap 窗口不会被标记为可用；
- [ ] 不完整尾部窗口按配置处理；
- [ ] 同一 Profile 重复运行产生稳定 Window ID。

### 14.4 ECGFounder 单导联输入

- [ ] 每个模型输入只包含一个导联；
- [ ] 不会把双导联伪装为一个单导联；
- [ ] 200 Hz 输入能够转换为 500 Hz；
- [ ] 10 秒模型输入恰好为 5,000 点；
- [ ] Lead I 和 Lead II 的来源身份独立保留；
- [ ] 50 Hz Notch 参数符合 Profile；
- [ ] 0.67–40 Hz 带通参数符合 Profile；
- [ ] 中值滤波基线扣除符合 Profile；
- [ ] Z-score 在正确的单窗口范围内计算；
- [ ] 平坦信号在 Z-score 之前完成质量判断；
- [ ] 不会对已经预处理的数据重复预处理；
- [ ] 每个模型窗口均能回溯原始 SourceSpan。

### 14.5 Replay

- [ ] 可以按原始样本顺序完成回放；
- [ ] 可以暂停和恢复；
- [ ] 重启后能够恢复到最后成功提交的 Chunk；
- [ ] 已提交窗口不会重复写入；
- [ ] 相同 Replay 配置可以复现相同窗口清单；
- [ ] 故障注入结果可追溯；
- [ ] 回放速度变化不会改变事件时间。

## 15. 集成测试

### Test 1：IRIDIA-AF 单条记录回放

输入：

- 一条完整 IRIDIA-AF 逻辑记录；
- 原始双导联；
- 200 Hz；
- 多个物理文件。

预期：

- 能正确组装逻辑 Stream；
- 能识别文件边界；
- 能检测缺失或重复；
- 能生成 10 秒原始窗口；
- 能生成独立 Lead I / Lead II ECGFounder 模型窗口；
- 每个窗口都能回溯原始文件和样本区间。

### Test 2：跨文件 AF Episode

输入：

- 一个 AF Episode 恰好跨越物理文件边界；
- 文件样本区间连续。

预期：

- Stream 不被错误拆断；
- 窗口可以跨文件；
- SourceSpan 包含两个物理文件；
- 后续 Event Aggregator 能读取连续窗口。

### Test 3：数据缺口

输入：

- 在两个 Chunk 之间注入一个样本缺口。

预期：

- Gap 被记录；
- 不跨 Gap 生成有效模型窗口；
- Gap 两侧的数据不被直接拼接；
- Replay Trace 能定位缺口。

### Test 4：重复 Chunk

输入：

- 同一个 Chunk 重复到达两次。

预期：

- 不产生重复 Window；
- 不重复更新 Stream 游标；
- Audit Trace 保留重复输入记录。

### Test 5：断点恢复

输入：

- 回放到一半时主动终止程序；
- 从最后一个 Checkpoint 恢复。

预期：

- 恢复后窗口序列与不中断回放一致；
- 已提交窗口不重复；
- 未提交窗口可以重新计算；
- Replay Run 的版本信息保持一致。

### Test 6：ECGFounder 输入一致性

输入：

- 一段已知 200 Hz 单导联 ECG；
- 同时通过整段离线预处理和分块处理两条路径。

预期：

- 两条路径的 500 Hz 输出长度一致；
- 对齐后信号差异在预先设定的容差内；
- 10 秒窗口均为 5,000 点；
- 分块边界没有明显的滤波瞬态；
- 单导联和来源映射正确。

---

# 第十一部分：验收标准与实施顺序

## 16. V1 最小验收标准

满足以下条件，认为 Signal Window & Streaming 模块达到 V1 可交付状态：

- [ ] 能从 IRIDIA-AF 读取原始数据；
- [ ] 能按 Chunk 方式读取长程 ECG；
- [ ] 能将多个物理文件组织为逻辑 Stream；
- [ ] 能识别文件边界、数据缺口和重复数据；
- [ ] 能生成稳定、可追溯的 SignalWindow；
- [ ] 能生成跨文件窗口；
- [ ] 能阻止跨 Gap 的无效窗口进入模型；
- [ ] 能执行确定性的 Offline Replay；
- [ ] 能暂停、恢复和重放；
- [ ] 能保存 Replay Checkpoint；
- [ ] 能保留原始双导联；
- [ ] 能为 Lead I、Lead II 分别生成单导联模型输入；
- [ ] 能将 200 Hz 原始输入转换为 500 Hz 派生输入；
- [ ] 能生成 10 秒、5,000 点的 ECGFounder 模型窗口；
- [ ] 能追溯预处理参数和原始数据来源；
- [ ] 能通过单元测试和集成测试。

## 17. 推荐实施顺序

建议按以下顺序实现，避免一次性开发所有组件：

### Step 1：核心 Schema

先完成：

- `SignalChunk`
- `StreamSegment`
- `StreamGap`
- `SignalWindow`
- `ModelInputWindow`
- `ReplayCheckpoint`

### Step 2：Chunk Reader

先使用 IRIDIA-AF Adapter，完成大文件分块读取。

### Step 3：Stream Assembler

实现：

- 样本顺序；
- SourceSpan；
- 文件边界；
- 重复识别；
- Gap 检测。

### Step 4：Native Window Processor

完成 200 Hz 原始信号的 10 秒窗口和 5 秒步长。

### Step 5：ECGFounder Single-Lead Adapter

完成：

- 单导联选择；
- 200 Hz 到 500 Hz 重采样；
- 官方滤波；
- 10 秒 5,000 点窗口；
- Z-score；
- 预处理 Trace。

### Step 6：Offline Replay

实现：

- 顺序回放；
- 暂停；
- 恢复；
- Checkpoint；
- 故障注入。

### Step 7：测试与性能评估

使用 IRIDIA-AF 的多条记录进行回放，验证数据完整性、窗口一致性和运行开销。

---

# 第十二部分：待确认事项

以下问题需要在正式编码前通过真实数据审计或小规模实验确认：

| 问题 | 当前建议 | 确认方式 |
|---|---|---|
| IRIDIA-AF 不同文件是否全部严格连续 | 不假设连续，逐文件审计 | 样本索引、时间和波形检查 |
| 10 秒、5 秒步长是否最优 | 先作为默认配置 | 比较 2/5/10 秒步长 |
| Lead II 是否适合当前 ECGFounder checkpoint | 独立输入，先不假定等价 | Lead I / II 分层验证 |
| 200→500 Hz 重采样的影响 | 使用 Polyphase | 与原始波形和模型表现对照 |
| 官方零相位滤波的分块 Guard Context 长度 | 不直接写死 | 与整段参考结果比较 |
| 低质量窗口阈值 | 不直接套用 NeuroECG 的 0.05 | 根据单位和真实数据校准 |
| Live 模式能否使用相同预处理 | 不作此假设 | 后续因果滤波专项验证 |
| 窗口数据保存策略 | 原始文件 + 派生文件引用 | 结合数据量和 I/O 测试 |

---

# 第十三部分：最终设计决策

ECG Agent V1 的 Signal Window & Streaming 模块采用：

**Raw Signal → Chunk Reader → Stream Assembler → Native SignalWindow → ECGFounder Single-Lead Derived Stream → ModelInputWindow → Offline Replay / Agent Trigger**

核心原则：

1. 原始 ECG 不可变，原始采样率和导联信息必须保留。
2. 物理文件不等于逻辑 Stream，文件边界不能自动切断事件。
3. 原始窗口与模型输入窗口是两个不同的数据视图。
4. ECGFounder 采用独立单导联预处理路径，不能把双导联拼接成单导联。
5. 200 Hz 到 500 Hz 的转换只发生在模型输入派生路径。
6. 预处理应在连续信号上执行，再生成模型窗口，避免独立逐窗口滤波的边缘问题。
7. 数据缺口不能静默补零或拼接。
8. Window Profile、Preprocessing Profile 和 Replay Profile 均必须版本化。
9. 所有窗口和模型输入均必须回溯到原始 SourceSpan。
10. V1 的 Offline Replay 只验证连续数据处理和 Agent 触发机制，不宣称已经完成真实设备实时部署验证。

**本模块的最终目标：** 将长程、多文件、原始采样率的 ECG 数据转换为可连续处理、可恢复、可追溯、可复现的标准信号窗口，并为 ECGFounder 单导联模型提供严格一致的模型输入接口。

---

# 参考资料与代码来源

## A. ECGFounder 官方论文与代码

1. Li J, Aguirre A, Moura J, et al. *An Electrocardiogram Foundation Model Built on over 10 Million Recordings with External Evaluation across Multiple Domains*. NEJM AI, 2025.
2. ECGFounder 官方仓库：  
   https://github.com/PKUDigitalHealth/ECGFounder
3. 官方单导联 Dataset 示例：  
   https://github.com/PKUDigitalHealth/ECGFounder/blob/master/dataset.py
4. 官方滤波实现：  
   https://github.com/PKUDigitalHealth/ECGFounder/blob/master/util.py

## B. NeuroECG 单导联适配参考

5. Gao J, Zhao Y, Xu C, et al. *NeuroECG: ECGFounder-Based Deep ECG Representation for EEG-Free Neurological Prognostication After Cardiac Arrest*.  
   https://arxiv.org/abs/2609.18891
6. NeuroECG 代码仓库：  
   https://github.com/goddream66/NeuroECG
7. 本次核对的代码快照：  
   `95409f8df36737014a4be922f6464fe31f975fcb`
8. 单导联数据集处理：  
   https://github.com/goddream66/NeuroECG/blob/95409f8df36737014a4be922f6464fe31f975fcb/data/datasets.py
9. 500 Hz 预处理实现：  
   https://github.com/goddream66/NeuroECG/blob/95409f8df36737014a4be922f6464fe31f975fcb/process_easy_500hz.py

---

**文档状态：V1.0 工程详细设计基线。**

本文件完成 Signal Window、Streaming、Offline Replay 和 ECGFounder 单导联输入接口的设计。具体 ECG 预处理实现、信号质量算法、R 峰检测、HR / HRV 和节律分析将在下一模块 `V1_ECG_Processing_Pipeline_Design.md` 中进一步确定。
