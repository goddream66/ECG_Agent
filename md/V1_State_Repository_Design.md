# ECG Agent V1：State Repository 设计

**文件名：** `V1_State_Repository_Design.md`\
**文档版本：** V1.0\
**日期：** 2026-12-02\
**状态：** V1 工程设计基线（待与现有代码及 Replay 联调）\
**所属阶段：** 第一阶段------基础数据与患者状态

**上游文档：** - `V1_Patient_State_Schema_Design.md` -
`V1_Data_Schema_and_Adapter_Design.md` -
`V1_Signal_Window_and_Streaming_Design.md` -
`V1_ECG_Processing_Pipeline_Design.md` -
`V1_IRIDIA_AF_End_to_End_Experiment_Addendum.md`

**下游模块：** - `Health State Tracker` -
`Event Detection / Event Aggregator` - `Rule Engine / Event Lifecycle` -
`Planner / Reactive Query / Proactive Workflow`

------------------------------------------------------------------------

# 0. 文档目的与核心决策

## 0.1 文档目的

`Patient State Schema`
已经定义患者状态由哪些对象和字段组成。本文件进一步定义这些对象如何被可靠地持久化、检索、版本化、恢复，并通过统一接口提供给
Health State Tracker 和后续 Agent 模块。

State Repository 负责：

1.  持久化 Patient、MonitoringContext 及其关联的结构化证据；
2.  追加保存
    SignalWindow、QualityAssessment、ECGObservation、EventCandidate
    等证据对象；
3.  保存 EventEpisode、Alert、BaselineProfile 和 TrendSnapshot 的版本；
4.  保存不可变的 PatientStateSnapshot，并维护每个 Scope 的当前 Snapshot
    指针；
5.  提供当前状态、历史状态、事件时间线和 As-of 查询；
6.  保证重复写入幂等，处理迟到、乱序和更正数据；
7.  支持 Replay 中断恢复、状态重建、备份和一致性校验；
8.  为后续 Tracker、Rule Engine 和 Agent 提供稳定的数据访问接口。

本文档定义**存储架构、持久化模型、事务边界、Repository
API、查询语义、恢复协议和验收标准**。

本文档不负责：

-   ECG 波形预处理、R 峰检测、HR/RR 计算或 AF 检测；
-   决定 EventCandidate 是否应聚合为 EventEpisode；
-   计算患者的临床诊断或风险结论；
-   决定 Baseline、Trend、AF burden 的医学解释；
-   代替 Health State Tracker 计算 Patient State；
-   代替 Event Aggregator 管理 Event 生命周期；
-   直接向患者或医护人员发送真实临床告警。

Repository 保存和提供结构化数据，不重新解释其临床含义。

## 0.2 上游 Schema 的约束

本设计必须遵守 `V1_Patient_State_Schema_Design.md` 中的以下约束：

  ------------------------------------------------------------------------
  上游约束                            Repository 的落实方式
  ----------------------------------- ------------------------------------
  Patient-level 与                    所有状态、证据和查询显式带 Scope
  MonitoringContext-level 两级 Scope  

  Observation / Event / State 分离    证据对象、事件版本和 Snapshot
                                      分开存储

  Append-first，Snapshot 可重建       证据追加保存，Snapshot 不可原地覆盖

  CurrentSignalState 与               Snapshot
  CurrentPhysiologicalState 分离      保留两种状态，不以最后写入记录替代

  Short / Medium / Long 多时间尺度    保存 Tracker 生成的完整状态视图及其
                                      Profile 版本

  Baseline 与 Trend 独立版本化        使用独立记录和稳定 ID

  AF Candidate、EventEpisode、Alert   不混用对象类型或统计口径
  分离                                

  AF burden 保存分子、分母和定义      原样保存完整
                                      BurdenMetric，不只保存百分比

  Event Time 与 Availability Time     所有证据和 Snapshot 保留时间语义
  分离                                

  Ground Truth 与 Runtime State 隔离  Runtime Repository 不接收 Evaluation
                                      Ground Truth

  历史 Snapshot 不被迟到数据改写      迟到数据触发新版本，不修改旧版本
  ------------------------------------------------------------------------

## 0.3 V1 核心决策

  ------------------------------------------------------------------------------------------
  设计项                              V1 决策
  ----------------------------------- ------------------------------------------------------
  首个运行场景                        IRIDIA-AF 单导联 Offline Replay

  首选数据库                          SQLite，单机、单写入协调者

  SQLite 模式                         WAL、Foreign Key、busy timeout、显式事务

  大型波形存储                        保留在原始 HDF5 / 文件或 Artifact Store，不塞入 SQLite

  Repository 事实源                   追加式 Evidence + 版本化 Event / Baseline / Trend +
                                      不可变 Snapshot

  当前状态                            `state_heads` 指向最新已提交 Snapshot

  Snapshot 存储                       完整 JSON Payload + 可索引的关键列

  幂等                                稳定 Object ID + Payload Hash + Unique Constraint

  并发控制                            单写入协调者 + State Version Compare-and-Swap

  迟到数据                            追加证据、标记受影响范围、重新计算并创建新 Snapshot

  As-of                               区分"当时已提交的状态"与"按历史知识截止点重建的状态"

  Replay 恢复                         Ingestion Checkpoint 与 State Projection Checkpoint
                                      分离

  事件通知                            Transactional Outbox；V1 可由本地轮询消费

  缓存                                仅作可重建加速，不作为事实源

  分布式消息队列                      V1 不引入

  Redis / Vector DB                   V1 不需要

  未来扩展                            通过 Repository Interface 迁移到
                                      PostgreSQL，不改变上层领域 API
  ------------------------------------------------------------------------------------------

## 0.4 为什么 V1 先使用 SQLite

V1 的主要验证方式是单机 Offline
Replay，目标是先证明数据接入、患者状态更新、事件生命周期和历史恢复的正确性，而不是先构建分布式部署平台。

SQLite 适合当前阶段：

-   不需要独立数据库服务；
-   支持事务、唯一约束、外键和索引；
-   可以将实验数据库随 Replay Run 一起归档；
-   易于复制、备份和开展确定性回放；
-   能满足单写入协调者的 V1 负载。

必须明确：SQLite
方案不等于已满足多节点、多写入进程或生产级实时部署要求。

出现以下情况时再评估 PostgreSQL：

1.  多个独立进程或服务需要并发写入；
2.  多患者、多监测任务并行运行且写入竞争明显；
3.  需要远程访问、权限隔离和集中式备份；
4.  需要部署多个 Agent Worker；
5.  单机 SQLite 的锁竞争或吞吐量成为可测量瓶颈。

V1 不为了"以后可能需要"提前引入数据库集群、消息中间件或缓存集群。

------------------------------------------------------------------------

# 第一部分：整体架构

## 1. Repository 在 ECG Agent 中的位置

``` text
                  Data Adapter / Streaming
                            |
                            v
                    SignalWindow Store
                            |
                            v
                  ECG Processing Pipeline
                            |
              +-------------+-------------+
              |             |             |
              v             v             v
        QualityAssessment ECGObservation EventCandidate
              |             |             |
              +-------------+-------------+
                            |
                            v
                     State Repository
                            |
          +-----------------+------------------+
          |                 |                  |
          v                 v                  v
   Evidence History   Event Versions     State Snapshots
          |                 |                  |
          |                 |                  v
          |                 |              State Heads
          |                 |                  |
          +-----------------+------------------+
                            |
                            v
                   Health State Tracker
                            |
                 Compute / Build Snapshot
                            |
                            v
                   State Repository
                            |
          +-----------------+------------------+
          |                 |                  |
          v                 v                  v
      Current Query    Historical Query    As-of Query
          |                 |                  |
          +-----------------+------------------+
                            |
                            v
                   Agent / Rule Engine
```

职责边界：

-   Processing Pipeline 产生 Observation 和 QualityAssessment；
-   Event Detection / Event Aggregator 产生并维护事件对象；
-   Repository 负责保存、查询、版本控制和恢复；
-   Health State Tracker 读取证据并计算状态；
-   Tracker 将新 Snapshot 提交给 Repository；
-   Rule Engine 和 Agent 读取已提交的状态与事件，不直接修改历史证据。

## 2. 三类存储

V1 采用"波形文件存储 + 事务元数据数据库 + 可重建缓存"的三层结构。

### 2.1 Source / Artifact Storage

存放：

-   原始 HDF5 / ECG 数据集文件；
-   必要的预处理缓存；
-   大型波形片段或模型输入输出文件；
-   需要长期保留的实验产物。

Repository 数据库只保存：

-   Artifact URI / 相对路径；
-   文件 Hash；
-   数据集 Namespace；
-   Record ID；
-   SourceSpan；
-   Lead；
-   Sampling Rate；
-   生成该 Artifact 的 Processing Profile 和版本。

不把整条 ECG 波形或大型 NumPy Array 写入 SQLite BLOB。

### 2.2 Transactional Metadata Store

V1 使用一个 SQLite 数据库，保存：

-   Patient / MonitoringContext；
-   Evidence Object 元数据和结构化 Payload；
-   Event Episode 版本；
-   Alert 版本；
-   BaselineProfile；
-   TrendSnapshot；
-   PatientStateSnapshot；
-   State Head；
-   Update Job；
-   Checkpoint；
-   Outbox；
-   Migration Version。

该数据库是结构化运行状态的事实源。

### 2.3 Rebuildable Cache

可缓存：

-   当前 PatientStateSnapshot；
-   常用时间线查询结果；
-   最近窗口的聚合统计；
-   Agent 读取上下文。

缓存必须能够从数据库重建。缓存丢失不得导致历史证据丢失或患者状态无法恢复。

## 3. 推荐目录

``` text
ecg-agent/
├── data/
│   ├── source/                    # 原始数据集或只读挂载
│   ├── artifacts/                 # 预处理缓存、波形片段等
│   └── runtime/
│       ├── state/
│       │   └── ecg_agent_v1.db
│       ├── backups/
│       └── replay_runs/
│
├── agent/
│   ├── repositories/
│   │   ├── __init__.py
│   │   ├── interfaces.py
│   │   ├── sqlite_state_repository.py
│   │   ├── repository_models.py
│   │   ├── repository_errors.py
│   │   ├── transactions.py
│   │   ├── query_builder.py
│   │   ├── checkpoint_repository.py
│   │   └── outbox_repository.py
│   │
│   ├── state/
│   │   ├── state_schema.py
│   │   ├── state_validator.py
│   │   └── state_builder.py
│   │
│   └── trackers/
│       └── health_state_tracker.py
│
├── migrations/
│   ├── 0001_initial.sql
│   ├── 0002_evidence_indexes.sql
│   └── ...
│
├── configs/
│   └── repository_v1.yaml
│
└── tests/
    ├── unit/
    │   └── repositories/
    ├── integration/
    │   ├── test_state_repository.py
    │   ├── test_as_of_query.py
    │   ├── test_replay_recovery.py
    │   └── test_repository_backup.py
    └── fixtures/
```

目录是模块边界建议。若现有 VitalAgent / ECG Agent 仓库已有统一的
`storage`、`database` 或 `persistence`
目录，应复用现有组织方式，不要为了匹配本文档而重复建立两套存储层。

------------------------------------------------------------------------

# 第二部分：持久化对象与数据模型

## 4. 对象持久化总表

  ----------------------------------------------------------------------------
  Schema 对象            Repository 持久化方式                    是否允许覆盖
  ---------------------- ------------------------ ----------------------------
  PatientRef             Patient 主记录                   仅允许受控元数据更新

  MonitoringContext      Monitoring Context                 仅允许受控状态更新
                         主记录                   

  SignalWindow           Evidence Object                                    否

  QualityAssessment      Evidence Object                                    否

  ECGObservation         Evidence Object                                    否

  EventCandidate         Evidence Object                                    否

  EventEpisode           Episode Identity +                       否，新增版本
                         Episode Version          

  AlertRecord            Alert Identity + Alert                   否，新增版本
                         Version                  

  PatientStateSnapshot   完整不可变 Snapshot                                否

  BaselineProfile        独立版本化对象                           否，新增版本

  TrendSnapshot          独立不可变对象                                     否

  UnresolvedItem         Snapshot                         通过新 Snapshot 更新
                         内嵌或独立记录，V1 以    
                         Snapshot Payload 为主    

  DataCoverageSummary    Snapshot Payload                 通过新 Snapshot 更新

  StateUpdateJob         可更新任务状态                                     是

  RepositoryCheckpoint   按提交边界更新                                     是

  OutboxEvent            追加创建，更新投递状态             仅投递元数据可更新
  ----------------------------------------------------------------------------

## 5. Scope 与身份键

### 5.1 Scope 类型

Repository 支持两种 Scope：

``` python
class ScopeType(str, Enum):
    PATIENT = "patient"
    MONITORING_CONTEXT = "monitoring_context"
```

统一 Scope 引用：

``` python
@dataclass(frozen=True)
class StateScope:
    scope_type: ScopeType
    scope_id: str
    patient_id: str
    monitoring_context_id: str | None
```

规则：

-   `patient` Scope 的 `scope_id == patient_id`；
-   `monitoring_context` Scope 的 `scope_id == monitoring_context_id`；
-   MonitoringContext 必须属于对应 Patient；
-   V1 的 AF burden、Episode 统计和数据覆盖率默认在 MonitoringContext
    Scope 计算；
-   不同 Dataset Namespace 下的相同原始患者编号不得自动合并。

### 5.2 Scope Key

用于日志、缓存和唯一约束的稳定键：

``` text
patient:{patient_id}
monitoring_context:{monitoring_context_id}
```

Scope Key 是 Repository 内部寻址方式，不取代上游 Canonical ID。

## 6. Patient 与 MonitoringContext 表

### 6.1 `patients`

  字段                  类型      说明
  --------------------- --------- ----------------------
  `patient_id`          TEXT PK   内部患者 ID
  `source_namespace`    TEXT      数据集或来源命名空间
  `source_patient_id`   TEXT      原始数据集患者 ID
  `created_at`          TEXT      创建时间
  `metadata_json`       TEXT      非敏感扩展元数据

唯一约束建议：

``` sql
UNIQUE(source_namespace, source_patient_id)
```

该约束只在数据集明确提供稳定身份映射时使用；不能根据不同数据集的同名编号跨
Namespace 合并。

### 6.2 `monitoring_contexts`

  字段                      类型        说明
  ------------------------- ----------- ----------------------------
  `monitoring_context_id`   TEXT PK     监测上下文 ID
  `patient_id`              TEXT FK     所属患者
  `source_record_id`        TEXT        原始记录 ID
  `source_namespace`        TEXT        数据来源
  `monitoring_status`       TEXT        当前监测状态
  `start_time_json`         TEXT        起始时间及时间基准
  `end_time_json`           TEXT NULL   结束时间及时间基准
  `profile_id`              TEXT        Monitoring Profile ID
  `profile_version`         TEXT        Monitoring Profile Version
  `created_at`              TEXT        创建时间
  `metadata_json`           TEXT        其他上下文信息

Repository 只维护上下文身份和持久化元数据。Monitoring Status
的领域更新由 Tracker 或 Monitoring Workflow 提交。

## 7. Evidence Object 统一封装

### 7.1 为什么需要统一 Evidence Envelope

不同证据对象有不同 Payload，但它们共享以下信息：

-   对象身份；
-   Patient / MonitoringContext Scope；
-   对应时间范围；
-   Availability Time；
-   来源窗口或 SourceSpan；
-   产生工具及版本；
-   Schema Version；
-   Payload Hash；
-   Replay Run；
-   创建和接收时间。

因此 V1 使用统一的 `Evidence Envelope`，具体业务字段保留在类型化 Payload
中。

### 7.2 Evidence Envelope

``` python
class EvidenceEnvelope:
    object_id: str
    object_type: str
    schema_version: str

    patient_id: str
    monitoring_context_id: str | None

    event_time_start: dict | None
    event_time_end: dict | None
    availability_time: dict

    time_domain_id: str
    source_window_ids: list[str]

    producer_name: str
    producer_version: str
    producer_run_id: str | None

    replay_run_id: str | None

    payload_hash: str
    payload: dict

    created_at_utc: str
```

`event_time_start`、`event_time_end` 和 `availability_time`
使用带时间基准的结构，不强制把数据集相对时间转换为 UTC。

### 7.3 Evidence 类型

V1 至少支持：

``` text
signal_window
quality_assessment
ecg_observation
event_candidate
human_review_record
```

`event_episode` 不使用普通 Evidence 的覆盖更新方式，而采用独立的 Episode
Version 表。

### 7.4 Evidence 表

建议表名：`evidence_objects`

  字段                       类型        说明
  -------------------------- ----------- -----------------------------
  `object_id`                TEXT        Canonical Object ID
  `object_type`              TEXT        对象类型
  `schema_version`           TEXT        Payload Schema 版本
  `patient_id`               TEXT        Patient ID
  `monitoring_context_id`    TEXT NULL   Monitoring Context ID
  `event_time_start_json`    TEXT NULL   生理时间起点
  `event_time_end_json`      TEXT NULL   生理时间终点
  `availability_time_json`   TEXT        可用时间
  `time_domain_id`           TEXT        时间域
  `source_window_ids_json`   TEXT        来源窗口 ID
  `producer_name`            TEXT        产生模块或工具
  `producer_version`         TEXT        工具 / 模块版本
  `producer_run_id`          TEXT NULL   处理 Run
  `replay_run_id`            TEXT NULL   Replay Run
  `payload_json`             TEXT        完整结构化 Payload
  `payload_hash`             TEXT        规范化 Payload SHA-256
  `change_seq`               INTEGER     Repository 单调递增变更序号
  `created_at_utc`           TEXT        实际写入时间

约束：

``` sql
PRIMARY KEY(object_id),
UNIQUE(object_type, object_id),
UNIQUE(change_seq)
```

若上游 Canonical ID 已保证全局唯一，可以只使用 `object_id`
主键。若不能保证，应在 Adapter 层先生成稳定的内部 ID，并保留原始 Source
ID。

### 7.5 Evidence Relation

建议增加 `evidence_relations`：

  -----------------------------------------------------------------------
  字段                                说明
  ----------------------------------- -----------------------------------
  `relation_id`                       关系 ID

  `source_object_id`                  当前对象

  `target_object_id`                  被引用对象

  `relation_type`                     `derived_from` / `supports` /
                                      `contradicts` / `supersedes` 等

  `created_at_utc`                    创建时间
  -----------------------------------------------------------------------

例如：

``` text
ECGObservation
    |
    +-- derived_from --> SignalWindow
    |
    +-- supported_by --> QualityAssessment
```

关系表用于证据追溯，不负责判定临床证据是否充分。

## 8. EventEpisode 版本存储

### 8.1 为什么 Episode 需要独立版本

EventEpisode 的生命周期可能发生变化：

-   `candidate` 被确认；
-   `active` 变成 `closed`；
-   事件起止时间被修订；
-   事件因 Gap 被标记为 interrupted / censored；
-   新证据使原有 Episode 被拆分或合并。

不能直接覆盖旧 Episode Payload，否则无法解释历史 Snapshot
当时依据的事件版本。

### 8.2 表结构

`event_episode_heads`

  字段                      说明
  ------------------------- -------------------
  `event_id`                稳定 Episode 身份
  `patient_id`              患者
  `monitoring_context_id`   监测上下文
  `latest_version`          当前版本号
  `latest_status`           当前生命周期状态
  `updated_at_utc`          最近更新时间

`event_episode_versions`

  字段                       说明
  -------------------------- ----------------------
  `event_id`                 Episode 身份
  `event_version`            单调递增版本
  `event_status`             当前版本状态
  `event_time_start_json`    Episode 起点
  `event_time_end_json`      Episode 终点
  `availability_time_json`   该版本何时可用
  `payload_json`             完整 Episode Payload
  `payload_hash`             Payload Hash
  `supersedes_version`       被替代的旧版本
  `change_reason`            修订原因
  `created_at_utc`           写入时间

唯一约束：

``` sql
PRIMARY KEY(event_id, event_version)
```

### 8.3 写入规则

-   Episode ID 标识事件身份，不因每次状态变化而改变；
-   每次生命周期或边界修订新增版本；
-   同一个版本不可被覆盖；
-   `event_episode_heads` 仅指向最新版本；
-   Snapshot 必须记录所使用的 Episode Version；
-   拆分或合并事件时，使用明确的关联关系记录旧、新 Event ID；
-   Repository 不决定拆分或合并策略，只保存 Aggregator 提交的结果。

## 9. Alert 版本存储

V1 可以实现最小 Alert Persistence，但不要求连接真实通知渠道。

建议采用：

-   `alert_heads`
-   `alert_versions`

Alert 与 Event 必须分开：

-   Event 表示被系统识别的异常事件；
-   Alert 表示系统根据规则或工作流产生的告警；
-   Event Closed 不自动等于 Alert Resolved；
-   Alert Resolved 不删除原始 Event；
-   Snapshot 中只保存 Alert 引用和摘要。

## 10. BaselineProfile 与 TrendSnapshot

### 10.1 BaselineProfile

建议表：`baseline_profiles`

主要索引字段：

-   `baseline_profile_id`
-   `patient_id`
-   `monitoring_context_id`
-   `baseline_scope`
-   `baseline_version`
-   `status`
-   `reference_period_start`
-   `reference_period_end`
-   `generated_at`
-   `valid_from`
-   `valid_until`
-   `profile_id`
-   `profile_version`
-   `payload_json`
-   `payload_hash`
-   `created_at_utc`

约束：

``` sql
UNIQUE(
    patient_id,
    monitoring_context_id,
    baseline_scope,
    baseline_version
)
```

Baseline Payload 必须保留纳入 / 排除 Observation ID、质量摘要、Coverage
和 Inclusion Policy 版本。

### 10.2 TrendSnapshot

建议表：`trend_snapshots`

主要索引字段：

-   `trend_snapshot_id`
-   `patient_id`
-   `monitoring_context_id`
-   `metric_code`
-   `bucket_start_json`
-   `bucket_end_json`
-   `aggregation_profile_id`
-   `aggregation_profile_version`
-   `generated_at`
-   `payload_json`
-   `payload_hash`
-   `created_at_utc`

Trend Snapshot 是不可变的计算结果。重算时生成新 ID
或新版本，并保留旧结果。

### 10.3 为什么不把 Baseline / Trend 全部塞进 PatientStateSnapshot

因为它们有独立的版本、时间范围、来源集合和重算逻辑。Snapshot
只引用当前采用的 Baseline 和
Trend，避免复制多份大型统计对象，也方便独立查询和审计。

------------------------------------------------------------------------

# 第三部分：PatientStateSnapshot 持久化

## 11. Snapshot 的存储原则

PatientStateSnapshot 是 Repository 中最重要的派生状态对象。

V1 采用：

**完整 Snapshot Payload + 关键字段索引 + Snapshot Evidence Relation +
State Head。**

不采用只保存最新状态字段并不断原地更新的方式。

### 11.1 `state_snapshots`

  ------------------------------------------------------------------------------------
  字段                                 类型                    说明
  ------------------------------------ ----------------------- -----------------------
  `snapshot_id`                        TEXT PK                 Snapshot ID

  `scope_type`                         TEXT                    patient /
                                                               monitoring_context

  `scope_id`                           TEXT                    Scope ID

  `patient_id`                         TEXT                    Patient ID

  `monitoring_context_id`              TEXT NULL               Monitoring Context ID

  `state_version`                      INTEGER                 Scope 内单调递增版本

  `schema_version`                     TEXT                    Patient State Schema
                                                               Version

  `profile_id`                         TEXT                    Monitoring Profile ID

  `profile_version`                    TEXT                    Monitoring Profile
                                                               Version

  `snapshot_status`                    TEXT                    complete / partial /
                                                               stale / rebuilding

  `generated_at_json`                  TEXT                    Snapshot
                                                               生成时间及时间基准

  `as_of_event_time_json`              TEXT NULL               Event Time 截止点

  `as_of_availability_time_json`       TEXT                    Availability Time
                                                               截止点

  `event_time_watermark_json`          TEXT NULL               Event Time Watermark

  `availability_time_watermark_json`   TEXT NULL               Availability Watermark

  `source_change_seq`                  INTEGER                 Snapshot 纳入的
                                                               Repository 变更序号

  `parent_snapshot_id`                 TEXT NULL               前一版本 Snapshot

  `payload_json`                       TEXT                    完整
                                                               PatientStateSnapshot

  `payload_hash`                       TEXT                    规范化 Payload Hash

  `tracker_version`                    TEXT                    生成 Snapshot 的
                                                               Tracker 版本

  `update_reason`                      TEXT                    更新原因

  `committed_at_utc`                   TEXT                    数据库事务提交时间
  ------------------------------------------------------------------------------------

唯一约束：

``` sql
UNIQUE(scope_type, scope_id, state_version)
```

### 11.2 `state_heads`

每个 Scope 只有一个当前 Head：

  字段                   说明
  ---------------------- -------------------------
  `scope_type`           Scope 类型
  `scope_id`             Scope ID
  `latest_snapshot_id`   最新已提交 Snapshot
  `state_version`        当前版本
  `revision`             Compare-and-Swap 修订号
  `updated_at_utc`       更新时间

唯一约束：

``` sql
PRIMARY KEY(scope_type, scope_id)
```

State Head 是查询当前状态的快捷指针，不是独立事实源。Head 丢失时可以从
Snapshot 历史重建。

### 11.3 `state_snapshot_evidence`

用于记录 Snapshot 的证据依赖关系：

  -----------------------------------------------------------------------
  字段                                说明
  ----------------------------------- -----------------------------------
  `snapshot_id`                       Snapshot ID

  `object_id`                         Evidence Object ID

  `object_version`                    若为版本化对象，记录具体版本

  `relation_role`                     `current_hr` / `current_rhythm` /
                                      `event_summary` / `coverage` 等
  -----------------------------------------------------------------------

约束：

``` sql
PRIMARY KEY(snapshot_id, object_id, relation_role)
```

Snapshot Payload 中仍然保留 Schema 定义的 `source_refs` 和具体 Summary
来源 ID。关系表是便于查询和完整性检查的索引，不替代 Payload。

## 12. Snapshot 完整性与 Hash

每次 Snapshot 提交前：

1.  按稳定规则序列化 Payload；
2.  计算 SHA-256；
3.  检查 Schema Version；
4.  检查 Scope 与 Patient / MonitoringContext 关系；
5.  检查 Snapshot 引用的 Evidence / Event / Baseline / Trend 是否存在；
6.  检查 Event Version 是否明确；
7.  检查 `state_version` 是否符合当前 Head；
8.  在同一事务中写入 Snapshot 和更新 Head。

Hash 用于发现意外修改，不代表 Payload 的医学正确性。

------------------------------------------------------------------------

# 第四部分：事务、幂等与并发控制

## 13. Repository 的写入边界

V1 将写入分成两类：

### 13.1 Evidence Append

接收新的 SignalWindow、QualityAssessment、ECGObservation、EventCandidate
等不可变证据。

### 13.2 Snapshot Commit

接收 Tracker 已经计算好的完整 PatientStateSnapshot，原子地保存
Snapshot、更新 State Head、推进 Projection Checkpoint，并写入 Outbox。

Repository 不在写入过程中自行计算 HR、AF burden 或事件聚合。

## 14. Evidence 幂等写入

### 14.1 幂等键

首选使用上游稳定 `object_id`。

对于无法提供稳定 ID 的对象，Adapter 必须构造稳定 ID，至少包含：

-   Dataset Namespace；
-   Source Record / Monitoring Context；
-   Window ID 或 SourceSpan；
-   Object Type；
-   Producer / Processing Run；
-   Schema / Profile Version。

不能简单使用随机 UUID 作为唯一去重依据。

### 14.2 重复写入处理

  ------------------------------------------------------------------------------
  情况                                Repository 行为
  ----------------------------------- ------------------------------------------
  相同 Object ID、相同 Payload Hash   返回 `already_exists`，不重复写入

  相同 Object ID、不同 Payload Hash   返回 `idempotency_conflict`，拒绝覆盖

  新 Object ID、相同来源窗口          允许保存，但由上游定义是否属于新处理版本

  同一对象重新处理且模型版本不同      生成新的 Processing Run / Object
                                      ID，保留版本关系

  迟到对象                            正常追加，触发受影响 Scope 的更新任务
  ------------------------------------------------------------------------------

若相同 ID 却产生不同 Payload，不能静默采取"最后写入覆盖"。

### 14.3 幂等性不等于内容去重

两个不同窗口即使数值完全相同，也可能是两个真实不同时间的观察。不能只根据
Payload Hash 去重。

## 15. Snapshot Commit 与 Compare-and-Swap

Tracker 读取当前 Snapshot Version 后，在内存中构建下一版 Snapshot。

提交时必须提供：

``` python
expected_previous_version: int
```

Repository 在事务内检查 State Head：

-   若当前版本等于预期版本，则允许提交新版本；
-   若当前版本已经变化，则返回 `version_conflict`；
-   不允许较旧的计算结果覆盖较新的 Head。

示例：

``` text
Tracker A 读取 state_version = 10
Tracker B 读取 state_version = 10

Tracker A 提交 version 11 -> 成功
Tracker B 提交 version 11 -> version_conflict

Tracker B 必须重新读取 version 11，
重新构建并提交 version 12。
```

V1 推荐单写入协调者，CAS 作为一致性保护，不把并发写入作为默认运行模式。

## 16. 关键事务：Commit Snapshot

以下操作必须在一个数据库事务内完成：

``` text
BEGIN TRANSACTION

1. 检查 Scope 是否存在
2. 检查 expected_previous_version
3. 检查 Snapshot Schema 与 Payload Hash
4. 检查 Snapshot 引用的对象存在
5. 插入新的 state_snapshot
6. 插入 state_snapshot_evidence 关系
7. 更新 state_heads
8. 标记对应 state_update_jobs 完成
9. 推进 state_projection_checkpoint
10. 插入 state.updated Outbox Event

COMMIT
```

事务提交前，其他模块不能看到新 Snapshot 为当前状态。

任何一步失败都应整体回滚，不允许出现：

-   Snapshot 已写入但 Head 未更新；
-   Head 已更新但 Snapshot 不存在；
-   Checkpoint 已推进但 Snapshot 未提交；
-   Snapshot 已提交但状态更新通知永久丢失。

## 17. 迟到、乱序和更正数据

### 17.1 迟到 Observation

假设当前状态已经处理到 event time 10:30。

在 availability time 10:35 收到 event time 10:10 的 Observation。

Repository 应：

1.  保存该 Observation；
2.  保留 event time = 10:10；
3.  保留 availability time = 10:35；
4.  创建受影响 Scope 的 State Update Job；
5.  不修改 10:30 时已经存在的历史 Snapshot；
6.  Tracker 根据新证据重算受影响的状态；
7.  创建新的 Snapshot Version；
8.  保留旧 Snapshot 和新 Snapshot 的父子关系。

### 17.2 更正数据

如果上游发现 Observation 内容错误：

-   原对象不原地覆盖；
-   新建更正对象或新处理版本；
-   通过 `supersedes` / `corrects` 关系指向旧对象；
-   保存更正原因、来源和时间；
-   Tracker 决定需要重算哪些状态。

### 17.3 EventEpisode 边界修订

EventAggregator 提交新 Event Version。

Repository 保存新版本，不自行修改 Episode 起止时间。

依赖旧 Event Version 的 Snapshot 保持不变；新 Snapshot 引用新版本。

------------------------------------------------------------------------

# 第五部分：As-of 与历史查询

## 18. 三种不同的时间

Repository 必须区分：

  时间                     含义
  ------------------------ ---------------------------------
  Event Time               ECG 生理信号实际发生的时间
  Availability Time        证据何时对 Agent / Tracker 可用
  Repository Commit Time   数据实际写入数据库的时间

Snapshot 还需要：

-   `generated_at`：Tracker 生成 Snapshot 的知识时钟时间；
-   `committed_at_utc`：Snapshot 实际提交到数据库的 UTC 时间。

在 Offline Replay 中，`availability_time` 和 `generated_at`
必须使用同一个 Replay Knowledge Clock；`committed_at_utc`
仍记录真实进程写入时间。

如果原始数据只有相对时间：

-   保留相对秒数或样本索引；
-   记录 `time_domain_id`；
-   不伪造 UTC 日期；
-   不能把不同 Record 的相对时间直接混合比较。

## 19. As-of 查询的两种模式

必须区分：

### 19.1 Recorded As-of：当时系统实际提交了什么状态

问题：

> 在知识时钟 T 时，系统已经生成并提交的最近一个 Patient State 是什么？

查询条件：

-   Snapshot 的 `generated_at <= T`；
-   Snapshot 的 `as_of_availability_time <= T`；
-   Snapshot 必须已经提交；
-   选择符合条件的最大 `state_version`。

该查询回答的是系统在那个知识时点实际拥有的已提交状态。

### 19.2 Reconstructed As-of：只使用 T 时刻前可用的证据重建状态

问题：

> 如果只允许使用 availability time 不晚于 T
> 的证据，重新构建状态会得到什么？

步骤：

1.  读取 `availability_time <= T` 的 Evidence；
2.  使用 T 时点适用的 Monitoring / Aggregation Profile；
3.  使用指定 Tracker Version；
4.  重建 State；
5.  保存为新的 Reconstruction Snapshot；
6.  标记 `reconstruction_mode = as_of_rebuild`；
7.  不覆盖原有历史 Snapshot。

两种模式不能混淆。Reconstructed As-of
不代表系统在历史时刻真的已经完成了该计算。

## 20. 查询 API 语义

``` python
get_current_snapshot(scope)
get_snapshot(snapshot_id)
list_snapshots(scope, limit, cursor)
get_recorded_state_as_of(scope, knowledge_time)
rebuild_state_as_of(scope, knowledge_time, profile_version, tracker_version)
```

额外的 `event_time_range` 用于筛选生理时间范围，不替代知识时间截止条件。

## 21. 历史时间线查询

Repository 至少提供以下查询：

-   Observation Timeline；
-   EventEpisode Timeline；
-   Alert Timeline；
-   State Snapshot Timeline；
-   Baseline Version Timeline；
-   Trend Timeline；
-   Data Gap / Quality Timeline。

时间线结果必须包含：

-   对象 ID；
-   对象类型；
-   Event Time；
-   Availability Time；
-   版本；
-   来源引用；
-   状态；
-   是否被后续版本修订。

Repository 返回结构化记录，不直接生成自然语言病情总结。

------------------------------------------------------------------------

# 第六部分：Checkpoint、恢复与 Outbox

## 22. 两类 Checkpoint 必须分开

Replay 处理至少有两个不同的提交进度：

### 22.1 Ingestion Checkpoint

表示数据源读取和证据持久化已经推进到哪里。

可保存：

-   `replay_run_id`
-   `stream_id`
-   `source_record_id`
-   `source_file_index`
-   `source_sample_cursor`
-   `last_committed_window_id`
-   `last_committed_change_seq`
-   `updated_at_utc`

只有窗口及其需要持久化的证据已经成功提交后，才能推进对应 Ingestion
Checkpoint。

### 22.2 State Projection Checkpoint

表示 Tracker 已经把哪些 Evidence 变更反映到 PatientStateSnapshot。

可保存：

-   `scope_type`
-   `scope_id`
-   `last_applied_change_seq`
-   `last_snapshot_id`
-   `state_version`
-   `updated_at_utc`

Projection Checkpoint 必须与 Snapshot Commit 在同一事务内推进。

### 22.3 为什么不能只使用一个 Checkpoint

数据已经写入 Repository，不代表 Tracker 已经成功更新 Patient State。

如果只维护一个游标，进程在两者之间崩溃时可能出现：

-   数据已持久化但状态更新丢失；
-   Checkpoint 已推进但 Snapshot 尚未生成；
-   恢复时无法判断应该重新读取数据还是重新计算状态。

因此，Ingestion 与 Projection 的提交进度必须分开。

## 23. State Update Job

证据写入后，应有可恢复的状态更新任务。

建议表：`state_update_jobs`

  字段                        说明
  --------------------------- ----------------------------------------
  `job_id`                    Job ID
  `scope_type` / `scope_id`   目标 Scope
  `trigger_object_id`         触发该任务的对象
  `target_change_seq`         需要处理到的 Repository 变更序号
  `status`                    pending / running / completed / failed
  `attempt_count`             尝试次数
  `available_at_utc`          可执行时间
  `lease_until_utc`           任务租约到期时间
  `last_error`                最近错误
  `created_at_utc`            创建时间
  `updated_at_utc`            更新时间

规则：

-   Evidence Append 与创建 Job 应在同一事务内完成；
-   相同 Scope、相同目标变更范围可合并任务；
-   Job 超时或进程退出后可以重新领取；
-   Job 重试不能重复插入 Evidence；
-   Snapshot Commit 成功后才将任务标记为 completed；
-   连续失败达到配置上限后保留失败记录，不静默丢弃。

## 24. Transactional Outbox

Snapshot 提交成功后，Rule Engine、Proactive Monitor
或其他模块可能需要收到状态更新通知。

不应采用：

``` text
先写数据库
再直接发消息
```

因为进程可能在两步之间崩溃。

V1 使用 Outbox：

`outbox_events`

  字段                 说明
  -------------------- --------------------
  `outbox_id`          Outbox ID
  `event_type`         `state.updated` 等
  `aggregate_id`       Scope ID
  `payload_json`       通知内容
  `created_at_utc`     创建时间
  `published_at_utc`   投递时间
  `attempt_count`      投递次数
  `last_error`         最近错误

Outbox Event 与 Snapshot 在同一事务内写入。

V1 可通过本地 Poller
读取未投递记录。未来若接入消息系统，再更换投递器，不改变 Snapshot Commit
语义。

消费者必须根据 `outbox_id` 或事件 ID 幂等处理，因为 Outbox
的投递保证按至少一次设计，而不是假定恰好一次。

## 25. 崩溃恢复矩阵

  -----------------------------------------------------------------------
  崩溃位置                持久化结果              恢复方式
  ----------------------- ----------------------- -----------------------
  读取窗口之前            无新数据                从 Ingestion Checkpoint
                                                  继续

  读取窗口后、Evidence    无已提交证据            重新读取窗口
  事务前                                          

  Evidence 事务中         事务回滚                重新提交

  Evidence                Evidence 与 Pending Job 重新领取 Job
  已提交、Tracker 未运行  存在                    

  Tracker 计算中          无新 Snapshot           重新读取证据并计算

  Snapshot Commit 事务中  全部提交或全部回滚      检查 State Head 和 Job
                                                  后重试

  Snapshot 已提交、Outbox Snapshot 与 Outbox      Poller 继续投递
  未投递                  均存在                  

  Outbox                  可能重复投递            消费者幂等
  已投递、未标记成功                              

  Replay 进程重启         已提交记录仍存在        由两个 Checkpoint
                                                  分别恢复
  -----------------------------------------------------------------------

------------------------------------------------------------------------

# 第七部分：Repository API

## 26. API 设计原则

Repository API 面向领域对象，不向上层暴露 SQL、SQLite Connection
或文件路径细节。

接口应：

-   使用 Canonical Schema 对象；
-   显式传入 Scope；
-   显式区分 Event Time 和 Availability Time；
-   写操作返回明确状态；
-   支持幂等；
-   不在 Repository 中执行临床计算；
-   不允许 Agent 直接修改历史 Snapshot；
-   所有查询结果携带来源和版本信息。

## 27. Repository Interface

``` python
from typing import Protocol


class StateRepository(Protocol):

    # Identity
    def register_patient(self, patient) -> None: ...
    def register_monitoring_context(self, context) -> None: ...
    def get_monitoring_context(self, monitoring_context_id): ...

    # Evidence
    def append_evidence(self, evidence) -> "AppendResult": ...
    def get_evidence(self, object_id): ...
    def query_evidence(self, query) -> "EvidencePage": ...

    # Event / Alert Versions
    def append_event_episode_version(self, episode) -> "VersionWriteResult": ...
    def get_event_episode(self, event_id, version=None): ...
    def query_event_episodes(self, query): ...
    def append_alert_version(self, alert) -> "VersionWriteResult": ...

    # Baseline / Trend
    def save_baseline_profile(self, baseline) -> None: ...
    def get_baseline_profile(self, baseline_profile_id): ...
    def get_active_baseline(self, scope): ...
    def save_trend_snapshot(self, trend) -> None: ...
    def query_trends(self, query): ...

    # Snapshot
    def get_current_snapshot(self, scope): ...
    def get_snapshot(self, snapshot_id): ...
    def list_snapshots(self, scope, query): ...
    def commit_snapshot(self, request) -> "SnapshotCommitResult": ...

    # As-of
    def get_recorded_state_as_of(self, scope, knowledge_time): ...
    def query_evidence_as_of(self, scope, knowledge_time, event_time_range=None): ...

    # Timeline
    def get_patient_timeline(self, scope, query): ...

    # Jobs / Checkpoints
    def enqueue_state_update(self, request): ...
    def claim_state_update_jobs(self, worker_id, limit): ...
    def complete_state_update_job(self, job_id, snapshot_id): ...
    def get_ingestion_checkpoint(self, replay_run_id, stream_id): ...
    def commit_ingestion_checkpoint(self, checkpoint): ...
    def get_projection_checkpoint(self, scope): ...

    # Outbox
    def get_pending_outbox_events(self, limit): ...
    def mark_outbox_published(self, outbox_id): ...
```

该接口是逻辑契约，具体返回类型在实现阶段定义为 Pydantic Model 或
dataclass。

## 28. 核心写入请求

### 28.1 AppendResult

``` python
class AppendResult:
    status: str
    # inserted / already_exists / rejected / conflict

    object_id: str
    object_type: str
    payload_hash: str

    change_seq: int | None
    state_update_job_id: str | None

    reason: str | None
```

### 28.2 SnapshotCommitRequest

``` python
class SnapshotCommitRequest:
    scope: StateScope

    snapshot: PatientStateSnapshot

    expected_previous_version: int
    source_change_seq: int

    evidence_refs: list[dict]
    baseline_refs: list[str]
    trend_refs: list[str]

    update_reason: str
    tracker_version: str

    completed_job_ids: list[str]
```

### 28.3 SnapshotCommitResult

``` python
class SnapshotCommitResult:
    status: str
    # committed / version_conflict / rejected / failed

    snapshot_id: str | None
    state_version: int | None
    previous_state_version: int | None

    outbox_event_id: str | None
    committed_at_utc: str | None

    reason: str | None
```

## 29. 查询 API 的返回约定

所有查询结果至少携带：

-   `scope`；
-   查询时间范围；
-   `knowledge_time`（如适用）；
-   `schema_version`；
-   `profile_version`；
-   对象 ID；
-   对象版本；
-   来源引用；
-   `next_cursor`（分页查询时）。

禁止只返回一个没有时间范围、没有单位、没有来源 ID 的 HR / AF burden
数值。

------------------------------------------------------------------------

# 第八部分：索引、性能与数据库配置

## 30. V1 必须建立的索引

  ---------------------------------------------------------------------------------------------------------------------
  表                          索引                                                       用途
  --------------------------- ---------------------------------------------------------- ------------------------------
  `monitoring_contexts`       `(patient_id, start_time)`                                 查询患者监测上下文

  `evidence_objects`          `(monitoring_context_id, object_type, event_time_start)`   按监测上下文和生理时间查证据

  `evidence_objects`          `(monitoring_context_id, availability_time)`               As-of 查询

  `evidence_objects`          `(source_window_id)` 或关联表索引                          根据窗口追溯证据

  `event_episode_versions`    `(event_id, event_version)`                                查询 Episode 版本

  `event_episode_heads`       `(monitoring_context_id, latest_status)`                   查询活动 Episode

  `state_snapshots`           `(scope_type, scope_id, state_version)`                    查询状态版本

  `state_snapshots`           `(scope_type, scope_id, generated_at)`                     历史 Snapshot / As-of 查询

  `state_snapshot_evidence`   `(object_id)`                                              反向追踪哪些 Snapshot
                                                                                         使用了该证据

  `baseline_profiles`         `(patient_id, monitoring_context_id, baseline_version)`    查询基线版本

  `trend_snapshots`           `(monitoring_context_id, metric_code, bucket_start)`       查询指标趋势

  `state_update_jobs`         `(status, available_at_utc)`                               获取待处理任务

  `outbox_events`             `(published_at_utc, created_at_utc)`                       获取待投递事件
  ---------------------------------------------------------------------------------------------------------------------

SQLite 的 JSON
字段不应成为所有查询的唯一索引入口。常用筛选字段应提升为独立列。

## 31. SQLite 配置

建议 V1 使用：

``` sql
PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;
PRAGMA synchronous = FULL;
PRAGMA busy_timeout = 5000;
```

说明：

-   `foreign_keys=ON`：启用外键约束；
-   `WAL`：支持读写并发，降低读操作阻塞；
-   `synchronous=FULL`：优先保障提交持久性；
-   `busy_timeout`：遇到短暂锁竞争时等待，而不是立即失败。

具体参数可根据实际运行环境做基准测试。不要为了提高 Replay
速度，在未评估崩溃恢复代价的情况下关闭持久性保护。

## 32. 连接与事务管理

-   每个工作线程使用独立数据库连接；
-   连接初始化时设置必要 PRAGMA；
-   写事务必须显式开始和提交；
-   不允许跨长时间模型推理持有数据库写锁；
-   Snapshot 计算在事务外完成；
-   Snapshot 最终提交使用短事务；
-   事务失败后根据错误类型决定是否重试；
-   不对 `version_conflict` 做无条件自动重试。

## 33. 分页与批量写入

-   Timeline / Evidence Query 使用游标分页；
-   避免一次加载整条 Holter 的所有 Observation；
-   Replay 可按小批次追加窗口证据；
-   每批提交后记录 Ingestion Checkpoint；
-   批量提交不能绕过单对象幂等检查；
-   Snapshot
    可以按一定批次或状态变化触发更新，不要求每个原始样本都生成一份
    Snapshot。

具体批次大小和 Snapshot 频率应在真实 Replay 压测后确定，不在 Schema
文档中写死。

------------------------------------------------------------------------

# 第九部分：Schema 迁移、备份与数据完整性

## 34. 两类版本必须分开

### 34.1 Repository Database Schema Version

表示数据库表结构版本，由 Migration 管理。

### 34.2 Domain Payload Schema Version

表示 PatientStateSnapshot、ECGObservation、EventEpisode
等领域对象结构版本。

两者不能混为一谈。

数据库从 `0001` 升级到 `0002`，不代表所有历史 Snapshot 的领域 Schema
都自动变成新版本。

## 35. Migration 原则

-   每次数据库结构变化新增 Migration；
-   Migration 必须可重复验证；
-   正式执行前备份数据库；
-   历史 Payload 不因表结构升级被静默改写；
-   若需要升级历史
    Payload，生成明确的迁移结果并保留原始版本或可回滚备份；
-   启动时检查数据库 Migration Version；
-   未知的未来版本应拒绝写入，不能尝试猜测兼容。

## 36. 备份策略

V1 至少备份：

1.  SQLite 数据库；
2.  相关 Artifact 文件；
3.  Replay Run Manifest；
4.  Monitoring Profile；
5.  Schema / Tracker / Processing Pipeline 版本清单。

推荐流程：

``` text
1. 暂停新的写入或使用一致性备份机制
2. 生成 SQLite 一致性备份
3. 复制被引用的 Artifact
4. 生成 Backup Manifest
5. 校验数据库文件 Hash
6. 校验 Artifact Hash
7. 在隔离目录执行恢复测试
8. 记录备份时间和恢复测试结果
```

不能在 WAL 模式下只随意复制主 `.db` 文件而忽略 WAL 状态。应使用 SQLite
Backup API 或受控的 checkpoint / backup 流程。

## 37. Artifact 完整性

每个外部 Artifact 至少保存：

-   Artifact ID；
-   URI / 相对路径；
-   SHA-256；
-   文件大小；
-   MIME / 格式；
-   Source Record；
-   SourceSpan；
-   生成工具及版本；
-   创建时间。

文件不存在或 Hash 不一致时，Repository 应返回明确的 `artifact_missing`
或 `artifact_integrity_error`，不能静默返回空波形。

## 38. 数据保留策略

V1 实验阶段：

-   不自动删除 Evidence；
-   不自动删除历史 Snapshot；
-   不自动删除 Event Version；
-   不自动删除 Baseline / Trend 历史版本；
-   可清理明确标记为可重建的缓存；
-   清理前必须检查 Artifact 引用关系。

未来如需数据保留或隐私删除机制，应单独设计审计、备份和删除策略。当前研究原型不应把普通缓存清理逻辑用于删除患者事实记录。

------------------------------------------------------------------------

# 第十部分：异常与错误处理

## 39. Repository Error 类型

  错误                          含义                           推荐处理
  ----------------------------- ------------------------------ --------------------
  `not_found`                   对象或 Scope 不存在            返回明确缺失
  `schema_validation_error`     Payload 不符合 Schema          拒绝写入
  `scope_mismatch`              Patient / Context 关系不一致   拒绝写入并记录
  `idempotency_conflict`        相同 ID 对应不同 Payload       隔离冲突，不覆盖
  `version_conflict`            Snapshot Head 已变化           重新读取并重建
  `foreign_reference_missing`   引用对象不存在                 暂缓或拒绝提交
  `time_domain_mismatch`        时间域无法比较                 拒绝相关计算或查询
  `database_locked`             SQLite 锁竞争超时              有界重试
  `database_integrity_error`    数据库完整性异常               停止写入并检查
  `artifact_missing`            引用文件不存在                 返回数据不可用
  `artifact_integrity_error`    Artifact Hash 不匹配           隔离 Artifact
  `migration_required`          数据库版本不兼容               先执行 Migration
  `checkpoint_conflict`         Checkpoint 非单调或不一致      停止推进并核查

## 40. 部分成功原则

例如某个窗口的 ECGObservation 已成功写入，但 Artifact 文件校验失败：

-   已成功写入的结构化证据不能被假装不存在；
-   相关 Artifact 状态标记为不可用；
-   State Update Job 应记录输入不完整；
-   Tracker 可以生成 partial Snapshot 或等待补齐，取决于状态计算策略；
-   Repository 不把缺失波形自动解释为正常生理状态。

------------------------------------------------------------------------

# 第十一部分：与 Health State Tracker 的协作

## 41. 职责分工

  操作                               Repository           Tracker
  ---------------------------------- -------------------- ------------
  保存 Observation                   执行                 提供输入
  校验基本 Schema                    执行                 可提前校验
  检查 Object ID 幂等                执行                 不负责
  选择最新有效 HR                    不负责               执行
  计算 Short / Medium / Long State   不负责               执行
  计算 AF burden                     不负责               按定义执行
  更新 Baseline / Trend              保存结果             计算结果
  构建 PatientStateSnapshot          不负责               执行
  保存 Snapshot                      执行                 提交
  更新 State Head                    执行                 不直接操作
  查询历史 Snapshot                  执行                 按需调用
  从证据重建状态                     提供证据和提交能力   执行重建

## 42. 推荐调用流程

``` text
ECG Processing Pipeline
        |
        v
Repository.append_evidence()
        |
        +---- Evidence 已持久化
        |
        +---- State Update Job 已创建
                         |
                         v
                 Health State Tracker
                         |
                 读取当前 Snapshot
                         |
                 读取新增 Evidence
                         |
                 计算状态与摘要
                         |
                 构建完整 Snapshot
                         |
                         v
             Repository.commit_snapshot()
                         |
              +----------+----------+
              |          |          |
              v          v          v
          New Snapshot State Head Outbox
              |
              v
        Rule Engine / Agent 可读取
```

## 43. Tracker 不应绕过 Repository

禁止：

-   Tracker 直接更新 SQLite 表；
-   Agent 直接修改 Snapshot JSON；
-   Rule Engine 直接修改 PatientState；
-   Planner 直接写入 Observation；
-   对话 Memory 代替 Patient State；
-   将 Ground Truth 写入 Runtime Repository。

所有持久化操作必须经过 Repository Interface。

------------------------------------------------------------------------

# 第十二部分：安全、隔离与临床边界

## 44. Runtime 与 Evaluation Store 隔离

Runtime Repository 不接收：

-   专家 AF onset / termination Ground Truth；
-   测试集参考标签；
-   用于评价的 Oracle Event；
-   从未来数据计算得到的评价信息。

Evaluation 结果应保存在独立的 Evaluation Store 或单独数据库中。

如果开展 Oracle-triggered Workflow
Test，必须使用显式的实验标记和隔离环境，不得污染 Runtime Patient State。

## 45. 患者身份和数据隔离

-   使用内部 Patient ID；
-   保留 Source Namespace；
-   MonitoringContext 必须归属一个 Patient；
-   V1 不做跨数据集患者身份自动匹配；
-   查询必须显式传入 Scope；
-   禁止默认返回所有患者的证据；
-   真实临床数据接入前，另行完成访问控制、审计和加密设计。

## 46. 临床安全边界

Repository 仅提供持久化和查询能力。

它不应：

-   根据 AF Candidate 自行生成临床诊断；
-   根据状态字段自动修改药物或治疗；
-   因缺少 Observation 推断患者正常；
-   将研究告警视为已发送给真实临床人员；
-   把历史统计描述成个体风险概率。

------------------------------------------------------------------------

# 第十三部分：测试与验收

## 47. 单元测试

### 47.1 Identity / Scope

-   [ ] Patient ID 唯一；
-   [ ] MonitoringContext 必须关联正确 Patient；
-   [ ] Patient Scope 与 MonitoringContext Scope 能正确区分；
-   [ ] 不同 Dataset Namespace 的相同源编号不自动合并。

### 47.2 Evidence Persistence

-   [ ] Evidence 能完整写入和读取；
-   [ ] Payload Hash 可复算；
-   [ ] 同 ID、同 Hash 重复提交返回 `already_exists`；
-   [ ] 同 ID、不同 Hash 返回 `idempotency_conflict`；
-   [ ] 迟到 Evidence 可以追加；
-   [ ] Source Window 和 Observation 的引用关系完整；
-   [ ] Ground Truth 不允许进入 Runtime Repository。

### 47.3 Snapshot

-   [ ] 每个 Scope 的 State Version 单调递增；
-   [ ] 同一 Scope 不存在重复 Version；
-   [ ] Snapshot Payload 与 Hash 一致；
-   [ ] Snapshot 引用的对象存在；
-   [ ] State Head 始终指向已提交 Snapshot；
-   [ ] Snapshot 历史不可原地覆盖；
-   [ ] Snapshot Commit 失败时 Head 不发生变化。

### 47.4 Event / Baseline / Trend

-   [ ] EventEpisode 新版本不覆盖旧版本；
-   [ ] Snapshot 能引用准确 Event Version；
-   [ ] Baseline Version 可独立查询；
-   [ ] Trend Snapshot 保留时间桶和 Profile Version；
-   [ ] 旧 Snapshot 仍能读取旧 Baseline / Event 引用。

## 48. 时间与 As-of 测试

### Test 1：正常可用时间

输入：

-   Event Time = 10:00；
-   Availability Time = 10:05；
-   Snapshot Knowledge Time = 10:06。

预期：

-   10:03 的 Recorded As-of 查询不包含该 Observation；
-   10:06 的 Snapshot 可以包含该 Observation。

### Test 2：迟到 Observation

输入：

-   当前状态已经处理到 Event Time 10:30；
-   新 Observation 的 Event Time = 10:10；
-   Availability Time = 10:35。

预期：

-   旧 Snapshot 不变；
-   新 Snapshot 纳入该 Observation；
-   受影响的历史 Trend 可以重算；
-   当前状态不会错误回退到 10:10。

### Test 3：不同时间域

输入：

-   两个不同 Record 的相对时间都是 100 秒。

预期：

-   不因数值相同而认为它们属于同一时间轴；
-   不允许跨 `time_domain_id` 直接计算时间差。

### Test 4：Recorded As-of 与 Reconstructed As-of

预期：

-   Recorded As-of 返回历史时刻实际提交的 Snapshot；
-   Reconstructed As-of 使用截止时间前的证据重新计算；
-   两者结果允许不同；
-   Reconstructed Snapshot 明确标记重建模式。

## 49. 事务与故障注入测试

至少模拟以下故障：

1.  Evidence 插入后、Job 创建前；
2.  Snapshot 插入后、Head 更新前；
3.  Head 更新后、Outbox 插入前；
4.  Snapshot Commit 完成后、Outbox 投递前；
5.  Outbox 投递后、Published 标记前；
6.  Replay 进程在 Checkpoint 推进前退出；
7.  两个 Tracker 同时提交同一 Scope；
8.  Artifact 文件在读取时缺失。

预期：

-   事务内步骤全部提交或全部回滚；
-   不出现指向不存在 Snapshot 的 State Head；
-   Pending Job 能恢复；
-   Outbox 能继续投递；
-   重试不重复累计统计；
-   CAS 能阻止旧状态覆盖新状态。

## 50. Backup / Restore 测试

-   [ ] 数据库备份可独立恢复；
-   [ ] WAL 状态被正确处理；
-   [ ] Artifact 文件完整；
-   [ ] Artifact Hash 校验通过；
-   [ ] 恢复后 State Head 与 Snapshot 对应；
-   [ ] 恢复后 As-of 查询可用；
-   [ ] 恢复后 Replay 能从 Checkpoint 继续。

## 51. IRIDIA-AF 集成验收

使用一条真实 IRIDIA-AF 记录完成：

``` text
HDF5 Source
    |
    v
SignalWindow
    |
    v
ECG Processing
    |
    v
QualityAssessment / ECGObservation
    |
    v
Repository Evidence Append
    |
    v
Health State Tracker
    |
    v
PatientStateSnapshot Commit
    |
    v
Stop / Restart
    |
    v
Repository Recovery
    |
    v
Continue Replay
```

验收要求：

-   [ ] 同一窗口重放不会重复插入相同 Evidence；
-   [ ] State Version 按 Scope 单调递增；
-   [ ] 重启后能找到最新已提交 Snapshot；
-   [ ] 未完成的 State Update Job 可以恢复；
-   [ ] Checkpoint 不越过未持久化数据；
-   [ ] 迟到数据生成新 Snapshot，不修改旧 Snapshot；
-   [ ] 可以查询任意已保存 Snapshot；
-   [ ] 可以执行 Recorded As-of 查询；
-   [ ] Evidence 可追溯到 SourceWindow / SourceSpan；
-   [ ] Snapshot 可追溯到具体 Observation / Event Version；
-   [ ] Ground Truth 未进入 Runtime Repository；
-   [ ] 恢复后的状态与不中断 Replay
    的结果在相同输入、相同配置和相同版本下保持一致。

------------------------------------------------------------------------

# 第十四部分：V1 实施顺序

## 52. Step 1：固定 Repository Contract

先实现：

-   `StateScope`
-   `EvidenceEnvelope`
-   `AppendResult`
-   `SnapshotCommitRequest`
-   `SnapshotCommitResult`
-   `RepositoryError`
-   `StateRepository` Protocol

此步骤先固定接口，不急于实现所有数据库表。

## 53. Step 2：实现最小 SQLite Schema

优先建立：

1.  `patients`
2.  `monitoring_contexts`
3.  `evidence_objects`
4.  `evidence_relations`
5.  `state_snapshots`
6.  `state_heads`
7.  `state_snapshot_evidence`

先确保 Evidence 和 Snapshot 的持久化与版本管理可靠。

## 54. Step 3：实现 Event / Baseline / Trend Persistence

建立：

-   `event_episode_heads`
-   `event_episode_versions`
-   `alert_heads`
-   `alert_versions`
-   `baseline_profiles`
-   `trend_snapshots`

其中 Event Episode Version 应在 Event Aggregator 开始联调前完成。

## 55. Step 4：实现事务与幂等

完成：

-   Evidence Append；
-   Payload Hash；
-   Duplicate Handling；
-   Snapshot Commit；
-   Compare-and-Swap；
-   外键约束；
-   事务回滚测试。

## 56. Step 5：实现查询接口

完成：

-   Current Snapshot；
-   Snapshot History；
-   Evidence Query；
-   Event Timeline；
-   Baseline / Trend Query；
-   Recorded As-of Query。

## 57. Step 6：实现 Job、Checkpoint 和 Outbox

完成：

-   State Update Job；
-   Ingestion Checkpoint；
-   State Projection Checkpoint；
-   Transactional Outbox；
-   崩溃恢复测试。

## 58. Step 7：接入 Health State Tracker

Tracker 不直接操作数据库，通过 Repository Interface 完成：

-   读取当前 Snapshot；
-   读取新增 Evidence；
-   计算新状态；
-   提交新 Snapshot；
-   检查提交结果。

## 59. Step 8：真实 Replay 验收

先用一条 IRIDIA-AF 记录完成完整回放、停止、重启和继续回放。

通过后再扩大到多条记录和长时运行。

------------------------------------------------------------------------

# 第十五部分：V1 不做的事情

为了控制工程复杂度，V1 暂不实现：

  --------------------------------------------------------------------------------
  暂不实现                            原因
  ----------------------------------- --------------------------------------------
  PostgreSQL 集群                     当前主要是单机 Replay

  Redis                               当前没有必须依赖的分布式缓存

  Kafka / RabbitMQ                    本地 Outbox + Poller 足以验证

  Vector Database                     Patient State
                                      是结构化时间序列，不需要向量检索作为事实源

  分布式锁                            V1 使用单写入协调者和 CAS

  多租户权限体系                      当前为研究原型，后续临床部署再设计

  跨患者队列分析                      不属于 Repository 基础职责

  自动删除历史 Snapshot               不利于复现与审计

  原始 ECG 波形写入数据库             大文件应由 Artifact / Source Storage 管理

  Repository 内置医学规则             应由 Rule Engine / Tracker 实现
  --------------------------------------------------------------------------------

------------------------------------------------------------------------

# 第十六部分：待确认事项

  ------------------------------------------------------------------------------------------------
  待确认事项                 当前建议                               确认方式
  -------------------------- -------------------------------------- ------------------------------
  SQLite                     暂定 SQLite                            检查现有代码和依赖
  是否与现有项目存储层兼容                                          

  ORM / SQL 层               先保持 Repository Interface 隔离       检查项目已有 SQLAlchemy /
                                                                    sqlite3 使用方式

  数据库路径                 `data/runtime/state/ecg_agent_v1.db`   与项目目录和数据管理规范统一

  Artifact 路径              使用统一 Artifact Root                 检查现有缓存和数据目录

  Object ID 生成             优先复用 Canonical ID                  对照 Data Schema

  Replay Availability Clock  使用确定性的 Replay Knowledge Clock    对照 Streaming / Addendum

  Snapshot 生成频率          由 Tracker 更新策略决定                Replay 压测

  Event Episode Version 结构 独立版本表                             与 Event Lifecycle 联调

  State Update Job 合并策略  同 Scope 可合并待处理变更              压测与故障注入

  Outbox 消费方式            本地 Poller                            与 Rule Engine 事件接口联调

  PostgreSQL 迁移时机        出现多写入 / 多服务需求后              性能和部署需求评估
  ------------------------------------------------------------------------------------------------

------------------------------------------------------------------------

# 第十七部分：最终设计结论

ECG Agent V1 的 State Repository 采用：

**Source / Artifact Storage + SQLite Transactional Metadata Store +
Rebuildable Cache**

其核心数据流为：

**Append-only Evidence → Versioned Event / Baseline / Trend → Immutable
PatientStateSnapshot → State Head → Query / As-of / Recovery**

必须遵守以下原则：

1.  Repository 是结构化运行数据的持久化与查询层，不负责临床解释。
2.  Patient-level 和 MonitoringContext-level Scope 必须明确区分。
3.  Observation、QualityAssessment 和 EventCandidate 采用追加式持久化。
4.  EventEpisode 和 Alert 通过独立版本保存生命周期变化。
5.  PatientStateSnapshot 不可原地覆盖，每个 Scope 有单调递增的 State
    Version。
6.  State Head 只作为当前 Snapshot 的索引指针，不是唯一事实源。
7.  BaselineProfile 和 TrendSnapshot 独立版本化。
8.  Event Time、Availability Time 和 Repository Commit Time 分开保存。
9.  Recorded As-of 与 Reconstructed As-of 必须区分。
10. 相同 Object ID、相同 Payload 幂等；相同 ID、不同 Payload
    必须报告冲突。
11. Snapshot、Head、Projection Checkpoint 和 Outbox
    必须在同一事务中提交。
12. Ingestion Checkpoint 与 State Projection Checkpoint 必须分离。
13. 迟到数据触发新状态版本，不修改历史 Snapshot。
14. 原始波形和大型 Artifact 不直接写入 SQLite。
15. Runtime Repository 与 Evaluation Ground Truth 严格隔离。
16. V1 先采用单机 SQLite，避免过早引入分布式基础设施。
17. 所有 Repository 操作通过统一接口完成，Tracker 和 Agent
    不直接操作底层数据库。
18. 恢复测试必须证明：相同输入、相同配置和相同版本能够得到一致的状态结果。

**本模块最终目标：** 为 ECG Agent
建立可靠、可追溯、可恢复的纵向状态持久化基础设施，使 Health State
Tracker、主动监测机制和 Agent Core
能够共享同一份有版本、有时间语义、有证据来源的患者状态。

------------------------------------------------------------------------

# 参考依据

## A. ECG Agent 项目已有设计

1.  `V1_Patient_State_Schema_Design.md`
    -   Patient-level 与 MonitoringContext-level 两级状态；
    -   Append-first、Snapshot 可重建；
    -   Baseline、Trend、Event Summary、AF burden；
    -   Event Time、Availability Time 和 As-of State；
    -   State Update Contract 与来源追溯。
2.  `V1_Data_Schema_and_Adapter_Design.md`
    -   Canonical Entity；
    -   PatientRef、MonitoringContext、SignalWindow、QualityAssessment、ECGObservation、EventCandidate、EventEpisode；
    -   SourceSpan、DataProvenance 和 Annotation 隔离。
3.  `V1_Signal_Window_and_Streaming_Design.md`
    -   Stream 时间轴和窗口时间；
    -   Offline Replay；
    -   Gap、乱序和重复数据；
    -   Replay Checkpoint。
4.  `V1_ECG_Processing_Pipeline_Design.md`
    -   单导联 ECG Processing；
    -   QualityAssessment；
    -   RPeak / RR / HR；
    -   RhythmObservation / AF Candidate；
    -   工具输出结构化和来源追溯。
5.  `V1_IRIDIA_AF_End_to_End_Experiment_Addendum.md`
    -   Replay 时间与证据可用性；
    -   窗口与事件聚合；
    -   幂等、Checkpoint 和端到端验收。

## B. 设计边界说明

本文档定义的是 ECG Agent V1 的 Repository
工程设计基线。SQLite、表结构、事务、Outbox 和 Checkpoint 方案是本项目的
V1 工程决策，不代表上游 Schema
已经规定必须采用某个数据库产品，也不代表其他项目（包括
VitalAgent）已经实现了本文档中的全部机制。

**文档状态：V1.0 工程设计基线，待与现有代码、Streaming 和 Health State
Tracker 联调。**

下一步建议整理 `V1_Health_State_Tracker_Design.md`，明确 Tracker
如何订阅 / 获取 Repository 中的新证据、计算不同时间尺度的状态、触发
Baseline / Trend 更新，以及提交可重建的 PatientStateSnapshot。
