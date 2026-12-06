# 10 心衰康复主动检测工具接入方案

## 当前代码接入与使用

已经接通 **逐搏证据、疑似 PVC 及成对室早、疑似长 RR、室性短阵候选、室性节律起点回放、运动后心率恢复**。合成波形和本地 WFDB 测试文件用于验证接口。真实队列可替换，PVC 可以直接使用逐搏位置开展评测。

### 启用专项监测

新建监测流时，通过 `replay`、`monitor` 或 `monitor-chunks` 的 `--profile` 加载以下配置。数值用于实验，需随实验协议冻结。启用 `alerts` 后，规则可生成内部提示及复核提案。用既有 `run-proposals` 将提案转为复核任务。回放或分块监测重启时会补处理已经提交的专项告警，也可通过 `specialty-alerts` 单独恢复。

```json
{
  "stride_seconds": 5,
  "specialty": {
    "pvc_screening": true,
    "pause_seconds": 3,
    "interval_history_seconds": 12,
    "ventricular_run_min_bpm": 100,
    "ventricular_run_min_beats": 3,
    "sustained_seconds": 30,
    "alerts": true
  }
}
```

本地 PVC 筛查用单导联形态模板和 RR 提前程度。前几搏用于建立模板，异常但没有充分早搏证据的搏动保留为不可判读。长 RR 需要 WFDB XQRS 支持两个端点且未检出中间心搏。缺样会切断连续性。NSVT 候选要求观察到短阵后续的可判读非 PVC 搏动。持续 VT 筛查记录达到配置条件时的候选证据。波形末端暂未获得右侧上下文的样本通过 `stream-progress` 的 `specialty_through_sample` 反映。

### 导入与评测

先回放记录。WFDB 注释通过同一份波形记录路径与 `--annotation atr` 导入。其他来源用按绝对采样位置升序排列的 UTF-8 JSONL。每行只需 `sample` 和 `label`，支持 `PVC_suspected`、`non_pvc`、`unassessable`、`vt_onset`、`vfl_onset`、`vf_onset`。生产者名称应包含版本，同一生产者的现有观察不能覆盖。

```text
ecg-agent --db state.sqlite3 replay --patient p1 --stream demo --record ecg --start 2026-01-01T00:00:00Z --profile specialty.json ./record.hea
ecg-agent --db state.sqlite3 specialty-import --patient p1 --stream demo --record ecg --producer annotated-v1 --annotation atr ./record.hea
ecg-agent --db state.sqlite3 specialty-import --patient p1 --stream demo --record ecg --producer external-v1 --source-kind detector ./beats.jsonl
ecg-agent --db state.sqlite3 specialty-summary --patient p1 --stream demo --record ecg --until 2026-01-01T00:30:00Z
ecg-agent --db state.sqlite3 specialty-observations --patient p1 --stream demo --record ecg --producer external-v1 --kind beat --until 2026-01-01T00:30:00Z
ecg-agent --db state.sqlite3 specialty-score --patient p1 --stream demo --record ecg --detector external-v1 --reference annotated-v1 --since 2026-01-01T00:00:00Z --until 2026-01-01T00:30:00Z --tolerance-ms 100
```

多生产者时 `specialty-summary` 需用 `--producer` 指定版本。查询可以用 `--available-by` 固定证据截点。事件可通过 `query episodes` 与 `event-history` 追溯。参考注释默认仅存证据。对回放流显式使用 `specialty-import --alerts`，可用 VT、VFL、VF 起点验证内部提示和复核。离线导入的可用时间是实际入库时间，不能把导入时的提示延迟解读为实时检测延迟。

逐搏精确率、召回率和 F1 应在参考已完整覆盖的同一范围计算。稀疏阳性标注适合复核用例和可检出性分析。PVC 负荷使用同一生产者的疑似 PVC 搏数除以可分类搏数。有效波形时长来自原生检测覆盖，外部逐搏导入只提供拍点。WFDB 和 JSONL 每搏的标签、采样位置、可用时间及窗口引用均可抽查。

### 计算心率恢复

在 `rehab-context-add --context session.json` 注册的会话中，运动阶段加 `"end_status": "observed"` 或 `"derived"`，紧接的恢复阶段加 `"recovery_mode": "active"` 或 `"passive"`。人工填写的阶段记录也要包含来源、版本和可用时间。多次运动时用 `--exercise-end` 选择一次运动。以下示例比较运动期间最高的有效 ECG 窗口心率与结束后第 60 秒前 10 秒的按时长加权心率。

```text
ecg-agent --db state.sqlite3 rehab-heart-rate-recovery --patient p1 --stream demo --session-id rehab-1 --until 2026-01-01T00:30:00Z --recovery-seconds 60 --window-seconds 10 --minimum-coverage 0.8
```

报告带会话版本、阶段来源、有效覆盖和参与计算的 ECG 窗口。只有完整落在相应阶段的有效 ECG 窗口可参与测量。恢复数据尚未到齐、终点不确定或覆盖不足时给出相应状态。

自动波形 VF 分类、专项 Judge、真实患者队列验证及下文的完整临床上下文联动仍是后续工作。

## 1. 范围与实施顺序

本方案面向 ECG_Agent 的心衰患者长程监测和康复会话。首批接入 **室性早搏逐搏检测、成对室早和计数**，并行验证**疑似长 RR 间歇**。康复会话有可靠运动终点时计算**运动后心率恢复**。非持续性室性心动过速、持续性室性心动过速、心室颤动先用已有标注回放验证提示链路，再评估自动检测器。单发室早可按一个采样点记录并触发规则，现有逐搏参考即可开展第一轮实验。

| 能力 | 当前可复用的实现 | 本方案要补的部分 |
|---|---|---|
| ECG 接入与采样 | WFDB 回放、分块接入、释放水位、窗口进度、质量和原始 R 峰 | 窗口间的逐搏去重、形态证据、相邻心搏配对 |
| 疑似房颤 | RR 规则、ECGFounder AF 下游模型、AF Worker、窗口并集和 Temporal Cell | 用现有任务作为回归基线，新增工具走各自的证据契约 |
| 心率与数据质量 | 实验性高低心率、信号不可用、缺样及采集超时 | 补足长 RR 候选的条件、证据和拒判原因 |
| 证据记忆与复核 | 事件版本、告警、患者快照、康复会话、Judge | 加入逐搏计数、短阵及心率恢复的引用和查询 |

R 峰测量当前按单导联使用 SciPy，房颤筛查的 `RhythmObservation` 只接受已有 AF 相关标签。新工具沿用来源、质量、时间、版本和回放契约，预留独立的逐搏证据入口。 [现有测量](../../agent/processing/measurements.py) · [节律观察契约](../../agent/processing/observations.py) · [事件账本](06_Event_Ledger_Memory.md)

## 2. 外部仓库如何借鉴

| 项目 | 可借鉴的实际能力 | 在 ECG_Agent 中的落点 |
|---|---|---|
| **VitalAgent** | 窗口测量更新生理状态，规则和可选 Judge 提供判断，再根据新事件或升级发提示。RR 规则用转折点等特征减少早搏模式误入 AF。 | 复用“信号证据、状态、触发条件、去重”的顺序。PVC 的分类来源独立，持续性和去重按每种事件定义。 [主动流程](https://github.com/dksezd/VitalAgent/blob/f2206e7dd74572fc4df15ec99cac07f01abfcc1f/agent/proactive/pipeline.py) · [RR 分类](https://github.com/dksezd/VitalAgent/blob/f2206e7dd74572fc4df15ec99cac07f01abfcc1f/agent/proactive/rhythm_classifier.py) |
| **ECG-kit / OSEA** | ECG-kit 提供逐搏分类和 WFDB 工作流。OSEA 的实现提供 QRS 定位和 PVC 等类别。 | 首版作独立离线对照，输出样本索引和逐搏类别。在已知波形上确认采样率、返回延迟、暖启动和索引含义。发布前核对所用版本许可证。 [ECG-kit](https://physionet.org/content/ecgkit/1.0/) · [OSEA Java 实现](https://github.com/MEDEVIT/OSEA-4-Java) |
| **NeuroKit2 / WFDB XQRS** | 两个可独立运行的 QRS 检测方法。 | 对疑似长 RR 条带做二次检峰。当前仓库已有 NeuroKit2 的离线对照、回退和一致性评估，可先复用。 [现有检峰对照](../../agent/evaluation/peak_comparison.py) · [NeuroKit2](https://neuropsychology.github.io/NeuroKit/functions/ecg.html) · [WFDB Python](https://wfdb-python.readthedocs.io/en/latest/processing.html) |
| **PhysioNet/CinC 2015 开放实现** | 公开了针对 ICU 告警真伪的算法，包含室速、室扑／室颤和多信号质量核验。 | 借鉴候选复核和同步脉搏证据的使用。独立评估从连续 ECG 首次发现事件的能力，另做运动伪差条件下的验证。 [挑战说明与源码](https://physionet.org/content/challenge-2015/1.0.0/sources/) |
| **rOpenSci spiro / PulseKit** | spiro 可读取部分代谢车格式并汇总负荷阶段。PulseKit 支持整理 Auricle 多模态信号、标志点和质量。 | 先通过文件导入阶段、时间和负荷。用 PulseKit 核对 ECG、PPG 与活动的时间线。恢复心率由 ECG_Agent 按固定协议计算。 [spiro](https://docs.ropensci.org/spiro/) · [PulseKit](https://github.com/chai-toronto/pulsekit) |
| **LangGraph** | 将固定节点和需要模型推理的节点放在同一工作流中。 | 流式检测和内置规则作为固定流程。复核任务可读取已验证的条带、运动阶段、血压和指南，并独立记录 Judge 结果。 [工作流和 Agent](https://docs.langchain.com/oss/python/langgraph/workflows-agents) |

## 3. 与现有仓库的接入边界

```text
WFDB 或波形流 → 原始样本、切窗、质量、R 峰
                    ├─ 现有 AF 支路 → AF Episode
                    ├─ 逐搏分类 → PVC 证据、计数、成对室早与短阵候选
                    ├─ 跨窗 R 峰配对 → 长 RR 间歇候选
                    └─ 同步康复阶段与心率 → 运动后心率恢复测量
已提交证据 → 患者状态与事件账本 → 确定性规则 → 内部提示或复核任务
已提交告警、会话与指南 → 可选复核 Judge、用户问答
```

### 3.1 证据和时间

| 拟增证据 | 主位置 | 最少保存的字段 |
|---|---|---|
| 逐搏观察 | 原始记录中的绝对采样位置 | 患者、流、记录、导联、采样率、拍点、来源窗口或条带、分类及可判定性、模型与预处理版本、事件时间、可用时间 |
| 长 RR 候选 | 两个相邻且可核验的 R 峰 | 两个采样位置、间期、信号连续范围、质量、第二检峰方法结果与拒判原因 |
| 室性短阵或节律候选 | 逐搏序列或波形段 | 起止样本、构成短阵的心搏及其版本、持续时间和速率、质量、边界依据、是否中断 |
| 康复测量 | 一次会话、一次运动及指定恢复时点 | 终点与来源、恢复方式、峰值或终点心率、测量区间、可用覆盖、处方或用药引用、方法版本 |

同一记录重叠窗口中的同一搏只计一次。稳定候选用原始采样位置，轻微检峰偏移在同一记录和导联内按验证集冻结的容差匹配。不同来源或模型版本可各保留结果，单次评测和状态投影指定有效生产者。所有样本区间沿用项目左闭右开语义。

计算状态持有最近已确认心搏、有效覆盖和滚动计数。提交逐搏证据、相关进度与下游任务使用事务边界。崩溃后按已提交位置恢复，跨缺样区间应清空连续性。需要右侧样本时记录 `required_input_end_sample`，水位到达前状态为待评估。现有原生检峰使用窗口内双向滤波，离线基线按窗口可用时间出结果。真正在线的时延验收另外核对预处理和等待右侧样本的代价。 [WFDB 入口](../../agent/data/adapters/wfdb.py) · [流式记忆](08_Streaming_Recovery_Memory.md) · [监测进度](../../agent/streaming/progress.py)

### 3.2 证据、提示和临床复核

单搏和恢复测量可以直接进入可查询证据。成对室早、长间歇和高风险节律候选需要触发工作流时，再生成带版本和来源的事件。新类型接入通用事件仓库和规则字段时，应逐项验证可用性、类型、能否重放和患者范围。首版采用现有内部提示和任务流。阈值由版本化实验配置提供，临床相关规则应带适用场景及来源。

Judge 利用已经计算好的计数、条带引用、信号质量和告警时已知的会话事实做影子复核。指南文本提供复核依据，长期波形和患者资料由工具按时间取用。运行时记录候选、规则命中、提示产生、Judge 启动和人工处理几个时间点，便于解释延迟来自哪一步。 [现有规则字段](../../agent/proactive/rules/conditions.py) · [康复会话](../../agent/reviews/rehab.py) · [Judge 门控](../../agent/reviews/judge_workflow.py)

### 3.3 首批代码改造位置

| 模块 | 建议落点 |
|---|---|
| 证据生产 | 在 `agent/processing` 实现逐搏证据构造、绝对采样对齐和工具适配。输入使用已提交的质量结果与源条带。现有 R 峰匹配逻辑用作评测。 |
| 逐搏运行和存储 | 在 `agent/streaming` 接入释放水位和逐条记录的进度。在现有 SQLite 迁移与业务仓库新增逐搏证据及修订，沿用稳定 ID、来源校验和已提交边界。 |
| 事件与规则 | 长间歇、成对室早和短阵以可核验的证据引用进入事件仓库。为对应事件增加明确的内部规则和承接任务。只逐搏记账的结果可直接按患者、记录和时间查。 |
| 康复与问答 | 复用注册会话、`event-history` 和事件引用。给恢复测量增加可追溯的会话输出，再扩展复核和查询的输入契约。 |

首批交付顺序为**参考逐搏导入、自动工具适配、连续与缺样测试、规则提示、临床上下文复核**。参考注释回放和自动工具回放使用不同运行配置，输出标明来源。对已提交的拍点或分类后来有更正时追加修订，使用新证据重算所影响的计数区间；旧告警继续能定位其触发时使用的证据版本。 [事件仓库](../../agent/repositories/event_repository.py) · [现有状态投影](../../agent/trackers/health_state_tracker.py)

## 4. 专项功能设计

### 4.1 PVC、成对室早与负荷

**Premature Ventricular Contraction（PVC，室性早搏）**首版要回答“哪一搏可疑，当前阶段累计多少”。先导入 MIT-BIH 的参考逐搏标签跑通证据和告警接口，再用 ECG-kit 或 OSEA 输出分类对照。后续若做项目内 Python 分类器，从 R 峰周围波形形态与邻搏 RR 特征起步，患者级拆分验证。明确 PAC、融合搏、起搏和噪声的标签映射及排除口径。当前 ECGFounder AF 模型的输出合同只包含 AF 相关分数。 [MIT-BIH 标签](https://physionet.org/content/mitdb/1.0.0/) · [当前模型合同](../../agent/processing/ecgfounder_model.py)

1. 单搏记录 `PVC_suspected`、其他已判读类别或 `unassessable`，带窗口和条带引用。
2. 成对室早要求两个相邻、可判读且有连续证据的室性搏动。已知其他搏动、未知拍点或波形缺口使连续性中断。相邻关系应跨窗口和文件边界检查记录身份与连续性。
3. 窗口和训练阶段同时输出疑似 PVC 数、可分类心搏数和有效覆盖时间。逐搏负荷使用疑似 PVC 搏数除以同一范围内可分类心搏数。每小时计数注明实际观察分母。零计数、有数值和不可估计分别表达。
4. 单发默认留下检测记录；成对、计数变化等是否创建复核任务由版本化规则决定。不同规则可复用同一搏证据。规则提示去重与心搏计数去重各自保留追踪记录。

### 4.2 疑似缓慢心律和长 RR 间歇

**Suspected bradyarrhythmia / prolonged RR interval（疑似缓慢心律／长 RR 间期）**使用连续可读波形里的相邻 R 峰。跨窗口保留尾部已核验心搏，等下一搏和必要的右侧样本可用后计算间期。用独立检峰器复核中间是否存在漏峰，记录起搏背景、削顶或失真。结果类型保留 `候选`、`检峰分歧`、`信号缺口` 和 `不可判读`。

对长 RR 持续到监测结束的情况保留右边界未知。在长 RR 候选和波形采集超时之间通过来源关联，读者能看到这是连续条带内的长间期，还是信号输入停止。高级别房室传导阻滞后续需要能辨识房室关系的条带和专门参考。 [现有质量检查](../../agent/processing/quality.py) · [AHA/ACC/HRS 心动过缓与传导延迟指南](https://professional.heart.org/en/science-news/2018-guideline-for-the-evaluation-and-management-of-bradycardia-and-cardiac-conduction-delay)

### 4.3 NSVT、VT 与 VF

**Nonsustained Ventricular Tachycardia（NSVT，非持续性室性心动过速）**的候选来自连续被判为室性的心搏序列。实验配置应同时冻结速率、连续搏动数、持续时间及不可判读规则。优先支持按实际起止样本回看，避免用 AF 专用的连续窗口确认策略折算短阵。

**Ventricular Tachycardia（VT，室性心动过速）**和 **Ventricular Fibrillation（VF，心室颤动）**用节律证据独立评估。先导入 VFDB 的节律转换标注检验回放提示、首次触发和去重。再将自动模型作为独立证据源与之对照。VF 存在难以稳健定位搏动的情况，评测保留波形节律和信号质量。能获取同时段 PPG 和血压时，可记录独立支持或质量冲突。高风险候选提示与节律亚型最终分类的时间分别计量。 [VFDB](https://physionet.org/content/vfdb/1.0.0/) · [ESC 室性心律失常指南](https://www.escardio.org/guidelines/clinical-practice-guidelines/all-esc-practice-guidelines/ventricular-arrhythmias-and-the-prevention-of-sudden-cardiac-death/)

### 4.4 运动后心率恢复

**Post-exercise Heart Rate Recovery（HRR，运动后心率恢复）**先作为会话测量。首版用运动峰值心率减去协议指定恢复时点的 ECG 心率，记录峰值估计方法、恢复测量窗及可用覆盖。如果协议采用运动结束时的心率作为起点，保存成独立口径。恢复举例可取运动结束后第 1 分钟并预设测量窗位置，所用样本到齐之后才发布结果。

优先使用术后康复数据的功率车标注起点、测试时长与同步加速度核对终点。实际结束时间存为 `observed`、`derived` 或 `unknown`。六分钟步行数据有实际行走超时的记录，进入 HRR 评测前核对终点。记录主动或被动恢复、体位、适用处方与影响心率的用药。阶段不清或测量窗无足够有效 ECG 时输出不可评价原因。 [术后康复数据](https://physionet.org/content/wearable-exercise-frailty/1.0.0/) · [心衰运动心率研究](https://doi.org/10.1161/CIRCHEARTFAILURE.109.877720) · [ESC 心脏康复指南](https://www.escardio.org/guidelines/clinical-practice-guidelines/pocket-guidelines/cardiac-rehabilitation/)

## 5. 数据与实验一起接入

| 数据 | 可直接使用的参考 | 用于哪一步 |
|---|---|---|
| **MIT-BIH Arrhythmia Database** | 有专家复核的逐搏、节律与质量标注 | 验证 R 峰、单发 PVC、可核对的成对室早和拒判。按已有逐搏位置派生窗口标签。 [数据](https://physionet.org/content/mitdb/1.0.0/) |
| **Icentia11k** | 连续单导联 ECG，有可区分正常搏、PAC 与 PVC 的逐搏标签 | 扩大逐搏验证和长程计算实验。预先排除与开发、微调或同源划分重叠的记录。 [数据](https://physionet.org/content/icentia11k-continuous-ecg/1.0/) |
| **MUSIC 慢性心衰队列** | 936 条长程 Holter 与患者级临床表关联，提供 24 小时室早计数、室速类别、最长 RR 间歇及背景 | 心衰队列验证全记录计数、最长 RR、触发负担及覆盖。记录级汇总用于整条记录对照，局部回放需有相应范围的参考才能评分。 [数据](https://physionet.org/content/music-sudden-cardiac-death/1.0.1/) · [字段表](https://physionet.org/content/music-sudden-cardiac-death/1.0.1/subject-info.csv) |
| **VFDB / Sudden Cardiac Death Holter Database** | VFDB 有节律转换标记，长程猝死 Holter 另有室颤起点和部分临床资料 | 测 VT/VF 提示和首次触发延迟。两个库含同源录制，按原始病例隔离划分。 [VFDB](https://physionet.org/content/vfdb/1.0.0/) · [SDDB](https://physionet.org/content/sddb/1.0.0/) |
| **术后康复队列 / Auricle** | 前者有 ECG、加速度、功率车数据和运动起点。后者有心衰受试者的同步 ECG、PPG、活动和带有效性标志的无创血压 | 前者验证运动阶段与 HRR。后者验证质量、同会话证据读取和复核，缺少节律时间标注的时段用于覆盖与流程分析。 [术后康复数据](https://physionet.org/content/wearable-exercise-frailty/1.0.0/) · [Auricle](https://physionet.org/content/auricle/1.0.1/) |

各数据集内部按原始患者、记录、会话、导联和时间轴关联。跨数据集统一工具输入和标签映射。MUSIC 的整条 Holter 结果仅作评测参考，回放过程只读取当时已可用的病史、测量和采集资料。先用一小批记录做文件、采样率、单位和标签审计。全量实验按患者切分，汇总保留可观察和可分类的分母，并报告不同导联、设备和信号质量下的表现。

## 6. 指标与实验对照

- **逐搏检测。** 用已有 `match_beats` 做固定容差的一对一匹配。报告 PVC 精确率、召回率、有效心搏覆盖及拍点误差。匹配到位置后再核对标签，漏峰与类别错分分别计数。参考 beat 标注可直接使用。
- **窗口与内部提示。** 需要对齐既有 VitalAgent 风格的形式时，用互不重叠的 10 秒评测窗，任何一个已标注 PVC 拍点在窗内即可产生正窗。无参考覆盖的窗口标未知，负窗要求可判读且有完整参考。分别记录检测窗和实际提示产生时间，带去重规则的提示不能反推检测能力。首轮无需制作 PVC 区间。 [现有 AF 评测形式](../../agent/evaluation/af_alert_metrics.py)
- **真实心衰回放。** 在 MUSIC 上报告记录级 PVC 计数误差、最长 RR 误差、有效监测时长和每小时提示数。每小时提示数描述告警负担。误报率需要能核验报警真伪的参考，局部挑选的阳性条带仅用于案例验证。
- **高风险节律回放。** 使用现成的节律起点标注，报告参考事件覆盖和首次提示延迟。首次可用提示时间用实际回放时钟。起点在记录外或质量不足时记录不可估计。区间重叠评估可用于后续定位边界问题。
- **运动恢复。** 报告可靠终点比例、有效恢复窗比例、心率和 HRR 与同方法参考的偏差、主动与被动恢复的分层。比较不同终点判定对 HRR 的影响，并核对术后队列中的用药和测试条件。
- **Judge 对照。** 固定工具、阈值和患者划分，分别对照规则流程与规则加影子 Judge 的复核结果。报告实际调用率、证据引用正确率、信息不足识别和模型延迟。影子 Judge 意见不进入该实验的原始告警评分。

## 7. 实施批次与完成条件

| 批次 | 要完成的代码接入 | 验收 |
|---|---|---|
| **P0 参考证据与逐搏链路** | WFDB 专项标签导入，逐搏证据、绝对采样位置对齐、多窗去重、质量与版本字段、事件账本读取 | 同一段连续 ECG 换成不同分块方式，结束后可核验的逐搏计数一致。重复回放无重复记录。AF 原有入口通过回归测试 |
| **P1 PVC 与长间歇** | 跑通外部逐搏工具适配；加成对室早、负荷、长 RR 候选及二次检峰；提交内部复核任务 | MIT-BIH／Icentia11k 能输出逐搏与窗口指标。MUSIC 能生成整条记录对账和覆盖。漏峰、真实长 RR 和缺样的样例分别处理 |
| **P2 心率恢复与同步上下文** | 将运动起止、来源和恢复方式导入会话；计算可追溯的 HRR；报告阶段计数和同步血压 | 带来源的运动终点才能进入主评测；未到达恢复测量时点保持等待；同次会话的阶段、血压和条带可从报告回查 |
| **P3 室性短阵与高风险节律** | 逐搏短阵聚合，VT/VF 注释回放，自动候选模型对照和告警去重 | 有专家参考的事件按首次提示时刻验收。覆盖重启、噪声、患者隔离和迟到修订。规则、Judge 与人工复核分别记录 |

实验先走本地小样本。需要扩展到 Hong 时，项目代码按现有仓库流程部署到 `/home/gaojiajun/ECG_Agent`。数据与结果留在 `/data/1shared/gaojiajun/ECG_Agent/`。运行清单保存 Git 提交、数据版本、样本范围、队列划分、工具与规则版本、时间口径和 CPU/GPU 设置。记录级任务可并行，单条记录按其采集顺序处理。 [现有 Hong 评测协议](05_Evaluation_and_Hong_Experiments.md) · [项目执行入口](../../README.md)
