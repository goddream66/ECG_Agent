# ECG Agent V1：ECG Processing Pipeline 设计

**文件名：** `V1_ECG_Processing_Pipeline_Design.md`  
**文档版本：** V1.0  
**日期：** 2026-12-02  
**状态：** V1 工程设计基线（工具选型待完成）  
**所属阶段：** 第一阶段——基础数据与患者状态  
**上游文档：**
- `ECG_Agent_General_Longitudinal_Monitoring_V1.0.md`
- `V1_Use_Case_and_Dataset_Selection.md`
- `V1_Data_Schema_and_Adapter_Design.md`
- `V1_Signal_Window_and_Streaming_Design.md`

---

# 0. 文档目的与核心决策

## 0.1 文档目的

本文档定义 ECG Agent V1 的 ECG Processing Pipeline：如何将已经完成接入和窗口化的单导联 ECG 信号，转换为经过质量控制、可追溯、可供后续 Patient State、Event Detection 和 Agent 使用的结构化 ECG Observation。

本模块解决：

1. 单导联 ECG 的输入检查与标准化；
2. ECGFounder 单导联预处理流程的适配；
3. 原始信号和预处理后信号的质量控制；
4. R 峰、RR interval 和 HR 等基础测量的生成；
5. 单导联节律分析与 AF 候选结果的标准化；
6. 不同算法和模型输出如何转换成统一 Observation；
7. 工具失败、信号质量不足和模型不确定时如何降级；
8. 如何保留每个结果的来源、参数、版本和不确定性；
9. 如何为后续工具盘点与选型建立统一评价框架。

**本文档先确定 Pipeline 的功能和接口，不提前确定最终使用哪些第三方算法库、模型或工具。**

## 0.2 V1 任务边界：只保留单导联

V1 的 ECG Processing Pipeline 按照**单导联输入、单导联分析**设计。

具体约束：

- 每次 Processing Run 只处理一个明确指定的 ECG 导联；
- 不进行双导联融合；
- 不把 Lead I 与 Lead II 拼接成多通道输入；
- 不把一个导联复制成多个通道来伪造多导联输入；
- 不在同一个 V1 任务中分别运行两个导联后再进行模型级投票；
- 每个 Observation 必须记录所使用的导联名称和来源样本范围。

IRIDIA-AF 原始数据包含 Lead I 和 Lead II，但 V1 的主处理路径只选择一个导联。

**初始默认候选：Lead I。**

选择 Lead I 的工程理由是 ECGFounder 官方 `LVEF_1lead_cls_Dataset` 示例明确将 `new_leads` 设置为 `['I']`。这只是与官方单导联输入示例保持一致的起点，不代表已经证明 Lead I 对 IRIDIA-AF 的 AF 任务最优。正式锁定前仍需审计数据质量、导联元数据和目标 checkpoint 的兼容性。

若某条记录没有可确认的 Lead I：

- 不允许静默切换到 Lead II；
- 不允许将未知导联映射成 Lead I；
- 应标记 `unsupported_lead` 或 `missing_primary_lead`；
- 如未来要使用其他导联，应建立独立 Profile 和独立实验，不改变 V1 主任务定义。

## 0.3 V1 的首要 ECG 任务

V1 仍以长程 Holter ECG 纵向监测与 AF Episode 事件驱动分析为首个验证场景。

在 ECG Processing 层，首要任务不是直接输出完整临床诊断，而是为后续事件管理提供可信的窗口级信号证据。

| 优先级 | 任务 | V1 定位 |
|---|---|---|
| P0 | 单导联输入验证与预处理 | 必须完成 |
| P0 | 原始信号质量评估 | 必须完成 |
| P0 | 预处理后信号质量评估 | 必须完成 |
| P0 | R 峰检测 | 必须完成 |
| P0 | RR Interval 生成 | 必须完成 |
| P0 | HR 测量 | 必须完成 |
| P0 | 窗口级节律分析 / AF 候选输出 | 必须建立接口并完成基线验证 |
| P1 | RR 不规则性及相关节律特征 | 在 P0 稳定后完成 |
| P1 | QRS 宽度或有限形态学测量 | 只有单导联性能经过验证后纳入 |
| P1 | 长时间区间 HRV 统计 | 由较长时间范围的有效 NN interval 计算，不强行在 10 秒窗口内计算 |
| P2 | ST 变化、缺血判断、复杂形态学解释 | 不属于当前 V1 验收范围 |
| P2 | 多导联互证和多导联模型融合 | 不属于当前 V1 任务范围 |

## 0.4 核心设计决策

| 设计项 | V1 决策 |
|---|---|
| 输入 | 一个明确指定的真实 ECG 导联 |
| 主数据集 | IRIDIA-AF |
| 初始导联候选 | Lead I，需通过数据审计后锁定 |
| 原始采样率 | 保留数据集原始采样率；IRIDIA-AF 基线为 200 Hz |
| ECGFounder 模型输入采样率 | 500 Hz |
| ECGFounder 输入长度 | 10 秒、5,000 点 |
| 原始分析窗口 | 沿用 Streaming 模块的 10 秒窗口、5 秒步长 |
| 预处理 | 以 ECGFounder 官方单导联代码路径为模型输入兼容基线 |
| 200→500 Hz 重采样 | 独立 Adapter；算法需要通过对照实验选择，不冒称为官方单导联 Dataset 类的内置步骤 |
| 质量评估 | 原始信号与预处理后信号分阶段保存 |
| R 峰 / RR / HR | P0 基础测量 |
| AF 输出 | 窗口级候选或模型分数，不直接等同于 EventEpisode 或临床诊断 |
| 工具选型 | 暂不锁定具体软件包、算法或模型 |
| LLM | 不进入逐窗口数值信号处理必经路径 |
| Ground Truth | 专家标注只用于 Evaluation，不进入 Runtime |
| 输出 | 版本化 `QualityAssessment` 与 `ECGObservation` |

## 0.5 与前序模块的边界

```text
Data Schema & Adapter
        |
        v
Signal Window & Streaming
        |
        v
ECG Processing Pipeline     <-- 本文档
        |
        +--> QualityAssessment
        |
        +--> ECGObservation
        |
        v
Patient State Tracker
        |
        v
Proactive Monitoring / Event Detection
        |
        v
Agent Core
```

本模块负责窗口级信号分析和结构化结果生成。

本模块**不负责**：

- 跨窗口 AF Candidate 合并；
- AF Episode 的 onset / termination 生命周期管理；
- 患者状态的长期聚合与趋势更新；
- Agent Planner 的工具选择；
- 临床告警阈值和处置决策；
- 生成面向患者的诊断或治疗建议。

这些职责分别属于后续 Patient State、Proactive Monitoring、Agent Core 和 Clinical Safety 模块。

---

# 第一部分：总体 Pipeline 架构

## 1. 总体数据流

```text
Single-lead SignalWindow
        |
        v
1. Input Validator
        |
        v
2. Lead / Unit / Sampling-rate Check
        |
        v
3. Raw Signal Quality Assessment
        |
        +---- unusable ----> Reject / Record Failure
        |
        v
4. ECGFounder-compatible Preprocessing
        |
        v
5. Processed Signal Quality Assessment
        |
        +---- unusable ----> Reject Model Input
        |
        v
6. Signal Measurement
        |
        +--> R-Peak Detection
        |       |
        |       v
        |    RR Interval
        |       |
        |       v
        |    HR / RR Features
        |
        v
7. Rhythm Analysis
        |
        +--> AF Candidate Score / Rhythm Observation
        |
        v
8. Observation Normalizer
        |
        v
9. Evidence & Provenance Binder
        |
        v
QualityAssessment + ECGObservation
        |
        v
Patient State / Event Detection
```

## 2. Pipeline 分层

| 层 | 模块 | 核心职责 |
|---|---|---|
| L0 | Input Validation | 检查输入结构、导联、采样率、单位和来源 |
| L1 | Signal Preparation | 单导联提取、重采样和 ECGFounder 预处理 |
| L2 | Signal Quality | 判断原始与处理后信号是否适合分析 |
| L3 | Beat Measurement | 检测 R 峰、生成 RR interval |
| L4 | Rhythm Analysis | 生成窗口级节律与 AF 候选结果 |
| L5 | Observation Normalization | 统一不同工具的输出 Schema |
| L6 | Provenance & Audit | 保存来源、版本、参数和处理轨迹 |

各层可以由不同工具实现，但层间接口必须稳定。替换某个算法不应导致 Patient State 或 Agent Core 的数据契约发生变化。

## 3. 同一窗口的两类信号视图

### 3.1 Raw Signal View

保存原始单导联波形：

- 原始采样率；
- 原始单位；
- 原始导联名称；
- 原始样本索引；
- 原始文件和 SourceSpan；
- 原始数据质量结果。

Raw Signal View 是所有派生处理的来源，不允许被滤波或归一化结果覆盖。

### 3.2 Model Input View

ECGFounder Model Input 是从 Raw Signal View 派生的模型输入：

- 单导联；
- 500 Hz；
- 10 秒；
- 5,000 点；
- 官方滤波流程；
- 单窗口 Z-score；
- 独立派生资产和预处理版本。

两者必须共享来源映射，但不能共用被原地修改的数组。

---

# 第二部分：输入契约与单导联约束

## 4. Pipeline 输入

### 4.1 输入对象

Pipeline 接收上游 `SignalWindow` 或由其派生的单导联视图。

```python
class SingleLeadSignalInput:
    input_id: str

    patient_id: str
    monitoring_context_id: str
    record_id: str
    stream_id: str
    stream_segment_id: str

    source_window_id: str

    lead_name: str
    source_lead_index: int

    sample_start: int
    sample_end: int
    sampling_rate_hz: float

    signal_unit: str
    payload_ref: str
    payload_shape: tuple[int, int]  # [n_samples, 1]
    payload_dtype: str

    source_spans: list[dict]
    continuity_status: str
    completeness_status: str

    window_profile_id: str
    window_profile_version: str

    provenance: dict
```

### 4.2 输入校验规则

- `lead_name` 必须明确，不能是空值或未经确认的别名；
- `payload_shape[1]` 必须等于 1；
- `sample_end > sample_start`；
- 样本数必须与样本区间一致；
- `sampling_rate_hz` 必须大于 0；
- 输入窗口必须具有可追溯的 `source_window_id`；
- `source_spans` 必须能够回溯到原始数据；
- `continuity_status` 不得为未解决的冲突状态；
- `completeness_status` 不得为 incomplete；
- 若单位未知，必须标记 unknown，不得自动假设为 mV；
- 如果输入导联不是当前 Profile 指定的导联，应拒绝或进入显式的 alternate profile。

### 4.3 Lead Selection Profile

```yaml
lead_selection:
  profile_id: iridia_af_single_lead_v1
  version: "1.0"

  mode: single_lead_only
  primary_lead: "Lead I"

  allow_implicit_fallback: false
  allow_multi_lead_fusion: false
  allow_channel_duplication: false

  missing_primary_lead_action: reject_and_record
```

Lead I 是初始默认候选，不是未经验证的最终临床最优选择。

正式锁定前应检查：

1. IRIDIA-AF 文件中的导联名称是否一致；
2. Lead I 在不同记录中的缺失比例；
3. Lead I 的数据质量分布；
4. 导联名称与波形通道索引是否正确对应；
5. ECGFounder checkpoint 的单导联输入要求；
6. Lead I 在 IRIDIA-AF AF 事件上的可用性和性能。

### 4.4 单导联数据不等于单一患者记录

如果原始 ECGRecord 有两个物理通道，Canonical Data Schema 可以继续保留原始数据的全部导联信息。

但 V1 Processing Run 只读取 Profile 指定的一个导联，生成一个单导联派生视图。

这意味着：

- 原始数据 Schema 不需要被破坏；
- 当前任务不会进行双导联分析；
- 其他导联不进入本次 Processing Run；
- 后续若更换主导联，必须记录新的 Profile 版本并重新评价。

---

# 第三部分：ECGFounder 单导联预处理

## 5. ECGFounder 官方单导联路径

### 5.1 代码依据

本设计以 ECGFounder 官方仓库中的以下实现作为预处理参考：

- `dataset.py`：`LVEF_1lead_cls_Dataset`
- `util.py`：`filter_bandpass()`

官方单导联 Dataset 示例：

- 将 `new_leads` 设置为 `['I']`；
- 选取 Lead I；
- 调用 `filter_bandpass(data, 500)`；
- 调用 Z-score normalization；
- 归一化公式为 `(signal - mean(signal)) / (std(signal) + 1e-8)`。

官方 `filter_bandpass()` 的处理顺序：

1. 50 Hz 工频陷波，`iirnotch(50, 30, fs)`；
2. 四阶 Butterworth 带通，0.67–40 Hz；
3. 使用 `filtfilt` 前后向滤波；
4. 使用约 0.4 秒的中值滤波估计基线；
5. 从滤波信号中减去基线。

官方单导联 Dataset 示例调用滤波函数时传入 500 Hz。该 Dataset 类本身没有在单导联路径中显式执行 200 Hz 到 500 Hz 的重采样。

因此，本项目需要区分：

- **ECGFounder 官方单导联滤波与归一化：** 作为兼容基线；
- **IRIDIA-AF 200 Hz 到 500 Hz 的重采样：** 本项目新增的输入适配步骤，必须独立验证。

### 5.2 ECGFounder-compatible 预处理流程

```text
Raw Single Lead ECG
        |
        v
Input Validation
        |
        v
Resampling to 500 Hz
        |
        v
50 Hz Notch Filter
Q = 30
        |
        v
4th-order Butterworth Bandpass
0.67 - 40 Hz
        |
        v
Forward-backward Filtering
filtfilt
        |
        v
Median Baseline Estimation
approximately 0.4 s kernel
        |
        v
Baseline Subtraction
        |
        v
10-second Model Segment
5,000 samples
        |
        v
Z-score Normalization
        |
        v
ECGFounder Model Input
```

### 5.3 关键参数

| 操作 | ECGFounder 官方代码参考 | V1 处理原则 |
|---|---|---|
| 单导联选择 | `new_leads = ['I']` | 初始采用 Lead I，先审计 |
| 输入采样率 | 滤波调用使用 500 Hz | 目标 500 Hz |
| 工频陷波 | 50 Hz，Q=30 | 按官方代码配置 |
| 带通滤波 | 0.67–40 Hz | 四阶 Butterworth |
| 滤波实现 | `filtfilt` | 离线兼容模式 |
| 基线估计 | Median Filter | 约 0.4 秒 kernel |
| 基线扣除 | filtered signal - baseline | 按官方代码执行 |
| 归一化 | Z-score | `(x - mean) / (std + 1e-8)` |
| 模型片段 | 10 秒输入设计 | 5,000 点 |

具体实现应锁定仓库 Commit、模型 checkpoint 和配置版本。不能只记录“使用 ECGFounder”，而不记录实际预处理代码版本。

### 5.4 200 Hz 到 500 Hz 的重采样适配

IRIDIA-AF 的原始采样率为 200 Hz，而当前 ECGFounder 单导联滤波调用基于 500 Hz。

因此，需要先生成 500 Hz 派生信号：

\[
f_{\text{source}} = 200\ \mathrm{Hz}
\]

\[
f_{\text{target}} = 500\ \mathrm{Hz}
\]

\[
\frac{f_{\text{target}}}{f_{\text{source}}} = \frac{5}{2}
\]

重采样算法暂不在本文档中最终锁定。

候选方案至少需要比较：

- 线性插值；
- Polyphase Resampling；
- 其他具有明确抗混叠行为的重采样实现。

选择依据：

1. 与 ECGFounder 论文或目标 checkpoint 的数据预处理约定是否一致；
2. QRS 波群形态和 R 峰时间位置是否受到明显影响；
3. 是否出现重采样伪影；
4. 处理后与参考实现的差异；
5. 长程数据的计算效率；
6. 分块处理时边界是否稳定。

**注意：** Polyphase 是可评估的工程候选，并不是 ECGFounder 官方 `LVEF_1lead_cls_Dataset` 单导联类中已明确调用的重采样方法。之前 Streaming 文档中将 Polyphase 作为建议，也不代表它已经被正式选定。

### 5.5 滤波顺序与连续性

`filtfilt` 使用前向和反向滤波，不适合将每一个 10 秒窗口独立视为完全独立的信号进行滤波。

V1 Offline Replay 的建议顺序：

1. 从连续 Stream 中提取指定单导联；
2. 识别 Gap，并按连续区间分段；
3. 在连续区间内执行重采样；
4. 在连续派生信号上执行 ECGFounder 滤波；
5. 在处理后的连续信号上生成 10 秒、5 秒步长的模型窗口；
6. 对每个 10 秒模型窗口执行 Z-score；
7. 保存窗口与原始样本区间映射。

长程记录不需要一次性全部载入内存。可以使用带上下文保护区的分块处理，但必须通过与整段离线参考结果的比较，确定保护区长度和边界误差。

### 5.6 Offline 与 Live 的区别

V1 使用 Offline Replay，因此可以采用官方 `filtfilt` 兼容流程。

未来如果接入实时 ECG：

- `filtfilt` 不能直接作为严格因果实时滤波器；
- 需要单独设计因果滤波器；
- 需要维护跨 Chunk 的滤波状态；
- 必须建立新的 Preprocessing Profile；
- 必须重新评价模型性能；
- 不得将 Offline 与 Live 两种预处理结果默认视为完全等价。

### 5.7 Z-score 与原始幅值的边界

Z-score 会改变信号的幅值尺度。

因此：

- ECGFounder 输入使用 Z-score 结果；
- 原始幅值、校准信息和单位仍需保留；
- 需要物理幅值的工具应使用原始或经过单位校准的信号视图；
- 不得从 Z-score 波形反推出原始 mV；
- 不同窗口归一化后的数值不能直接用于跨患者绝对幅值比较。

### 5.8 ECGFounder 不是 AF 检测器的同义词

ECGFounder 是 ECG Foundation Model。使用其单导联输入方式，并不意味着它可以未经验证直接输出可靠的 AF Episode 结果。

V1 应区分：

1. Foundation Model Encoder：生成 ECG 表征；
2. Downstream Classifier：针对 AF 等具体任务训练或适配的分类器；
3. Rhythm Analysis Tool：向 Pipeline 提供结构化节律结果；
4. Event Detector：后续 Proactive 模块根据窗口级结果构建事件。

在工具选型完成前，不应把 ECGFounder 的某个预训练输出直接当作已经验证的 AF 诊断概率。

---

# 第四部分：Signal Quality Assessment

## 6. 质量评估的两道 Gate

V1 对同一单导联窗口保留两个独立的质量评估阶段。

### 6.1 Raw Signal Quality

在滤波和归一化之前检查原始信号。

目的：

- 判断数据是否完整；
- 检查信号是否平坦或中断；
- 检查是否存在明显饱和或削顶；
- 识别严重噪声；
- 检查单位、采样率和导联元数据；
- 决定是否允许进入预处理。

### 6.2 Processed Signal Quality

在 ECGFounder 预处理后重新评估。

目的：

- 检查预处理是否成功；
- 检查是否出现数值异常；
- 检查滤波是否产生明显边缘伪影；
- 检查有效波形是否仍可用于模型输入；
- 判断模型输出是否需要降级或拒绝。

原始质量评估不能被预处理后质量覆盖。两者分别保存。

## 7. 质量问题类别

| 问题类别 | 典型表现 | 可能影响 | V1 处理 |
|---|---|---|---|
| Missing Data | NaN、Inf、样本缺失 | 波形不完整 | 按比例与位置决定拒绝或标记 |
| Flatline | 长时间近似恒定 | 无有效心电信息 | 严重时拒绝 |
| Clipping / Saturation | 波形顶部或底部截断 | 振幅与形态失真 | 标记并按规则拒绝 |
| Baseline Wander | 基线缓慢漂移 | 影响形态和阈值分析 | 记录程度，进入预处理 |
| Powerline Noise | 50 Hz 或 60 Hz 干扰 | 影响波形与峰值识别 | 记录频率特征 |
| High-frequency Noise | 高频肌电或设备噪声 | 影响 QRS 检测 | 标记并评估可用性 |
| Motion Artifact | 运动伪差 | 影响节律判断 | 低质量窗口降级或拒绝 |
| Lead-off / Contact Issue | 导联脱落或接触异常 | 波形失真 | 识别后拒绝 |
| Edge Artifact | 滤波窗口边界异常 | 影响局部波形 | 通过连续滤波和 Guard Context 降低 |
| Unknown | 无法判断 | 不确定 | 不伪造质量分数 |

## 8. QualityAssessment 输出

```python
class QualityAssessment:
    quality_assessment_id: str

    target_type: str
    target_id: str

    assessment_stage: str
    # raw_signal / preprocessed_signal / model_input

    quality_status: str
    # usable / usable_with_caution / unusable / unknown

    quality_score: float | None
    score_definition_version: str | None

    issues: list[str]
    metrics: dict

    usable_intervals: list[dict]
    analysis_allowed: bool

    lead_name: str
    sampling_rate_hz: float

    tool_name: str
    tool_version: str

    created_at: str
    provenance: dict
```

### 8.1 质量门控原则

- `usable`：允许执行全部适用的后续处理；
- `usable_with_caution`：允许执行，但下游 Observation 必须保留质量警告；
- `unusable`：停止依赖波形质量的后续分析；
- `unknown`：不自动认定为可用，按任务安全策略处理。

质量状态是数据可分析性状态，不代表患者临床风险或疾病严重程度。

### 8.2 不在 V1 中直接写死质量阈值

以下参数暂不设定最终数值：

- flatline 最长持续时间；
- clipping ratio；
- high-frequency noise ratio；
- baseline wander 强度；
- 最低有效波形比例；
- 最低 QRS 可检测比例；
- 允许的异常样本比例。

这些阈值需要根据数据集单位、Noise Holter 质量标签、真实信号分布和专家审核结果确定。

不得直接把某一个第三方项目的阈值迁移到 IRIDIA-AF。

### 8.3 质量门控与工具执行

```text
Raw Signal
    |
    v
Raw Quality Gate
    |
    +---- unusable ------> Reject
    |
    v
Preprocessing
    |
    v
Processed Quality Gate
    |
    +---- unusable ------> Reject Model Input
    |
    v
Signal Measurement
    |
    v
Rhythm Analysis
```

若原始信号质量不合格，系统仍应保存失败记录和质量证据，但不应生成看似正常的 HR、RR 或 AF 结果。

---

# 第五部分：基础心电测量

## 9. R-Peak Detection

### 9.1 目标

从单导联 ECG 中检测 R 峰位置，为 RR interval、HR 和后续节律分析提供基础时间序列。

输入：

- 单导联 ECG；
- 采样率；
- SignalWindow；
- QualityAssessment；
- 预处理 Profile。

输出：

- R 峰样本索引；
- R 峰时间；
- 峰值置信信息（若工具支持）；
- 检测失败信息；
- 算法和版本。

### 9.2 输出 Schema

```python
class RPeakObservation:
    observation_id: str

    lead_name: str
    peak_sample_indices: list[int]
    peak_times_seconds: list[float]

    peak_confidences: list[float] | None

    source_window_id: str
    source_spans: list[dict]

    sampling_rate_hz: float
    tool_name: str
    tool_version: str

    detection_status: str
    uncertainty: dict | None
    provenance: dict
```

### 9.3 R 峰检测注意事项

- R 峰位置必须能映射回原始时间轴；
- 预处理采样率与原始采样率不同，需要保存映射关系；
- 不应把 R 峰数量直接等同于真实心搏数量；
- 低质量窗口应允许检测失败；
- 对疑似漏检、误检或双峰情况保留异常信息；
- 不允许为了得到完整 RR 序列而静默删除异常结果；
- 算法输出应保留原始检测结果，修正后的结果作为新的派生结果保存。

## 10. RR Interval

### 10.1 定义

相邻 R 峰之间的时间间隔：

\[
RR_i = t_{R_{i+1}} - t_{R_i}
\]

如果使用样本索引：

\[
RR_i = \frac{n_{i+1}-n_i}{f_s}
\]

其中 \(f_s\) 为对应信号视图的采样率。

### 10.2 RR 输出

```python
class RRIntervalObservation:
    observation_id: str

    lead_name: str
    rr_intervals_seconds: list[float]

    rpeak_observation_id: str

    valid_interval_mask: list[bool]
    correction_status: str

    source_window_id: str
    source_spans: list[dict]

    tool_name: str
    tool_version: str
    provenance: dict
```

### 10.3 RR 质量控制

需要识别：

- 非生理或明显异常的间隔；
- R 峰漏检导致的长间隔；
- R 峰误检导致的短间隔；
- 可能的异位搏动；
- 窗口边缘造成的不完整 RR；
- 跨窗口 RR 的重复或遗漏。

原始 RR 序列与校正后 RR 序列必须分开保存。

### 10.4 RR 与 AF 分析

AF 常表现为 RR 间期不规则，但 RR 不规则并不能单独证明 AF。

因此：

- RR irregularity 可以作为 AF 候选的支持特征；
- 不能仅凭一个不规则性指标输出 AF 诊断；
- 必须结合节律分析工具的输出和信号质量；
- 在后续 Event Aggregator 中再处理连续窗口的时间一致性。

---

## 11. Heart Rate

### 11.1 HR 计算

根据有效 RR 间期计算瞬时心率：

\[
HR_i = \frac{60}{RR_i}
\]

窗口级 HR 可输出：

- mean HR；
- median HR；
- minimum HR；
- maximum HR；
- valid beat count；
- valid RR count。

统计口径必须明确，不能把不同工具的平均方式混为一谈。

### 11.2 HR 输出 Schema

```python
class HeartRateObservation:
    observation_id: str

    lead_name: str

    mean_hr_bpm: float | None
    median_hr_bpm: float | None
    min_hr_bpm: float | None
    max_hr_bpm: float | None

    valid_beat_count: int
    valid_rr_count: int

    source_rr_observation_id: str
    source_window_id: str
    source_spans: list[dict]

    quality_assessment_ids: list[str]

    tool_name: str
    tool_version: str
    uncertainty: dict | None
    provenance: dict
```

### 11.3 HR 的边界

- 不从模型输出的节律类别反推 HR；
- 优先从可追溯的 R 峰和 RR 计算；
- 若 R 峰检测失败，HR 可以为空；
- 不使用未经校准的第三方 HR 作为原始 ECG 测量的替代；
- 不把单个 10 秒窗口 HR 直接解释为患者长期静息心率或运动耐量。

---

# 第六部分：窗口级节律分析与 AF 候选

## 12. Rhythm Analysis

### 12.1 目标

对单导联 ECG 窗口生成节律相关结构化结果，为后续 AF Event Detector 提供输入。

V1 的首要目标是 AF 候选识别，不是构建覆盖所有心律失常的通用诊断系统。

### 12.2 输出范围

建议的窗口级输出类别：

- `AF_suspected`
- `non_AF_or_other`
- `indeterminate`
- `analysis_unavailable`

具体类别定义和阈值必须在工具选型、数据标注映射和验证实验中确定。

不能把 `non_AF_or_other` 直接等同于正常窦性心律；它只表示当前任务中未达到 AF 候选条件。

### 12.3 RhythmObservation Schema

```python
class RhythmObservation:
    observation_id: str

    lead_name: str

    rhythm_label: str
    # AF_suspected / non_AF_or_other / indeterminate / analysis_unavailable

    class_scores: dict | None
    calibrated_probability: float | None

    decision_threshold: float | None
    threshold_profile_version: str | None

    event_time_start: str | None
    event_time_end: str | None

    source_window_id: str
    source_spans: list[dict]

    quality_assessment_ids: list[str]
    supporting_observation_ids: list[str]

    tool_name: str
    tool_version: str
    model_name: str | None
    model_version: str | None

    uncertainty: dict | None
    provenance: dict
```

### 12.4 不确定性与拒绝机制

以下情况应允许输出 `indeterminate` 或 `analysis_unavailable`：

- 信号质量不足；
- R 峰检测明显不可靠；
- 模型输出超出训练分布；
- 多个工具结果冲突；
- 模型分数未经过校准；
- 输入长度或采样率不符合模型要求；
- 处理过程中发生异常。

不能为了提高覆盖率而强制每个窗口输出 AF 或非 AF 二分类结果。

### 12.5 不把窗口级 AF 结果等同于 AF Episode

窗口级 RhythmObservation 只回答：

> 该时间窗口的单导联 ECG 是否出现值得关注的 AF 候选证据？

它不回答：

- AF Episode 是否已经开始；
- Episode 是否持续；
- Episode 是否已经结束；
- 多个候选窗口是否属于同一次 Episode；
- 最终 AF burden 是多少。

这些问题由下一阶段的 Event Detection、Event Aggregator 和 Event Lifecycle 负责。

---

# 第七部分：HRV 与其他扩展测量

## 13. HRV 的处理边界

### 13.1 不在 10 秒窗口中强行计算完整 HRV

传统 HRV 指标通常需要足够长度、质量合格的 NN interval 序列。

10 秒窗口主要服务于 ECGFounder 模型输入和窗口级节律分析，不应为了“每个窗口都有 HRV”而输出缺乏稳定性的指标。

V1 建议：

- 10 秒窗口输出有效 RR 序列和基础 RR 统计；
- 长时间 HRV 在较长滚动区间中计算；
- HRV 计算需要明确 NN interval 选择和异位搏动处理策略；
- AF 期间的 RR 变异性不能被简单解释为自主神经 HRV；
- 每个 HRV 结果都记录时间范围、有效间隔数量和质量状态。

### 13.2 可选 HRV 指标

后续候选指标：

- SDNN；
- RMSSD；
- pNN50；
- 频域指标（需满足相应数据长度和稳定性条件）。

这些指标先作为 P1 候选，不在当前 P0 验收中强制要求。

## 14. QRS 与形态学测量

单导联可支持部分波形测量，但其可观测信息受导联方向、信号质量和形态影响。

P1 可评估：

- QRS duration；
- QRS amplitude；
- R-peak amplitude；
- beat morphology clustering；
- beat-to-beat morphology variation。

限制：

- 单导联结果不能伪装成 12 导联测量；
- 不能根据单导联形态直接输出需要多导联证据的诊断；
- P 波不可见或不清晰时必须允许输出 unknown；
- QT/QTc、ST 和复杂形态学结果必须先确认单导联可用性、算法定义和外部验证；
- 未经过验证的形态学指标不得进入 P0 核心验收。

---

# 第八部分：工具盘点与选择框架

## 15. 当前不锁定具体工具

本文件不指定最终使用的：

- Python 信号处理库；
- R 峰检测算法；
- RR 校正算法；
- SQI 工具；
- AF 检测模型；
- ECG Foundation Model checkpoint；
- HRV 计算库。

原因是工具必须围绕已确定的任务和数据契约选择，而不是先选择工具，再把工具能做的事情当成 V1 的临床任务。

工具盘点和选型应作为独立工作包完成。

## 16. 需要盘点的工具类别

| 工具类别 | 需要解决的问题 | 输入 | 输出 | 选型时重点检查 |
|---|---|---|---|---|
| Resampler | 不同采样率如何转换 | 单导联原始 ECG、fs | 目标采样率 ECG | 波形保真、抗混叠、时间映射 |
| Filter / Denoiser | 去除工频、基线漂移和噪声 | 单导联 ECG | 派生 ECG | 与 ECGFounder 兼容性、边界伪影 |
| Signal Quality Assessment | 判断窗口是否可分析 | 原始或处理后 ECG | SQI、质量状态 | 单导联适配、Noise Holter 验证 |
| R-Peak Detector | 定位心搏 | 单导联 ECG | R 峰位置 | 灵敏度、PPV、时间误差 |
| RR Correction | 识别漏检、误检和异常 RR | R 峰 / RR | 原始和校正 RR | 是否保留原始结果、可审计性 |
| HR Calculator | 计算窗口级 HR | 有效 RR | HR 统计 | 统计口径、有效间隔规则 |
| HRV Calculator | 长时间 HRV 统计 | NN interval | HRV 指标 | 数据长度、伪差处理、AF 场景限制 |
| Rhythm / AF Detector | 窗口级 AF 候选 | 单导联 ECG / RR | 类别、分数、不确定性 | 单导联性能、外部验证、校准 |
| ECG Foundation Model | 表征或下游分类 | 符合 checkpoint 的单导联 ECG | embedding / logits / feature | checkpoint 任务、输入约束、许可证 |
| Morphology Tool | QRS 或其他形态测量 | 单导联 ECG | 形态指标 | 单导联可测性、标注依据 |
| Signal Visualizer | 查看波形与工具定位 | ECG、R 峰、事件区间 | 可视化证据 | 时间轴一致性、人工复核效率 |

## 17. 工具选型评价表

每个候选工具必须填写：

```yaml
tool_candidate:
  tool_id:
  name:
  category:
  repository_or_reference:
  version_or_commit:
  license:

  supported_input:
    lead_count:
    lead_names:
    sampling_rate_hz:
    duration:
    signal_unit:

  supported_output:
    output_schema:
    uncertainty:
    sample_level_mapping:

  validation:
    datasets:
    patient_level_split:
    external_validation:
    published_metrics:

  engineering:
    runtime:
    hardware:
    dependencies:
    memory:
    reproducibility:

  limitations:
    known_failure_modes:
    single_lead_limitations:
    domain_shift:
    calibration_requirements:

  decision:
    status: candidate
    rationale:
    unresolved_questions:
```

## 18. 工具评分维度

候选工具不应只按 AUROC 或论文排名选择。

建议至少评价：

| 维度 | 评价问题 |
|---|---|
| Task Fit | 是否真正解决 V1 已定义的单导联任务 |
| Single-lead Validity | 是否有单导联验证，而非只报告 12 导联结果 |
| Dataset Compatibility | 是否支持 IRIDIA-AF 的采样率、时长和数据格式 |
| Accuracy | 是否提供与当前任务相关的性能指标 |
| Robustness | 是否在噪声、低质量和异常输入下稳定 |
| Calibration | 输出分数是否可校准，是否能拒绝不确定输入 |
| Explainability | 是否能提供 R 峰、RR、波形片段等可核验证据 |
| Provenance | 能否记录模型、参数、版本和输入范围 |
| Reproducibility | 是否有代码、checkpoint、依赖和明确许可证 |
| Runtime | 是否满足长程回放的计算开销 |
| Integration | 是否容易封装为稳定的 Tool Adapter |
| Failure Handling | 失败时能否返回明确状态，而非静默生成结果 |

## 19. 工具选择流程

```text
明确任务与输入契约
        |
        v
盘点候选算法 / 模型 / 工具
        |
        v
检查单导联适配性
        |
        v
检查许可证、代码和 checkpoint
        |
        v
统一数据预处理与测试集
        |
        v
建立 Baseline
        |
        v
比较性能、鲁棒性和运行开销
        |
        v
专家审核关键失败案例
        |
        v
确定 Tool Adapter
        |
        v
锁定版本与配置
```

一个任务可以保留：

- 一个默认工具；
- 一个可替换备选工具；
- 一个用于对照实验的基线算法。

不能为了追求工具数量而把多个功能相同的模型全部接入 Agent。

## 20. ECGFounder 在工具体系中的定位

V1 将 ECGFounder 作为候选 ECG Foundation Model 和预处理兼容对象，而不是预先认定它承担全部 ECG 分析工作。

需要单独验证：

1. 目标 checkpoint 是否适合单导联输入；
2. 输入是否必须为 Lead I；
3. 是否要求 500 Hz、10 秒；
4. 预处理与训练时是否一致；
5. 当前 checkpoint 是否具备 AF 相关下游能力；
6. 是直接使用已有下游分类头，还是提取 embedding 后训练 AF classifier；
7. 是否需要 IRIDIA-AF 或 AFDB 上的下游微调；
8. 如何进行患者级数据划分；
9. 是否存在数据集或患者重叠；
10. 模型输出是否经过校准。

ECG-R1 等推理模型不属于本 Pipeline 的基础数值信号处理组件。它们是否进入 Agent Core，应在后续 Agent 模块中单独评估。

---

# 第九部分：统一 Observation 与工具接口

## 21. Observation 设计原则

Pipeline 输出的 Observation 必须符合上游 Data Schema 中的 `ECGObservation` 契约。

每个结果必须能够回答：

- 谁的信号？
- 哪一条记录？
- 哪一个导联？
- 哪个时间窗口？
- 哪段原始样本？
- 使用了哪个工具？
- 使用了哪个版本？
- 输入质量如何？
- 结果是否不确定？
- 结果何时生成？
- 是否经过校正或后处理？

## 22. V1 Observation 类型

| 类型 | 代表内容 | V1 优先级 |
|---|---|---|
| `QualityObservation` | 原始与处理后信号质量 | P0 |
| `RPeakObservation` | R 峰位置和检测状态 | P0 |
| `RRIntervalObservation` | RR 序列和有效性 | P0 |
| `MeasurementObservation` | HR 等数值测量 | P0 |
| `RhythmObservation` | 窗口级节律与 AF 候选 | P0 |
| `HRVObservation` | 长时间 HRV 统计 | P1 |
| `MorphologyObservation` | QRS 等形态测量 | P1 |

## 23. Observation 示例

以下为结构示例，字段值不代表真实患者结果。

```json
{
  "observation_id": "obs-rhythm-0001",
  "patient_id": "patient-001",
  "monitoring_context_id": "monitoring-001",
  "record_id": "record-001",
  "stream_id": "stream-001",

  "observation_type": "rhythm",
  "code": "af_candidate",
  "value": {
    "rhythm_label": "AF_suspected",
    "score": 0.82,
    "calibrated_probability": null
  },
  "unit": null,

  "event_time_start": null,
  "event_time_end": null,
  "availability_time": "2026-12-02T10:00:12Z",

  "source_window_ids": ["window-001"],
  "source_spans": [],

  "quality_assessment_ids": ["quality-001"],
  "tool_name": "rhythm_tool_adapter",
  "tool_version": "0.1.0",
  "model_name": "candidate-model",
  "model_version": "candidate-checkpoint",

  "uncertainty": {
    "status": "uncalibrated_score",
    "reason": "threshold_not_finalized"
  },

  "provenance": {},
  "schema_version": "1.0"
}
```

## 24. Tool Adapter 统一接口

```python
class ECGProcessingTool:
    tool_name: str
    tool_version: str

    def validate_input(self, signal_input):
        ...

    def run(self, signal_input, config):
        ...

    def validate_output(self, result):
        ...

    def export_provenance(self):
        ...
```

建议每个工具都返回统一执行状态：

```python
class ToolExecutionResult:
    status: str
    # success / partial_success / rejected / failed / timeout

    output_observation_ids: list[str]
    quality_assessment_ids: list[str]

    error_code: str | None
    error_message: str | None

    tool_name: str
    tool_version: str
    config_version: str

    started_at: str
    completed_at: str

    provenance: dict
```

---

# 第十部分：Pipeline 调度与失败处理

## 25. Pipeline Orchestrator

Pipeline Orchestrator 负责按配置执行固定的信号处理流程。

它不是 LLM Planner。

V1 中的 Orchestrator 使用确定性配置：

```text
Validate Input
    |
    v
Raw Quality Assessment
    |
    v
Preprocess
    |
    v
Processed Quality Assessment
    |
    v
R-Peak Detection
    |
    v
RR Generation
    |
    v
HR Calculation
    |
    v
Rhythm Analysis
    |
    v
Normalize Observations
    |
    v
Persist Results
```

不同任务可以有不同的 Pipeline Profile，但不应让 LLM 在每个 10 秒窗口内随意决定滤波参数或数值计算方式。

## 26. 失败状态

| 状态 | 说明 | 后续行为 |
|---|---|---|
| `invalid_input` | 输入结构错误 | 停止 |
| `unsupported_lead` | 导联不支持 | 停止并记录 |
| `unknown_unit` | 单位未知 | 允许非幅值敏感路径，限制相关工具 |
| `incomplete_window` | 窗口不完整 | 不进入模型推理 |
| `raw_quality_rejected` | 原始质量不合格 | 保存质量结果，停止 |
| `preprocessing_failed` | 预处理失败 | 保存错误和 Trace |
| `processed_quality_rejected` | 处理后质量不合格 | 拒绝模型输入 |
| `rpeak_failed` | R 峰检测失败 | 不生成依赖 R 峰的 HR / RR |
| `rhythm_unavailable` | 节律工具不可用 | 保留其他有效测量 |
| `partial_success` | 部分工具成功 | 保存成功结果和失败原因 |
| `success` | 所需处理成功 | 正常提交 Observation |

## 27. 部分成功原则

不同分析任务之间应尽可能解耦。

例如：

- R 峰检测失败，不代表原始质量评估结果需要删除；
- HR 计算失败，不代表节律模型结果必须删除；
- ECGFounder 模型运行失败，不代表传统 R 峰结果无效；
- 质量评估为 usable_with_caution，不代表所有工具都必须拒绝；
- 某个模型返回不确定结果，不应覆盖其他工具的原始结果。

所有部分成功都必须明确记录，不能把缺失输出当成正常结果。

---

# 第十一部分：存储与来源追溯

## 28. 存储分层

| 对象 | 存储 | 说明 |
|---|---|---|
| 原始 ECG | Raw Signal Store | 不可变 |
| 单导联派生波形 | Derived Signal Store | 保留来源导联 |
| ECGFounder 500 Hz 波形 | Derived Signal Store | 独立版本 |
| 预处理模型窗口 | Derived Signal Store | 10 秒、5,000 点 |
| QualityAssessment | Metadata Store | 按处理阶段保存 |
| RPeak / RR | Metadata Store 或派生文件 | 保存样本位置 |
| HR / Rhythm Observation | Metadata Store | 结构化可查询 |
| Tool Execution Trace | Audit Store | 可复现 |

## 29. Provenance

每一个派生信号和 Observation 至少记录：

- 原始 `source_asset_id`；
- 原始 `record_id`；
- 原始 `stream_id`；
- 原始 `source_window_id`；
- 原始导联名称和通道索引；
- 原始样本起止区间；
- 原始采样率和目标采样率；
- 原始单位；
- 重采样算法和版本；
- 滤波参数；
- 归一化参数；
- Tool Name / Version；
- Model Name / Checkpoint；
- Profile ID / Version；
- 处理开始和结束时间；
- 处理状态；
- 错误和质量标记。

## 30. 幂等性

建议使用以下逻辑身份：

```text
processing_run_id =
hash(
    source_window_id,
    selected_lead,
    preprocessing_profile_id,
    preprocessing_profile_version,
    toolchain_version
)
```

相同输入、导联、Profile 和工具链版本重复运行时：

- 可以复用已完成的派生结果；
- 不能重复创建相同 Observation；
- 如果工具版本变化，应创建新的 Processing Run；
- 不得覆盖历史版本结果；
- 旧结果仍应可供实验复现和审计。

---

# 第十二部分：评价指标与实验设计

## 31. 评价分层

不能只用 AF 分类 AUROC 判断 ECG Processing Pipeline 是否完成。

需要分别评价：

1. 预处理正确性；
2. 信号质量门控；
3. R 峰检测；
4. RR / HR 测量；
5. 窗口级节律分析；
6. Pipeline 完整性和运行效率。

## 32. 建议指标

| 模块 | 指标 |
|---|---|
| Input Validation | Invalid Input Detection、Lead Mapping Accuracy |
| Resampling | Output Length Accuracy、Timing Error、Waveform Difference |
| Filtering | Signal Distortion、Boundary Artifact、Frequency Response |
| Quality Assessment | Sensitivity、Specificity、Macro-F1、Low-quality Rejection Rate |
| R-Peak Detection | Sensitivity、PPV、F1、Timing Error、False Peaks per Hour |
| RR Interval | MAE、Median Absolute Error、Valid Interval Coverage |
| HR | MAE、Median Absolute Error、Valid Window Coverage |
| AF Window Analysis | AUROC、AUPRC、Sensitivity、Specificity、F1、Calibration |
| Uncertainty | Abstention Rate、Selective Risk、Coverage-Risk Curve |
| Pipeline | Processing Success Rate、Failure Rate、Throughput、Latency |

具体指标阈值不在本文档中提前写死，应在 Benchmark 设计和实验预注册时确定。

## 33. 数据集分工

### IRIDIA-AF

主要用于：

- 长程单导联 AF 候选识别；
- 窗口级节律分析；
- R 峰与 RR 结果验证（需核实参考标注适用性）；
- 长程回放中的质量和处理失败统计；
- 后续事件级评价。

IRIDIA-AF 原始数据为双导联，但 V1 只使用选定的一个导联作为 Pipeline 输入。

### AFDB

用于：

- 辅助算法开发；
- R 峰 / RR 或节律分析的外部对照；
- 单导联兼容性验证（按实际导联可用性确定）。

不能未经数据审计就与 IRIDIA-AF 混合随机划分。

### NSRDB

用于：

- 阴性对照；
- 观察非 AF 长程 ECG 上的误触发；
- 评价长程误报负担。

### Noise Holter

用于：

- 质量评估；
- 噪声条件下的低质量拒绝能力；
- 分析信号质量对 R 峰和节律工具的影响。

Noise Holter 的导联、采样率和标注形式需要先审计；只有可明确映射到 V1 单导联输入的部分才进入对应测试。

## 34. 数据划分与标签隔离

- IRIDIA-AF 按患者 ID 分组划分；
- 同一患者的多条记录不能跨训练、验证和测试集；
- 不允许按 10 秒窗口随机切分；
- 记录数据集版本和 `split_manifest.csv`；
- AF 专家标注只用于训练、验证和最终 Evaluation；
- Agent Runtime 不能读取真实 AF onset / termination 标签；
- 窗口级标签的生成规则应在 Benchmark 文档中单独定义；
- 若用专家标注直接触发 Agent，仅可作为 Oracle-triggered Workflow Test，不能计入端到端 AF 检测成绩。

---

# 第十三部分：测试与验收

## 35. 单元测试

### 35.1 输入与单导联检查

- [ ] 只能接收一个导联；
- [ ] 多通道输入不会被静默接受；
- [ ] Lead I 映射到正确的原始通道；
- [ ] 缺失 Lead I 时拒绝，不自动切换 Lead II；
- [ ] 单位未知时不假设 mV；
- [ ] 样本区间和 payload 长度一致；
- [ ] 不完整窗口被拒绝或按 Profile 处理。

### 35.2 ECGFounder 预处理

- [ ] 50 Hz notch 参数正确；
- [ ] Butterworth 阶数与截止频率正确；
- [ ] `filtfilt` 的离线实现正确；
- [ ] 0.4 秒 median baseline 处理正确；
- [ ] baseline subtraction 顺序正确；
- [ ] Z-score 公式与 epsilon 正确；
- [ ] 预处理前后样本数正确；
- [ ] 500 Hz、10 秒输入为 5,000 点；
- [ ] 原始波形没有被覆盖；
- [ ] 同一输入和 Profile 产生可复现结果；
- [ ] 分块处理结果与整段参考处理的误差在约定范围内。

### 35.3 Quality Assessment

- [ ] NaN / Inf 能识别；
- [ ] flatline 能识别；
- [ ] clipping 能识别；
- [ ] 缺失区间能识别；
- [ ] 质量状态与质量分数分开保存；
- [ ] 原始质量和处理后质量不会互相覆盖；
- [ ] 不合格窗口不会产生看似正常的完整测量结果。

### 35.4 R 峰、RR 和 HR

- [ ] R 峰位置正确映射到原始样本时间；
- [ ] 漏检和误检能记录；
- [ ] RR 的单位为秒；
- [ ] HR 的单位为 bpm；
- [ ] 校正 RR 不覆盖原始 RR；
- [ ] 无有效 RR 时 HR 为空而不是 0；
- [ ] 低质量窗口可以返回检测失败。

### 35.5 Rhythm Analysis

- [ ] 单导联输入满足模型要求；
- [ ] 采样率和长度错误时拒绝；
- [ ] 输出分数与类别分开保存；
- [ ] 未校准分数不会伪装为概率；
- [ ] 支持 indeterminate；
- [ ] 每个结果都能回溯原始窗口；
- [ ] 窗口级 AF 结果不会自动创建 EventEpisode。

## 36. 集成测试

### Test 1：单导联 IRIDIA-AF 端到端处理

输入：

- 一条 IRIDIA-AF 记录；
- 选定 Lead I；
- 原始采样率 200 Hz；
- 按 10 秒窗口、5 秒步长回放。

预期：

- 只处理 Lead I；
- 原始双导联文件不被修改；
- 生成单导联派生信号；
- 生成 500 Hz、5,000 点模型窗口；
- 生成 Raw / Processed QualityAssessment；
- 生成 R 峰、RR、HR 和窗口级节律结果；
- 每个结果都能回溯原始样本区间。

### Test 2：低质量信号

输入：

- 一段含明显噪声或平坦区间的单导联 ECG。

预期：

- 质量门控识别异常；
- 不合格信号不会生成正常的完整分析结果；
- 质量评估和失败原因仍然保存；
- 其他可用区间可以独立处理（如果 Profile 允许）。

### Test 3：重采样一致性

输入：

- 一段 200 Hz 单导联 ECG；
- 两种候选重采样算法。

预期：

- 输出长度和时间轴正确；
- 波形差异可量化；
- R 峰时间偏移可量化；
- 记录计算耗时；
- 由实验结果决定最终重采样实现。

### Test 4：工具失败与部分成功

输入：

- R 峰工具失败，但 Rhythm Model 可运行；
- 或 Rhythm Model 失败，但 R 峰工具成功。

预期：

- 成功结果保留；
- 失败状态明确；
- 不把部分成功误报为完整成功；
- 不因一个工具失败删除其他工具结果。

### Test 5：预处理可复现

输入：

- 相同 Raw SignalWindow；
- 相同 Lead Profile；
- 相同 Preprocessing Profile；
- 相同工具版本。

预期：

- 输出波形在数值容差内一致；
- Observation ID / Processing Run 可幂等识别；
- 参数和版本完整保存。

---

# 第十四部分：代码组织与实施顺序

## 37. 推荐目录

```text
ecg-agent/
│
├── agent/
│   ├── processing/
│   │   ├── __init__.py
│   │   ├── pipeline_orchestrator.py
│   │   ├── pipeline_profiles.py
│   │   ├── input_validator.py
│   │   ├── lead_selector.py
│   │   ├── preprocessing/
│   │   │   ├── base.py
│   │   │   ├── resampler.py
│   │   │   ├── ecgfounder_preprocessor.py
│   │   │   └── preprocessing_trace.py
│   │   ├── quality/
│   │   │   ├── base.py
│   │   │   ├── raw_quality.py
│   │   │   └── processed_quality.py
│   │   ├── measurements/
│   │   │   ├── rpeak_adapter.py
│   │   │   ├── rr_processor.py
│   │   │   ├── hr_calculator.py
│   │   │   └── hrv_calculator.py
│   │   ├── rhythm/
│   │   │   ├── rhythm_adapter.py
│   │   │   └── af_candidate_adapter.py
│   │   ├── observations/
│   │   │   ├── normalizer.py
│   │   │   └── provenance.py
│   │   └── tools/
│   │       ├── base.py
│   │       └── registry.py
│   │
│   ├── data/
│   │   └── schemas/
│   │       ├── quality_assessment.py
│   │       ├── ecg_observation.py
│   │       ├── rpeak_observation.py
│   │       └── processing_run.py
│   │
│   └── repositories/
│       ├── derived_signal_repository.py
│       ├── quality_repository.py
│       └── observation_repository.py
│
├── configs/
│   ├── lead_profiles/
│   │   └── iridia_af_lead_i.yaml
│   ├── preprocessing_profiles/
│   │   └── ecgfounder_singlelead_v1.yaml
│   ├── quality_profiles/
│   │   └── singlelead_quality_v1.yaml
│   └── pipeline_profiles/
│       └── iridia_af_singlelead_v1.yaml
│
├── experiments/
│   └── tool_selection/
│       ├── candidate_inventory.csv
│       ├── resampling_comparison/
│       ├── quality_assessment/
│       ├── rpeak_detection/
│       └── rhythm_detection/
│
└── tests/
    ├── unit/
    │   └── processing/
    ├── integration/
    │   └── test_singlelead_pipeline.py
    └── fixtures/
```

目录只是建议，实际实现可调整，但不能破坏模块边界。

## 38. 实施顺序

### Step 1：固定输入契约

完成：

- `SingleLeadSignalInput`
- Lead Selection Profile
- Input Validator
- 单导联来源映射

### Step 2：实现 ECGFounder 预处理基线

完成：

- 单导联提取；
- 200 Hz 到 500 Hz 重采样接口；
- 官方 notch / bandpass / baseline 处理；
- Z-score；
- 预处理 Trace；
- 与官方代码的数值一致性测试。

### Step 3：建立质量评估接口

先完成：

- Raw Quality；
- Processed Quality；
- QualityAssessment Schema；
- Reject / Caution / Usable 状态处理。

具体算法和阈值通过工具盘点后选择。

### Step 4：建立基础测量接口

完成：

- R-Peak Adapter；
- RR Processor；
- HR Calculator；
- 结果与原始时间轴映射。

具体 R 峰检测工具暂不锁定。

### Step 5：建立 Rhythm Analysis 接口

完成：

- Rhythm Tool Adapter；
- AF Candidate 输出 Schema；
- 不确定性和拒绝机制；
- 窗口级结果与参考标注评价接口。

具体模型和分类器在工具选型后决定。

### Step 6：建立 Observation Normalizer

将不同工具输出统一为：

- QualityAssessment；
- MeasurementObservation；
- RhythmObservation；
- ModelObservation。

### Step 7：工具盘点与基线实验

按第八部分完成候选工具登记、比较、专家审核和版本锁定。

### Step 8：端到端回放

将 Pipeline 接入 Signal Window & Streaming，使用 IRIDIA-AF 完成多记录 Offline Replay。

---

# 第十五部分：V1 验收标准

## 39. 最小交付标准

满足以下条件，认为 ECG Processing Pipeline 达到 V1 最小可交付状态：

- [ ] V1 主处理路径只接收一个明确指定的导联；
- [ ] 默认 Lead I 选择经过 IRIDIA-AF 数据审计；
- [ ] 缺失 Lead I 时不会静默切换导联；
- [ ] 原始 ECG 不被覆盖；
- [ ] ECGFounder 官方单导联预处理步骤有可复现实现；
- [ ] 200 Hz 到 500 Hz 的重采样实现经过对照验证；
- [ ] 10 秒模型输入为 5,000 点；
- [ ] Raw Quality 与 Processed Quality 分开保存；
- [ ] 能生成 R 峰、RR 和 HR 的结构化结果；
- [ ] 能输出窗口级 RhythmObservation / AF Candidate；
- [ ] 支持 indeterminate 和 analysis_unavailable；
- [ ] 所有 Observation 均能追溯原始窗口和 SourceSpan；
- [ ] 所有工具调用均记录版本和参数；
- [ ] Ground Truth 与 Runtime 隔离；
- [ ] 至少完成一条 IRIDIA-AF 记录的端到端处理；
- [ ] 处理失败和部分成功都有明确状态；
- [ ] 具体工具选型有可复现的比较记录。

---

# 第十六部分：待确认事项

| 待确认事项 | 当前建议 | 确认方式 |
|---|---|---|
| IRIDIA-AF 主导联 | Lead I 初始候选 | 元数据与波形质量审计 |
| 200→500 Hz 重采样算法 | 线性插值、Polyphase 等候选 | 波形、R 峰偏移、模型性能比较 |
| ECGFounder checkpoint | 暂不锁定 | 核对官方权重、输入和下游任务 |
| 单导联 AF 模型 | 暂不锁定 | 候选工具盘点与 IRIDIA-AF 验证 |
| SQI 算法 | 暂不锁定 | Noise Holter 与专家复核 |
| R 峰检测器 | 暂不锁定 | 标注数据上的检测比较 |
| RR 校正规则 | 暂不锁定 | 误检、漏检和异位搏动分析 |
| HRV 计算窗口 | P1，暂不锁定 | 依据有效 NN 序列和任务定义 |
| 质量阈值 | 不提前写死 | 数据分布与专家审核 |
| AF 窗口判定阈值 | 不提前写死 | 患者级验证集校准 |
| 实时因果预处理 | V1 不实现 | 后续 Live Streaming 专项验证 |

---

# 第十七部分：最终设计结论

ECG Agent V1 的 ECG Processing Pipeline 采用：

**Single-lead Input → ECGFounder-compatible Preprocessing → Signal Quality Gate → R-Peak / RR / HR → Rhythm Analysis → ECGObservation**

本模块的核心原则：

1. V1 只保留单导联分析任务，初始默认 Lead I，最终以数据审计和 checkpoint 兼容性验证为准。
2. 不进行双导联融合，不把不同导联伪装成一个模型输入。
3. 原始 ECG 永远保留，所有滤波、重采样和归一化都生成派生信号。
4. ECGFounder 官方单导联预处理作为模型输入兼容基线，但重采样需要独立适配和验证。
5. 质量评估分为原始信号和预处理后信号两个阶段。
6. R 峰、RR 和 HR 是基础测量；HRV 和复杂形态学分析按优先级逐步加入。
7. AF 分析先输出窗口级候选和不确定性，不在本模块完成 EventEpisode 生命周期。
8. 专业工具负责可重复的数值处理，LLM 不进入逐窗口信号处理必经路径。
9. 当前先建立工具盘点和比较框架，不提前锁定第三方工具或模型。
10. 每个结果必须保留来源、时间、导联、质量、工具版本和处理参数。

**本模块最终目标：** 将单导联 ECG 转换为可信、可复现、可追溯的信号质量结果、基础测量结果和窗口级节律证据，为 Patient State、Proactive Monitoring 和 Agent Core 提供可靠的底层输入。

---

# 参考资料与代码来源

## A. ECGFounder 官方实现

1. Li J, Aguirre A, Moura J, et al. *An Electrocardiogram Foundation Model Built on over 10 Million Recordings with External Evaluation across Multiple Domains*. NEJM AI, 2025.
2. ECGFounder 官方仓库：  
   https://github.com/PKUDigitalHealth/ECGFounder
3. 官方单导联 Dataset：  
   https://github.com/PKUDigitalHealth/ECGFounder/blob/master/dataset.py
4. 官方滤波函数：  
   https://github.com/PKUDigitalHealth/ECGFounder/blob/master/util.py

## B. V1 项目内部设计依据

5. `V1_Use_Case_and_Dataset_Selection.md`
6. `V1_Data_Schema_and_Adapter_Design.md`
7. `V1_Signal_Window_and_Streaming_Design.md`

---

**文档状态：V1.0 工程设计基线，工具选型待完成。**

下一步应先独立完成单导联 ECG 工具盘点与选型，而不是直接进入编码。建议工具盘点至少覆盖：信号质量评估、R 峰检测、RR 处理、HR/HRV 计算、单导联 AF 检测，以及 ECGFounder checkpoint 的下游适配。
