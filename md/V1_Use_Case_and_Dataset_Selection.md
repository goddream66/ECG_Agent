# ECG Agent V1：初始使用场景与数据集选择

**文档版本：** V1.0\
**日期：** 2026-12-02\
**状态：** V1 前置设计决策基线\
**上游文档：**《ECG Agent 通用长期纵向监测框架与工程实现方案 V1.0》

------------------------------------------------------------------------

## 0. 文档目的与决策摘要

本文档确定 ECG Agent V1
的第一个可运行验证场景、数据集组合、实验任务范围和评价边界，是后续 Data
Schema、Streaming、Patient State & Memory、Proactive Engine、Agent Core
和 Evaluation 设计的前置依据。

### 0.1 核心决策

  ------------------------------------------------------------------------------------------
  决策项                              V1 决策
  ----------------------------------- ------------------------------------------------------
  系统定位                            通用 Longitudinal ECG Agent，不限定为单一疾病 Agent

  首个验证场景                        长程 Holter ECG 纵向状态跟踪与事件驱动分析

  首个事件类型                        房颤发作（AF Episode）

  主数据集                            IRIDIA-AF

  开发辅助数据集                      MIT-BIH Atrial Fibrillation Database（AFDB）

  阴性对照                            MIT-BIH Normal Sinus Rhythm Database（NSRDB）

  信号质量专项评价                    Noise Holter Database

  后续扩展候选                        Long-Term ST Database（LTSTDB）

  数据运行方式                        Offline Replay
                                      模拟连续数据到达，不宣称真实设备实时接入

  核心验证能力                        数据接入、窗口化、质量控制、患者状态更新、AF
                                      事件检测与合并、事件驱动工具调用、纵向查询、证据验证

  输出                                带时间、来源、质量和不确定性信息的结构化事件分析报告

  临床边界                            研究原型；不自主诊断、开药、停药或修改治疗方案
  ------------------------------------------------------------------------------------------

### 0.2 最重要的定位原则

**AF Episode 是 V1 用来验证通用 ECG Agent 的第一个事件类型，不是 ECG
Agent 的最终产品定位。**

V1 要验证可复用的长期监测与 Agent
执行机制，而不是只训练一个房颤分类器。后续可在相同底层架构上增加室性心律失常、ST
段事件、心衰康复期间的异常监测等任务。

------------------------------------------------------------------------

## 1. 初始使用场景定义

### 1.1 场景名称

**Longitudinal Holter ECG Monitoring and Event-centric Analysis**\
长程动态 ECG 纵向监测与事件驱动分析。

### 1.2 场景描述

一名患者接受长程 Holter ECG 监测。系统接收连续或按时间顺序分段提供的 ECG
波形，将数据按可配置窗口处理，提取结构化 ECG
观察结果，并持续维护患者级状态时间线。

当专业信号处理工具或事件检测模块产生疑似 AF 事件时，Proactive Engine
形成候选事件、合并跨窗口或跨文件的连续异常、跟踪事件持续与终止，并按配置触发
Agent Task。

被触发的 Agent 不应只重复一次分类结果，而应围绕事件主动获取证据，例如：

-   检索事件发生前后的 ECG 片段；
-   获取对应窗口的信号质量和节律分析结果；
-   查询患者当前状态和历史 AF 事件；
-   计算本次监测期间 AF episode 数量、持续时间和 AF burden；
-   比较本次事件与同一患者此前事件的差异；
-   检查证据是否完整、时间关系是否一致；
-   证据不足时明确表达不确定性，或生成待人工复核事项。

最后，系统保存事件、证据引用、工具调用轨迹和结构化报告，使 Reactive
Engine
能够回答"本次监测发生了哪些事件""哪次事件持续时间最长""本次事件与既往事件有什么不同"等纵向问题。

### 1.3 端到端流程

``` text
Long-term Holter ECG
        |
        v
Data Adapter / Offline Replay
        |
        v
Window Processor
        |
        v
Signal Quality Assessment
        |
        v
ECG Signal Processing
        |
        v
Patient Longitudinal State Tracker
        |
        v
AF Candidate / Event Detection
        |
        v
Event Aggregation and Lifecycle
        |
        v
Proactive Trigger
        |
        v
Shared Agent Core
  Planner -> Tools -> Evidence -> Verifier
        |
        v
Structured Event Analysis Report
        |
        v
Event Store + Patient Timeline + Agent Trace
        |
        v
Reactive Longitudinal Query
```

### 1.4 "持续监测"的准确含义

V1 首先采用 **Offline Replay**：从公开长程 ECG
数据集中读取原始记录，按照记录时间顺序逐段送入系统，模拟连续数据到达。

Offline Replay
用于验证窗口连续性、时间戳、状态更新、跨窗口/跨文件事件合并、事件生命周期、检查点恢复和事件触发后的
Agent 执行。

**Offline Replay 不等同于真实设备实时接入。** V1
不据此宣称已验证穿戴设备端到端延迟、无线传输可靠性、真实世界实时告警效果或临床部署安全性。

### 1.5 为什么选择 AF Episode

AF Episode 具有较明确的事件时间边界，长程 Holter 数据中存在专家标注的 AF
onset 和 termination。它能够同时检验信号分析与纵向事件管理能力：

1.  事件识别：识别疑似 AF 节律片段；
2.  事件边界：估计 AF onset 与 termination；
3.  跨窗口合并：避免将同一次持续 AF 拆成多个事件；
4.  跨文件关联：处理跨越 24 小时文件边界的事件；
5.  纵向统计：统计 episode 次数、持续时间和监测期间 AF burden；
6.  患者级比较：比较同一患者不同监测记录中的事件变化；
7.  主动证据获取：事件触发后检索波形、质量和历史状态；
8.  可追溯报告：结论能够回溯到原始记录、窗口和工具输出。

### 1.6 研究结论边界

IRIDIA-AF 来自阵发性 AF 患者队列，并非普通人群筛查队列。因此，基于
IRIDIA-AF 的实验不能直接证明 Agent 能在普通人群中完成 AF
新发筛查，也不能单独证明其临床诊断能力。

V1 场景应准确表述为：

> 在已知包含阵发性 AF 的长程 Holter 记录中，验证 ECG Agent 对 AF episode
> 的纵向跟踪、事件生命周期管理、证据获取和事件驱动分析能力。

------------------------------------------------------------------------

## 2. V1 功能范围与非目标

### 2.1 V1 必须覆盖

  -----------------------------------------------------------------------------------
  功能域                  V1 能力                            验证重点
  ----------------------- ---------------------------------- ------------------------
  Data Acquisition        读取长程 ECG、元数据和参考标注     完整性、来源追溯

  Streaming Adapter       按时间顺序回放                     时间戳、缺口、重复处理

  Window Processor        形成标准 SignalWindow              窗口边界和样本索引

  Signal Quality Gate     判断窗口是否适合分析               质量分类、低质量拒绝

  ECG Signal Processing   提取 QRS、RR、HR 和节律结果        工具输出有效性

  Patient State Tracker   更新当前状态、趋势和历史摘要       患者级状态一致性

  Event Detector          产生 AF 候选事件                   事件级灵敏度和 PPV

  Event Aggregator        合并跨窗口、跨文件的同一事件       边界和重复事件控制

  Event Lifecycle         管理 Candidate、Active、Resolved   状态迁移和恢复逻辑
                          等状态                             

  Proactive Engine        事件触发 Agent Task                触发正确性

  Shared Agent Core       规划工具调用、获取证据、验证结果   动态工具使用能力

  Reactive Engine         查询患者时间线和历史事件           纵向检索、时间一致性

  Persistence / Trace     保存事件、状态、证据和执行轨迹     重启恢复、审计追溯
  -----------------------------------------------------------------------------------

### 2.2 V1 不做

-   不开发心衰专用风险预测模型。
-   不把 AF burden 直接等同于卒中风险或临床预后。
-   不根据 AF 检测结果自主开药、停药或修改抗凝治疗。
-   不生成未经临床规则或专业人员审核的治疗方案。
-   不验证药物干预前后疗效；所选核心数据集不提供充分的干预和结局纵向数据。
-   不验证 ECG、血压、SpO₂、运动负荷和症状的多模态融合。
-   不把 Offline Replay 的结果表述为真实设备实时监测结果。
-   不要求 V1 同时支持所有心律失常、缺血事件和结构性心脏病任务。
-   不让 LLM 取代信号处理、确定性事件规则或安全机制。

------------------------------------------------------------------------

## 3. 数据集选择原则

数据集不是只根据"能否训练 AF 分类器"选择，而要根据它能否支撑整个 Agent
链路来选择。

  -------------------------------------------------------------------------------------
  选择维度                具体要求                           对 Agent 的意义
  ----------------------- ---------------------------------- --------------------------
  原始波形                能获取原始 ECG，而非只有报告或特征 支持数据接入和信号工具链

  记录时长                优先多小时至多日长程 ECG           支持纵向状态和事件追踪

  时间标注                有事件起止时间或可还原的节律标注   支持 Event Lifecycle 评价

  患者标识                有稳定的匿名患者 ID                支持患者级 Memory

  重复记录                最好有同一患者多次记录             支持跨监测周期比较

  质量信息                有信号质量标注或真实噪声片段       支持 Quality Gate

  公开可访问              有明确许可、下载地址和引用要求     支持可复现实验

  数据规模                可在研究环境中下载和处理           控制 V1 工程成本
  -------------------------------------------------------------------------------------

V1 采用主数据集与专项辅助数据集组合：

-   主数据集：负责长程、患者级、事件级纵向验证；
-   开发辅助数据集：负责快速开发和基础信号处理验证；
-   阴性对照：负责观察无显著心律失常记录上的误触发；
-   质量专项数据集：负责真实噪声和质量门控评价；
-   未来扩展数据集：用于后续新增事件类型，不进入 V1 核心验收。

------------------------------------------------------------------------

## 4. V1 数据集组合与选择结论

### 4.1 数据集总览

  ------------------------------------------------------------------------------------
  数据集            数据特征                      V1 定位            第一阶段
  ----------------- ----------------------------- ------------------ -----------------
  IRIDIA-AF         167 条记录、152               主数据集           是
                    位患者；双导联；200                              
                    Hz；19--95 小时；专家审核 AF                     
                    episode 标注                                     

  MIT-BIH AFDB      25 条长程记录；23 条有 ECG    开发与辅助验证     是
                    波形；双导联；250 Hz；每条约                     
                    10 小时；节律标注                                

  MIT-BIH NSRDB     18 条长程                     阴性对照           是
                    ECG；受试者无显著心律失常                        

  Noise Holter      258                           质量专项评价       是，独立子集
  Database          位受试者的双导联记录；6,255                      
                    个标注片段；Clean/N1/N2                          
                    质量标注                                         

  Long-Term ST      86 条记录、80 位受试者；每条  后续事件类型扩展   否
  Database          21--24 小时；ST                                  
                    episode、节律和质量标注                          
  ------------------------------------------------------------------------------------

不同数据集的采样率、记录长度、标注内容和文件结构不同。不得未经适配和验证就将它们视为同分布数据，也不得简单合并为一个训练/测试集合。

### 4.2 主数据集：IRIDIA-AF

**定位：V1 核心主数据集。**

-   论文：Gilon C, et al. *IRIDIA-AF, a large paroxysmal atrial
    fibrillation long-term electrocardiogram monitoring database*.
    Scientific Data, 2023.
-   论文 DOI：<https://doi.org/10.1038/s41597-023-02621-1>
-   Zenodo：<https://zenodo.org/records/8405941>
-   数据版本：v1.0.1。

**数据概况**

-   167 条 Holter 记录，来自 152 位患者；
-   记录时长约 19--95 小时；
-   双导联 ECG：Lead I 和 Lead II；
-   采样率 200 Hz；
-   AF episode 由人工标注，并由心脏科医师和专业心脏护理人员审核；
-   包含 ECG 波形、AF episode 标注、RR 间期及相关标注；
-   压缩数据约 10.5 GB；
-   同一患者可能有多次 Holter 记录，匿名患者 ID
    保留同一患者记录之间的关联；
-   长记录拆分为多个 24 小时文件。

**对 Agent 的价值**

  -----------------------------------------------------------------------
  数据能力                            对应 Agent 模块
  ----------------------------------- -----------------------------------
  原始双导联长程 ECG                  Data Adapter、Window Processor

  200 Hz 采样率和波形元数据           SignalWindow Schema、Signal
                                      Processing

  AF onset / termination 标注         Event Detector、Event
                                      Aggregator、Event Evaluation

  RR 间期数据                         RR / HR 分析工具、辅助证据

  患者 ID 和重复记录关系              Patient State、Longitudinal Memory

  多日记录及 24 小时文件拆分          Streaming Replay、跨文件事件关联

  专家审核的事件标注                  Event-level Benchmark
  -----------------------------------------------------------------------

**必须处理的数据细节**

1.  **24 小时文件边界：** 同一个 AF episode
    可能从一个文件开始、在下一个文件结束。不能把文件边界当作事件边界。
2.  **首段校准数据：** 论文说明每条记录开头约 30
    秒对应设备校准阶段。Adapter
    应保留该信息，并在特征计算前按数据说明处理。
3.  **时间偏移：**
    患者记录日期经过随机时间偏移；同一患者多次记录的先后顺序得到保留。因此应使用匿名患者
    ID
    和记录相对顺序构建纵向时间线，不应把数据中的日期直接解释为真实临床日历日期。
4.  **噪声覆盖有限：**
    数据集在筛选时排除了高噪声记录，不能仅依靠它充分评价真实世界严重运动伪差下的
    Quality Gate。
5.  **RR 数据来源：** RR 间期由设备软件自动 QRS
    标注导出，不应未经验证就视为无误差的人工金标准。
6.  **患者群体限制：** 数据集来自阵发性 AF
    患者，不能代表普通人群，也不能单独支持人群筛查特异性评价。
7.  **临床上下文限制：** 数据集不提供足以支撑药物干预效果、症状-ECG
    关联或治疗结局分析的完整纵向临床信息。

**选择结论：** IRIDIA-AF 最适合承担 V1
的主验证任务：长程数据回放、患者状态维护、AF episode
追踪、事件合并、跨文件边界处理、纵向查询和事件驱动 Agent 分析。

### 4.3 开发辅助数据集：MIT-BIH Atrial Fibrillation Database（AFDB）

-   PhysioNet：<https://physionet.org/content/afdb/1.0.0/>
-   原始文献：Moody GB, Mark RG. *A new method for detecting atrial
    fibrillation using R-R intervals*. Computers in Cardiology, 1983.

**数据概况**

-   共 25 条长程 ECG 记录；
-   其中 23 条包含两路 ECG 波形，另 2
    条仅有节律和未经审核的心搏标注文件；
-   每条记录约 10 小时；
-   双导联，250 Hz，12-bit；
-   `.atr` 文件提供人工节律标注，包括 AFIB、AFL、J 和 N 等类别；
-   解压数据约 605.9 MB。

**适合用途**

-   快速验证 WFDB 数据读取；
-   验证窗口切分和时间索引；
-   验证基础 AF 节律识别；
-   验证从节律标注生成事件区间；
-   测试不同采样率和数据来源适配；
-   在主数据集之外做辅助外部验证。

**使用限制**

-   记录数量和时长小于 IRIDIA-AF；
-   不具备 IRIDIA-AF 同等的患者级多次记录和多日纵向结构；
-   两条记录没有原始 ECG 波形，不能作为波形分析输入；
-   `.qrs`
    心搏标注为自动生成且未人工修正；精细心搏分析应确认是否有可用人工修正版本；
-   AFDB 同样是 AF 受试者数据，不能代替普通人群阴性对照。

**结论：** AFDB 用于加速开发和辅助检验，不取代 IRIDIA-AF 作为 V1
纵向主数据集。

### 4.4 阴性对照：MIT-BIH Normal Sinus Rhythm Database（NSRDB）

-   PhysioNet：<https://physionet.org/content/nsrdb/1.0.0/>
-   DOI：<https://doi.org/10.13026/C2NK5R>

**数据概况**

-   18 条长程 ECG 记录；
-   受试者曾转诊至心律失常实验室，但未发现显著心律失常；
-   包含 5 名男性和 13 名女性，年龄范围 20--45 岁；
-   解压数据约 582.7 MB。

**适合用途**

-   检查无显著心律失常记录上是否出现过多 AF 候选事件；
-   计算误告警/监测小时；
-   检查长期状态更新是否产生不合理异常；
-   检查 Event Aggregator 是否将正常波动错误合并为事件。

**使用限制**

-   数据集规模较小，受试者年龄和来源具有特定性；
-   "无显著心律失常"不等于严格筛选的健康普通人群；
-   与 IRIDIA-AF 的设备、采样和队列分布不同；
-   不应将 NSRDB 与 IRIDIA-AF 直接随机混合后宣称完成无偏的人群筛查验证。

**结论：** NSRDB 作为独立阴性对照，重点报告 false alerts per monitoring
hour。

### 4.5 信号质量专项数据集：Noise Holter Database

-   PhysioNet：<https://physionet.org/content/noise-holter-database/1.0.0/>
-   DOI：<https://doi.org/10.13026/8kac-hn03>
-   版本：1.0.0，2026-11-17 发布。

**数据概况**

-   258 位不同受试者的双导联 Holter 记录；
-   6,255 个 ECG 片段，约 35 小时标注数据；
-   包含真实临床 Holter 环境中的多种心律失常和自然噪声；
-   质量标注分为：
    -   `Clean`：信号清晰，可进行分析；
    -   `N1`：存在噪声，但 QRS 仍可识别；
    -   `N2`：噪声严重，QRS 无法可靠识别；
-   标注者一致性验证子集 Cohen's kappa 为 0.83。

**适合用途**

-   评估 Signal Quality Classifier；
-   验证低质量信号拒绝机制；
-   测试噪声条件下 R-peak / RR / Rhythm 工具鲁棒性；
-   验证 Agent 是否能在证据质量不足时 abstain，而不是输出确定性结论。

**使用限制**

-   它是片段级质量评价数据，不是多日患者纵向主数据集；
-   不应用它替代主数据集完成患者级长期状态和事件生命周期评价；
-   质量类别是信号可分析性的功能分级，不等同于临床风险等级。

**结论：** Noise Holter Database 作为独立质量门控测试集，不进入 V1
主纵向数据集随机切分。

### 4.6 后续扩展候选：Long-Term ST Database（LTSTDB）

-   PhysioNet：<https://physionet.org/content/ltstdb/1.0.0/>
-   原始论文：Jager F, et al. *Long-term ST database: a reference for
    the development and evaluation of automated ischaemia detectors and
    for the study of the dynamics of myocardial ischaemia*. Medical &
    Biological Engineering & Computing, 2003.

**数据概况**

-   86 条记录，来自 80 位受试者；
-   每条记录约 21--24 小时；
-   每条包含 2 或 3 路 ECG；
-   提供 ST episode、节律变化、信号质量变化相关标注，以及 beat-level QRS
    标注和 ST level 测量。

**后续价值：** 可用于验证通用架构能否从 AF Episode
扩展到另一类具有时间边界的 ECG 事件。

**V1 不将 LTSTDB 纳入首阶段验收。** 当前先把 AF
事件端到端链路跑通，再增加第二种事件类型，避免同时引入不同的事件定义、信号特征和临床解释标准。

------------------------------------------------------------------------

## 5. 数据集与 Agent 模块映射

  ------------------------------------------------------------------------------------------------------------------
  Agent 模块        主要数据来源                   使用方式                           主要验证内容
  ----------------- ------------------------------ ---------------------------------- ------------------------------
  Data Adapter      IRIDIA-AF、AFDB、NSRDB         读取 HDF5 / WFDB 记录及元数据      数据完整性、来源和格式兼容

  Offline Replay    IRIDIA-AF、AFDB                按时间顺序模拟数据到达             时间连续性、缺口、重复和恢复

  Window Processor  IRIDIA-AF、AFDB                对原始 ECG 分窗                    窗口索引和时间戳正确性

  Signal Quality    Noise Holter；IRIDIA-AF 辅助   质量分类、拒绝低质量窗口           Quality
  Gate                                                                                classification、abstention

  ECG Signal        IRIDIA-AF、AFDB                QRS、RR、HR、节律分析              测量误差、节律检测性能
  Processing                                                                          

  Patient State     IRIDIA-AF                      按患者更新状态                     State update correctness
  Tracker                                                                             

  Baseline / Trend  IRIDIA-AF、NSRDB               建立和更新个体状态摘要             基线与趋势一致性

  Event Detector    IRIDIA-AF、AFDB                AF 候选事件检测                    Event sensitivity / PPV

  Event Aggregator  IRIDIA-AF                      跨窗口、跨 24 小时文件合并         Episode boundary / merge
                                                                                      accuracy

  Event Lifecycle   IRIDIA-AF                      事件开始、持续、终止和关闭         Lifecycle transition
                                                                                      correctness

  Proactive Trigger IRIDIA-AF 回放事件             候选事件启动 Agent Task            Trigger correctness、duplicate
                                                                                      trigger

  Planner /         基于事件标注构建任务集         动态选择工具和证据                 Tool selection、plan
  Executor                                                                            completion

  Evidence          原始波形、质量结果、历史状态   组合证据并保留来源                 Evidence coverage / provenance
  Aggregator                                                                          

  Verifier          工具输出和独立标注             检查时间、来源、质量和结论一致性   Verifier issue detection

  Reactive Engine   IRIDIA-AF 患者时间线           回答历史和事件查询                 Timeline retrieval / temporal
                                                                                      consistency

  Persistence /     全部数据源                     保存患者状态、事件和执行轨迹       Recovery、audit completeness
  Trace                                                                               
  ------------------------------------------------------------------------------------------------------------------

**关键原则：** 参考标注只用于训练、验证和最终评价，不得在正常 Agent
执行路径中被当作可读取的患者证据。否则会发生标签泄漏，导致系统表现被高估。

------------------------------------------------------------------------

## 6. V1 最小实验任务

V1 先完成以下四项端到端任务。

### Task 1：Longitudinal State Tracking

**目标：** 在长程 ECG
回放过程中，持续维护患者当前状态、历史观察和趋势摘要。

输入：患者 ID、ECG SignalWindow、窗口时间戳、信号质量和 ECG 工具输出。\
输出：当前状态快照、按时间组织的观察记录、可检索历史状态、状态更新来源和版本。

评价： - State Update Correctness； - Timeline Retrieval Accuracy； -
Trend Calculation Error； - Patient Context Isolation； - State
Persistence / Recovery。

### Task 2：AF Event Detection and Lifecycle Management

**目标：** 识别 AF
候选事件，合并连续窗口，管理事件起始、持续、终止和关闭。

输入：ECG 窗口、节律工具结果、信号质量和患者当前状态。\
输出：AF Candidate、Event ID、onset / termination、episode
duration、lifecycle status，以及关联的原始窗口和工具证据。

评价： - Event-level Sensitivity； - Event-level PPV； - Onset /
Termination Error； - Episode Boundary Accuracy； - Event Merge
Accuracy； - Duplicate Event Rate； - False Alerts per Monitoring Hour。

### Task 3：Event-driven Agent Analysis

**目标：** 候选事件触发 Agent 后，Agent
根据任务目标动态获取补充证据并形成事件报告。

示例任务：

> 系统检测到一个疑似 AF episode。请获取该事件前后 ECG
> 片段、对应的质量评估和节律结果，并与患者既往事件进行比较，给出可追溯的事件分析报告。

允许的工具示例： - `get_event_waveform` - `assess_signal_quality` -
`analyze_rhythm` - `get_patient_timeline` - `get_recent_events` -
`calculate_af_burden` - `compare_event_episodes`

评价： - Tool Selection Accuracy； - Tool Argument Validity； - Tool
Execution Success； - Evidence Coverage； - Temporal Consistency； -
Verifier Issue Detection Rate； - Task Completion Rate； - Unsupported
Claim Rate。

### Task 4：Longitudinal Patient Query

**目标：** 用户查询患者一段监测期内的事件和状态变化，Agent
按需读取历史状态和证据。

示例问题： - 本次监测期间发生了多少次 AF episode？ -
哪一次事件持续时间最长？ - 总 AF duration 和 AF burden 是多少？ -
是否有事件跨越 24 小时文件边界？ -
本次事件与患者此前记录中的事件有何差异？ - 哪些结论受到 ECG
质量不足的影响？

评价： - Timeline Retrieval Accuracy； - Event Count / Duration
Error； - Temporal Consistency； - Evidence Provenance； - Unsupported
Claim Rate。

------------------------------------------------------------------------

## 7. Agent Benchmark 构建原则

### 7.1 区分数据集 Ground Truth 与 Agent Ground Truth

IRIDIA-AF 等数据集提供 ECG / AF 事件层面的参考标注，不会直接提供正确的
Agent 工具调用序列、规划过程、证据组合方式或报告质量标准。

因此，Agent Benchmark 需要在原始标注之上另行构建：

1.  事件层标签：AF onset、termination、episode ID；
2.  状态层参考：从参考事件和 ECG 记录派生的事件计数、持续时间和 AF
    burden；
3.  查询任务：基于患者时间线构造可核验的问题和参考答案；
4.  工具任务：定义可用工具、工具输入输出契约和任务完成条件；
5.  执行轨迹：为部分任务构建专家认可的参考证据集合或可接受的工具路径；
6.  报告评价：评价报告是否引用正确事件、时间和证据，是否准确表达不确定性。

一个任务可能存在多条合理工具调用路径，因此不应只用"是否完全复现唯一标准工具序列"评价
Planner。应评价工具是否适用、证据是否充分、执行是否成功以及最终任务是否完成。

### 7.2 防止标签泄漏

系统运行时： - Agent 只能读取原始
ECG、已产生的工具输出、患者状态和允许访问的历史数据； - AF
专家标注仅保留在 Evaluation / Ground Truth 层； - 不允许把真实 AF onset
/ termination 直接作为 Agent 输入，再评价 Agent 是否找到了事件； -
若为单独测试报告生成而使用专家标注构造事件任务，必须标记为
**Oracle-triggered Workflow Test**，不能与端到端事件检测成绩混为一谈。

### 7.3 数据划分

-   IRIDIA-AF 必须按 `patient_id` 分组划分，不能按 ECG Window 随机切分。
-   同一患者的多条记录必须全部位于同一个 split。
-   先审计患者数量、重复记录数量和各患者事件分布，再固定训练、验证和测试清单。
-   每次实验保存版本化的 `split_manifest.csv`。
-   AFDB 可作为独立辅助数据或外部数据验证，不应未经分布分析就与
    IRIDIA-AF 混合后随机划分。
-   NSRDB 作为独立阴性对照报告误触发率。
-   Noise Holter 作为独立质量测试集报告质量分类和低质量拒绝能力。

### 7.4 建议评价指标

  -----------------------------------------------------------------------
  评价层                              指标
  ----------------------------------- -----------------------------------
  数据接入                            Window Generation
                                      Correctness、Timestamp
                                      Accuracy、Data Loss Rate、Gap
                                      Detection

  信号质量                            Quality Classification、Low-quality
                                      Abstention

  AF 事件                             Event Sensitivity、Event PPV、Onset
                                      Error、Termination Error

  事件管理                            Event Merge Accuracy、Duplicate
                                      Event Rate、Recovery Detection

  纵向状态                            State Update Correctness、Timeline
                                      Retrieval Accuracy、AF Burden Error

  Agent 工具使用                      Tool Selection、Argument
                                      Validity、Execution
                                      Success、Unnecessary Tool Call Rate

  证据与验证                          Evidence Coverage、Provenance
                                      Completeness、Temporal
                                      Consistency、Unsupported Claim Rate

  系统可靠性                          Replay Recovery、State
                                      Persistence、LLM Failure
                                      Fallback、Audit Trace Completeness
  -----------------------------------------------------------------------

具体 AF episode
匹配容差、告警阈值、最短事件持续时间和临床判定阈值，不在本文件中预先设定。它们需要在后续临床规则与
Evaluation 设计中根据数据标注、研究目的和专家意见确定。

------------------------------------------------------------------------

## 8. 数据处理与运行策略

### 8.1 统一时间轴

系统至少区分： - `record_start_time`：原始记录开始时间； -
`sample_index`：原始波形样本索引； - `window_start_time` /
`window_end_time`：窗口时间范围； - `event_onset_time` /
`event_end_time`：事件边界； - `ingest_time`：系统接收数据时间； -
`processing_time`：工具或 Agent 处理时间。

对于经过时间偏移的数据集，应使用患者级相对时间轴和原始样本索引保证事件顺序及边界可追溯。不能把偏移日期解释为真实日历时间。

### 8.2 Offline Replay 要求

Replay Engine 支持： - 按原始样本时间顺序回放； - 可配置回放速度； -
按窗口逐步发送； - 暂停、继续和从检查点恢复； -
注入可控的数据缺口、重复窗口和乱序窗口； - 保留原始记录 ID、文件
ID、样本起止索引； - 记录 replay run ID，确保实验可复现。

回放速度只影响系统处理节奏，不得改变原始信号采样时间和事件时间。

### 8.3 多数据集适配

每个数据集通过独立 Adapter 转换为统一内部 Schema：

``` text
IRIDIA-AF HDF5 Adapter ----+
AFDB WFDB Adapter ---------+--> Canonical ECGRecord / SignalWindow
NSRDB WFDB Adapter --------+
Noise Holter Adapter ------+
```

统一 Schema 至少保留： - dataset name / version； - source record ID； -
patient ID（数据集内匿名 ID）； - lead names； - sampling rate； -
physical units； - sample index； - start / end time； - signal
quality； - annotation provenance； - raw file reference。

统一的是内部接口，不是抹平不同数据集的原始文件格式、采样率、导联数和标注语义。

------------------------------------------------------------------------

## 9. 交付与验收标准

### 9.1 数据集准备

-   [ ] 获取并校验 IRIDIA-AF v1.0.1；
-   [ ] 获取 MIT-BIH AFDB；
-   [ ] 获取 MIT-BIH NSRDB；
-   [ ] 获取 Noise Holter Database v1.0.0；
-   [ ] 保存数据集版本、许可、DOI、下载日期和校验信息；
-   [ ] 生成数据集文件清单；
-   [ ] 审计 IRIDIA-AF 的
    patient_id、record_id、多次记录关系和文件数量；
-   [ ] 确认 AF onset / termination 标注字段和跨文件事件关系；
-   [ ] 确认首段校准数据处理方式；
-   [ ] 生成患者级 split manifest。

### 9.2 场景与任务准备

-   [ ] 固定 V1 场景为长程 Holter ECG 纵向监测与事件驱动分析；
-   [ ] 固定 AF Episode 为首个事件类型；
-   [ ] 明确 Offline Replay 不等于真实实时监测；
-   [ ] 定义四个最小实验任务；
-   [ ] 明确 Ground Truth 与 Agent Runtime Input 隔离；
-   [ ] 定义首版评价指标及待专家确认的阈值项目；
-   [ ] 明确 V1 不输出自主治疗决策。

### 9.3 下游设计输入

  ----------------------------------------------------------------------------------
  下游设计文档                        本文档提供的输入
  ----------------------------------- ----------------------------------------------
  Data Schema & Data Adapter Design   数据格式、字段、导联、采样率、来源和时间语义

  Streaming & Replay Design           长程记录、24 小时文件边界、Offline Replay 需求

  Patient State & Memory Design       患者
                                      ID、重复记录关系、纵向时间线和状态更新对象

  Proactive Monitoring Design         AF 事件定义、起止标注和事件生命周期需求

  Agent Core Design                   事件触发任务、工具使用场景和纵向查询任务

  Evaluation & Benchmark Design       数据划分、Ground Truth、任务集和评价指标
  ----------------------------------------------------------------------------------

------------------------------------------------------------------------

## 10. 风险、限制与待确认事项

  ----------------------------------------------------------------------------------------------------
  风险 / 待确认项              影响                           处理原则
  ---------------------------- ------------------------------ ----------------------------------------
  IRIDIA-AF 为阵发性 AF        无法代表普通人群筛查           明确结论边界；引入独立阴性对照
  患者队列                                                    

  IRIDIA-AF 高噪声记录筛除     不足以验证真实噪声鲁棒性       引入 Noise Holter

  患者记录日期偏移             不能解释为真实日历日期         使用匿名 ID、相对顺序和样本索引

  同一事件跨越 24h 文件边界    可能产生重复事件或错误终止     Event Aggregator 必须跨文件工作

  RR 间期来自自动 QRS 标注     RR 参考值并非绝对无误差        保留来源与质量标识，必要时回到原始波形

  不同数据集采样率和设备不同   域偏移影响模型和工具表现       Adapter 分离，独立报告结果

  缺乏完整治疗和临床结局       无法验证治疗建议或疗效预测     V1 不纳入治疗决策任务

  Agent 任务轨迹没有原始标注   无法直接评价唯一正确工具序列   构建专家审核的 Agent Task Benchmark

  患者数量有限                 统计不确定性较大               报告患者数、事件数、置信区间和限制

  事件阈值和临床规则未定       影响事件检测和告警解释         后续根据临床依据和专家意见确定
  ----------------------------------------------------------------------------------------------------

### 10.1 后续专项设计需要解决的问题

1.  AF episode 最短持续时间和边界容差如何定义？
2.  Event Aggregator 使用什么合并间隔和恢复规则？
3.  SignalWindow 的长度、步长和重叠策略如何配置？
4.  AF burden 的统计时间范围和分母如何定义？
5.  哪些事件需要启动 LLM，哪些仅由规则和信号工具处理？
6.  是否需要将专家标注之外的临床上下文引入第二阶段数据？
7.  Agent 报告由哪些固定字段组成，哪些结论必须人工审核？

------------------------------------------------------------------------

## 11. 最终决策

ECG Agent V1 采用"通用架构 + 单一事件类型端到端验证"的策略：

-   系统定位为通用长期 ECG Agent；
-   首个验证场景为长程 Holter ECG 纵向监测与事件驱动分析；
-   首个事件类型选择 AF Episode；
-   IRIDIA-AF 作为纵向主数据集；
-   MIT-BIH AFDB 用于开发和辅助验证；
-   NSRDB 用于阴性对照；
-   Noise Holter Database 用于信号质量专项评价；
-   LTSTDB 留作后续新增 ST 事件类型时的扩展数据集；
-   V1 通过 Offline Replay
    验证连续数据处理和事件驱动执行，不宣称真实设备实时部署；
-   V1 重点验证患者状态、事件生命周期、Agent
    动态证据获取、纵向查询和执行可追溯性。

**本决策的目标不是证明 ECG Agent
已经能够完成所有临床任务，而是先证明通用 ECG Agent
的核心架构能够在一个真实、可标注、可复现的长程 ECG 场景中端到端运行。**

------------------------------------------------------------------------

## 参考文献与数据资源

1.  Gilon C, Grégoire JM, Mathieu M, Carlier S, Bersini H. IRIDIA-AF, a
    large paroxysmal atrial fibrillation long-term electrocardiogram
    monitoring database. *Scientific Data*. 2023;10:714. DOI:
    <https://doi.org/10.1038/s41597-023-02621-1>.
2.  Gilon C, et al. IRIDIA-AF dataset, version 1.0.1. Zenodo.
    <https://zenodo.org/records/8405941>.
3.  Moody GB, Mark RG. A new method for detecting atrial fibrillation
    using R-R intervals. *Computers in Cardiology*. 1983:227--230.
    MIT-BIH AFDB: <https://physionet.org/content/afdb/1.0.0/>.
4.  Moody GB. MIT-BIH Normal Sinus Rhythm Database. PhysioNet, version
    1.0.0. DOI: <https://doi.org/10.13026/C2NK5R>.
    <https://physionet.org/content/nsrdb/1.0.0/>.
5.  Fleury Q, Dubois R, Christophle-Boulard S, Extramiana F,
    Maison-Blanche P. Noise Holter Database: a multi-device,
    multi-arrhythmia real-world clinical ECG signal quality benchmark.
    PhysioNet, version 1.0.0, 2026. DOI:
    <https://doi.org/10.13026/8kac-hn03>.
    <https://physionet.org/content/noise-holter-database/1.0.0/>.
6.  Jager F, Taddei A, Moody GB, et al. Long-term ST database: a
    reference for the development and evaluation of automated ischaemia
    detectors and for the study of the dynamics of myocardial ischaemia.
    *Medical & Biological Engineering & Computing*. 2003;41:172--183.
    <https://physionet.org/content/ltstdb/1.0.0/>.

------------------------------------------------------------------------

**文档状态：V1.0 前置设计决策基线。**\
后续若更换主数据集、首个事件类型或初始使用场景，应更新本文件版本，并同步检查
Data Schema、Proactive Engine 和 Evaluation 设计。
