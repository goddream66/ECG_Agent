# ECG Agent 通用长期纵向监测框架与工程实现方案

## V1.0：基于双引擎、纵向状态与工具增强推理的通用 ECG Agent

**文档版本：** V1.0\
**修订日期：** 2026-12-02\
**系统定位：** 面向长期 ECG
及相关生理数据监测的通用、事件驱动、工具增强型 Agent\
**英文名称：** *ECG Agent: A General Framework for Longitudinal ECG
Monitoring, Dynamic Evidence Acquisition, and Tool-Augmented Reasoning*\
**架构参考：** VitalAgent 官方代码仓库（`DKSEZD/VitalAgent`，参考快照
`f2206e7dd74572fc4df15ec99cac07f01abfcc1f`）

------------------------------------------------------------------------

# 版本说明

## V1.0 的设计目标

本版本不把心衰、心脏康复、房颤、药物安全或术后随访中的任何一个具体任务设为系统的唯一目标。

V1.0 首先建立一个可长期运行的 ECG Agent 基础框架，使其具备：

1.  持续或周期性接收 ECG 数据的能力；
2.  将连续信号切分、分析并形成结构化生理状态的能力；
3.  维护患者级纵向状态、个人基线、趋势、异常事件和历史告警的能力；
4.  在新数据、异常事件或用户查询到来时启动相应 Agent 流程的能力；
5.  根据任务目标动态选择专业工具、获取证据并验证结果的能力；
6.  在证据不足或工具结果冲突时重新规划，或转交人工审核的能力；
7.  将事件、分析结果和处理状态持久化，支持后续查询、追踪和恢复的能力。

**V1.0 的核心不是预先规定 Agent
必须完成哪些临床任务，而是建立一套可以适配不同任务的长期监测与 Agent
执行基础设施。**

## 相对 v1.1 心脏康复版本的主要调整

  ---------------------------------------------------------------------------------------------------------------
  维度                    v1.1 心脏康复版本                V1.0 通用长期监测版本
  ----------------------- -------------------------------- ------------------------------------------------------
  系统定位                心脏康复纵向监测 Agent           通用 ECG 纵向监测 Agent

  基本时间单位            Rehabilitation Episode / Session Patient / Monitoring Episode / Signal Stream /
                                                           Observation / Event

  数据范围                ECG、运动负荷、RPE、康复记录等   ECG 为核心，可扩展
                                                           HR、HRV、BP、SpO₂、症状、药物和临床记录

  运行模式                主要围绕康复阶段和 Session       Reactive Query + Proactive Monitoring 双引擎

  核心记忆                康复轨迹与训练 Session           患者纵向状态、原始信号索引、派生状态、事件和任务记忆

  Planner                 按康复阶段规划                   根据触发来源、任务配置和证据缺口动态规划

  Tool Registry           ECG、运动、康复专用工具          通用 ECG / Signal / Longitudinal / Context
                                                           工具，领域工具可插拔

  数据存储                以研究型数据结构为主             明确区分内存窗口状态、持久化患者状态和原始波形存储

  扩展方式                增加康复任务                     增加 Task Profile、Tool Pack 和 Monitoring Profile
  ---------------------------------------------------------------------------------------------------------------

## 本版本明确不做的事

-   不在 V1.0 中预设某个疾病专用风险预测模型；
-   不把 ECG-R1、ECG-FM 或其他单一模型视为完整 Agent；
-   不让 LLM 持续读取每个 ECG 心搏或每个原始信号窗口；
-   不让 LLM 取代确定性信号处理、规则引擎或紧急告警通道；
-   不让 Agent 自主诊断、开药、停药或修改治疗方案；
-   不要求 V1.0 一开始就采用多 Agent 协作、复杂微服务或 Kubernetes；
-   不把内存缓存、对话历史或 JSON 文件等同于生产级患者长期存储。

------------------------------------------------------------------------

# 第一部分：系统定位与总体设计原则

## 1. 系统定位

### 1.1 ECG Agent 是什么

ECG Agent 是一个以患者为中心、以 ECG
信号为核心输入、通过纵向状态维护和专业工具调用完成持续监测与动态证据推理的智能体系统。

它由四类能力组成：

1.  **长期数据感知：** 接收连续 ECG、长程记录、间歇上传 ECG
    和相关生理信息；
2.  **患者状态维护：**
    将每次信号分析结果和临床观察组织为患者纵向时间线；
3.  **Agent 推理与工具协调：**
    根据用户查询或监测事件，决定需要读取哪些历史信息、调用哪些工具、补充哪些证据；
4.  **事件与工作流管理：**
    记录异常事件、生成结构化结果、触发人工审核并追踪后续状态。

系统不等同于一个 ECG
分类器，也不等同于一个能够调用工具的聊天机器人。它需要在多个时间尺度上持续运行，并能在不同触发条件下恢复患者上下文。

### 1.2 系统应支持的输入形式

V1.0 采用 ECG-first、multimodal-ready 的设计。

  ---------------------------------------------------------------------------------------
  输入类型                 V1.0 支持定位           说明
  ------------------------ ----------------------- --------------------------------------
  连续 ECG 流              核心                    通过 Stream Adapter 和 Window
                                                   Processor 接入

  Holter / 长程 ECG        核心                    按时间窗口回放或批量导入

  间歇上传 ECG             核心                    单次记录也进入同一患者时间线

  12 导联 ECG              支持                    保留导联、采样率和单位信息

  单导联 ECG               支持                    必须标注导联数量和适用模型

  ECG 图像 / 报告          兼容                    作为独立数据类型，不替代原始波形

  HR / HRV                 支持                    可由 ECG 工具计算，也可接收设备结果

  BP / SpO₂ / 呼吸频率     可扩展                  通过标准化 Observation 接入

  症状、药物、检查和病史   可扩展                  作为患者上下文，不默认每个任务都需要
  ---------------------------------------------------------------------------------------

### 1.3 系统的基本运行模式

V1.0
必须同时支持两种运行模式，并让两种模式共享患者状态、工具注册表和证据验证能力。

**A. Reactive Mode（查询驱动）**

由用户问题或外部应用请求触发，例如：

-   查询患者当前 ECG 状态；
-   解释最近一次异常事件；
-   比较当前与之前某段时间的 ECG；
-   查询过去一段时间的心率或节律变化；
-   查询某次告警的证据和处理状态。

基本流程：

`User Query → Context Retrieval → Planner → Tools → Validation → Replan（必要时）→ Response`

**B. Proactive Mode（信号驱动）**

由连续 ECG 或新数据触发，例如：

-   新的 ECG 窗口到达；
-   检测到候选异常事件；
-   纵向状态出现需要复核的变化；
-   数据质量持续不合格；
-   某个已配置的监测条件被触发。

基本流程：

`Signal Stream → Window Processing → State Tracking → Event Detection → Rule / Context Evaluation → Event Record → Agent Orchestration（按需）`

重要原则：Proactive Mode 不等于每个窗口都调用
LLM。信号处理、滚动状态更新和确定性规则应在低延迟路径中执行；只有需要上下文分析、证据补充或报告生成时，才唤醒
LLM Agent。

------------------------------------------------------------------------

## 2. 核心设计原则

### 2.1 双引擎，共享核心

Reactive 和 Proactive
是两种不同的触发入口，不应被实现为两套完全独立的系统。

二者共享：

-   Patient Longitudinal State；
-   Patient Context；
-   Tool Registry；
-   LLM Client；
-   Evidence / Validation Contracts；
-   Event / Alert Store；
-   Audit Trace。

两种模式的区别主要在于触发方式和执行目标，而不是各自拥有一套重复的工具和患者记忆。

### 2.2 数据平面与 Agent 控制平面分离

**数据平面（Data Plane）** 负责高频、确定性、低延迟的信号工作：

-   数据接入；
-   时间对齐；
-   Windowing；
-   Signal Quality；
-   ECG Feature Extraction；
-   Rhythm / Event Detection；
-   Rolling State Update。

**Agent 控制平面（Agent Control Plane）**
负责低频、任务驱动的推理和协调：

-   Task Understanding；
-   Planning；
-   Tool Selection；
-   Evidence Acquisition；
-   Validation；
-   Replanning；
-   Report Generation；
-   Human Handoff。

LLM 不应进入每一个信号窗口的必经路径。即使 LLM
服务不可用，基础信号处理和已经配置的确定性安全规则仍应能够运行。

### 2.3 专业计算外置，LLM 负责协调

原始 ECG 的数值测量、滤波、R 峰检测、HR / HRV
计算、节律识别和信号质量评估应由可重复、可测试的专业工具完成。

LLM 主要负责：

-   理解任务；
-   选择工具；
-   决定需要的证据；
-   解释工具结果；
-   识别信息缺口；
-   组织纵向证据；
-   生成结构化输出。

原始波形默认不直接进入 LLM Prompt。工具向 LLM
返回结构化特征、事件片段索引、质量信息和证据摘要。

### 2.4 患者长期记忆不能等同于对话历史

患者状态必须由结构化状态存储和时间线构成。对话历史只保存交互上下文，不能作为患者事实的唯一来源。

需要区分：

-   Raw Signal Reference；
-   Derived Observation；
-   Patient State Snapshot；
-   Baseline Profile；
-   Trend Snapshot；
-   Event / Alert Record；
-   Agent Task Memory；
-   Human Review Record。

### 2.5 事件触发，不是每个窗口都启动完整 Agent

Proactive Engine 应持续处理数据，但完整 Agent 工作流只在以下情况启动：

-   达到已配置的事件触发条件；
-   需要进行跨窗口或跨时间段比较；
-   出现模型冲突或证据不足；
-   用户提出查询；
-   定时任务需要生成纵向摘要；
-   有未完成的事件需要跟进。

LLM 的调用应具备触发门控、缓存、频率限制、超时和失败回退机制。

### 2.6 确定性安全通道独立于 LLM

对于已经由临床团队审核并配置的紧急规则，Proactive Engine
应能直接触发安全告警，不应等待 LLM 完成推理。

LLM
可以补充上下文、解释证据和生成报告，但不能自行撤销、降低或静默覆盖确定性安全规则触发的告警。

### 2.7 所有结论都必须保留来源和时间

每个工具结果、测量值、事件和报告结论至少应保留：

-   patient_id；
-   source_record_id / source_window_id；
-   event_time；
-   acquisition_time；
-   ingestion_time；
-   processing_time；
-   tool_name；
-   tool_version；
-   model_version（如适用）；
-   quality_status；
-   provenance；
-   uncertainty / confidence（如工具提供）。

不得将缺失数据解释为正常，也不得将过期数据描述为当前状态。

------------------------------------------------------------------------

# 第二部分：VitalAgent 代码架构参考与设计取舍

## 3. VitalAgent 实际代码结构分析

参考仓库：

-   [VitalAgent
    Repository](https://github.com/DKSEZD/VitalAgent/tree/f2206e7dd74572fc4df15ec99cac07f01abfcc1f)
-   [VitalAgent
    README](https://github.com/DKSEZD/VitalAgent/blob/f2206e7dd74572fc4df15ec99cac07f01abfcc1f/README.md)
-   [VitalAgent Paper](https://arxiv.org/abs/2605.29483)

以下内容依据上述代码快照的
README、目录树和关键源文件整理。需要区分：哪些是 VitalAgent
仓库中已经存在的实现，哪些是本 ECG Agent V1.0 准备新增或强化的设计。

### 3.1 VitalAgent 的实际目录组织

VitalAgent 的核心目录如下：

``` text
VitalAgent/
├── agent/
│   ├── reactive/
│   ├── proactive/
│   ├── tools/
│   ├── state/
│   ├── mhealth/
│   ├── data/
│   ├── encoder/
│   ├── llm/
│   ├── evaluation/
│   ├── demo/
│   ├── config.py
│   └── schemas.py
├── scripts/
│   ├── analysis/
│   └── vitalbench/
├── dataset/
│   └── vitalbench/
├── tests/
│   └── unit/
├── docs/
├── pyproject.toml
├── uv.lock
├── .env.example
└── README.md
```

它最值得借鉴的是：Reactive Engine、Proactive Engine、Tool
Registry、State、Data、Encoder、LLM Client、Evaluation 和 Tests
被明确拆分，而不是将所有功能写在一个 Agent 类中。

### 3.2 关键源文件与职责

  ----------------------------------------------------------------------------------------------------------------
  VitalAgent 源文件                            现有职责                                 ECG Agent V1.0 的借鉴方式
  -------------------------------------------- ---------------------------------------- --------------------------
  `agent/reactive/pipeline.py`                 查询驱动的完整执行流程                   保留 Reactive Engine
                                                                                        的独立入口

  `agent/reactive/planner.py`                  根据用户问题生成工具调用计划             扩展为共享任务规划能力

  `agent/reactive/validation.py`               检查工具执行完整性、字段和跨工具一致性   保留独立 Verifier

  `agent/reactive/llm_agent.py`                根据经过验证的工具结果生成回答           保留结构化响应生成

  `agent/proactive/pipeline.py`                按窗口处理连续信号并生成主动事件         作为长期监测主流程参考

  `agent/proactive/tracker.py`                 维护短、中、长时间尺度的生理状态         保留多时间尺度 Tracker

  `agent/proactive/intervention_decision.py`   合并确定性规则与 LLM 判断                保留分层决策机制

  `agent/proactive/llm_judge.py`               对需要上下文的窗口进行 LLM 判断          采用门控、缓存和限频机制

  `agent/proactive/patient_context.py`         Episode Log、Baseline、Trend             保留患者监测上下文设计
                                               Buffer、Alert Memory                     

  `agent/tools/registry.py`                    通过注册机制管理工具及参数描述           作为统一 Tool Registry
                                                                                        的基础

  `agent/state/mhealth_state_store.py`         按患者、记录和窗口维护状态时间线         扩展为持久化 State
                                                                                        Repository

  `agent/mhealth/schemas.py`                   定义结构化 MonitoringState               采用统一 Observation /
                                                                                        State Schema

  `agent/data/streaming.py`                    将长记录切成标准窗口                     保留独立 Streaming /
                                                                                        Windowing 层

  `agent/encoder/ecg_signal_processor.py`      ECG 信号处理和生理特征提取               作为 Signal Processing
                                                                                        层参考

  `agent/llm/client.py`                        统一 OpenAI-compatible LLM 调用          保留共享 LLM Client

  `agent/config.py`                            环境变量和分角色配置                     保留集中式配置管理
  ----------------------------------------------------------------------------------------------------------------

### 3.3 VitalAgent 的两个引擎值得保留

VitalAgent 的 Reactive Pipeline 采用：

`Planner → Tool Execution → Validation Gate → LLM Answer`

当验证失败时，可以根据验证问题重新规划并重新执行工具。

VitalAgent 的 Proactive Pipeline 采用：

`ECG Window → Signal Processor → Health State Tracker → Rule / LLM Judge → Intervention Decision`

两条路径共享患者生理上下文和结构化工具接口。

ECG Agent V1.0 保留这一基本思想，但增加一个共享的 Agent Core，使
Proactive 产生的事件也能够触发更完整的任务规划、证据获取和报告流程。

### 3.4 VitalAgent 的多时间尺度状态管理

VitalAgent 的 `HealthStateTracker` 采用短、中、长时间尺度的状态结构：

-   Short Window：当前心率、节律和近期状态；
-   Medium Window：聚合心率、HRV 和异常频率；
-   Long Window：基线和较长期趋势；
-   Optional Embedding Channel：用于信号表征漂移分析。

这套设计适合长期 ECG 监测。

ECG Agent V1.0
不直接固定所有窗口长度，而是将窗口长度、步长、聚合周期和基线更新策略放入
Monitoring Profile。不同设备、采样率和监测场景可以使用不同配置。

### 3.5 VitalAgent 的患者上下文设计

VitalAgent 的 `PatientContext` 包含：

1.  Episode Log：记录异常事件的开始、结束、持续时间和升级情况；
2.  Baseline Profile：保存患者个人基线；
3.  Trend Buffer：保存周期性趋势快照；
4.  Alert Memory：保存最近主动告警，支持后续解释和查询。

ECG Agent V1.0 保留这四类概念，但进一步区分：

-   运行时内存中的活动上下文；
-   持久化的患者状态和事件历史；
-   原始 ECG 文件及其存储位置；
-   Agent 单次任务的临时执行记忆。

### 3.6 必须补足的工程能力

VitalAgent
是非常有价值的架构和代码参考，但不能把其当前实现直接等同于生产级长期患者监测平台。

本 V1.0 特别补充以下能力：

  -----------------------------------------------------------------------------------------------------------
  能力                    VitalAgent 参考实现中的情况          ECG Agent V1.0 的要求
  ----------------------- ------------------------------------ ----------------------------------------------
  多引擎架构              已有 Reactive / Proactive 两条路径   保留并增加共享 Agent Core

  Tool Registry           已有注册机制                         增加严格输入/输出 Schema、权限和副作用元数据

  多尺度 Tracker          已有                                 增加持久化、断流恢复和配置化窗口

  Patient Context         有内存事件层和基线序列化             增加统一持久化接口

  State Store             当前实现包含内存状态存储和 JSONL     增加 SQLite / PostgreSQL Repository
                          加载                                 

  Streaming               已有窗口化处理和回放                 增加数据缺口、乱序、重复、断点续传和队列管理

  Alert Lifecycle         已有事件去重、恢复和告警上下文设计   统一事件状态机和通知审计

  Runtime Recovery        有离线回放和评测流程                 增加检查点、幂等处理和进程恢复

  Clinical Workflow       有告警解释和建议输出                 增加人工审核、任务接管和处理结果记录
  -----------------------------------------------------------------------------------------------------------

特别说明：VitalAgent 的 `MHealthStateStore`
是内存型状态存储，`PatientContext`
也主要是面向运行和评测的事件上下文；不能据此认为它已经实现了完整的生产级数据库、权限体系和跨进程恢复。ECG
Agent V1.0 将通过 Repository Interface 补足这一层。

------------------------------------------------------------------------

# 第三部分：ECG Agent 总体架构

## 4. 总体架构

### 4.1 架构总览

采用：

**双引擎（Reactive + Proactive）+ 共享 Agent Core + 纵向患者状态 + Tool
Registry + 独立验证 + 持久化事件工作流。**

``` mermaid
flowchart TB
    subgraph INPUT["A. Data Acquisition"]
        A1["Continuous ECG Stream"]
        A2["Holter / Long ECG Record"]
        A3["Intermittent ECG Upload"]
        A4["Clinical / Physiological Context"]
    end

    subgraph DATA["B. Data Plane"]
        B1["Data Adapter & Normalization"]
        B2["Time Alignment & Windowing"]
        B3["Signal Quality Control"]
        B4["ECG Signal Processing"]
        B5["Feature / Rhythm / Event Detection"]
        B6["Multi-timescale State Tracker"]
    end

    subgraph PROACTIVE["C. Proactive Engine"]
        C1["Event Gate"]
        C2["Rule-based Evaluation"]
        C3["Optional Contextual LLM Judge"]
        C4["Event / Alert Lifecycle"]
    end

    subgraph CORE["D. Shared Agent Core"]
        D1["Orchestrator"]
        D2["Task Understanding"]
        D3["Planner"]
        D4["Tool Router & Executor"]
        D5["Evidence Aggregator"]
        D6["Verifier"]
        D7["Replanning"]
        D8["Response Generator"]
    end

    subgraph REACTIVE["E. Reactive Engine"]
        E1["User Query / API Request"]
        E2["Context Resolver"]
    end

    subgraph SHARED["F. Shared Resources"]
        F1["Patient Longitudinal State"]
        F2["Baseline / Trend / Episode / Alert Memory"]
        F3["Tool Registry"]
        F4["LLM Client"]
        F5["Task / Monitoring Profiles"]
    end

    subgraph OUTPUT["G. Output & Workflow"]
        O1["Structured Monitoring Report"]
        O2["Event Alert"]
        O3["Human Review"]
        O4["Follow-up / Unresolved Task"]
        O5["Audit & Observability"]
    end

    INPUT --> B1 --> B2 --> B3 --> B4 --> B5 --> B6 --> C1
    C1 --> C2 --> C3 --> C4
    C4 --> D1
    E1 --> E2 --> D1
    SHARED <--> DATA
    SHARED <--> CORE
    SHARED <--> PROACTIVE
    D1 --> D2 --> D3 --> D4 --> D5 --> D6
    D6 -->|Evidence insufficient| D7 --> D3
    D6 -->|Validated| D8
    D8 --> OUTPUT
    C4 --> O2
    O2 --> O3 --> O4
    O4 --> F1
    O5 --- CORE
```

### 4.2 架构层级与职责

  --------------------------------------------------------------------------------------
  层级                    模块                    主要职责
  ----------------------- ----------------------- --------------------------------------
  数据接入层              Data Adapter            读取连续、批量和间歇 ECG 数据

  数据处理层              Windowing / QC / Signal 处理波形、质量、测量和特征
                          Processor               

  状态维护层              Tracker / Patient State 更新短期、中期、长期状态

  主动监测层              Proactive Engine        检测事件、执行规则、管理告警

  查询处理层              Reactive Engine         处理用户问题和外部查询

  Agent 核心层            Orchestrator / Planner  组织任务、规划工具和动态执行
                          / Executor              

  工具层                  Tool Registry           管理专业工具及其调用契约

  验证层                  Evidence Aggregator /   验证数据、时间、来源、完整性和一致性
                          Verifier                

  记忆层                  State Store / Patient   保存患者时间线、基线、事件和任务
                          Context                 

  工作流层                Alert / Review /        管理通知、审核、未完成任务和反馈
                          Follow-up               
  --------------------------------------------------------------------------------------

### 4.3 两个引擎的边界

**Proactive Engine 不负责完成所有复杂临床推理。**

它负责高频窗口处理、状态更新、事件检测和必要的即时安全触发。

**Reactive Engine 不负责持续读取信号流。**

它负责用户查询、历史分析、事件解释和任务请求。

**Shared Agent Core 不直接处理每个原始信号窗口。**

它接收结构化任务和证据，根据需要调用工具。

------------------------------------------------------------------------

# 第四部分：数据接入与信号处理

## 5. Data Acquisition 与数据标准化

### 5.1 数据接入模块

建议将数据源分为三类：

  ----------------------------------------------------------------------------------
  数据来源                接入方式                示例
  ----------------------- ----------------------- ----------------------------------
  Streaming Source        实时或准实时读取        设备
                                                  SDK、WebSocket、文件流、设备网关

  Record Source           批量加载                WFDB、CSV、EDF、DICOM 等

  Clinical Context Source API / 数据库查询        病史、药物、检查报告、生命体征
  ----------------------------------------------------------------------------------

每个数据源通过独立 Adapter 转换成内部统一的数据契约。不要让 Planner 或
LLM 直接依赖某个数据集的原始字段命名。

### 5.2 Signal Window 设计

连续 ECG 进入 Agent 前，先转化为标准化 Window。

建议字段：

  字段                                      含义
  ----------------------------------------- ----------------------------
  `window_id`                               窗口唯一 ID
  `patient_id`                              去标识化患者 ID
  `monitoring_context_id`                   本次监测上下文 ID
  `stream_id`                               数据流 ID
  `record_id`                               原始记录 ID
  `window_index`                            当前窗口序号
  `sample_start` / `sample_end`             原始采样索引范围
  `window_start_time` / `window_end_time`   窗口时间范围
  `stream_offset_s`                         相对于记录起点的时间偏移
  `sampling_rate_hz`                        采样率
  `lead_names`                              导联名称
  `signal_unit`                             信号单位
  `signal_ref`                              原始信号位置或对象存储引用
  `quality_status`                          质量状态
  `continuity_status`                       是否连续、是否存在缺口
  `source_metadata`                         设备、数据源和导入信息

V1.0
应同时保留绝对时间和相对偏移。数据集若做过去标识化或时间偏移，应尊重数据集原有时间关系，不能推断真实采集日期。

### 5.3 时间戳必须区分

至少区分：

-   `event_time`：生理事件实际发生时间；
-   `acquisition_time`：设备采集时间；
-   `ingestion_time`：系统收到数据的时间；
-   `processing_time`：算法处理时间；
-   `availability_time`：该数据在某个决策时点是否已经可用；
-   `created_at`：系统记录创建时间。

所有纵向比较和历史决策必须基于正确的时间锚点。不能用决策发生之后才获得的数据反向支持此前的判断。

### 5.4 Windowing 策略

Windowing 配置不能在代码中写死。

建议每个 Monitoring Profile 定义：

``` yaml
monitoring_profile:
  profile_id: default_ecg_stream
  modality: ecg
  window_seconds: 10
  stride_seconds: 10
  drop_incomplete_window: true
  gap_policy: mark_discontinuity
  out_of_order_policy: bounded_reorder
  duplicate_policy: idempotent_dedup
```

上述数值仅为工程配置示例，不代表临床阈值或适用于所有设备的最佳窗口长度。

Windowing 层需要处理：

-   采样率不一致；
-   窗口不完整；
-   数据重复；
-   数据乱序；
-   设备断流；
-   患者或记录切换；
-   时间戳缺失；
-   导联变化；
-   采集设备变化。

发生时间缺口时，应中断当前连续事件计时和短期窗口累积，但不能删除患者历史状态。

------------------------------------------------------------------------

## 6. ECG Signal Processing 与模型接口

### 6.1 信号处理工具

建议将信号处理和模型推理分开管理。

  -------------------------------------------------------------------------------
  工具                         输入                    输出
  ---------------------------- ----------------------- --------------------------
  `ecg_loader`                 record_id / signal_ref  波形、元数据

  `lead_validator`             ECG、lead_names         导联检查结果

  `ecg_quality_assessor`       ECG Window              质量等级、问题和可用区间

  `ecg_preprocessor`           ECG、配置               处理后波形和处理日志

  `r_peak_detector`            ECG Window              R 峰位置和检测质量

  `heart_rate_analyzer`        R 峰 / RR               HR、HR 曲线

  `hrv_analyzer`               NN / RR intervals       HRV 指标

  `ecg_interval_measurement`   ECG                     PR、QRS、QT、QTc 等

  `rhythm_detector`            ECG / RR                节律候选和时间区间

  `morphology_analyzer`        ECG                     波形形态特征

  `ecg_fm_adapter`             符合模型输入要求的 ECG  模型表征或任务输出

  `ecg_r1_adapter`             符合模型输入要求的 ECG  ECG 解释和证据文本
                               / 图像                  
  -------------------------------------------------------------------------------

每个工具必须明确支持的导联数、采样率、单位、窗口长度和输入格式。

不能把单导联 ECG 伪装成 12 导联 ECG，也不能因为某个模型在 12
导联测试集上表现良好，就默认它适用于运动单导联数据。

### 6.2 ECG-FM 与 ECG-R1 的定位

ECG-FM 和 ECG-R1 都是专业工具，而不是 Agent 本身。

-   ECG-FM 可以作为信号表征、分类或经过验证的下游预测工具；
-   ECG-R1 可以作为 ECG 解释和证据提取工具；
-   传统信号处理算法负责可重复的数值计算；
-   Planner 根据当前任务选择适用工具；
-   Verifier 检查输入规格、输出完整性和结果冲突。

不要要求所有任务都同时调用 ECG-FM 和
ECG-R1。工具选择应由任务需要和模型适用范围决定。

### 6.3 信号质量必须贯穿整个证据链

质量检查不应只在数据接入时执行一次。

建议保留：

1.  原始信号质量；
2.  预处理后质量；
3.  模型输入质量；
4.  工具输出质量；
5.  当前窗口是否可用于纵向比较。

质量工具应返回：

``` json
{
  "window_id": "window_000123",
  "quality_status": "usable_with_caution",
  "issues": ["motion_artifact", "intermittent_signal_dropout"],
  "usable_intervals": [
    {"start_s": 0.0, "end_s": 8.0}
  ],
  "analysis_allowed": true,
  "recommended_action": "review_signal_and_check_adjacent_windows"
}
```

以上仅为数据契约示例，不代表通用临床质量阈值。

------------------------------------------------------------------------

# 第五部分：Patient Longitudinal State 与 Memory

## 7. 患者纵向状态设计

### 7.1 为什么需要独立的 Patient State

长期监测 Agent 不能每次都从头读取所有历史 ECG，也不能仅依靠 LLM
上下文窗口记住患者。

需要将患者信息组织为可查询、可更新、可追溯的结构化时间线。

建议将 Patient State 分为六类：

  --------------------------------------------------------------------------
  状态类别                            内容
  ----------------------------------- --------------------------------------
  Patient Baseline                    患者基础信息、基线 HR / HRV、基线 ECG
                                      特征和基线建立状态

  Signal Timeline                     ECG 记录、窗口索引、设备和采集信息

  Derived State                       HR、HRV、节律、测量、质量和模型输出

  Trend State                         短期、中期和长期趋势摘要

  Event / Alert State                 异常事件、告警、升级、恢复和处理状态

  Task State                          Agent
                                      已执行任务、未完成事项和人工审核结果
  --------------------------------------------------------------------------

### 7.2 建议的数据关系

``` text
Patient
 ├── Patient Profile
 ├── Monitoring Contexts
 │    ├── Device / Stream Metadata
 │    ├── Signal Records
 │    │    └── Signal Windows
 │    ├── Derived Observations
 │    ├── State Snapshots
 │    ├── Baseline Profiles
 │    ├── Trend Snapshots
 │    └── Event Episodes
 │         ├── Alert Records
 │         ├── Evidence References
 │         ├── Human Reviews
 │         └── Follow-up Records
 ├── Agent Tasks
 │    ├── Plans
 │    ├── Tool Calls
 │    ├── Validation Results
 │    └── Reports
 └── Clinical Context
      ├── Diagnoses
      ├── Medication Timeline
      ├── Measurements
      └── Clinical Documents
```

### 7.3 三种 Memory

**A. Task Memory**

只负责单次 Agent 任务：

-   当前 task_id；
-   触发来源；
-   当前目标；
-   时间锚点；
-   已读取的患者状态；
-   已调用工具；
-   工具结果；
-   证据缺口；
-   当前计划；
-   验证问题；
-   重规划次数；
-   人工审核状态；
-   停止条件。

任务结束后，Task Memory 可以归档为执行
Trace，但不能代替患者长期事实记录。

**B. Patient Longitudinal Memory**

负责患者级长期信息：

-   历史 ECG 记录索引；
-   多时间尺度生理状态；
-   个人基线；
-   历史异常 Episode；
-   历史 Alert；
-   临床上下文；
-   未完成的 follow-up；
-   已审核的临床处理结果。

**C. Procedural Memory**

保存经过验证的系统使用规则：

-   哪些工具适用于单导联或多导联；
-   哪些任务必须先进行质量检查；
-   哪些工具输出需要人工复核；
-   哪些数据缺失会阻止某类判断；
-   哪些规则版本已被临床团队审核；
-   哪些工具失败需要回退到替代工具。

Procedural Memory 不应自动从一次未经验证的模型输出中学习并改变临床规则。

### 7.4 多时间尺度 Tracker

建议沿用 VitalAgent 的短、中、长窗口思想，但将时间窗口配置化。

  ------------------------------------------------------------------------------------
  层级                    作用                    典型内容
  ----------------------- ----------------------- ------------------------------------
  Short-term              近期即时状态            HR、RR、当前节律、短期异常持续时间

  Medium-term             局部趋势                HR / HRV 统计、异常频率、节律变化

  Long-term               患者基线和长期趋势      Resting HR baseline、HRV
                                                  trend、异常事件频率、个人状态变化
  ------------------------------------------------------------------------------------

注意：

-   窗口长度由 Monitoring Profile 定义；
-   缺失数据不能自动填充为正常；
-   时间缺口应重置依赖连续性的短期统计；
-   长期历史不能因断流而清空；
-   基线更新必须有质量门控；
-   出现异常、质量差或临床标记的窗口不应无条件进入正常基线；
-   基线更新策略必须保留版本和更新记录。

### 7.5 Patient Context 与持久化 State Store 的区别

建议明确区分：

  ---------------------------------------------------------------------------------------------
  模块                    作用                                          生命周期
  ----------------------- --------------------------------------------- -----------------------
  `PatientContext`        当前监测过程的活动上下文、滚动状态、Episode   运行时
                          和最近告警                                    

  `StateRepository`       持久化患者观察、状态快照、事件和历史记录      长期

  `TaskMemory`            单次 Agent 执行上下文                         单次任务 / 可归档

  `RawSignalRepository`   原始 ECG 文件和波形位置                       按数据保留策略
  ---------------------------------------------------------------------------------------------

PatientContext
可以使用内存和环形缓冲区提高速度，但必须定期将关键状态、事件和检查点写入持久化存储。

------------------------------------------------------------------------

# 第六部分：Proactive Engine------长期主动监测引擎

## 8. Proactive Engine 的内部设计

### 8.1 核心处理流程

``` mermaid
flowchart TD
    A["Incoming ECG Window"] --> B["Window Validation"]
    B --> C["Signal Quality Assessment"]
    C --> D["Signal Processing"]
    D --> E["Feature Extraction"]
    E --> F["Health State Tracker"]
    F --> G["Event Candidate Detector"]
    G --> H["Deterministic Rule Engine"]
    H --> I{"Need Contextual Evaluation?"}
    I -->|No| J["Rule Decision"]
    I -->|Yes| K["Gated LLM Judge"]
    K --> L["Decision Merger"]
    J --> L
    L --> M["Event / Alert Lifecycle"]
    M --> N["Persist State and Event"]
    N --> O{"Need Agent Task?"}
    O -->|No| P["Continue Monitoring"]
    O -->|Yes| Q["Publish Trigger Event"]
    Q --> R["Shared Agent Orchestrator"]
```

### 8.2 模块职责

  ------------------------------------------------------------------------
  模块                                职责
  ----------------------------------- ------------------------------------
  `stream_window_processor`           接收并验证每个窗口

  `signal_quality_gate`               判断窗口是否可用于后续分析

  `signal_processor`                  计算 ECG 特征

  `health_state_tracker`              更新短、中、长期状态

  `event_candidate_detector`          发现候选异常事件

  `rule_engine`                       执行确定性、版本化规则

  `llm_judge`                         对需要上下文判断的事件进行补充分析

  `intervention_decision`             合并规则和上下文判断

  `alert_lifecycle`                   去重、确认、升级、恢复和关闭

  `patient_context`                   维护活动 Episode、Baseline、Trend 和
                                      Alert Memory

  `proactive_pipeline`                协调整条主动监测路径

  `replay`                            离线回放和可复现实验
  ------------------------------------------------------------------------

### 8.3 Event Candidate 与 Alert 必须分开

信号检测器产生的候选事件，不应直接等同于已经发送给用户或临床人员的告警。

建议分为：

1.  `candidate`：检测器发现候选信号；
2.  `under_review`：等待质量或上下文确认；
3.  `confirmed`：达到已配置的确认条件；
4.  `active`：事件仍然持续；
5.  `escalated`：事件等级上升；
6.  `resolved`：事件条件已恢复；
7.  `closed`：后续审核和工作流已完成。

部分紧急规则可以在确认后立即触发安全告警，不必等待 LLM 参与。

### 8.4 Event / Alert 去重与恢复

Proactive Engine
必须避免同一个持续事件在连续多个窗口中重复发送大量告警。

建议具备：

-   Event Identity；
-   Episode Start / End；
-   Consecutive Confirmation；
-   Hysteresis；
-   Recovery Condition；
-   Notification Cooldown；
-   Urgency Escalation；
-   Re-alert Policy；
-   Duplicate Suppression；
-   Alert Acknowledgement。

同一个事件持续存在时，应更新同一个
Episode；只有满足恢复条件后再次发生，才创建新的 Episode。

### 8.5 LLM Judge 的调用策略

LLM Judge 是可选上下文判断层，不是实时监测的必经组件。

建议在以下情况触发：

-   规则命中但需要结合患者历史解释；
-   多个工具给出冲突结果；
-   异常持续时间或组合条件需要上下文；
-   需要生成告警解释或结构化报告；
-   定时纵向总结需要自然语言组织。

应设置：

-   `judge_gate`；
-   `max_calls_per_interval`；
-   `cache_ttl`；
-   `timeout`；
-   `retry_limit`；
-   `fallback_policy`。

如果 LLM 不可用，确定性监测和已审核的安全规则继续运行。

------------------------------------------------------------------------

# 第七部分：Reactive Engine 与共享 Agent Core

## 9. Reactive Engine

### 9.1 Reactive Pipeline

``` mermaid
flowchart TD
    A["User Query / API Request"] --> B["Intent and Context Resolution"]
    B --> C["Load Patient State"]
    C --> D["Shared Planner"]
    D --> E["Tool Router"]
    E --> F["Tool Executor"]
    F --> G["Evidence Aggregator"]
    G --> H["Verifier"]
    H --> I{"Valid and Sufficient?"}
    I -->|No, Recoverable| J["Replan"]
    J --> D
    I -->|No, Not Recoverable| K["Safe Failure / Human Handoff"]
    I -->|Yes| L["Response Generator"]
    L --> M["Structured Response"]
```

### 9.2 Reactive Engine 的职责

-   接收自然语言查询或 API 任务；
-   识别患者、监测上下文和时间范围；
-   查询患者纵向状态；
-   生成工具调用计划；
-   调用工具；
-   验证结果；
-   必要时重新规划；
-   生成结构化回答；
-   记录查询 Trace。

Reactive Engine 不直接读取整段原始 ECG 波形。它通过 Tool Registry 调用
ECG 分析和时间线查询工具。

------------------------------------------------------------------------

## 10. Shared Agent Core

### 10.1 为什么需要 Shared Agent Core

VitalAgent 的 Reactive Planner 和 Proactive Judge
分别处理查询驱动与信号驱动的任务。

ECG Agent V1.0 在此基础上进一步明确：Proactive
事件在触发后，也可能需要执行一组多步骤证据获取任务。

因此，建议将通用任务执行能力抽离为共享 Agent Core：

-   Orchestrator；
-   Task Understanding；
-   Planner；
-   Tool Router；
-   Tool Executor；
-   Evidence Aggregator；
-   Verifier；
-   Replanner；
-   Response Generator。

Reactive 和 Proactive 只负责将不同来源的触发转换为标准化 Agent Task。

### 10.2 Orchestrator

Orchestrator 负责：

1.  接收 User Query、Event Trigger 或 Scheduled Task；
2.  创建唯一 `run_id` 和 `task_id`；
3.  解析患者和 Monitoring Context；
4.  加载当前 Patient State；
5.  选择适用 Task Profile；
6.  启动 Planner；
7.  管理工具调用；
8.  管理验证和重规划；
9.  判断是否需要人工接管；
10. 保存完整执行 Trace。

### 10.3 Planner

Planner 不是简单选择一个工具，而是需要生成可执行的结构化计划。

输入：

-   当前任务目标；
-   触发来源；
-   患者状态快照；
-   当前时间锚点；
-   已有证据；
-   缺失证据；
-   可用工具及其 Schema；
-   Task Profile；
-   安全和权限约束。

输出：

-   Task Type；
-   Objective；
-   Required Evidence；
-   Planned Tool Calls；
-   Tool Dependencies；
-   Expected Output；
-   Stop Conditions；
-   Human Review Conditions；
-   Retry Budget。

示例：

``` json
{
  "task_id": "task_00021",
  "trigger_type": "proactive_event",
  "patient_id": "patient_001",
  "monitoring_context_id": "monitoring_001",
  "objective": "review_new_rhythm_event_in_patient_context",
  "anchor_time": "2026-12-02T10:15:30Z",
  "required_evidence": [
    "event_window",
    "ecg_quality",
    "rhythm_analysis",
    "recent_patient_baseline",
    "previous_related_events"
  ],
  "planned_tools": [
    "load_ecg_window",
    "assess_ecg_quality",
    "analyze_rhythm",
    "get_patient_baseline",
    "get_recent_events"
  ],
  "stop_condition": "required_evidence_validated_or_human_handoff",
  "human_review_required": true
}
```

以上为接口示例，不代表特定临床事件的诊断路径。

### 10.4 Replanning

出现以下情况时可以重新规划：

-   工具失败；
-   关键字段缺失；
-   信号质量不合格；
-   证据不足；
-   工具结果冲突；
-   数据源不可用；
-   需要替代工具；
-   新证据改变了当前任务所需步骤。

重规划必须有最大次数和总执行时间上限。不可恢复的问题应停止自动执行并返回明确原因。

### 10.5 Stop Conditions

每个 Task 必须有明确停止条件：

-   必需证据已经获得并通过验证；
-   进一步调用工具不会增加必要信息；
-   达到最大调用次数或时间预算；
-   关键数据无法获得；
-   出现需要人工接管的情况；
-   模型或工具冲突无法解决；
-   任务超出当前 Tool Profile 的适用范围。

------------------------------------------------------------------------

# 第八部分：Tool Registry 与专业工具设计

## 11. Tool Registry

### 11.1 统一工具注册

借鉴 VitalAgent 的 Decorator Registry 思路，但 V1.0 应增加更严格的契约。

建议每个 Tool 注册：

  字段                     含义
  ------------------------ --------------------
  `name`                   唯一工具名
  `description`            工具功能
  `input_schema`           输入 Schema
  `output_schema`          输出 Schema
  `category`               工具类别
  `supported_modalities`   支持的信号类型
  `supported_leads`        支持的导联规格
  `input_requirements`     输入要求
  `limitations`            不适用场景
  `side_effect`            是否产生外部副作用
  `requires_approval`      是否需要人工确认
  `timeout_s`              超时时间
  `idempotent`             是否幂等
  `version`                工具版本
  `enabled`                是否启用

工具注册表应同时用于运行时调用、Planner Prompt 生成、权限检查和测试。

### 11.2 工具分类

V1.0 只建立通用工具组，不预设具体疾病任务。

  ----------------------------------------------------------------------------------------------------------
  工具组                  示例工具                                                   职责
  ----------------------- ---------------------------------------------------------- -----------------------
  ECG I/O                 `ecg_loader`、`list_ecg_records`                           数据读取和记录查询

  Signal QC               `ecg_quality_assessor`、`lead_validator`                   信号质量

  ECG Measurement         `heart_rate_analyzer`、`ecg_interval_measurement`          数值测量

  Rhythm Analysis         `rhythm_detector`、`episode_analyzer`                      节律和事件

  Model Adapter           `ecg_fm_adapter`、`ecg_r1_adapter`                         专业模型调用

  Longitudinal            `get_patient_timeline`、`compare_time_windows`             纵向比较

  State Access            `get_current_state`、`get_baseline`、`get_recent_events`   患者状态查询

  Proactive Context       `get_recent_alerts`、`explain_event`                       告警上下文

  Clinical Context        `get_medication_timeline`、`get_lab_results`               临床数据查询

  Knowledge               `medical_knowledge_search`                                 医学知识检索

  Reporting               `generate_structured_report`                               结构化报告

  Workflow                `create_review_task`、`update_followup_status`             工作流任务管理
  ----------------------------------------------------------------------------------------------------------

### 11.3 Tool Result 统一格式

所有工具必须返回统一结果，避免 Planner 和 Verifier
处理不同工具时出现大量特殊分支。

``` json
{
  "tool_name": "heart_rate_analyzer",
  "tool_version": "0.1.0",
  "status": "success",
  "patient_id": "patient_001",
  "source_record_id": "ecg_record_001",
  "source_window_id": "window_000123",
  "data": {
    "mean_hr_bpm": 82.4,
    "min_hr_bpm": 61.0,
    "max_hr_bpm": 118.0
  },
  "quality_status": "usable",
  "provenance": {
    "algorithm": "r_peak_based_hr",
    "algorithm_version": "0.1.0"
  },
  "warnings": [],
  "error": null,
  "execution_time_ms": 35
}
```

`status` 建议至少支持：

-   `success`；
-   `partial`；
-   `unavailable`；
-   `invalid_input`；
-   `failed`；
-   `timeout`。

缺失、不可用和失败必须明确区分，不能统一映射为数值 0 或正常状态。

### 11.4 工具权限与副作用

工具可分为：

-   Read-only Tool：读取 ECG、患者状态和历史事件；
-   Compute Tool：执行信号分析和模型推理；
-   State Update Tool：写入派生状态或事件；
-   Workflow Tool：创建审核、通知或随访任务；
-   External Action Tool：对外部系统产生实际动作。

Planner
可以自动选择经过授权的只读和计算工具。涉及外部通知、修改临床记录或其他有副作用的工具时，必须遵循显式权限和人工审批策略。

------------------------------------------------------------------------

# 第九部分：Evidence Aggregator 与 Verifier

## 12. Evidence Aggregator

Evidence Aggregator 将多个工具结果转换为统一证据集合。

每条 Evidence 至少包含：

-   `evidence_id`；
-   `patient_id`；
-   `source_record_id`；
-   `source_window_id`；
-   `event_time_range`；
-   `tool_name`；
-   `tool_version`；
-   `finding_type`；
-   `value`；
-   `unit`；
-   `quality_status`；
-   `confidence`（若工具提供）；
-   `provenance`；
-   `limitations`。

Evidence Aggregator
不负责将冲突结果强行合并成一个确定结论。冲突应保留并交给 Verifier 处理。

## 13. Verifier

Verifier 应独立于 Planner，至少检查以下维度。

### 13.1 计划完整性

-   计划中的必要步骤是否执行；
-   是否存在缺失结果；
-   是否遗漏必需工具；
-   是否达到任务要求的证据覆盖率。

### 13.2 工具执行与 Schema

-   工具是否成功执行；
-   输出是否符合 Schema；
-   必需字段是否存在；
-   单位和数据类型是否正确；
-   是否存在空值被误解为正常值。

### 13.3 患者和来源一致性

-   patient_id 是否一致；
-   record_id / window_id 是否匹配；
-   是否将其他患者的数据错误关联；
-   是否存在重复记录；
-   是否使用了错误设备或导联信息。

### 13.4 时间一致性

-   输入数据是否在任务时间锚点之前可用；
-   是否混淆 event_time 和 ingestion_time；
-   是否将未来数据用于历史判断；
-   是否将不同记录时间错误拼接；
-   是否出现时间缺口但仍计算连续事件时长。

### 13.5 信号质量与适用范围

-   ECG 质量是否满足工具输入要求；
-   模型是否支持当前导联数和采样率；
-   运动伪差是否影响结果；
-   当前模型是否适用于该信号类型；
-   是否将低质量信号的输出当作可靠证据。

### 13.6 跨工具一致性

例如：

-   HR 与 RR interval 是否明显矛盾；
-   节律模型与独立分析工具是否冲突；
-   信号质量较差时是否仍然输出确定性结论；
-   同一事件的时间范围是否一致；
-   当前状态与历史状态是否出现无法解释的突变。

### 13.7 安全与不确定性

-   是否违反已经审核的规则；
-   是否超出工具或模型适用范围；
-   是否提出未经授权的外部操作；
-   是否在证据不足时输出确定性判断；
-   是否需要人工审核或拒绝回答。

Verifier 的结果应为结构化 `ValidationResult`，包括
`passed`、`issues`、`coverage`、`uncertainty` 和
`human_review_required`。

------------------------------------------------------------------------

# 第十部分：事件、告警和反馈工作流

## 14. Event / Alert Management

### 14.1 事件记录

建议事件对象包含：

``` json
{
  "event_id": "event_00031",
  "patient_id": "patient_001",
  "monitoring_context_id": "monitoring_001",
  "event_type": "rhythm_event_candidate",
  "status": "active",
  "start_time": "2026-12-02T10:15:20Z",
  "last_update_time": "2026-12-02T10:16:10Z",
  "end_time": null,
  "urgency": "medium",
  "triggered_rules": ["rule_001"],
  "evidence_refs": ["evidence_001", "evidence_002"],
  "source_window_ids": ["window_123", "window_124"],
  "agent_task_id": "task_00021",
  "human_review_status": "pending",
  "resolution": null
}
```

### 14.2 Alert 与 Event 的区别

-   Event 表示系统识别到的异常或值得跟踪的状态变化；
-   Alert 表示系统依据配置的规则和策略，向某个接收方发出的通知；
-   Human Review 表示人工确认、补充信息或处理事件的记录；
-   Follow-up 表示事件后续需要完成的任务。

一个 Event 可以对应多次状态更新，但不一定每个窗口都生成新的 Alert。

### 14.3 告警生命周期

建议统一状态：

`created → acknowledged → under_review → action_recorded → resolved → closed`

如事件持续存在或风险升级，可以在同一 Event 下更新 urgency 和
evidence，而不是重复创建多个无关告警。

### 14.4 反馈写回

人工审核结果必须记录：

-   reviewer_id / role；
-   review_time；
-   reviewed_event_id；
-   reviewed_evidence；
-   reviewer_decision；
-   action_taken；
-   follow-up_required；
-   resolution_status。

LLM
生成的建议不能自动写成已执行的临床行动。只有获得真实的人工或系统反馈后，才能更新对应工作流状态。

------------------------------------------------------------------------

# 第十一部分：核心 Schema 与接口

## 15. 建议的核心数据契约

### 15.1 AgentRunState

``` python
class AgentRunState:
    run_id: str
    task_id: str
    trigger_type: str
    patient_id: str
    monitoring_context_id: str | None
    task_profile_id: str | None
    anchor_time: str

    patient_state_snapshot: dict
    task_objective: str
    required_evidence: list
    missing_evidence: list

    plan: dict | None
    tool_calls: list
    tool_results: list

    evidence: list
    validation_result: dict | None
    replanning_count: int

    response: dict | None
    human_review_required: bool
    execution_status: str
```

### 15.2 MonitoringStateSnapshot

``` python
class MonitoringStateSnapshot:
    patient_id: str
    monitoring_context_id: str
    snapshot_time: str

    short_state: dict
    medium_state: dict
    long_state: dict

    baseline_profile_id: str | None
    recent_event_ids: list
    recent_alert_ids: list

    data_coverage: dict
    signal_quality_summary: dict
    provenance: list
```

### 15.3 ToolResult

``` python
class ToolResult:
    run_id: str
    step_id: str
    tool_name: str
    tool_version: str

    status: str
    input_refs: list
    data: dict
    quality_status: str | None
    provenance: dict

    warnings: list
    error: dict | None
    execution_time_ms: int
```

### 15.4 EventRecord

``` python
class EventRecord:
    event_id: str
    patient_id: str
    monitoring_context_id: str

    event_type: str
    status: str
    start_time: str
    end_time: str | None

    urgency: str
    triggered_rules: list
    evidence_refs: list
    source_window_ids: list

    alert_ids: list
    human_review_status: str
    resolution: dict | None
```

以上为接口级伪代码，实际实现时使用 Pydantic 或等价的强类型
Schema，并为字段增加枚举、校验和版本迁移规则。

------------------------------------------------------------------------

# 第十二部分：代码仓库组织结构

## 16. 推荐的 ECG Agent V1.0 项目目录

以下是本项目建议采用的目录结构。它借鉴 VitalAgent
的模块化组织，但不是对其目录的机械复制；其中 `core/`、持久化 Repository
和统一事件工作流是 ECG Agent V1.0 的扩展。

``` text
ecg-agent/
│
├── README.md
├── pyproject.toml
├── uv.lock
├── .env.example
├── .gitignore
│
├── configs/
│   ├── app.yaml
│   ├── llm_profiles.yaml
│   ├── monitoring_profiles/
│   │   ├── default_ecg_stream.yaml
│   │   └── offline_replay.yaml
│   └── task_profiles/
│       └── README.md
│
├── agent/
│   ├── __init__.py
│   ├── config.py
│   ├── schemas.py
│   │
│   ├── core/
│   │   ├── __init__.py
│   │   ├── orchestrator.py
│   │   ├── planner.py
│   │   ├── tool_router.py
│   │   ├── tool_executor.py
│   │   ├── evidence_aggregator.py
│   │   ├── verifier.py
│   │   ├── replanner.py
│   │   └── response_generator.py
│   │
│   ├── reactive/
│   │   ├── __init__.py
│   │   ├── pipeline.py
│   │   ├── query_router.py
│   │   └── prompts/
│   │       ├── planner_system.txt
│   │       └── response_system.txt
│   │
│   ├── proactive/
│   │   ├── __init__.py
│   │   ├── pipeline.py
│   │   ├── tracker.py
│   │   ├── event_detector.py
│   │   ├── rhythm_classifier.py
│   │   ├── rule_engine.py
│   │   ├── intervention_decision.py
│   │   ├── llm_judge.py
│   │   ├── alert_lifecycle.py
│   │   ├── patient_context.py
│   │   ├── aggregator.py
│   │   ├── replay.py
│   │   └── guidelines/
│   │
│   ├── tools/
│   │   ├── __init__.py
│   │   ├── registry.py
│   │   ├── ecg/
│   │   │   ├── loader.py
│   │   │   ├── quality.py
│   │   │   ├── measurement.py
│   │   │   ├── rhythm.py
│   │   │   └── morphology.py
│   │   ├── signal/
│   │   │   ├── heart_rate.py
│   │   │   ├── hrv.py
│   │   │   └── signal_quality.py
│   │   ├── longitudinal/
│   │   │   ├── timeline.py
│   │   │   ├── comparison.py
│   │   │   └── trend.py
│   │   ├── context/
│   │   │   ├── patient_history.py
│   │   │   ├── medication.py
│   │   │   └── clinical_records.py
│   │   └── proactive/
│   │       ├── recent_events.py
│   │       └── alert_context.py
│   │
│   ├── data/
│   │   ├── __init__.py
│   │   ├── contracts.py
│   │   ├── streaming.py
│   │   ├── record_repository.py
│   │   ├── loaders/
│   │   └── adapters/
│   │       ├── wfdb_adapter.py
│   │       ├── csv_adapter.py
│   │       └── device_adapter.py
│   │
│   ├── encoder/
│   │   ├── __init__.py
│   │   ├── ecg_signal_processor.py
│   │   ├── ecg_model_runtime.py
│   │   └── ecgfounder_runtime.py
│   │
│   ├── state/
│   │   ├── __init__.py
│   │   ├── schemas.py
│   │   ├── repository.py
│   │   ├── memory_store.py
│   │   ├── sqlite_store.py
│   │   ├── postgres_store.py
│   │   └── migrations/
│   │
│   ├── llm/
│   │   ├── __init__.py
│   │   ├── client.py
│   │   └── profiles.py
│   │
│   ├── tasks/
│   │   ├── __init__.py
│   │   ├── base.py
│   │   ├── registry.py
│   │   └── profiles/
│   │
│   ├── workflows/
│   │   ├── __init__.py
│   │   ├── alert_manager.py
│   │   ├── human_review.py
│   │   ├── followup.py
│   │   └── notification.py
│   │
│   ├── evaluation/
│   │   ├── reactive/
│   │   ├── proactive/
│   │   ├── longitudinal/
│   │   └── system/
│   │
│   └── demo/
│       ├── live_session.py
│       └── data_sources.py
│
├── datasets/
│   ├── README.md
│   ├── manifests/
│   ├── sample/
│   └── raw/                 # 不提交真实原始数据
│
├── scripts/
│   ├── data/
│   ├── replay/
│   └── evaluation/
│
├── tests/
│   ├── unit/
│   │   ├── data/
│   │   ├── encoder/
│   │   ├── proactive/
│   │   ├── reactive/
│   │   ├── core/
│   │   ├── state/
│   │   └── tools/
│   ├── integration/
│   ├── contract/
│   └── fixtures/
│
└── docs/
    ├── architecture.md
    ├── data_schema.md
    ├── tool_registry.md
    ├── monitoring_profiles.md
    └── safety_and_privacy.md
```

### 16.1 目录组织原则

-   `core/`：放置两种运行模式共享的 Agent 任务执行能力；
-   `reactive/`：放置用户查询入口及查询驱动 Pipeline；
-   `proactive/`：放置连续监测、状态跟踪、事件检测和主动告警；
-   `tools/`：放置可独立测试和注册的专业工具；
-   `data/`：放置原始数据读取、数据适配、窗口化和记录访问；
-   `encoder/`：放置信号处理器和模型运行时；
-   `state/`：放置持久化状态 Schema 和 Repository；
-   `llm/`：统一管理模型调用和分角色配置；
-   `tasks/`：未来不同临床任务的可插拔适配；
-   `workflows/`：放置告警、人工审核和随访流程；
-   `evaluation/`：分别评价 Reactive、Proactive、Longitudinal 和
    System；
-   `tests/`：目录结构尽量与被测模块保持对应。

### 16.2 目录中哪些内容是 V1 必须实现的

第一阶段不需要一次性创建所有空目录。

**V1 必须实现：**

-   `agent/core/`；
-   `agent/reactive/`；
-   `agent/proactive/`；
-   `agent/tools/`；
-   `agent/data/`；
-   `agent/encoder/`；
-   `agent/state/`；
-   `agent/llm/`；
-   `tests/unit/`；
-   `scripts/replay/`。

**可以先定义接口、后续再实现：**

-   `postgres_store.py`；
-   `tasks/profiles/`；
-   `workflows/notification.py` 的外部通知集成；
-   真实设备 Adapter；
-   复杂知识检索；
-   生产级多节点部署。

------------------------------------------------------------------------

# 第十三部分：关键模块内部接口

## 17. 核心模块的接口设计

### 17.1 Streaming Adapter

职责：将不同来源的 ECG 记录转换为统一 Window。

``` python
class ECGStreamAdapter:
    def open_stream(self, source_config):
        ...

    def iter_windows(self, stream):
        ...

    def close_stream(self, stream):
        ...
```

要求：

-   输出统一 SignalWindow；
-   保留原始采样索引和时间；
-   能标记数据缺口；
-   能检测重复窗口；
-   不负责临床判断。

### 17.2 Signal Processor

``` python
class ECGSignalProcessor:
    def assess_quality(self, window):
        ...

    def preprocess(self, window, config):
        ...

    def extract_features(self, window):
        ...

    def detect_events(self, window):
        ...
```

输出必须包含输入窗口 ID、算法版本和质量信息。

### 17.3 Health State Tracker

``` python
class HealthStateTracker:
    def update(self, window_result):
        ...

    def interrupt_stream(self, reason):
        ...

    def get_current_state(self, patient_id):
        ...

    def get_trend(self, patient_id, time_range):
        ...

    def export_snapshot(self, patient_id):
        ...
```

Tracker 负责运行时的短、中、长期状态更新，不直接负责生成临床报告。

### 17.4 Proactive Pipeline

``` python
class ProactivePipeline:
    def process_window(self, window):
        ...

    def process_stream(self, windows):
        ...

    def restore_context(self, monitoring_context_id):
        ...

    def replay(self, record_id, config):
        ...
```

`process_window` 的返回结果应包含：

-   当前状态快照；
-   特征和质量结果；
-   候选事件；
-   规则判断；
-   是否触发告警；
-   是否需要启动 Agent Task；
-   执行 Trace。

### 17.5 Tool Registry

``` python
@register_tool(
    name="analyze_heart_rate",
    description="Compute heart-rate statistics from an ECG window",
    input_schema=HeartRateInput,
    output_schema=HeartRateOutput,
    category="signal_analysis",
)
def analyze_heart_rate(...):
    ...
```

注册表应支持：

-   `register_tool`；
-   `get_tool`；
-   `list_tools`；
-   `get_tool_schema`；
-   `is_tool_enabled`；
-   `call_tool`；
-   `get_tools_for_profile`。

### 17.6 Shared Orchestrator

``` python
class ECGAgentOrchestrator:
    def handle_query(self, query, patient_id, context=None):
        ...

    def handle_event(self, event_id, patient_id, context=None):
        ...

    def handle_scheduled_task(self, task_config):
        ...
```

三种入口都转换为标准 Agent Task，再由共享 Planner、Executor、Verifier 和
Response Generator 执行。

### 17.7 State Repository

``` python
class StateRepository:
    def append_observation(self, observation):
        ...

    def save_state_snapshot(self, snapshot):
        ...

    def get_patient_timeline(self, patient_id, time_range):
        ...

    def get_current_state(self, patient_id):
        ...

    def get_recent_events(self, patient_id, limit=20):
        ...

    def save_agent_trace(self, trace):
        ...
```

实际实现可以先使用 SQLite，后续替换 PostgreSQL 或其他数据库，但上层
Agent 不应直接依赖某个数据库产品。

------------------------------------------------------------------------

# 第十四部分：持久化、配置与运行恢复

## 18. 持久化存储

### 18.1 数据存储分层

  ----------------------------------------------------------------------------------
  存储层                  内容                               推荐实现
  ----------------------- ---------------------------------- -----------------------
  Raw Signal Storage      原始 ECG 文件和大体积波形          本地文件 / 对象存储

  Metadata Store          患者、记录、设备和时间元数据       SQLite（MVP）/
                                                             PostgreSQL

  State Store             Observation、State                 SQLite / PostgreSQL
                          Snapshot、Baseline、Trend          

  Event Store             Event、Alert、Review、Follow-up    SQLite / PostgreSQL

  Task Store              Agent Task、Plan、Tool             SQLite / PostgreSQL
                          Call、Validation                   

  Runtime Cache           当前窗口、短期滚动统计和临时结果   内存 / Ring Buffer
  ----------------------------------------------------------------------------------

不要将所有原始波形复制到数据库，也不要将完整原始 ECG 放入 LLM 上下文。

### 18.2 必须持久化的内容

-   患者和 Monitoring Context 的标识；
-   原始 ECG 记录索引；
-   派生 Observation；
-   关键 State Snapshot；
-   Baseline Profile 及其版本；
-   Event / Alert 生命周期；
-   人工审核和处理结果；
-   Agent Run Trace；
-   Tool Call 输入输出摘要；
-   配置版本和模型版本。

### 18.3 检查点与恢复

系统必须考虑：

-   进程意外退出；
-   LLM API 超时；
-   工具执行失败；
-   数据流中断；
-   同一窗口重复到达；
-   消息队列重复投递；
-   Agent 任务执行到一半中断。

建议：

1.  每个窗口使用稳定 `window_id`；
2.  状态更新具备幂等性；
3.  Event 使用稳定 `event_id`；
4.  Agent Run 使用 `run_id`；
5.  任务步骤保存执行状态；
6.  恢复时读取最后一个已提交检查点；
7.  对具有副作用的工具进行重复执行保护。

### 18.4 配置管理

VitalAgent 使用集中式 `config.py`、环境变量和分角色 LLM 配置。ECG Agent
V1.0 保留这种方式，并增加 Monitoring Profile。

建议配置类别：

-   LLM Provider / Model；
-   Signal Processing；
-   Windowing；
-   State Tracker；
-   Event Detection；
-   Rule Registry；
-   LLM Judge Gate；
-   Tool Enablement；
-   Storage Backend；
-   Runtime Limits；
-   Logging。

临床规则和阈值必须有版本、来源和审核状态，不应散落在 Python 代码常量中。

------------------------------------------------------------------------

# 第十五部分：Monitoring Profile 与 Task Profile

## 19. 可扩展机制

通用框架不意味着所有监测场景都使用同一套参数。

建议将配置分成两层。

### 19.1 Monitoring Profile

描述数据如何被接收和处理：

-   输入模态；
-   导联数；
-   采样率；
-   Window 长度和步长；
-   质量规则；
-   Tracker 时间窗口；
-   基线建立策略；
-   Event Detector；
-   确定性规则；
-   LLM Judge Gate；
-   告警去重和恢复策略。

### 19.2 Task Profile

描述某种任务需要什么：

-   Task Objective；
-   Trigger Type；
-   Required Data；
-   Required Evidence；
-   Allowed Tools；
-   Tool Dependencies；
-   Output Schema；
-   Validation Policy；
-   Human Review Policy；
-   Stop Condition。

Task Profile 是后续适配不同临床或生活场景的入口。V1.0 只建立 Profile
Interface，不需要提前把所有任务实现完毕。

### 19.3 Task Profile 示例

``` yaml
task_profile:
  task_id: longitudinal_ecg_review
  trigger_types:
    - user_query
    - scheduled_task
    - proactive_event

  required_context:
    - patient_baseline
    - recent_ecg_records
    - current_state_snapshot

  allowed_tools:
    - ecg_quality_assessor
    - rhythm_detector
    - get_patient_timeline
    - compare_time_windows
    - get_recent_events

  output_schema: longitudinal_review_report

  validation:
    require_source_provenance: true
    require_temporal_consistency: true
    require_quality_check: true

  human_review:
    on_high_uncertainty: true
    on_critical_event: true
```

该配置仅用于说明扩展接口，不代表已经确定的临床任务或临床标准。

------------------------------------------------------------------------

# 第十六部分：运行流程

## 20. Proactive 运行流程

1.  数据源产生 ECG 数据；
2.  Adapter 接收数据并完成标准化；
3.  Window Processor 形成 SignalWindow；
4.  QC 判断数据是否可分析；
5.  Signal Processor 计算特征；
6.  Tracker 更新患者短、中、长期状态；
7.  Event Detector 生成候选事件；
8.  Rule Engine 执行已配置规则；
9.  必要时由 LLM Judge 补充上下文判断；
10. Intervention Decision 合并结果；
11. Alert Lifecycle 进行事件去重、确认、升级或恢复；
12. Event 和 State Snapshot 写入持久化存储；
13. 如果需要进一步证据分析，发布 Agent Trigger；
14. Shared Orchestrator 读取患者上下文并执行任务；
15. Verifier 验证证据；
16. 生成结构化报告或人工审核任务；
17. 接收后续处理结果并更新患者状态。

## 21. Reactive 运行流程

1.  用户提交查询；
2.  Query Router 识别患者和时间范围；
3.  Context Resolver 加载患者纵向状态；
4.  Planner 生成工具调用计划；
5.  Tool Router 选择可用工具；
6.  Tool Executor 执行工具；
7.  Evidence Aggregator 整理结果；
8.  Verifier 检查结果；
9.  如有可恢复问题，Replanner 重新规划；
10. Response Generator 生成回答；
11. 保存 Agent Trace。

## 22. 两种模式如何共享记忆

示例：

-   Proactive Engine 在 10:15 检测到一个候选事件；
-   事件和对应 ECG Window ID 被写入 Event Store；
-   Agent 对该事件执行证据补充并生成报告；
-   之后用户询问"今天上午发生了什么异常"；
-   Reactive Engine 查询同一个 Event Store、Alert Memory 和 Patient
    Timeline；
-   Planner 根据问题调用 `get_recent_events`、`get_event_evidence` 和
    `compare_time_windows`；
-   回答引用之前已经保存的证据和处理状态。

这要求两种模式共享同一患者状态和事件标识，而不是各自维护互不相通的上下文。

------------------------------------------------------------------------

# 第十七部分：系统实现与依赖管理

## 23. 推荐技术栈

  -----------------------------------------------------------------------
  模块                    V1 推荐方案             说明
  ----------------------- ----------------------- -----------------------
  Python Runtime          Python 3.10+            与 VitalAgent 代码兼容

  Package Management      uv + pyproject.toml     依赖锁定和可复现环境

  Schema                  Pydantic                统一输入输出契约

  Signal Processing       NumPy / SciPy / WFDB /  按实际工具需求选用
                          NeuroKit2               

  ECG Model Runtime       独立 Adapter            不将模型依赖耦合到
                                                  Agent Core

  LLM Client              OpenAI-compatible       统一模型调用
                          Client                  

  Agent Orchestration     显式 Python Pipeline /  V1 不强制引入 LangGraph
                          State Machine           

  State Store             SQLite（MVP）           先验证状态模型

  Production Store        PostgreSQL              后续替换 Repository
                                                  Backend

  Raw Waveform            文件 / 对象存储         与结构化数据库分离

  Tests                   pytest                  单元、契约和集成测试

  Lint / Format           ruff                    代码规范

  Demo                    Gradio / Streamlit /    用于观察运行状态和
                          Web UI                  Trace
  -----------------------------------------------------------------------

V1 不需要为了使用 Agent 框架而强制引入 Multi-Agent 或
LangGraph。先用清晰的
Pipeline、状态对象和可测试的执行节点实现；当出现复杂分支、长时间等待和多任务恢复需求时，再评估状态图框架。

## 24. 配置文件与环境变量

`.env.example` 保存密钥和环境相关配置模板，不提交真实密钥。

建议配置项：

``` text
OPENAI_API_KEY=
OPENAI_BASE_URL=
LLM_MODEL=

LLM_PLANNER_MODEL=
LLM_AGENT_MODEL=
LLM_PROACTIVE_MODEL=

ECG_DATA_ROOT=
ECG_RAW_STORAGE_ROOT=
ECG_STATE_DB_URL=

PIPELINE_MAX_RETRIES=2
PROACTIVE_ENABLED=true
LLM_PROACTIVE_ENABLED=false

DEFAULT_WINDOW_SECONDS=10
DEFAULT_STRIDE_SECONDS=10
MAX_TOOL_CALLS_PER_TASK=12
MAX_TASK_RUNTIME_SECONDS=120
```

以上是工程配置示例。窗口长度、阈值、规则和 LLM 调用策略应由 Profile
控制，不应把示例值作为临床标准。

------------------------------------------------------------------------

# 第十八部分：测试与评价体系

## 25. V1.0 的评价目标

当前先评价通用长期监测 Agent 的基础能力，不提前把某个疾病任务设为唯一
Benchmark。

### 25.1 数据接入与 Streaming

-   Window Generation Correctness；
-   Window Timestamp Accuracy；
-   Data Loss Rate；
-   Duplicate Window Rate；
-   Out-of-order Handling；
-   Stream Gap Detection；
-   Stream Recovery Success；
-   Processing Throughput；
-   End-to-end Window Latency。

### 25.2 Signal Processing

-   ECG Quality Classification；
-   R-peak Detection；
-   HR Measurement Error；
-   HRV Measurement Error；
-   Rhythm Detection Sensitivity / PPV；
-   Lead / Sampling Rate Compatibility；
-   Low-quality Signal Abstention。

### 25.3 Longitudinal State

-   State Update Correctness；
-   Timeline Retrieval Accuracy；
-   Baseline Update Correctness；
-   Trend Calculation Error；
-   Event Episode Boundary Accuracy；
-   Patient Context Isolation；
-   State Persistence / Recovery。

### 25.4 Proactive Monitoring

-   Event-level Sensitivity；
-   Event-level PPV；
-   False Alerts per Monitoring Hour；
-   Alert Latency；
-   Duplicate Alert Rate；
-   Event Merge Accuracy；
-   Recovery Detection Accuracy；
-   Escalation Accuracy。

### 25.5 Agent Reasoning 与 Tool Use

-   Tool Selection Accuracy；
-   Tool Argument Validity；
-   Tool Execution Success；
-   Plan Completion Rate；
-   Evidence Coverage；
-   Verifier Issue Detection Rate；
-   Replanning Success Rate；
-   Unnecessary Tool Call Rate；
-   Task Completion Rate；
-   Unsupported Claim Rate。

### 25.6 安全与可靠性

-   Unsafe Recommendation Rate；
-   Missed Critical Rule Rate；
-   Human Handoff Accuracy；
-   Invalid Data Abstention Rate；
-   LLM Failure Fallback Success；
-   Duplicate Side-effect Prevention；
-   Audit Trace Completeness。

### 25.7 必须设置的对照系统

建议至少比较：

  -----------------------------------------------------------------------
  系统                    组成                    目的
  ----------------------- ----------------------- -----------------------
  Signal-only Baseline    ECG 算法和特征提取      测量底层信号能力

  Rule-based Monitoring   Signal Processing +     验证确定性监测能力
                          Fixed Rules             

  LLM without Tools       LLM + 静态摘要          检验工具增强的价值

  Agent without Planner   固定工具调用顺序        检验动态规划价值

  Agent without Memory    不读取患者纵向状态      检验长期记忆价值

  Agent without Verifier  不做独立证据验证        检验验证层价值

  Full ECG Agent          Proactive + Reactive +  完整系统
                          Memory + Tools +        
                          Verifier                
  -----------------------------------------------------------------------

不能仅凭 Full ECG Agent
输出更长或解释更自然，就认为它优于规则系统。必须在事件检测、工具执行、纵向查询、错误控制和系统可靠性上进行对照。

------------------------------------------------------------------------

# 第十九部分：开发路线图

## 26. V1 的实施阶段

### Phase 0：Repository Foundation

目标：

-   建立 Python 包和目录结构；
-   配置 `pyproject.toml`、uv 和 `.env.example`；
-   建立核心 Schema；
-   建立日志和配置管理；
-   建立 pytest / ruff；
-   建立最小 CI。

交付物：

-   可安装项目；
-   可运行测试；
-   基础目录和接口。

### Phase 1：ECG Data Plane

目标：

-   ECG Loader；
-   Streaming Adapter；
-   SignalWindow Schema；
-   Windowing；
-   ECG Quality Control；
-   基础 ECG Signal Processor；
-   Offline Replay。

交付物：

-   可以从公开 ECG 记录生成连续窗口；
-   每个窗口保留正确时间和来源；
-   能检测数据缺口和质量问题。

### Phase 2：Longitudinal State & Memory

目标：

-   HealthStateTracker；
-   Short / Medium / Long State；
-   Baseline Profile；
-   Trend Snapshot；
-   Event / Alert Schema；
-   StateRepository Interface；
-   SQLite Backend。

交付物：

-   患者级状态时间线；
-   基线和趋势查询；
-   程序重启后可以恢复关键状态。

### Phase 3：Proactive Engine

目标：

-   Event Candidate Detector；
-   Rule Engine；
-   Optional LLM Judge；
-   Intervention Decision；
-   Alert Lifecycle；
-   Event Persistence；
-   Event Trigger Bus。

交付物：

-   连续 ECG 回放中能够更新状态；
-   触发候选事件；
-   进行去重、升级和恢复；
-   将需要进一步分析的事件交给 Agent Core。

### Phase 4：Reactive Engine & Shared Agent Core

目标：

-   Planner；
-   Tool Registry；
-   Tool Executor；
-   Evidence Aggregator；
-   Verifier；
-   Replanner；
-   Response Generator；
-   Patient Context Retrieval。

交付物：

-   可以回答患者历史和当前 ECG 相关查询；
-   可以根据任务动态调用工具；
-   可以验证工具结果并有限重规划。

### Phase 5：Proactive--Agent Integration

目标：

-   Proactive Event 触发 Agent Task；
-   Agent 加载事件上下文；
-   主动调用补充工具；
-   生成结构化事件报告；
-   创建人工审核和 follow-up 任务；
-   处理结果写回患者状态。

交付物：

-   一条完整的事件驱动 Agent 执行链路；
-   Reactive 和 Proactive 共享同一患者记忆。

### Phase 6：Benchmark & Robustness

目标：

-   建立连续 ECG 回放测试集；
-   构建事件级标注；
-   设计查询驱动的纵向 QA；
-   设计工具调用和验证测试；
-   执行消融和对照实验；
-   测试断流、重复、乱序、工具失败和 LLM 不可用场景。

交付物：

-   ECG-Agent V1 Benchmark；
-   系统评价报告；
-   可复现实验脚本。

------------------------------------------------------------------------

# 第二十部分：V1.0 的最终架构决策

## 27. 需要先固定的架构决策

1.  **采用双引擎。** Reactive Engine 处理用户查询，Proactive Engine
    处理连续监测和事件触发。
2.  **采用共享 Agent Core。** 两种入口共享 Planner、Tool
    Registry、Executor、Verifier、Memory 和 Response Generator。
3.  **信号处理与 LLM 推理分离。** 原始 ECG 由专业工具处理，LLM
    使用结构化结果和证据。
4.  **采用患者级纵向状态。**
    原始信号索引、派生状态、基线、趋势、事件和任务都必须有统一患者 ID
    和时间关系。
5.  **采用多时间尺度 Tracker。**
    短、中、长期状态窗口可配置，不能把某个数据集的窗口长度当作全局常量。
6.  **采用独立事件生命周期。** Event、Alert、Human Review 和 Follow-up
    不应混成一个布尔值。
7.  **采用 Tool Registry。** 所有专业工具统一注册、描述、验证和调用。
8.  **采用独立 Verifier。**
    计划执行、数据质量、来源、时间和跨工具一致性必须独立验证。
9.  **采用持久化 Repository。** 内存 Tracker 负责实时状态，Repository
    负责长期事实和历史记录。
10. **采用 Task Profile 扩展。** 后续临床任务通过 Profile、Tool Pack
    和规则配置适配，不重写 Agent Core。

## 28. V1.0 的最小验收标准

满足以下条件，才认为通用 ECG Agent V1.0 的基础框架已经搭建完成：

-   [ ] 能读取至少一种真实 ECG 数据格式；
-   [ ] 能将长程 ECG 记录切分为标准窗口；
-   [ ] 能检测并记录数据质量和时间缺口；
-   [ ] 能运行 ECG 基础信号分析工具；
-   [ ] 能维护患者短、中、长期状态；
-   [ ] 能持久化患者状态、事件和告警记录；
-   [ ] 能在新窗口到达时更新 Proactive Tracker；
-   [ ] 能通过规则层产生候选事件或告警；
-   [ ] 能管理事件去重、升级、恢复和关闭；
-   [ ] 能通过 Reactive Engine 接收用户查询；
-   [ ] Planner 能根据查询或事件动态选择工具；
-   [ ] Tool Registry 能校验工具输入和输出；
-   [ ] Verifier 能发现缺失、冲突和时间不一致；
-   [ ] Replanner 有调用次数和时间上限；
-   [ ] Proactive 事件能够启动 Agent Task；
-   [ ] 两种模式能够读取同一患者纵向状态；
-   [ ] LLM 不可用时基础监测仍可继续；
-   [ ] 所有关键执行均有可追溯 Trace；
-   [ ] 单元测试和集成测试覆盖核心链路。

------------------------------------------------------------------------

# 参考资料与代码来源

## A. VitalAgent 论文

1.  Zhu D, Wu YY, Jia H, Saeed A, Kostakos V, Dang T. **VitalAgent: A
    Tool-Augmented Agent for Reactive and Proactive Physiological
    Monitoring over Wearable Health Data.**\
    https://arxiv.org/abs/2605.29483

## B. VitalAgent 代码仓库

以下链接固定到本方案检查的代码快照
`f2206e7dd74572fc4df15ec99cac07f01abfcc1f`，用于保证目录和源文件引用可追溯。

2.  Repository README：\
    https://github.com/DKSEZD/VitalAgent/blob/f2206e7dd74572fc4df15ec99cac07f01abfcc1f/README.md

3.  Reactive Pipeline：\
    https://github.com/DKSEZD/VitalAgent/blob/f2206e7dd74572fc4df15ec99cac07f01abfcc1f/agent/reactive/pipeline.py

4.  Reactive Planner：\
    https://github.com/DKSEZD/VitalAgent/blob/f2206e7dd74572fc4df15ec99cac07f01abfcc1f/agent/reactive/planner.py

5.  Validation Gate：\
    https://github.com/DKSEZD/VitalAgent/blob/f2206e7dd74572fc4df15ec99cac07f01abfcc1f/agent/reactive/validation.py

6.  Proactive Pipeline：\
    https://github.com/DKSEZD/VitalAgent/blob/f2206e7dd74572fc4df15ec99cac07f01abfcc1f/agent/proactive/pipeline.py

7.  Health State Tracker：\
    https://github.com/DKSEZD/VitalAgent/blob/f2206e7dd74572fc4df15ec99cac07f01abfcc1f/agent/proactive/tracker.py

8.  Intervention Decision：\
    https://github.com/DKSEZD/VitalAgent/blob/f2206e7dd74572fc4df15ec99cac07f01abfcc1f/agent/proactive/intervention_decision.py

9.  Patient Context：\
    https://github.com/DKSEZD/VitalAgent/blob/f2206e7dd74572fc4df15ec99cac07f01abfcc1f/agent/proactive/patient_context.py

10. Tool Registry：\
    https://github.com/DKSEZD/VitalAgent/blob/f2206e7dd74572fc4df15ec99cac07f01abfcc1f/agent/tools/registry.py

11. Monitoring State Store：\
    https://github.com/DKSEZD/VitalAgent/blob/f2206e7dd74572fc4df15ec99cac07f01abfcc1f/agent/state/mhealth_state_store.py

12. Streaming Data：\
    https://github.com/DKSEZD/VitalAgent/blob/f2206e7dd74572fc4df15ec99cac07f01abfcc1f/agent/data/streaming.py

13. ECG Signal Processor：\
    https://github.com/DKSEZD/VitalAgent/blob/f2206e7dd74572fc4df15ec99cac07f01abfcc1f/agent/encoder/ecg_signal_processor.py

14. LLM Client：\
    https://github.com/DKSEZD/VitalAgent/blob/f2206e7dd74572fc4df15ec99cac07f01abfcc1f/agent/llm/client.py

------------------------------------------------------------------------

**文档状态：V1.0 架构基线。**\
本版本用于确定通用 ECG Agent
的模块边界、数据流、状态管理、代码组织和运行机制。具体疾病任务、预测模型、临床规则和任务专用
Benchmark 应在此基础上以可插拔方式增加，不作为 V1.0 核心架构的前置条件。
