# ECG_Agent 代码架构审计与重构规划

-   **审计对象**：用户上传的 `ECG_Agent.zip`
-   **代码版本范围**：压缩包内文件，README 标注项目版本 `0.1.0`
-   **审计日期**：2026-12-03
-   **审计类型**：代码结构审查、模块职责审查、数据流审查、测试执行审查、V1
    架构差距分析
-   **审计结论**：保留现有数据接入、SQLite 状态仓库、状态投影和 AF
    专项事件处理基础；先做边界整理和契约统一，再实现通用 Rule Engine 与
    Agent Core
-   **本次是否修改代码**：否。本文件只给出审计结论和实施规划

------------------------------------------------------------------------

# 1. 执行摘要

## 1.1 总体判断

当前 ECG_Agent 已经形成一个可运行的长期 ECG 监测研究原型，主要能力包括：

1.  WFDB 单段记录回放和追加式 JSONL 窗口接入；
2.  IRIDIA-AF HDF5 多文件记录接入、跨文件窗口和 SourceSpan；
3.  单导联基础信号质量判断、R 峰候选检测、HR/RR 测量；
4.  基于 SQLite 的窗口、事件、检查点和历史记录持久化；
5.  Evidence Object、Patient State Projection、Recorded / Reconstructed
    As-of Query；
6.  普通监测事件的基础状态转换和内部 Review Job；
7.  AF 外部节律观察结果导入、窗口级 Assessment、Episode
    Aggregation、Lifecycle 和版本修订；
8.  基础查询工具、静态 Task Profile、结果来源检查和 CLI。

这些是有效的工程基础，不建议推倒重写。

但当前实现与目标 ECG Agent V1 仍有明显差距：

-   通用 Patient State、Event、Alert、Task
    等领域对象尚未形成统一、严格的契约；
-   普通监测事件与 AF Episode 分别保存在两套数据结构和生命周期中；
-   `proactive.py`
    混合了窗口接入、信号分析、阈值判断、普通事件生命周期、告警记录和任务触发；
-   `patient_state.py` 同时承担状态计算、查询和投影提交编排；
-   AF Replay
    每次都重新扫描当前水位之前的全部窗口，尚不是面向长时间运行的增量式
    Event Processing；
-   `core.py` 是固定查询任务执行器，不具备通用 Planner / Executor /
    Replanner 闭环；
-   Rule Engine、独立 Alert Lifecycle、LLM Judge Gate 尚未形成实现；
-   ECG 预处理仍是自定义 SciPy QRS 带通与峰值检测，并未接入 ECGFounder
    单导联预处理；
-   测试以合成信号和合成 HDF5 为主，尚不能证明真实 ECG 测量和 AF
    识别性能。

## 1.2 成熟度分层

  --------------------------------------------------------------------------------------
  层次                    当前状态                结论
  ----------------------- ----------------------- --------------------------------------
  数据接入与窗口处理      已有可运行实现          保留，补充真实数据审计和来源完整性

  基础 ECG 测量           有研究原型              保留为
                                                  baseline，独立验证后再决定替换或扩展

  State Repository        已有较完整基础          保留，补 Schema Migration 和领域接口

  Patient State Tracker   有投影逻辑              拆分计算与编排，补严格 Schema

  普通 Event Detection /  基础实现                从 ProactiveEngine 中拆出
  Lifecycle                                       

  AF Event Detection /    有专项实现              保留专项算法，统一对外 Event Contract
  Aggregation / Lifecycle                         

  Rule Engine             未实现                  新建独立模块

  Alert Lifecycle         仅有简单内部 Alert 记录 新建独立生命周期

  Agent Core              固定查询执行器          保留查询工具，重新设计 Task / Planner
                                                  / Executor / Verifier

  LLM Judge Gate          未实现                  Rule Engine 稳定后再接入
  --------------------------------------------------------------------------------------

**核心结论：目前完成的是 ECG
长程监测与事件证据管理基础设施，而不是完整的主动决策型 ECG Agent。**

## 1.3 重构原则

1.  不推倒重写已验证的 Repository、IRIDIA Adapter 和 AF 专项逻辑。
2.  不为追求目录整齐而进行一次性大规模迁移。
3.  先统一领域对象与模块接口，再扩展 Rule Engine 和 Agent Core。
4.  保留 AF 专项检测、聚合和生命周期算法；统一其输出接口，而不是强行把
    AF 细节塞进通用 Event 模块。
5.  所有状态变化必须有来源证据、版本、时间语义和可重放记录。
6.  Runtime 不读取 Ground Truth；Evaluation 才能读取参考标注。
7.  V1 继续保持单导联 ECG 任务边界，不提前引入没有数据支持的多模态功能。
8.  任何临床风险阈值、报警等级和治疗建议都不能仅凭工程规则或模型分数直接定义。

------------------------------------------------------------------------

# 2. 审计范围与验证方法

## 2.1 压缩包内容

压缩包共包含 24 个文件，主要包括：

-   `agent/`：16 个 Python 文件；
-   `tests/`：4 个测试文件；
-   `README.md`；
-   `pyproject.toml`；
-   `docs/`：1 份待细化设计记录；
-   `.gitignore`。

本次代码审计实际读取了压缩包内的 Python
源码、README、项目配置、设计记录和测试文件。

压缩包没有包含独立的 Rule Engine、Task Schema、Planner、Tool
Registry、Executor、Evidence Aggregator、Verifier、Replanner
设计文档。因此，本次对这些模块的审查以当前代码是否具备实现为准；不声称已经完成了对压缩包外文档的逐条代码映射。

## 2.2 执行过的检查

  ----------------------------------------------------------------------------------
  检查                    结果                    说明
  ----------------------- ----------------------- ----------------------------------
  Python `compileall`     通过                    `agent/` 与 `tests/` 可编译

  AF / IRIDIA / State     12 项通过               使用临时 `wfdb`
  Projection 测试                                 导入占位模块，仅用于不调用 WFDB
                                                  API 的测试

  Monitoring 非 WFDB 测试 3 项通过                排除了真实 WFDB CLI 回放测试

  完整 pytest 收集        未完成                  当前环境缺少
                                                  `wfdb`，测试收集阶段报
                                                  `ModuleNotFoundError`

  真实 WFDB 回放          未验证                  需要在安装项目依赖的环境中执行

  真实 IRIDIA 数据        未验证                  当前测试使用合成 HDF5
                                                  文件，不代表完整真实数据文件审计

  ECG 算法临床 /          未验证                  没有真实参考标注上的 R 峰、HR 或
  数据集性能                                      AF 性能报告
  ----------------------------------------------------------------------------------

因此，本次可以确认工程代码路径和合成测试行为，但不能将测试通过等同于真实数据性能验证。

------------------------------------------------------------------------

# 3. 当前代码架构还原

## 3.1 当前模块清单

  --------------------------------------------------------------------------------------------------------------------------
  文件                               实际职责                                             审计判断
  ---------------------------------- ---------------------------------------------------- ----------------------------------
  `agent/schema.py`                  MonitoringProfile、SignalWindow、时间与 ID 工具      保留；需要补充更完整领域 Schema

  `agent/data.py`                    WFDB 回放、JSONL 追加式接入                          保留；补来源完整性和流式边界测试

  `agent/iridia.py`                  IRIDIA-AF HDF5                                       保留；这是重要数据适配层
                                     Manifest、文件分段、SourceSpan、窗口生成             

  `agent/iridia_reference.py`        IRIDIA 参考标注转换                                  保留在 Evaluation 层，不进入
                                                                                          Runtime

  `agent/encoder.py`                 SciPy 单导联 QRS 带通、R 峰候选、HR/RR               保留为 baseline；算法需要独立评估

  `agent/proactive.py`               窗口处理、简单事件、事件状态、内部 Alert、Review Job 需要拆分，当前职责过重

  `agent/state.py`                   SQLite DDL、事务、窗口/普通事件/检查点/备份          保留；需要迁移机制和 Repository
                                                                                          边界

  `agent/projection_store.py`        Evidence Object、状态更新任务、Snapshot、Outbox      保留；进一步抽象接口

  `agent/patient_state.py`           状态计算、指标汇总、As-of 查询、投影恢复和提交       拆分为 Projector 与
                                                                                          Tracker/Application Service

  `agent/af_detection.py`            RhythmObservation、AFProfile、窗口级 AF Assessment   保留；补 Producer 兼容性约束

  `agent/af_aggregation.py`          AF 支持区间聚合、Episode Merge / Split / Reconcile   保留；补增量计算设计

  `agent/af_lifecycle.py`            AF Activation / Termination / Interrupted / Censored 保留；作为 AF 专项 Lifecycle
                                     判断                                                 Policy

  `agent/af_store.py`                AF 观察导入、Assessment、聚合、版本写入和回放编排    保留但拆分 Application Service 与
                                                                                          Repository

  `agent/core.py`                    Task、Tool、固定任务映射、查询、证据检查、运行报告   保留查询能力；重构为 Agent Core
                                                                                          的只读工具层

  `agent/cli.py`                     CLI                                                  保留为入口；减少领域逻辑
                                     参数、数据接入编排、Replay、Query、Project、Backup   

  `tests/test_monitoring.py`         普通监测、恢复、WFDB、JSONL                          扩充

  `tests/test_iridia.py`             IRIDIA HDF5、跨文件、Gap、Checkpoint                 保留并增加真实样本验收

  `tests/test_state_projection.py`   Snapshot、Late Revision、Outbox、Backup              保留并增加统计一致性测试

  `tests/test_af_events.py`          AF Lifecycle、Merge / Split、Late Evidence           保留并增加规模和边界测试
  --------------------------------------------------------------------------------------------------------------------------

## 3.2 当前数据流

``` text
WFDB / JSONL / IRIDIA HDF5
            |
            v
        data.py / iridia.py
            |
            v
        SignalWindow
            |
            v
       ProactiveEngine
            |
            +------------------------------+
            |                              |
            v                              v
       encoder.py                    _condition()
       HR / RR / Quality              简单阈值判断
            |                              |
            +---------------+--------------+
                            |
                            v
                    windows / events
                            |
                            v
                    ProjectionRepository
                            |
                            v
                    Evidence Objects
                            |
                            v
                    patient_state.py
                            |
                            v
                  PatientStateSnapshot
                            |
             +--------------+---------------+
             |                              |
             v                              v
       core.py 查询工具                 AF Replay 路径
       Task / Tool / verify             af_detection.py
             |                          af_aggregation.py
             v                          af_lifecycle.py
       runs / review_jobs               af_store.py
```

当前架构的主要特点：

-   数据接入与状态持久化已经形成基础闭环；
-   普通事件路径和 AF 专项事件路径并行存在；
-   Patient State 能够读取普通事件和 AF
    Episode，但两者并不是同一种内部对象；
-   `proactive.py` 直接调用 `core.py` 的 `run_task()` 处理 Review Job；
-   Rule Engine 尚未处于 Event 与 Agent Core 之间；
-   `core.py` 的任务是预定义查询任务，不是由 Agent Planner
    动态规划出来的任务。

------------------------------------------------------------------------

# 4. 逐模块审计

# 4.1 Data Schema 与 Signal Window

**相关文件：** `agent/schema.py`

### 已实现

-   `MonitoringProfile`；
-   `SignalWindow`；
-   时间戳时区校验和 UTC 规范化；
-   固定窗口长度与 stride 计算；
-   单导联数组检查；
-   样本数组复制并设为只读；
-   `window_id` 与 `fingerprint`；
-   `identity`、`source_spans`、`grid_anchor`、`preceding_gap` 等 IRIDIA
    扩展信息。

### 需要完善

1.  `SignalWindow.identity` 和 `source_spans` 是普通可变 Dictionary /
    Tuple 内容，虽然 Dataclass
    frozen，但嵌套对象仍可被修改。需要冻结或在构造时深拷贝。
2.  `source_spans`
    当前没有完整字段级校验，不能保证每个来源区间与窗口样本范围一致。
3.  `MonitoringProfile` 还没有独立的 profile ID、版本、创建来源和配置
    Hash。
4.  当前 `SignalWindow`
    主要是输入信号对象，不应继续承载所有处理结果、Evidence、患者状态字段。
5.  `stream_id` 与 `monitoring_context_id` 在不同模块中交替使用，需要在
    Canonical Schema 中明确二者关系。

### 处理建议

保留 `SignalWindow`，不立即改变现有构造方式。先补充：

-   `MonitoringProfileRef`；
-   `SourceSpan`；
-   `SignalWindowIdentity`；
-   Profile Hash / Version；
-   SourceSpan 的边界校验。

兼容旧 JSON 数据，避免一次性破坏现有 SQLite 数据库。

**优先级：P1。**

------------------------------------------------------------------------

# 4.2 数据接入与 IRIDIA Adapter

**相关文件：** `agent/data.py`、`agent/iridia.py`

### 已实现

WFDB：

-   单段 WFDB 记录；
-   默认第一导联或指定导联；
-   按窗口和步长读取；
-   通过采样点 Checkpoint 恢复。

JSONL：

-   逐行读取完整窗口；
-   Follow 模式等待不完整尾行；
-   记录字节偏移；
-   检查文件替换和截断。

IRIDIA：

-   官方 Metadata CSV 解析；
-   HDF5 文件索引和长度校验；
-   文件 SHA-256；
-   双通道数据选择；
-   30 秒校准段处理；
-   10 秒窗口、5 秒步长；
-   跨 HDF5 文件窗口；
-   SourceSpan；
-   Gap 与尾部未分析区间；
-   可见样本水位；
-   基于 Manifest 和采样点的恢复。

### 需要完善

1.  WFDB Adapter 没有像 IRIDIA Manifest
    一样建立完整源文件内容校验；当前记录绑定主要依赖路径、录制元数据和配置。
2.  JSONL 的运行协议假设文件严格追加，仍需要明确文件轮转、进程重启、同
    inode 覆写等边界。
3.  IRIDIA Manifest 在审计阶段计算文件
    Hash，正式读取期间还需要防止文件在 Manifest 建立后被替换或修改。
4.  当前 IRIDIA 的测试使用合成
    HDF5，真实文件字段和记录例外仍需要单独审计。
5.  当前 Adapter 主要是本地文件回放，不是设备连接层；不能把 JSONL Follow
    等同于完整设备接入。
6.  `iridia_reference.py`
    只做标注区间映射，还需要单独核对参考终止索引的闭开区间语义。

### 处理建议

不重写 Adapter。把公共接口抽象为：

``` python
class ECGSourceAdapter:
    def iter_windows(self, cursor, visible_until=None):
        ...

    def source_manifest(self):
        ...

    def validate_resume(self, checkpoint):
        ...
```

WFDB、JSONL、IRIDIA 各自实现
Adapter。源文件完整性、记录身份和窗口来源信息统一进入 Manifest /
Provenance。

**优先级：P1。**

------------------------------------------------------------------------

# 4.3 ECG Processing Pipeline

**相关文件：** `agent/encoder.py`

### 当前实现

`encoder.py` 使用：

-   SciPy Butterworth 三阶 5--20 Hz 带通；
-   `sosfiltfilt` 零相位滤波；
-   绝对值 QRS 响应；
-   中位数与 MAD 类噪声估计；
-   `find_peaks` 候选峰检测；
-   最小峰间距和峰值阈值；
-   至少三个峰后计算 RR 与 HR；
-   对平坦、非有限、过幅、单位不支持和峰值不足情况弃权。

当前分析器版本为：

``` python
ANALYZER_VERSION = "qrs-bandpass-1"
```

### 重要判断

当前代码**没有使用 ECGFounder 的单导联预处理代码，也没有集成 ECGFounder
模型推理**。

它是一个自定义的基础 QRS 测量实现。它可以作为工程
baseline，但不能据此认定已经复现 ECGFounder 预处理，更不能认定已经具备
AF 检测能力。

AF 检测当前通过 `af-replay` 导入外部节律模型产生的
`RhythmObservation`。因此，ECG 处理与 AF 模型推理是两条不同的路径。

### 需要完善

  子模块                 当前状态             需要补充
  ---------------------- -------------------- ------------------------------
  Signal Preprocessing   自定义带通           对照 ECGFounder 单导联实现
  R Peak Detection       简单峰值检测         与参考 R 峰标注评估
  HR / RR                基于检测峰计算       误差、异常 RR 和质量分层评估
  Signal Quality         基础弃权规则         噪声、伪差、饱和、导联脱落
  AF Rhythm Inference    外部 JSONL 导入      明确模型 Adapter 和推理版本
  HRV                    未形成独立指标模块   后续在 RR 质量稳定后加入
  Morphology             未实现               V1 暂不要求

### 推荐的实现策略

不要直接删除当前 `encoder.py`。

建议建立两个可切换实现：

-   `QRSBaselineProcessor`：保留当前 SciPy 实现；
-   `ECGFounderPreprocessor`：按照选定 ECGFounder
    版本、单导联配置和模型输入要求实现 Adapter。

两者使用相同的输入窗口与统一输出 Schema，在真实数据上比较：

-   R 峰 Sensitivity / PPV；
-   R 峰定位误差；
-   HR MAE / RMSE；
-   有效信号覆盖率；
-   低质量弃权率；
-   不同噪声条件下的性能。

在 ECGFounder 的具体
Commit、权重、采样率、单位、归一化和张量布局未锁定前，不应把它标记为已集成。

另外，`sosfiltfilt`
使用整个窗口的前后样本，因此当前处理应被理解为有界窗口分析，而非零延迟的逐样本实时分析。系统应记录窗口结束、处理完成和结果可用时间。

**优先级：P1；算法性能验证在真实数据实验前必须完成。**

------------------------------------------------------------------------

# 4.4 Patient State Schema 与 Health State Tracker

**相关文件：** `agent/patient_state.py`、`agent/projection_store.py`

### 已实现

`monitoring_state()` 已生成包含以下内容的状态：

-   `current_signal_state`；
-   `current_physiological_state`；
-   `short_term_state`；
-   `medium_term_state`；
-   `long_term_state`；
-   `trend`；
-   `event_summary`；
-   `alert_summary`；
-   `data_coverage`；
-   `unresolved_items`；
-   `source_refs`。

同时支持：

-   Event Time；
-   Availability Time；
-   Evidence Watermark；
-   最近有效 HR/RR；
-   测量新鲜度；
-   数据覆盖率；
-   AF Episode Version References；
-   Recorded Snapshot；
-   Reconstructed As-of State。

### 主要问题 A：Patient State 尚不是严格领域 Schema

当前状态由 Dictionary 动态构建，只有部分结构在 SQL 层受到约束。

需要补充：

-   `PatientStateSnapshot`；
-   `CurrentSignalState`；
-   `CurrentPhysiologicalState`；
-   `TemporalSummary`；
-   `TrendSummary`；
-   `EventSummary`；
-   `AlertSummary`；
-   `DataCoverageSummary`；
-   `UnresolvedItem`；
-   `SourceReferences`。

每个字段都应定义类型、单位、允许空值、时间语义和版本。

### 主要问题 B：Tracker 计算和 Repository 编排混在一起

`patient_state.py` 同时包含：

-   时间区间计算；
-   HR/RR 统计；
-   Baseline；
-   State Snapshot 构造；
-   Evidence 查询；
-   Pending Job 处理；
-   Repository Commit；
-   Projection Failure Retry。

建议拆成：

1.  `state_projector.py`：只负责由 Evidence 计算状态；
2.  `health_state_tracker.py`：负责触发、调度和协调状态更新；
3.  `state_repository.py`：负责 Snapshot、Version、Checkpoint 和事务。

### 主要问题 C：重叠窗口统计语义不一致

当前代码存在两套统计方法：

-   `StateStore.summary()`：利用窗口累计的 `hr_count` / `hr_sum` 计算；
-   `patient_state.measurement_summary()`：通过时间区间并集分配有效贡献时间。

对于 IRIDIA 的 10 秒窗口、5 秒步长，窗口有 50%
重叠。逐窗口累计统计与区间去重统计不等价。

这会导致不同查询入口中的 HR 汇总口径不一致。

**修复要求：** 建立唯一的 `TemporalMeasurementAggregator`，所有
Snapshot、趋势和窗口摘要共享同一套区间去重与时间加权语义，并增加重叠窗口测试。

### 处理建议

保留目前 Patient State 字段组织和 ProjectionRepository 的版本机制，先补
Schema 和统一统计器，再拆分计算与编排。

**优先级：P0（统计语义统一）；P1（严格 Schema 与模块拆分）。**

------------------------------------------------------------------------

# 4.5 State Repository

**相关文件：**
`agent/state.py`、`agent/projection_store.py`、`agent/af_store.py`

### 已实现

-   SQLite；
-   WAL；
-   Foreign Keys；
-   Transaction；
-   `BEGIN IMMEDIATE` 写事务；
-   Stream / Record Binding；
-   Window Checkpoint；
-   Replay Manifest；
-   Evidence Object；
-   State Update Job；
-   Snapshot Version；
-   State Head；
-   Projection Checkpoint；
-   Snapshot Evidence Link；
-   State Components；
-   Reconstructed States；
-   Transactional Outbox；
-   Backup 与 Integrity Check；
-   Evidence Revision；
-   Optimistic Version Conflict。

这是当前项目最值得保留的工程基础之一。

### 需要完善

1.  当前 `state_repository_schema` 只有版本字段初始化，没有完整的数据库
    Migration Runner。
2.  `StateStore.__init__()` 直接执行多组
    `CREATE TABLE IF NOT EXISTS`。这可以创建新表，但不能替代已有表的结构迁移。
3.  StateStore 同时引入普通 Event DDL、Projection DDL 和 AF
    DDL，初始化层耦合较强。
4.  Evidence Object、Event Version、Snapshot 的 Schema Version
    需要有兼容和迁移策略。
5.  需要明确并发写入模型。目前 SQLite
    单连接与事务适合当前本地研究原型，但不能默认具备多 Worker
    分布式写入能力。
6.  需要补进程强杀、数据库升级、旧库恢复、源文件替换和多写入者冲突测试。

### 处理建议

先保留 SQLite，不因 Agent 功能增加就立即迁移 PostgreSQL。

增加：

-   `schema_migrations`；
-   版本化 SQL Migration；
-   Repository Protocol；
-   事务边界；
-   数据库升级测试；
-   备份恢复测试。

新模块只通过 Repository 接口读写，不直接拼 SQL 或自行打开数据库连接。

**优先级：P0。**

------------------------------------------------------------------------

# 4.6 Event Detection、Event Aggregator 与 Event Lifecycle

**相关文件：**
`agent/proactive.py`、`agent/af_detection.py`、`agent/af_aggregation.py`、`agent/af_lifecycle.py`、`agent/af_store.py`

### 当前实际存在两套事件路径

#### 路径 A：普通监测事件

在 `proactive.py` 中：

-   `signal_unusable`；
-   `experimental_low_hr`；
-   `experimental_high_hr`；
-   `stream_gap`。

它通过 `_condition()` 判断当前窗口状态，通过 `_update_events()`
更新事件状态，通过 `_save()` 写入事件历史、Alert 和 Review Job。

#### 路径 B：AF Episode

在 AF 专项模块中：

-   `RhythmObservation`；
-   `AF Assessment`；
-   `AF Candidate`；
-   Support Interval；
-   Activation；
-   Termination；
-   Interrupted；
-   Censored；
-   Merge / Split；
-   Reopen / Retraction；
-   Episode Version。

AF
路径的事件聚合和生命周期比普通监测事件更复杂，也更接近我们此前设计的事件证据模型。

### 主要架构问题

两套路径有不同的：

-   数据结构；
-   ID 规则；
-   状态名称；
-   Version 方式；
-   存储表；
-   查询入口；
-   事件历史记录方式。

Patient State 通过不同查询分别获取普通事件和 AF Episode。

这并不意味着必须把两套算法合并。真正需要统一的是它们向下游提供的事件契约。

### 推荐统一的 Event Contract

``` python
class EventEpisode:
    event_id: str
    event_type: str

    patient_id: str
    monitoring_context_id: str

    event_time_start: str
    event_time_end: str | None
    availability_time: str

    status: str
    event_version: int

    evidence_refs: list[str]
    source_window_refs: list[str]

    boundary_semantics: str
    confidence_assessment: dict | None

    detector_id: str
    detector_version: str

    provenance: dict
```

具体 AF 的
`support_intervals`、`termination_assessment`、`candidate_ids`、`merge/split`
信息仍然放在 AF 专项 Payload 中。

普通信号质量事件也可以使用同一个外层 Event Contract，但拥有自己的 Event
Policy。

### 重构建议

-   保留 `af_detection.py`；
-   保留 `af_aggregation.py`；
-   保留 `af_lifecycle.py`；
-   保留 AF 专项 Repository；
-   新增统一 Event DTO / Event Query Interface；
-   将 `proactive.py` 中的普通事件逻辑拆成独立 Detector 和 Lifecycle
    Service；
-   让 Rule Engine 只消费统一 Event Contract，不依赖 AF 数据表细节。

**不建议立即把所有事件数据迁移到一张数据库表。先统一接口和读取模型，待测试稳定后再决定是否统一物理存储。**

**优先级：P0。**

------------------------------------------------------------------------

# 4.7 AF Detection / Aggregation / Lifecycle 的专项问题

**相关文件：**
`agent/af_detection.py`、`agent/af_aggregation.py`、`agent/af_lifecycle.py`、`agent/af_store.py`

### 已实现的机制

-   外部模型结果以 JSONL 导入；
-   Observation 有 Producer / Version；
-   同一窗口观察结果支持 Supersedes；
-   Profile 参数冻结；
-   标签和 Score 两种模式；
-   Quality Gate；
-   Indeterminate / Failed / Not Evaluable；
-   Episode Support Interval 并集；
-   Activation / Termination；
-   Stability Watermark；
-   Merge / Split Reconciliation；
-   Event Version；
-   Lifecycle Transition；
-   Late Evidence Revision。

这些设计应当保留。

### 需要完善的问题 A：Label Mode 的 Producer 适用范围

当前 `AFProfile` 的 Score Mode 要求指定 Producer 和 Version；Label Mode
则会收集当前窗口所有有效 Producer 的标签。

这意味着 Label Mode 没有通过 Profile 显式限定允许参与判断的 Producer /
Version。

建议补充：

-   `allowed_producers`；
-   `allowed_producer_versions`；
-   主模型 / 辅助模型角色；
-   多 Producer 冲突策略；
-   Producer 优先级；
-   Observation Schema Version。

避免无关模型或版本的结果直接参与 AF Assessment。

### 需要完善的问题 B：AF Replay 不是增量式长程处理

`replay_af()` 每次都会查询当前 Watermark 之前的全部 Windows，重新构造
Assessment 列表，再运行 Aggregator 和 Reconcile。

虽然已有 Assessment ID 和 Episode Version 的幂等 /
版本机制，但计算过程仍然会重复扫描历史窗口。

对于不断增长的长期记录，重复全量扫描会带来逐渐增加的运行成本。

建议后续引入：

-   `af_processing_checkpoints`；
-   `last_processed_window_id`；
-   `last_processed_change_seq`；
-   当前 Open Candidate / Episode State；
-   Watermark；
-   Late Evidence 影响范围；
-   需要重新聚合的时间区间。

正常新窗口只增量处理；迟到证据只重算受影响区间及其相邻边界。

### 需要完善的问题 C：AF 模型评估与 Episode 评估分离

目前 AF 测试重点是生命周期、聚合、修订和数据冲突行为，不是 AF
分类模型的临床性能。

必须分别评估：

1.  Window-level Rhythm Classification；
2.  Event-level Episode Detection；
3.  Episode Onset / Offset Delay；
4.  AF Burden Error；
5.  Data Quality Stratified Performance。

### 处理建议

AF 专项算法不重写。优先完善 Producer
Contract、增量处理、版本追溯和真实参考标注评估。

**优先级：P1。**

------------------------------------------------------------------------

# 4.8 Rule Engine

**当前状态：没有独立 Rule Engine 实现。**

`proactive.py::_condition()` 只是固定阈值判断，不能替代已设计的通用 Rule
Engine。

当前缺失：

  Rule Engine 子模块          当前代码状态
  --------------------------- -----------------------------------------
  Rule Definition             无
  Rule Set / Rule Profile     无通用规则集
  Rule Registry               无
  Trigger Adapter             无
  Context Resolver            无
  Condition AST               无
  Tri-state Evaluator         无
  Temporal Evaluator          部分逻辑散落在 AF Lifecycle / Proactive
  Evidence Eligibility Gate   有局部逻辑，没有统一规则门控
  Conflict Resolver           无
  Deduplication / Cooldown    有局部去重，不是 Rule Trigger 管理
  Trigger Lifecycle           无独立对象
  ActionProposal Builder      无
  AlertRequest Builder        无

### 推荐新建模块

``` text
agent/rules/
    __init__.py
    schema.py
    registry.py
    profile.py
    trigger_adapter.py
    context.py
    evidence_gate.py
    condition.py
    temporal.py
    evaluator.py
    conflict.py
    trigger_store.py
    proposal.py
    service.py
```

### 实施边界

Rule Engine：

-   消费已提交的 Patient State / Event Version；
-   读取对应 Evidence；
-   进行确定性规则评估；
-   输出 RuleEvaluation；
-   管理 Trigger；
-   产生 ActionProposal；
-   必要时产生 AlertRequest；
-   不直接执行工具。

V1 不应让 LLM 成为普通规则执行的必经路径。

**优先级：P1，前置条件是 P0 的 Event Contract 和 State Repository
接口稳定。**

------------------------------------------------------------------------

# 4.9 Alert Lifecycle

**当前状态：只有简单内部 Alert 记录，不具备独立 Alert Lifecycle。**

普通事件路径中的 `alerts` 表以 `event_id`
作为主键，当前记录内容主要包括：

-   channel；
-   created_at；
-   observed_until；
-   window_id。

它与 Event 强绑定，无法完整表达一个独立 Alert 的生命周期。

缺少：

-   Alert ID；
-   Alert Version；
-   Alert Type；
-   Severity；
-   Evidence References；
-   Trigger References；
-   Acknowledge；
-   Resolve；
-   Dismiss；
-   Retract；
-   Escalation；
-   Human Review；
-   Delivery Status；
-   Notification Adapter；
-   Alert Idempotency。

### 推荐

新增独立的：

-   `AlertRequest`；
-   `AlertRecord`；
-   `AlertLifecycle`；
-   `AlertRepository`；
-   `NotificationAdapter`。

V1 的 Delivery Mode 固定为 `internal_only` 或 `simulated`。

Event Closed 不自动 Resolve Alert；Event Retracted 也不直接删除历史
Alert。

**优先级：P1，与 Rule Engine 一起实施。**

------------------------------------------------------------------------

# 4.10 Agent Core

**相关文件：** `agent/core.py`

### 当前已有能力

-   `Task`；
-   `ToolResult`；
-   `Tool`；
-   静态 `TOOLS`；
-   静态 `TASK_PROFILES`；
-   `verify()`；
-   `run_task()`；
-   查询结果保存到 `runs`。

这些功能有用，但当前定位是固定查询执行器。

### 为什么它还不是通用 Agent

当前：

``` python
TASK_PROFILES = {
    "latest": ("get_latest_window",),
    "trend": ("get_hr_trend",),
    "events": ("get_recent_events",),
    "event": ("get_event_evidence",),
    "state": ("get_patient_state",),
    "af-events": ("get_af_events",),
}
```

任务意图和工具顺序在代码中预先固定。

`run_task()` 按照映射执行工具，再调用 `verify()` 检查结果。

它没有根据工具返回的证据动态决定下一步动作，也没有任务拆分、依赖管理和失败重规划。

### 缺失模块

  Agent Core 模块              当前状态
  ---------------------------- --------------------------
  Task Schema                  只有查询 Task
  Planner                      无
  Plan Schema                  无
  Tool Registry                静态字典
  Executor                     由 `run_task()` 直接执行
  Evidence Aggregator          无独立模块
  Verifier                     有简单来源检查
  Replanner                    无
  Task Lifecycle               无
  Approval / Permission Gate   无完整机制

### 现有代码如何保留

`core.py` 中的六个查询工具有继续使用价值：

-   `get_latest_window`；
-   `get_hr_trend`；
-   `get_recent_events`；
-   `get_event_evidence`；
-   `get_patient_state`；
-   `get_af_events`。

建议将它们作为只读 Tool 的初始集合。

后续 Planner 决定使用哪个工具、何时使用、是否需要补充查询；Executor
负责实际调用；Verifier 负责检查任务目标和证据完整性。

**优先级：P2（在 Rule Engine 输出 ActionProposal 后开始实现）。**

------------------------------------------------------------------------

# 5. 需要优先修正的具体问题

以下问题不是泛泛的架构建议，而是从当前实现中识别出的具体工作项。

  ------------------------------------------------------------------------------------------------------------------------------------------
  ID             问题                     代码位置                                           影响                             优先级
  -------------- ------------------------ -------------------------------------------------- -------------------------------- --------------
  A01            重叠窗口下两条 HR        `state.py`、`patient_state.py`                     趋势和状态摘要不一致             P0
                 汇总路径统计口径不同                                                                                         

  A02            普通事件与 AF Episode    `proactive.py`、`af_store.py`                      Rule Engine 无法统一消费         P0
                 没有统一 Event Contract                                                                                      

  A03            `proactive.py`           `proactive.py`                                     后续修改互相影响                 P0
                 混合多层职责                                                                                                 

  A04            Repository 缺少正式      `state.py`、`projection_store.py`、`af_store.py`   版本升级风险                     P0
                 Migration Runner                                                                                             

  A05            Patient State 由动态     `patient_state.py`                                 Schema 演进和校验困难            P1
                 Dictionary 构造                                                                                              

  A06            State Projector          `patient_state.py`                                 难以独立测试与扩展               P1
                 与投影编排混合                                                                                               

  A07            AF Label Mode 没有显式   `af_detection.py`                                  模型来源适用性不够明确           P1
                 Producer Allowlist                                                                                           

  A08            AF Replay                `af_store.py`                                      长程计算成本增长                 P1
                 重复扫描全部历史窗口                                                                                         

  A09            自定义 QRS 处理尚未对照  `encoder.py`                                       不符合预定预处理路线，性能未知   P1
                 ECGFounder                                                                                                   

  A10            WFDB 源记录没有与 IRIDIA `data.py`                                          源文件变化后的恢复可信度不足     P1
                 同等级的内容 Manifest                                                                                        

  A11            Alert 与 Event 强绑定    `state.py`、`proactive.py`                         无法表达独立告警生命周期         P1

  A12            Task 仅描述查询参数      `core.py`                                          无法表示 Agent                   P2
                                                                                             目标、约束和完成标准             

  A13            Tool Registry 缺少参数   `core.py`                                          无法安全扩展工具调用             P2
                 Schema、权限和执行策略                                                                                       

  A14            Verifier 主要检查来源与  `core.py`                                          尚不能验证复杂任务目标           P2
                 HR/RR 一致性                                                                                                 

  A15            缺少真实 ECG             `tests/`                                           工程通过不代表算法有效           P1
                 算法评估集成测试                                                                                             
  ------------------------------------------------------------------------------------------------------------------------------------------

------------------------------------------------------------------------

# 6. 目标代码架构

## 6.1 建议的逻辑分层

``` text
Interfaces
    CLI / Replay Runner / Query API
                |
                v
Application Services
    Ingestion Service
    Health State Tracker
    Event Processing Service
    Rule Engine
    Agent Core
    Alert Lifecycle
                |
                v
Domain
    SignalWindow / Evidence
    PatientStateSnapshot
    EventEpisode
    RuleEvaluation / Trigger
    ActionProposal
    Task / Plan / ToolCall
    AlertRecord
                |
                v
Ports / Repository Interfaces
    Signal Source
    State Repository
    Event Repository
    Rule Repository
    Task Repository
    Alert Repository
    Tool Registry
                |
                v
Infrastructure
    SQLite
    WFDB Adapter
    JSONL Adapter
    IRIDIA HDF5 Adapter
    ECG Processing Adapter
    Model Adapter
```

这是逻辑职责分层，不要求第一轮就将每个目录完全迁移。

## 6.2 建议的目录结构

``` text
agent/
    domain/
        common/
            time.py
            provenance.py
            evidence.py
        monitoring/
            signal_window.py
            profile.py
            patient_state.py
        events/
            event.py
            lifecycle.py
        af/
            observation.py
            assessment.py
            aggregation.py
            lifecycle.py
        rules/
            definition.py
            evaluation.py
            trigger.py
            proposal.py
        alerts/
            alert.py
        tasks/
            task.py
            plan.py
            tool_call.py

    application/
        ingestion/
            service.py
        state/
            tracker.py
            projector.py
        events/
            service.py
        rules/
            engine.py
        alerts/
            lifecycle.py
        agent_core/
            planner.py
            executor.py
            evidence_aggregator.py
            verifier.py
            replanner.py

    infrastructure/
        adapters/
            wfdb.py
            jsonl.py
            iridia.py
        processing/
            qrs_baseline.py
            ecgfounder.py
        persistence/
            sqlite/
                database.py
                migrations/
                state_repository.py
                event_repository.py
                rule_repository.py
                task_repository.py
                alert_repository.py
        models/
            rhythm_model.py

    tools/
        registry.py
        ecg_queries.py

    interfaces/
        cli.py
```

### 迁移策略

不要求一次性完成上述目录结构。

第一轮只拆出职责最混杂的模块，并保留旧入口作为兼容层。例如：

-   `proactive.py` 暂时保留 `ProactiveEngine`，内部委托给新 Service；
-   `core.py` 暂时保留现有查询 API，底层调用新 Tool 实现；
-   `patient_state.py` 暂时保留旧函数名，内部调用新 Projector /
    Tracker。

这样可以减少对现有 CLI 和数据库的影响。

------------------------------------------------------------------------

# 7. 保留、修改、新增、暂缓清单

## 7.1 直接保留

  文件 / 模块                        原因
  ---------------------------------- -------------------------------------------------------
  `iridia.py`                        Manifest、跨文件窗口、SourceSpan 和数据水位机制有价值
  `iridia_reference.py`              Runtime / Ground Truth 隔离方向正确
  `schema.SignalWindow`              已有稳定输入对象和样本身份基础
  `projection_store.py`              Evidence、Snapshot、Outbox、As-of 基础较完整
  `af_aggregation.py`                支持区间聚合与 Merge / Split
  `af_lifecycle.py`                  支持终止证据、水位和删失语义
  `af_detection.py`                  Observation / Assessment 契约可继续扩展
  `tests/test_iridia.py`             跨文件和恢复测试有价值
  `tests/test_af_events.py`          AF Lifecycle 和 Late Evidence 测试有价值
  `tests/test_state_projection.py`   状态版本、Outbox 和恢复测试有价值

## 7.2 需要重构

  -----------------------------------------------------------------------------
  文件                                重构方向
  ----------------------------------- -----------------------------------------
  `proactive.py`                      拆分
                                      Ingestion、Detection、Lifecycle、Review
                                      Dispatch

  `patient_state.py`                  拆分 Projector、Tracker、统计服务

  `state.py`                          保留 SQLite 基础，增加 Migration 和
                                      Repository API

  `af_store.py`                       拆分 AF Application Service 与 Repository

  `core.py`                           保留只读查询工具，移除其作为 Agent
                                      Planner 的定位

  `cli.py`                            保留命令入口，转交 Application Services

  `encoder.py`                        保留 baseline，实现 ECGFounder 对照
                                      Adapter
  -----------------------------------------------------------------------------

## 7.3 必须新增

1.  Canonical Patient State Schema；
2.  Canonical Evidence Envelope / Provenance；
3.  Canonical Event Contract；
4.  独立 Event Query Interface；
5.  Schema Migration Runner；
6.  Temporal Measurement Aggregator；
7.  Rule Engine；
8.  Trigger Store / Lifecycle；
9.  ActionProposal；
10. AlertRequest / Alert Lifecycle；
11. Task Schema；
12. Plan Schema；
13. Planner；
14. Tool Registry；
15. Executor；
16. Evidence Aggregator；
17. Verifier；
18. Replanner；
19. 真实 ECG 算法 Evaluation Pipeline。

## 7.4 暂缓

-   多导联扩展；
-   多模态患者状态；
-   自动治疗或药物调整；
-   真实临床通知；
-   多患者人群风险模型；
-   分布式 Agent Worker；
-   复杂的多 Agent 协作；
-   未经验证的临床风险分层。

这些功能不是 V1 当前必须解决的问题。

------------------------------------------------------------------------

# 8. 分阶段重构实施计划

## Phase 0：建立稳定基线

**目标：** 让当前代码成为可以对照的稳定版本。

工作项：

1.  固定 Git Commit / Tag；
2.  备份当前 SQLite 数据库；
3.  固定 Python 版本和依赖；
4.  安装项目全部依赖；
5.  完整运行 `pytest -q`；
6.  保存测试结果；
7.  保存一条合成回放和一条真实数据回放的基线输出；
8.  记录现有数据库 Schema Version。

验收：

-   [ ] 完整测试可执行；
-   [ ] WFDB 回放测试通过；
-   [ ] IRIDIA HDF5 测试通过；
-   [ ] AF 测试通过；
-   [ ] State Projection 测试通过；
-   [ ] 当前数据库可以备份并恢复；
-   [ ] 代码版本、配置和数据库版本可以对应。

## Phase 1：修复基础契约和统计一致性

**目标：** 先消除会影响后续模块的基础不一致。

工作项：

1.  新增 Migration Runner；
2.  固定 `PatientStateSnapshot` Schema；
3.  固定 `EvidenceEnvelope` Schema；
4.  固定 `SourceSpan` Schema；
5.  固定 `EventEpisode` 外层 Contract；
6.  建立统一时间字段语义；
7.  实现统一 Temporal Measurement Aggregator；
8.  统一重叠窗口的 HR 汇总口径；
9.  为所有对象补 Schema Version。

验收：

-   [ ] 旧数据库可以迁移；
-   [ ] 旧查询结果在兼容范围内保持一致；
-   [ ] 10 秒窗 / 5 秒步长不会重复计算重叠时间；
-   [ ] 同一时间区间在不同查询入口获得一致的汇总；
-   [ ] Event / Evidence / Snapshot 均可追溯来源版本；
-   [ ] As-of 查询不会读取未来可用证据。

## Phase 2：拆分现有事件处理模块

**目标：** 不改变核心算法，先拆分职责和统一接口。

工作项：

1.  将 `ProactiveEngine.ingest()` 的窗口提交逻辑拆到 Ingestion Service；
2.  将 `_condition()` 拆为普通 Event Detector；
3.  将 `_update_events()` 拆为普通 Event Lifecycle；
4.  将 `_save()` 中 Alert / Review Job 写入拆出；
5.  AF 继续使用原来的 Aggregator / Lifecycle；
6.  新增 Event Adapter，将普通事件和 AF Episode 映射为 Canonical Event；
7.  Patient State 统一通过 Event Query Interface 读取；
8.  保留旧 `ProactiveEngine` 作为兼容入口。

验收：

-   [ ] 普通事件与 AF 事件均能转换成 Canonical Event；
-   [ ] 原 AF Episode Version 和 Merge / Split 行为不变；
-   [ ] 原普通事件的恢复、打断和去重行为不变；
-   [ ] Event ID、Evidence Ref、Version 可追溯；
-   [ ] Patient State 不需要知道 AF 内部数据库结构；
-   [ ] 现有 CLI 与测试不因拆分而失效。

## Phase 3：完善 ECG Processing Pipeline

**目标：** 固定单导联 ECG 处理路线，并用参考数据验证。

工作项：

1.  冻结当前 `qrs-bandpass-1` baseline；
2.  审核选定 ECGFounder 版本的单导联预处理代码；
3.  固定采样率、单位、滤波、归一化、输入长度和张量布局；
4.  实现 ECGFounder Adapter；
5.  统一 QualityAssessment / Measurement Output；
6.  建立 R 峰和 HR 的参考标注评估；
7.  将节律模型推理与 ECG 预处理分离；
8.  保留外部 RhythmObservation 导入接口。

验收：

-   [ ] 当前 baseline 可以复现；
-   [ ] ECGFounder 预处理版本可追溯；
-   [ ] 相同输入、相同版本得到可复现输出；
-   [ ] R 峰、HR、RR 指标有真实参考数据结果；
-   [ ] 不可用窗口不会产生确定性生理结论；
-   [ ] 处理可用时间与窗口事件时间分离记录。

## Phase 4：实现 Rule Engine

**目标：** 让 Event / Patient State 变化可以产生确定性 Trigger 和
ActionProposal。

实施顺序：

1.  Rule Definition / Rule Set；
2.  Rule Registry；
3.  Trigger Adapter；
4.  Context Resolver；
5.  Evidence Eligibility Gate；
6.  Typed Condition AST；
7.  Tri-state Evaluator；
8.  Temporal Evaluator；
9.  RuleEvaluation；
10. Trigger Deduplication / Lifecycle；
11. Conflict Resolver；
12. ActionProposal；
13. AlertRequest；
14. Repository / Outbox；
15. As-of Re-evaluation；
16. Rule Evaluation Harness。

第一批规则只验证机制：

-   AF Episode Activated；
-   AF Episode Interrupted；
-   AF Episode Reopened；
-   AF Episode Retracted；
-   StreamGap；
-   Repeated Unusable Signal；
-   AF Recurrence（参数经过验证后启用）。

不在 V1 直接启用未经验证的临床风险分层和治疗动作。

验收：

-   [ ] 规则配置有版本；
-   [ ] True / False / Unknown 语义正确；
-   [ ] 缺失和低质量不等于阴性；
-   [ ] Trigger 不重复；
-   [ ] Late Evidence 可以重评；
-   [ ] Trigger Retraction 保留历史；
-   [ ] ActionProposal 能被 Planner 幂等接收；
-   [ ] V1 不发送真实通知；
-   [ ] Rule Engine 不直接调用工具。

## Phase 5：实现 Agent Core

**目标：** 从固定查询执行器升级为可规划、多步骤、可验证的 Agent。

实施顺序：

1.  Task Schema；
2.  Task Lifecycle；
3.  Plan Schema；
4.  Planner；
5.  Tool Registry；
6.  Executor；
7.  Evidence Aggregator；
8.  Verifier；
9.  Replanner；
10. Task Repository；
11. 与 Rule Engine ActionProposal 联调。

初始工具继续复用现有查询能力：

-   获取最新 ECG Window；
-   查询 HR Trend；
-   查询普通事件；
-   查询 AF Episode；
-   查询单个事件证据；
-   查询 Patient State。

先完成确定性 Planner / Workflow，再考虑引入 LLM 参与复杂任务规划。

验收：

-   [ ] ActionProposal 可以转换为 AgentTask；
-   [ ] Planner 可以拆分多步骤任务；
-   [ ] 每一步工具调用有输入 / 输出 Schema；
-   [ ] Tool Call 有权限、范围和超时约束；
-   [ ] Executor 记录调用与失败；
-   [ ] Evidence Aggregator 保留来源；
-   [ ] Verifier 检查任务完成条件；
-   [ ] 证据不足时 Replanner 可以追加步骤；
-   [ ] 任务失败不会伪装成完成；
-   [ ] 同一任务重试不会产生重复副作用。

## Phase 6：联调与端到端回放

目标链路：

``` text
IRIDIA-AF / WFDB / JSONL
            |
            v
       SignalWindow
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
            v
       Health State Tracker
            |
            v
      PatientStateSnapshot
            |
            v
          Rule Engine
            |
            v
     ActionProposal / AlertRequest
            |
            v
          Planner
            |
            v
       Tool Registry
            |
            v
          Executor
            |
            v
     Evidence Aggregator
            |
            v
          Verifier
            |
       +----+----+
       |         |
       v         v
   Completed   Replanner
```

验收：

-   [ ] 单条真实记录可完成全流程回放；
-   [ ] 重启后可从 Checkpoint 恢复；
-   [ ] 重叠窗口和跨文件窗口正确；
-   [ ] Gap / Missing / Unusable 正确处理；
-   [ ] AF Episode 可追溯到原始 Window 和 Observation；
-   [ ] RuleEvaluation 可追溯到 State / Event Version；
-   [ ] Agent Task 可追溯到 ActionProposal；
-   [ ] 工具调用和最终结论可追溯到 Evidence；
-   [ ] Replay 可重复；
-   [ ] Ground Truth 不进入 Runtime；
-   [ ] 实验结果与 Code Commit / Config Version 对应。

------------------------------------------------------------------------

# 9. P0 / P1 / P2 任务总表

  --------------------------------------------------------------------------------
  优先级            任务                     依赖               预期产出
  ----------------- ------------------------ ------------------ ------------------
  P0                固定运行环境和测试基线   无                 可复现的基线报告

  P0                增加 SQLite Migration    基线               可升级的数据库
                    Runner                                      Schema

  P0                统一重叠窗口 HR 统计语义 无                 Temporal
                                                                Aggregator 与测试

  P0                定义 Canonical Event     State / AF 现状    Event DTO 与
                    Contract                                    Adapter

  P0                拆分 `proactive.py` 职责 Event Contract     Ingestion /
                                                                Detector /
                                                                Lifecycle /
                                                                Dispatcher

  P1                Patient State 严格       Migration          Typed Snapshot
                    Schema                                      

  P1                拆分 State Projector /   Patient State      独立计算和编排层
                    Tracker                  Schema             

  P1                Evidence / SourceSpan    Migration          Evidence Schema
                    统一契约                                    

  P1                AF Producer Policy       AF Detection       Producer Allowlist
                                                                / Conflict Policy

  P1                AF Replay 增量处理       AF Repository      Checkpoint / Late
                                                                Evidence
                                                                Reconciliation

  P1                ECGFounder 单导联        数据和算法评估集   可复现预处理实现
                    Adapter                                     

  P1                独立 Alert Lifecycle     Event Contract     AlertRecord /
                                                                Version /
                                                                Lifecycle

  P1                Rule Engine              Event / State      RuleEvaluation /
                                             Contract           Trigger / Proposal

  P2                Task Schema              ActionProposal     AgentTask

  P2                Planner                  Task Schema        Plan / Step

  P2                Tool Registry / Executor Plan / Tool        可控工具执行
                                             Contracts          

  P2                Evidence Aggregator /    Executor           任务证据闭环
                    Verifier                                    

  P2                Replanner                Verifier           动态任务调整

  P2                LLM Judge Gate           Rule Engine /      复杂情况辅助复核
                                             Evidence           
  --------------------------------------------------------------------------------

**说明：** P0 表示在大量新增模块之前应先解决的基础问题；P1 表示 V1
主体功能实现阶段；P2 表示 Agent Core
的高级任务执行阶段。该排序是工程依赖排序，不代表临床重要性排序。

------------------------------------------------------------------------

# 10. 推荐的第一轮具体开发任务

不建议现在直接开始 Planner，也不建议同时改动所有文件。

第一轮只做以下四项：

## Task 1：统一 HR / RR 时间统计语义

修改范围：

-   `agent/state.py`；
-   `agent/patient_state.py`；
-   新增 `agent/temporal_aggregation.py`；
-   `tests/test_state_projection.py`；
-   `tests/test_monitoring.py`。

交付：

-   一套统一的时间区间并集算法；
-   一套重叠窗口加权规则；
-   非重叠与重叠窗口的手算测试；
-   10 秒窗、5 秒步长的回归测试。

## Task 2：建立 Canonical Event Contract

修改范围：

-   新增 `agent/events/schema.py`；
-   新增 `agent/events/adapters.py`；
-   修改 `agent/patient_state.py` 的 Event Query 入口；
-   为普通 Event 和 AF Episode 分别增加 Adapter；
-   新增 `tests/test_event_contract.py`。

交付：

-   普通事件和 AF Episode 都可以转换为统一 Event DTO；
-   保留原有 AF 内部字段；
-   不强制合并两套物理数据库表；
-   下游可以通过统一接口读取事件。

## Task 3：拆分 `proactive.py`

修改范围：

-   新增 `agent/ingestion/service.py`；
-   新增 `agent/events/detection.py`；
-   新增 `agent/events/lifecycle.py`；
-   新增 `agent/reviews/dispatcher.py`；
-   旧 `proactive.py` 保留兼容 Facade。

交付：

-   Window Ingestion 不直接决定临床规则；
-   Detector 不直接写 Alert；
-   Event Lifecycle 不直接调用 Agent Task；
-   Review Dispatcher 只处理已提交的 Review / Proposal；
-   原有测试行为保持不变。

## Task 4：加入数据库 Migration

修改范围：

-   新增 `agent/persistence/migrations/`；
-   修改 `StateStore` 初始化流程；
-   增加旧库迁移测试。

交付：

-   数据库 Schema 有明确版本；
-   新版本按顺序升级；
-   迁移失败可以回滚；
-   已有数据库不因新增表或字段而丢失数据。

------------------------------------------------------------------------

# 11. 需要补充的测试与实验

## 11.1 工程测试

-   [ ] 全部测试在项目声明的 Python 版本下运行；
-   [ ] WFDB 实际读写；
-   [ ] IRIDIA 跨文件和跨 Gap；
-   [ ] JSONL 不完整尾行；
-   [ ] Checkpoint 恢复；
-   [ ] 相同窗口重复投递；
-   [ ] 冲突窗口；
-   [ ] 进程强制退出；
-   [ ] 数据库升级；
-   [ ] 备份恢复；
-   [ ] Outbox 重复投递；
-   [ ] 并发写入冲突；
-   [ ] Late Evidence；
-   [ ] Event Merge / Split；
-   [ ] As-of 查询；
-   [ ] Replay Determinism。

## 11.2 ECG 算法评估

当前测试中的波形主要是合成周期性脉冲，不能替代真实 ECG 算法评估。

至少需要：

-   R Peak Sensitivity；
-   R Peak Positive Predictive Value；
-   R Peak Localization Error；
-   HR MAE；
-   HR RMSE；
-   RR Error；
-   Signal Quality Coverage；
-   Unusable / Abstention Rate；
-   噪声分层结果。

## 11.3 AF Event 评估

至少需要：

-   Event Sensitivity；
-   Event Precision；
-   Event F1；
-   False Episodes per Recording Hour；
-   Onset Delay；
-   Termination Delay；
-   Episode Duration Error；
-   AF Burden Error；
-   Quality-stratified Performance；
-   Gap / Missing / Censored 场景表现。

## 11.4 Agent 评估

Agent Core 完成后再增加：

-   Task Success Rate；
-   Planner Step Efficiency；
-   Tool Call Accuracy；
-   Evidence Completeness；
-   Verifier Error Rate；
-   Unsupported Conclusion Rate；
-   Replanning Success Rate；
-   Duplicate Action Rate；
-   Task Latency；
-   Cost per Task。

------------------------------------------------------------------------

# 12. 当前设计与代码的边界

以下内容需要特别明确，避免把当前代码能力描述得过高。

  项目              当前真实情况
  ----------------- ---------------------------------------------------
  长程监测          有本地文件回放和追加 JSONL Follow 原型
  实时设备连接      未实现完整设备协议与连接管理
  单导联 ECG 处理   有自定义 QRS / HR / RR baseline
  ECGFounder        当前压缩包中未集成
  AF 检测           通过外部 RhythmObservation 导入，不是内置 AF 模型
  AF Episode 管理   有专项聚合、生命周期和版本处理
  Patient State     有状态投影，但还不是严格统一的领域 Schema
  Rule Engine       未实现
  Alert Lifecycle   只有简单内部 Alert 记录
  Planner           未实现
  Executor          有固定查询工具执行，不是通用 Agent Executor
  Verifier          有基础来源和数值一致性检查
  Replanner         未实现
  LLM Judge Gate    未实现
  临床风险预测      未实现完整的临床预测模型
  治疗建议          未实现临床验证与授权流程
  真实告警投递      未实现，当前是内部研究记录

------------------------------------------------------------------------

# 13. 最终结论

当前 ECG_Agent 不需要推倒重来。

真正应该做的是把已经存在的工程基础升级为具有明确领域边界和标准接口的系统。

**建议保留的核心资产：**

1.  `SignalWindow` 与时间 / 样本索引设计；
2.  IRIDIA HDF5 Manifest、SourceSpan 和跨文件切窗；
3.  SQLite State Repository；
4.  Evidence Object、Snapshot Version、Outbox 和 As-of Query；
5.  AF Window Assessment；
6.  AF Support Aggregation；
7.  AF Lifecycle；
8.  Late Evidence、Merge / Split 和 Episode Version；
9.  现有查询工具与合成回放测试。

**必须优先重构的部分：**

1.  统一重叠窗口的统计语义；
2.  统一普通事件与 AF Episode 的 Event Contract；
3.  拆分 `proactive.py`；
4.  拆分 Patient State 计算与 Tracker 编排；
5.  为 SQLite 增加 Migration；
6.  明确 Evidence / State / Event 的类型与版本契约。

**之后再新增：**

1.  Rule Engine；
2.  Trigger Lifecycle；
3.  ActionProposal；
4.  Alert Lifecycle；
5.  Task Schema；
6.  Planner；
7.  Tool Registry；
8.  Executor；
9.  Evidence Aggregator；
10. Verifier；
11. Replanner。

整个重构的核心目标不是把项目变成一个目录很多的代码库，而是确保每个模块只负责一种明确的事情，并且通过稳定的数据契约协作。

最终应该形成：

**ECG 数据接入与处理 → Evidence → Patient State / Event → Rule Engine →
ActionProposal → Planner → Tool Execution → Evidence Aggregation →
Verification → Replanning**

这条完整的主动决策闭环。

------------------------------------------------------------------------

# 附录 A：本次代码审计的关键定位

以下位置用于后续开发时快速定位：

  --------------------------------------------------------------------------------------------------------------------------
  文件                          关键位置                                                             内容
  ----------------------------- -------------------------------------------------------------------- -----------------------
  `agent/schema.py`             `MonitoringProfile`、`SignalWindow`                                  输入契约与窗口身份

  `agent/data.py`               `replay_wfdb()`、`journal_windows()`                                 数据接入

  `agent/iridia.py`             `Manifest`、`manifest()`、`windows()`                                IRIDIA 适配

  `agent/encoder.py`            `analyze()`                                                          当前 ECG baseline

  `agent/proactive.py`          `ingest()`、`_condition()`、`_update_events()`、`_save()`            混合职责的核心位置

  `agent/state.py`              `DDL`、`StateStore`、`summary()`、`save_event()`                     SQLite 和旧事件路径

  `agent/projection_store.py`   `ProjectionRepository.append()`、`commit()`                          Evidence / Snapshot /
                                                                                                     Outbox

  `agent/patient_state.py`      `monitoring_state()`、`project_pending()`                            State 计算和投影编排

  `agent/af_detection.py`       `AFProfile`、`RhythmObservation`、`assess()`                         AF 观察和 Assessment

  `agent/af_aggregation.py`     `aggregate()`、`reconcile()`                                         AF Episode 聚合

  `agent/af_lifecycle.py`       `termination_assessment()`、`lifecycle()`                            AF 生命周期判断

  `agent/af_store.py`           `import_observation()`、`replay_af()`                                AF 持久化与全量回放编排

  `agent/core.py`               `Task`、`Tool`、`TOOLS`、`TASK_PROFILES`、`verify()`、`run_task()`   固定查询执行器

  `agent/cli.py`                `ingest()`、`ingest_iridia()`、`main()`                              命令入口和用例编排
  --------------------------------------------------------------------------------------------------------------------------

# 附录 B：审计限制

1.  本次依据上传的 ZIP 内容审计，没有访问 Hong
    服务器上的运行数据库和原始数据。
2.  没有修改现有代码，也没有执行数据库迁移。
3.  当前执行环境缺少 `wfdb`，完整 WFDB 测试未能运行。
4.  没有使用真实 IRIDIA-AF 完整记录进行文件级复核。
5.  没有对 ECGFounder 仓库、模型权重和预处理实现进行本轮外部代码核验。
6.  本文中的 P0 / P1 / P2 是工程实施优先级，不是临床风险等级。
7.  本次结论是代码架构审计，不构成临床有效性或医疗器械合规性评价。
