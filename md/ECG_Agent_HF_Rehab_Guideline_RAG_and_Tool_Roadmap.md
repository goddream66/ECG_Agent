# ECG_Agent 下一步改造方案：心衰康复指南检索与工具接入

2026-12-03 · 设计提案 · 基于 `D:/ECG_Agent` 当前工作树，包含 HEAD `f5de8b0` 之后尚未提交的实现。

## 1. 改造顺序

**指南 RAG 可以先于 LLM Judge 开工。** 先做可独立验收的指南语料、检索和引用核验，再把检索结果接到现有事件复核，使用模板输出。待检索、患者证据和审核接口稳定之后，再用 LLM Judge 做复杂病例的辅助复核。

```text
已提交的 ECG 窗口、节律观察、事件版本
                         ↓
           现有 Task Profile → 工具 → Verifier
                         ↓
          康复会话证据 + 按场景检索的指南条款
                         ↓
      首版：模板复核报告 → 人工复核
      后续：LLM Judge 影子对照 → 人工复核
```

首版只跑通一个场景：**康复会话内出现疑似 AF，或既知 AF 伴心室率变化，需要核对负荷、症状和处方**。指南库可以提前收录其他类别；检测工具按输入条件和验证进度独立上线。第 5 节给出已核对的外部工具及论文，第 8 节展开贴文中的临床与生理约束全名。

## 2. 当前仓库可复用的能力

| 当前实现 | 本次复用方式 |
| --- | --- |
| 原生 R 峰、HR/RR 和波形质量 | 读取已提交的测量，保留分析器版本、拒判原因和源采样点。检峰候选对照已有评价入口 |
| `rr-screen`、`RhythmObservation`、ECGFounder、OR 融合回放 | 读取已运行的筛查结果、生产者版本和分歧。RR 基线及融合的真实队列效果继续用既有评价流程验证 |
| `query ecg-window-analysis --window-id`、`get_ecg_window_analysis` | 读取指定窗的来源、测量、质量与节律证据。沿用 `until`、`available_by` 和测量版本核验，旧测量上的节律结果在报告中明确标识 |
| `review_af_episode`、`get_pinned_episode`、已有内部复核 | 以固定的事件版本和证据截止时间启动复核。同一事件可在后续证据到达后生成新版补充报告 |
| 类型化 Rule Engine、确定性 Planner/Executor/Verifier | 继续负责可执行条件、计划、权限和证据验证。当前工作树只有 Judge 的架构设计和人工复核，未发现已接通的 LLM 客户端、Judge 运行链路或指南检索模块 |

定位见 [RR 筛查入口](../agent/streaming/rr_screening.py)、[窗口查询工具](../agent/tools/ecg_window.py)、[复核配置](../agent/core/profiles.py)、[结果验证](../agent/core/verifier.py)、[已有架构与评测](../docs/architecture.md#rr-节律筛查与检峰对照)。此前的 [VitalAgent 信号处理改进方案](ECG_Agent_VitalAgent_Signal_Processing_Improvement_Plan.md) 是当时的设计基线，本文以上表的当前实现为准。

## 3. P0：先做定向指南检索

### 3.1 语料按适用场景组织

首版维护一份人工审核的指南清单和条款索引，按章节建议或表格行切分。一个条目应连同所属标题、适用范围和必要脚注一起保存。优先保存团队撰写的释义及原文定位，只有来源许可允许时才纳入原文。

| 字段 | 用途 |
| --- | --- |
| `guideline_id`、发布机构、文档类型、版本、发布日期 | 区分正式指南与专家共识，冻结来源版本 |
| `clause_id`、章节、表号/行名、URL、来源摘要 | 可回到原始建议或表格行 |
| `scenario` | 区分训练开始前、训练中、恢复期、长期随访，另区分运动试验、监督训练和居家监测 |
| `population`、`event_types`、`required_context`、`exceptions` | 表达 HF 人群、异常类别、必要证据和例外条件。适用范围同时包含场景及临床前提 |
| `review_status`、`source_hash`、`corpus_version` | 记录人工审核、来源变更与可复现性。只有已审核条款供首版复核使用 |

首批语料范围：

- 训练资格与风险分层。用 **2026 ESC 心脏康复指南表 4**、**中国心衰指南 2024 运动康复章节**和**慢性心衰心脏康复中国专家共识**做第一批场景标签。来源保留各自的表头和语境。 [ESC 指南表 4](https://academic.oup.com/eurheartj/article/47/39/5631/8766284) · [中国心衰指南](https://csc.cma.org.cn/art/2024/4/18/art_619_56221.html) · [中国专家共识](https://cmab.yiigle.com/uploads/guide_html/%E6%85%A2%E6%80%A7%E5%BF%83%E5%8A%9B%E8%A1%B0%E7%AB%AD%E5%BF%83%E8%84%8F%E5%BA%B7%E5%A4%8D%E4%B8%AD%E5%9B%BD%E4%B8%93%E5%AE%B6%E5%85%B1%E8%AF%86.html)
- 训练中异常与复核。用 **JCS/JACR 指南表 20**保留其训练终止条件分类，用 **2024 ESC AF 指南**归档筛查、心电证据与临床确认的条款，便于解释已知 AF、疑似首次观测和临床确认新发这三种情况。 [JCS/JACR 表 20](https://www.jstage.jst.go.jp/article/circj/87/1/87_CJ-22-0234/_html/-char/en) · [2024 ESC 房颤指南](https://doi.org/10.1093/eurheartj/ehae176)

### 3.2 独立检索接口与返回值

P0 已提供独立的本地检索命令。从仓库根目录可用以下固定日期的样例复现训练前引用。

```powershell
python -m agent.cli guideline-lookup --as-of 2026-12-03 --query '房颤' --scenario supervised_training --phase pre_session --population heart_failure --af-status confirmed_new_onset --corpus-version hf-rehab-1.0.0
```

返回的 `applicable` 表示索引中的适用范围匹配。`source_verified` 表示源码记录中的出处和释义经过核对，临床审核状态另行记录。报告返回的哈希涵盖所用语料及索引中的来源元数据和条款记录。当前索引保存文献定位和短释义，可独立用于离线研究复核。ESC 对指南内容用于软件和生成式 AI 发布了权限说明，接入正式语料或 Judge 前应按发布方说明核对使用条件。 [ESC 发布方说明](https://www.escardio.org/guidelines/clinical-practice-guidelines/all-esc-practice-guidelines/atrial-fibrillation/)

建议在 `agent/guidelines/` 实现本地语料读取和条款检索，用离线命令核对条款索引。首版数据量较小，采用**场景/人群/事件过滤 + 关键词及中英文同义词匹配**，固定排序和并列顺序。后续根据召回失败案例评估是否有必要加入向量混合检索。

- 输入结构化上下文，例如 `scenario=supervised_training`、`phase=exercise`、`event_type=af_suspected`、`known_af=unknown`、语料版本及文献有效日期。检索使用最少事实字段，指南索引存公开资料。
- 先过滤明确不适用的条款，再匹配主题。若关键场景未知，允许返回需要补充上下文的参考条款，状态标为 `context_missing`。同时支持 `applicable`、`no_match`、`source_conflict`，并记录原因。多个独立来源不一致时，分别返回条款和适用条件。
- 返回的条款 ID、原文定位、来源版本、适用理由和未满足的前提组成可核验引用。报告分别保存**患者证据截止时间**与**指南语料版本及有效日期**，历史回放可重现当时检索结果。
- 指南索引评估标准为条款召回、场景错配和出处可核验性。至少覆盖「疑似首次 AF 与确诊新发」「训练前与训练中」「监督训练与居家」「运动试验与训练」「信息缺失」「来源版本变更」六类对照。对金标条款计算 Recall@k，另外报告场景错配率和引用定位成功率。

可借鉴 VitalAgent 将指南库设计为独立组件的做法。其本地 `agent/proactive/guidelines/__init__.py` 支持按章节读取，Judge 在需要时调用。ECG_Agent 的首版增加场景匹配和检索测试即可，独立于模型运行。

## 4. P1：用 AF 场景接通患者证据与指南

### 4.1 先补康复上下文

首版新增最小的康复会话证据和版本化运动处方记录。可先用明确的离线样例导入做回放验收。

| 记录 | 首版输入 |
| --- | --- |
| 康复会话 | 会话 ID、患者、监测流、活动阶段和时间区间，标明监督训练或居家 |
| 运动负荷与症状 | 实测负荷或 Borg、症状及其发生时间，BP/SpO₂ 有记录时引用。缺失与明确无症状分别保存 |
| 处方与病史 | 有效处方版本、适用会话阶段、已知 AF 状态。设备或药物信息有来源时按有效期引用 |

每条记录都有事件时间、可用时间、来源、单位和质量状态。与 ECG 仅在同一患者及会话范围对齐。对于异常后补测的血压，首次复核只显示当时缺失，后续复核版本再引用补到的测量。对暂停或恢复阶段也沿用同一规则。

### 4.2 报告先用模板，接入现有复核

离线复核命令已接入现有 `run-proposals` 生成的任务。用返回的 `task_id`、一份版本化会话记录和明确的指南日期生成补充报告。

```powershell
python -m agent.cli --db runtime/state.sqlite3 rehab-review --patient P001 --stream S001 --task-id TASK_ID --context session.json --guideline-as-of 2026-12-03 --output af-rehab-review.json
```

会话 JSON 顶层提供 `patient`、`stream`、`session_id`、`version`、`time_domain_id` 和 `scenario`，已知时附 `population`。`phases`、`observations`、`prescriptions` 及 `af_history` 的证据条目都带 `id`、`source`、`version`、`available_at`。阶段有 `phase/start/end`，测量有 `kind/observed_at/unit/quality/value`，处方有 `phase/effective_from/effective_until` 及可选 `max_heart_rate_bpm`，病史有 `status/effective_from`。完整样例见 [AF 复核集成测试](../tests/integration/test_af_events.py)。将 `symptoms` 的已确认无症状值写为空列表。缺记录保留为缺失。后续使用 `--available-by` 和新输出路径可以重做同一事件的补充报告，保留已锁定的窗口证据和原事件版本。处方对照仅在可用 ECG 窗口整段属于同一阶段和处方时输出。

1. 现有 AF 复核继续固定 `event_id`、`event_version`、`until` 和 `available_by`。模板报告读取已核验的事件结果和相关 ECG 窗口，附上测量与节律观察 ID。回放中的疑似 AF 仍按筛查语义呈现。
2. 用已核验的阶段、病史和事件类型构造检索请求，合并两个部分形成**独立的复核补充报告**，关联原 `run_id`。建议包含 ECG 事实、康复上下文、缺失证据、适用条款及人工复核问题。没有可用条款时照常提供 ECG 证据，并记录检索状态。
3. 现有 `get_pinned_episode` 保持任务主结果。现有 `Executor` 对 `context_only` 步骤保留证据但丢弃返回数据，`run_task` 也只用首步作为主结果。首版建议在已提交的 review run 之后做报告组合。若后续把指南检索注册为工具，明确其返回数据如何交给报告组合器，并为无波形依赖的公开引用增加专门的 `guideline_clause` 验证，使用语料清单和条款哈希校验。
4. 确定性条件由审核过的 Profile 显式声明，例如已有处方边界和阶段一致、测量可用、值已超出该处方。规则可以保存固定条款 ID 作为设计依据。检索负责呈现相关条款及适用性，运行时发布的规则按绑定版本执行。

例：某运动阶段发生疑似 AF，心室率证据已提交，病史未提供，BP 尚未到达。报告可写「运动阶段观察到疑似 AF；既往 AF 状态未知；血压待补。请复核条带、病史和同期生命体征」，并分别挂患者证据与指南条款。待病史明确后，按新增证据生成新版补充报告。

落点见 [Episode 复核工作流](../agent/core/proposal_workflow.py)、[Executor](../agent/core/executor.py)、[任务报告](../agent/core/orchestrator.py)、[现有规则解释器](../agent/proactive/rules/conditions.py)。

## 5. ECG 工具按成熟度逐个加入

| 顺序 | 工具或能力 | 接入条件与落点 |
| --- | --- | --- |
| 首版 | **AF 疑似事件、HR/RR 与窗口质量** | 复用 `get_ecg_window_analysis`、固定版本 AF Episode 与 RR/ECGFounder 观察。补最小的会话与处方读取即可 |
| 第二批 | **缓慢心律、长间歇候选** | 复用逐搏索引和质量证据。先完成漏检、断导、缺样、起搏干扰的回放验证。高级别 AVB 另需可判读房室活动的条带、经验证工具或人工标注 |
| 第二批 | **PVC、Couplet、NSVT，以及 VT/VF 高风险证据** | 先接入带来源的逐搏结果或专家标注，保留形态、顺序、速率、持续时间及短阵边界。覆盖正常、噪声和真实异常后，再决定是否注册自动检测工具。高风险复核路径可先用已标注事件验收 |
| 后续 | **ST/T、QTc、心率反应和恢复** | ST/T、QTc 先读符合要求的 ECG 测量报告。心率反应和恢复先精确记录负荷、运动终点和恢复协议，数据满足后才实现计算工具 |

每类工具先有稳定结果和失败状态，再接入对应 Task Profile。报告明确表示「尚未具备能力」「证据质量不足」「结果不确定」等状态，能够处理白名单中某个工具不可用的现实情况。

### 5.1 已核对的工具仓库与论文

下表给出每项资源的输入、产出及在 ECG_Agent 的试接方式。表中的新入口是建议名称。先把外部工具的结果转换为有来源、时间和质量状态的证据，再由 Agent 查询。

| 能力 | 论文与仓库 | 可复用的输入与输出 | ECG_Agent 的接入和验收 |
| --- | --- | --- | --- |
| **房颤筛查、心率和间期分析** | [VitalAgent 仓库](https://github.com/dksezd/VitalAgent)、[VitalAgent 论文](https://arxiv.org/abs/2605.29483)、[ECGFounder 论文](https://arxiv.org/abs/2410.04133)、[论文所列代码仓库](https://github.com/bdsp-core/ECGFounder) | RR 规则读取 R 峰间期，输出变异系数、差分熵、转折点比例与筛查标签。ECGFounder 提供心电图表征或分类输出 | 首版复用本项目 `rr-screen`、现有 ECGFounder 房颤下游分类头和单窗分析工具。冻结两路生产者、模型阈值及融合配置，回放检验误报、拒判和延迟。在心衰康复会话中单独分层评价 |
| **R 峰复核与较长 RR 间期** | [NeuroKit2 仓库](https://github.com/neuropsychology/NeuroKit)、[Makowski 等，2021](https://doi.org/10.3758/s13428-020-01516-y)、[WFDB Python 仓库](https://github.com/MIT-LCP/wfdb-python) | NeuroKit2 提供清洗、检峰和质量方法。Waveform Database（WFDB）Python 包读取原波形及参考标注 | 已有 NeuroKit2 可选评价依赖，直接扩展 [检峰对照](../agent/evaluation/peak_comparison.py)。在固定源采样坐标上对照原生与候选检峰，输出一致性、缺样、漏峰核查和较长间期候选。加入噪声和起搏分层，人工复核疑似真实停搏 |
| **室性早搏逐搏分类基线** | [ecg-kit 仓库](https://github.com/marianux/ecg-kit)、[Demski 和 Llamedo Soria，2016](https://doi.org/10.5334/jors.86) | MATLAB 工具箱提供逐搏检测及分类，可离线输出拍点与类别 | 先做适配器或导出标注导入，保留原始类别、映射版本、源采样点及导联。在 [MIT-BIH 心律失常数据库](https://physionet.org/content/mitdb/1.0.0/) 上验证室性搏动，再按连续搏动、速率和边界生成室性短阵候选 |
| **高风险室性节律参考事件** | [MIT-BIH 恶性室性异位搏动数据库](https://physionet.org/content/vfdb/1.0.0/)、[Greenwald 的心室颤动检测研究](https://dspace.mit.edu/handle/1721.1/92988) | 公开波形与节律标注可回放持续性室性心动过速、心室扑动或心室颤动相关片段 | 优先复用现有事件评价时间轴，在可观察时间内测事件检出、误报和首次提示延迟。逐搏 PVC 分类与 VT/VF 节律检测分别验收，阶段一可先用真值标注测试高风险复核流程 |
| **P 波、QRS 波群、T 波边界及 ST/QT 测量** | [ECGdeli MATLAB 仓库](https://github.com/KIT-IBT/ECGdeli)、[Pilia 等，2021](https://doi.org/10.1016/j.softx.2020.100639)、[PhysioNet ecgpuwave 文档](https://archive.physionet.org/physiotools/ecgpuwave/)、[NeuroKit2 波形分界接口](https://neuropsychology.github.io/NeuroKit/_modules/neurokit2/ecg/ecg_delineate.html) | 波形分界工具输出 P、QRS、T 的标志点，可用于测量 PR/QRS/QT，并给 ST 测量提供位置参考。ECGdeli 使用 MATLAB，仓库采用 GPL-3.0 系列许可 | 首版接收标准心电图报告，保存导联、原始区间、校正公式、基线及质量。后续在 [QT 数据库](https://physionet.org/content/qtdb/1.0.0/) 和 [Lobachevsky University Electrocardiography Database](https://physionet.org/content/ludb/1.0.1/) 对照标志点误差，在 [MIT-BIH ST Change Database](https://physionet.org/content/stdb/1.0.0/) 单独评估 ST 幅度和事件。房室传导阻滞、缺血和尖端扭转型室速另需事件级证据 |
| **运动负荷分段、气体交换与恢复心率** | [rOpenSci spiro 仓库](https://github.com/ropensci/spiro)、[Nolte，2023](https://doi.org/10.21105/joss.05089)、[Phan 等的射血分数保留心衰运动研究](https://pubmed.ncbi.nlm.nih.gov/19917649/) | R 包读取支持的代谢车逐次呼吸数据，输出各负荷阶段的心率、摄氧量等指标。心衰研究为变时功能和恢复心率提供目标人群依据 | 先从 `spiro_summary()` 或医院报告导入阶段数据，另用 ECG 计算定义明确的运动后心率下降。保存运动终点、恢复方式、时间偏差、用药与设备背景，缺少这些条件时返回原因。R 工具可离线执行，Python 运行时读取导出的数据 |
| **生命体征、体重与心衰长期趋势** | [HL7 FHIR R4 Vital Signs](https://hl7.org/fhir/R4/vitalsigns.html)、[LINK-HF 多中心研究](https://pubmed.ncbi.nlm.nih.gov/32093506/)、[随机 LINK-HF2 研究](https://pubmed.ncbi.nlm.nih.gov/42853165/) | 标准提供生命体征交换结构。LINK-HF 提供出院后多传感器个人基线设计，LINK-HF2 提供告警连到临床工作流的可行性参考 | 先用版本化 JSON 或 FHIR Observation 导入实测血压、血氧饱和度、体重，用已有纵向状态存放来源和时间。研究可借鉴个人基线与多变量偏离；LINK-HF2 的探索性临床结局未显示明确改善，项目须独立评估。这里引用的是研究与互操作规范，未核实有可直接调用的 LINK-HF 模型发行物 |

### 5.2 心衰康复研究和通用数据的分工

- **康复会话与处方设计**。HF-ACTION 的全名为 *Heart Failure: A Controlled Trial Investigating Outcomes of Exercise Training*（心力衰竭患者运动训练结局对照试验）。参考其监督训练与居家阶段、会话记录和处方进展。BioLINCC 提供申请入口，应按数据字典确认可申请字段和使用条件。逐搏波形加同步负荷、症状、设备和结局仍需独立核实。 [HF-ACTION 原始试验](https://pmc.ncbi.nlm.nih.gov/articles/PMC2916661/) · [NHLBI BioLINCC 数据与方案](https://biolincc.nhlbi.nih.gov/studies/hf_action/)
- **长期心衰波形和间期**。PhysioNet 的 BIDMC Congestive Heart Failure Database 可用于长程心衰波形回放。Congestive Heart Failure RR Interval Database（`chf2db`）可用于已有心搏注释的 RR 序列测试，其原始波形未发布。两者适用于长期测量或拒判分析。康复会话的阶段识别及生理约束仍需具有同步辅助证据的数据。 [BIDMC 心衰数据库](https://physionet.org/content/chfdb/1.0.0/) · [心衰 RR 间期数据库](https://physionet.org/content/chf2db/1.0.0/)
- **验证计划**。通用逐搏和波形数据库用于验证工具行为，标注回放用于验证多证据复核，真实心衰康复会话用于验证场景表现。三者分别报告结果。将外部工具版本、数据版本、导联、单位和参考标注来源放入回放清单。首版 AF 复核先补会话/处方导入，外部工具按任务逐个验收。


## 6. P2：满足条件后接入 LLM Judge

[LLM Judge 详细设计](V1_LLM_Judge_Gate_Design.md) 对照 VitalAgent，说明 ECG_Agent 的报告级门控、出处校验、可选缓存和 Hong/API 对照运行方式。

**Judge 的接入条件**是定向检索已完成验证，AF 模板报告已跑通，且能固定本次输入的事件、测量、语料和截止时间。随后可以按相同样例做模板与 Judge 的影子对照。

当前已有影子 Judge 的输入封装、结果校验和回退接口。`rehab-judge-check` 可用本地响应文件核对，其中声明 `report_id` 和 `findings`。每条发现包含 `kind`、`question`、`patient_evidence_ids` 和 `guideline_clause_ids`。`rehab-judge-run` 可显式调用模型端点并走相同的校验。回放可用注入的响应函数测试超时、越界引用和输入被改动。

- **调用时机**。初期针对人工触发的复核，以及已进入复核流程的证据冲突或复杂情形。保持诊断、规则和告警入口由现有路径独立运行。
- **执行位置**。当前 `query_state` 和 `run_pending_proposals` 在 SQLite 写事务内运行 Agent Core。Judge 的模型调用应使用已提交证据，在写事务外运行。结果提交前核对任务和事件引用，按输入版本及模型配置幂等保存。
- **输入与输出**。输入为已核验事实、缺失字段、允许引用的条款 IDs 和任务范围。输出用结构化字段表达复核意见，例如证据不足、分支冲突、建议人工核对的内容，并为每个判断绑定患者证据与条款引用。Verifier 检查范围和引用有效性，人工复核判断医学表述是否与证据相符。保留模型版本、提示版本、语料版本及运行记录。
- **失败回退**。超时、模型不可用、结构校验失败或引用越界时，保留原模板报告及人工复核任务，记录失败原因。Judge 意见写入单独的复核记录，事件事实或告警处理动作沿用已有版本化工作流。

### 6.1 Hong 的 Qwen 8B 与外部 API 共用的端点配置

VitalAgent 的 `ProactiveLLMJudge` 先根据心率、节律和持续性异常筛窗口，再用指南摘要和 `read_guideline_section` 支持模型取证。其 `InterventionDecision` 缓存有效判定，区分不可用和正常判定，并合并规则与 Judge 的干预结果。ECG_Agent 在已完成的 AF 复核之后按需运行影子 Judge，直接给它已筛选的证据与条款索引，不启用模型工具调用。端点适配器见 [judge_endpoint.py](../agent/reviews/judge_endpoint.py)，本地结果校验见 [rehab_judge.py](../agent/reviews/rehab_judge.py)。

若 Hong 已运行兼容 Chat Completions 的服务，先在 Hong 确认它注册的模型名。以下端口和模型名为示例，实际配置用服务返回值。如果服务器只有权重，确认具体 Qwen 版本和已安装的服务框架，再决定如何启动。已有服务可直接复用。 [Qwen 的 vLLM 部署文档](https://qwen.readthedocs.io/en/stable/deployment/vllm.html) · [vLLM API 文档](https://docs.vllm.ai/en/stable/serving/online_serving/openai_compatible_server/)

```bash
curl -fsS http://127.0.0.1:8000/v1/models
```

将端点信息保存为 `hong-judge.json`。`model_version` 建议填权重 revision 或本次部署版本，便于对照结果。只有端点确实支持对应的 Qwen thinking 参数时，才在配置里加入 `enable_thinking`。 [Qwen thinking 参数说明](https://qwen.readthedocs.io/en/stable/deployment/vllm.html)

```json
{
  "base_url": "http://127.0.0.1:8000/v1",
  "model": "served-model-name",
  "model_version": "recorded-weight-revision",
  "response_format": "json_schema",
  "timeout_seconds": 30,
  "max_tokens": 1024
}
```

```bash
python -m agent.cli rehab-judge-run --report af-rehab-review.json --endpoint-profile hong-judge.json
```

外部兼容 API 使用另一份配置，设 HTTPS `base_url`、对应的 `model` 和 `model_version`。如需鉴权，用 `api_key_env` 指定密钥环境变量名。按服务能力选择 `json_schema`、`json_object` 或 `prompt`，以及 `max_tokens` 或 `max_completion_tokens`。三个模式都经过同一份本地结果校验。请求只发送必要的结构化事实、临时证据编号和指南索引定位，原始 ECG、患者 ID、文件路径、自由文本症状及指南正文保留在本地。外部测试先用同一批合成样例。

对照记录保留端点配置指纹、声明与实际返回的模型名、尝试和耗时、可用的 token 统计，及校验后的 Judge 结果。用模板、Hong Qwen 和外部 API 跑同一批固定报告，比较结构合格率、越界引用率、复核问题覆盖和延迟。网络失败回退模板，测试结果不影响告警。

## 7. 首轮交付与验收

| 阶段 | 交付 | 完成条件 |
| --- | --- | --- |
| P0 指南检索 | 版本化语料清单、条款索引、本地检索、标注题集 | 同一输入与语料版本可复现，引用可定位，训练前/中及试验/训练的明确错配在关键对照样例中为零 |
| P1 AF 复核 | 最小会话输入、固定事件证据、带指南引用的模板补充报告 | 能回放已知 AF、疑似首次观测、缺处方、缺 BP、晚到测量、RR/模型分歧和检索失败；旧任务按各自截止时间复核 |
| P2 Judge 影子对照 | 结构化输出、出处校验、异步执行与降级 | 检查无证据断言、有效引用、复核完整性与调用耗时。比较模板与 Judge 在同组异常上的表现，由人工复核评价是否有增益 |

当前已实现 **指南检索、基于现有 AF 复核任务的离线补充报告，以及影子 Judge 的端点调用、引用校验和回退**。真实康复回放、临床审核、外部检测器验收和 Hong 的模型端点联调仍需要单独完成。

## 8. 附录：临床约束和生理约束的中英文全名

以下按贴文内容建立双语名称。适用场景作为指南索引元数据，实际患者证据在会话、处方、设备或检验记录中保存。条款示例供索引和回放设计，未写入可执行规则。

### 8.1 临床约束全名

| 中文全名 | 英文全名 | 场景和所需证据 |
| --- | --- | --- |
| 心力衰竭患者运动康复适应证、禁忌证与训练前危险分层 | Indications, Contraindications, and Pre-exercise Risk Stratification for Exercise-based Cardiac Rehabilitation in Heart Failure | 临床确认的稳定性心衰、纽约心脏协会心功能分级（New York Heart Association Functional Classification, NYHA）、急性失代偿性心力衰竭（Acute Decompensated Heart Failure, ADHF）、血流动力学稳定性。早期床旁活动和正式训练有各自阶段。 [中国心衰指南·运动康复](https://csc.cma.org.cn/art/2024/4/18/art_619_56221.html) · [ESC 心脏康复指南](https://academic.oup.com/eurheartj/article/47/39/5631/8766284) |
| 运动试验和运动训练的绝对与相对终止指征 | Absolute and Relative Criteria for Terminating Exercise Testing or Exercise Training | `exercise_testing` 与 `exercise_training` 分开标注。JCS/JACR 表 20 对应运动训练，包含心脏骤停、严重心动过缓、致命性室性心律失常、症状或生命体征突变及符合导联条件的 ST 抬高。相对指征包含新发心律失常、ST 压低、血压与血氧异常和症状恶化。导联排除条款随原文保存。 [JCS/JACR 表 20](https://www.jstage.jst.go.jp/article/circj/87/1/87_CJ-22-0234/_html/-char/en) |
| 新发心房颤动或心房扑动、伴快速心室率的房颤及室上性心动过速 | New-onset Atrial Fibrillation (AF) or Atrial Flutter (AFL), Atrial Fibrillation with Rapid Ventricular Response (AF with RVR), and Supraventricular Tachycardia (SVT) | 指南资格限制、运动中观察以及临床确认分别记录。需要有质量记录的心电图、心室率、症状、血压和既往史。 [ESC 心脏康复表 4](https://academic.oup.com/eurheartj/article/47/39/5631/8766284) · [ESC 房颤指南](https://doi.org/10.1093/eurheartj/ehae176) |
| 室性早搏、成对或三联室性搏动、非持续性室性心动过速、持续性室性心动过速和心室颤动 | Premature Ventricular Contractions (PVCs), Ventricular Couplets or Triplets, Non-sustained Ventricular Tachycardia (NSVT), Sustained Ventricular Tachycardia (VT), and Ventricular Fibrillation (VF) | 逐搏形态、频率、连续搏动数、持续时间、症状和血流动力学支持。长期室性早搏负荷（Premature Ventricular Contraction Burden）单列。 [ESC 室性心律失常指南](https://doi.org/10.1093/eurheartj/ehac262) |
| 窦性心动过缓、窦性停搏与房室传导阻滞 | Sinus Bradycardia, Sinus Arrest, and Atrioventricular Block (AV Block, AVB) | 展开为二度房室传导阻滞（Second-degree Atrioventricular Block）、高度房室传导阻滞（High-grade Atrioventricular Block）与三度或完全性房室传导阻滞（Third-degree or Complete Atrioventricular Block）。保留可观察的房室活动和起搏背景。 [中国心衰指南](https://csc.cma.org.cn/art/2024/4/18/art_619_56221.html) · [JCS/JHRS 心律失常诊断与风险评估指南](https://www.jstage.jst.go.jp/article/circj/86/11/86_CJ-22-0827/_html/-char/en) |
| 运动诱发的心肌缺血、ST 段压低或抬高、T 波倒置 | Exercise-induced Myocardial Ischaemia, ST-segment Depression or Elevation, and T-wave Inversion | ESC 表 4 的「低强度运动即出现显著缺血」保存为训练前相关资格条款，记录来源条件（低于 2 MET 或低于 50 W）及具体试验方式。训练中单独保存实际导联、ST 偏移、基线、症状和负荷。 [ESC 心脏康复表 4](https://academic.oup.com/eurheartj/article/47/39/5631/8766284) · [JCS/JACR 表 20](https://www.jstage.jst.go.jp/article/circj/87/1/87_CJ-22-0234/_html/-char/en) |
| 心率校正 QT 间期延长及尖端扭转型室性心动过速风险 | Heart Rate-corrected QT Interval (QTc) Prolongation and Risk of Torsades de Pointes (TdP) | 保存 QT、QTc、公式、导联、基线、药物及检验。贴文的 500 ms 和相对基线 60 ms 属于药物相关院内 QT 监测来源，归入该场景索引。 [AHA/ACCF 院内 TdP 预防科学声明](https://doi.org/10.1161/CIRCULATIONAHA.109.192704) |
| 心脏植入式电子装置状态与运动限制 | Cardiac Implantable Electronic Device (CIED) Status and Exercise Limits | 心脏起搏器（Cardiac Pacemaker）、植入式心律转复除颤器（Implantable Cardioverter-defibrillator, ICD）、心脏再同步治疗（Cardiac Resynchronization Therapy, CRT）、带除颤功能的心脏再同步治疗（Cardiac Resynchronization Therapy with Defibrillation, CRT-D）。起搏感知（Sensing）、夺获（Capture）、设备放电（Device Shock）和检测/治疗区间用设备记录，运动上限用有效个体处方。 [中国慢性心衰心脏康复共识·特殊患者](https://cmab.yiigle.com/uploads/guide_html/%E6%85%A2%E6%80%A7%E5%BF%83%E5%8A%9B%E8%A1%B0%E7%AB%AD%E5%BF%83%E8%84%8F%E5%BA%B7%E5%A4%8D%E4%B8%AD%E5%9B%BD%E4%B8%93%E5%AE%B6%E5%85%B1%E8%AF%86.html) · [JCS/JACR 指南·装置植入后康复](https://www.jstage.jst.go.jp/article/circj/87/1/87_CJ-22-0234/_html/-char/en) |

### 8.2 生理约束全名

| 中文全名 | 英文全名 | 记录口径 |
| --- | --- | --- |
| 运动处方的频率、强度、时间与类型 | Frequency, Intensity, Time, and Type (FITT) of Exercise Prescription | 保存每周次数、每次时长、负荷区间及运动方式。有效处方及运动阶段同时进入证据。 [2026 ESC 心衰指南](https://doi.org/10.1093/eurheartj/ehag100) |
| 实际运动负荷与代谢当量 | Exercise Workload and Metabolic Equivalent of Task (MET) | 功率单位为瓦特（watt, W），MET 同时保存来源或估计方法。绑定设备、运动方式、阶段和持续时间。 [ESC 心脏康复指南](https://academic.oup.com/eurheartj/article/47/39/5631/8766284) |
| 心率储备、静息心率、最大心率与目标训练心率 | Heart Rate Reserve, Resting Heart Rate, Maximum Heart Rate, and Target Training Heart Rate | 心率储备字段用 `heart_rate_reserve_bpm`，按处方记录静息与最大心率来源、选用比例和目标值。AHA/AACVPR 科学声明所列「低于试验异常发生心率 10 次/min」归入处方参考条款。 [AHA/AACVPR 心脏康复核心组成 2024 更新](https://www.ahajournals.org/doi/pdf/10.1161/CIR.0000000000001289#page=7) |
| 峰值摄氧量、摄氧量储备及心肺运动试验 | Peak Oxygen Uptake (VO₂peak), Oxygen Uptake Reserve (VO₂R), and Cardiopulmonary Exercise Testing (CPET) | 记录绝对或体重归一单位、试验方案和峰值计算方法。同章可记录无氧阈（Anaerobic Threshold, AT）及六分钟步行试验（Six-minute Walk Test, 6MWT）的来源。 [中国慢性心衰心脏康复专家共识](https://cmab.yiigle.com/uploads/guide_html/%E6%85%A2%E6%80%A7%E5%BF%83%E5%8A%9B%E8%A1%B0%E7%AB%AD%E5%BF%83%E8%84%8F%E5%BA%B7%E5%A4%8D%E4%B8%AD%E5%9B%BD%E4%B8%93%E5%AE%B6%E5%85%B1%E8%AF%86.html) |
| Borg 主观用力程度评分 | Borg Rating of Perceived Exertion (RPE) Scale | 保存量表类型，贴文使用 6–20 量表。用药、房颤和起搏背景下记录处方实际选择的强度方法。 [AHA/AACVPR 2024 科学声明](https://doi.org/10.1161/CIR.0000000000001289) |
| 运动变时功能不全与运动后心率恢复 | Chronotropic Incompetence (CI) and Post-exercise Heart Rate Recovery (HRR) | 运动后心率恢复用 `heart_rate_recovery_bpm`，保存运动终点、测量时间点、主动/被动恢复、药物与设备状态。心率储备和心率恢复都常缩写为 HRR，数据库使用全义字段。 [Phan 等，心衰运动心率研究](https://pubmed.ncbi.nlm.nih.gov/19917649/) |
| 运动血压反应、收缩压及舒张压 | Blood Pressure Response to Exercise, Systolic Blood Pressure (SBP), and Diastolic Blood Pressure (DBP) | 区分负荷递增时下降和单次低/高血压，保存阶段及 mmHg。贴文 <80、≥250、≥115 mmHg 分别对应 JCS/JACR 表 20 的相对终止条款。 [JCS/JACR 表 20](https://www.jstage.jst.go.jp/article/circj/87/1/87_CJ-22-0234/_html/-char/en) |
| 外周血氧饱和度下降 | Peripheral Oxygen Saturation (SpO₂) Desaturation | 保存脉搏血氧读数和静息基线、运动读数质量及吸氧背景。指南中的低于 90% 或较静息下降至少 5% 按源条款保存，数值字段区分血氧百分值与差值。 [JCS/JACR 表 20](https://www.jstage.jst.go.jp/article/circj/87/1/87_CJ-22-0234/_html/-char/en) |
| 容量状态、液体潴留与心力衰竭恶化信号 | Volume Status, Fluid Retention, and Signs and Symptoms of Worsening Heart Failure | 体重、静息心率、外周水肿、呼吸困难、疲劳和活动耐量按日或实际测量时间记录。贴文中静息心率增加 >15 次/min、3 日内增重 2 kg 以上可追溯到基层版心衰指南的症状自我管理场景。 [中国心力衰竭基层诊断与治疗指南 2024](https://icuguideline.com/wp-content/uploads/2024/05/%E4%B8%AD%E5%9B%BD%E5%BF%83%E5%8A%9B%E8%A1%B0%E7%AB%AD%E5%9F%BA%E5%B1%82%E8%AF%8A%E6%96%AD%E4%B8%8E%E6%B2%BB%E7%96%97%E6%8C%87%E5%8D%97%EF%BC%882024%E5%B9%B4%EF%BC%89.pdf#page=24) |
| 低钾血症、高钾血症和低镁血症 | Hypokalaemia, Hyperkalaemia, and Hypomagnesaemia | 血清或血浆钾浓度（Serum or Plasma Potassium Concentration, K⁺）和镁浓度（Serum or Plasma Magnesium Concentration, Mg²⁺）保存采样时点、单位、实验室参考范围及有效期。血钾 4.0–5.0 mmol/L 来自急性心衰合并室性心律失常共识的管理语境。 [ESC 急性心衰室性心律失常临床共识](https://pmc.ncbi.nlm.nih.gov/articles/PMC11525034/) |
| 运动相关症状及血流动力学不稳定 | Exercise-related Symptoms and Haemodynamic Instability | 结构化记录胸痛或心绞痛（Chest Pain or Angina）、呼吸困难（Dyspnoea）、头晕（Dizziness）、晕厥或意识丧失（Syncope or Loss of Consciousness）、严重疲劳（Severe Fatigue）与低血压（Hypotension）。保存发生时负荷、趋势、测量时间及报告人。 [JCS/JACR 表 20](https://www.jstage.jst.go.jp/article/circj/87/1/87_CJ-22-0234/_html/-char/en) |

术语缩写补充。HF 为 Heart Failure（心力衰竭），HFrEF 为 Heart Failure with Reduced Ejection Fraction（射血分数降低的心力衰竭），HFpEF 为 Heart Failure with Preserved Ejection Fraction（射血分数保留的心力衰竭），ECG 为 Electrocardiogram（心电图），RR Interval 为 R–R Interval（相邻 R 峰间期），HR 为 Heart Rate（心率），BP 为 Blood Pressure（血压），RAG 为 Retrieval-Augmented Generation（检索增强生成）。RR 是波形标志点命名；ST 段是 QRS 波群结束至 T 波开始之间的心电图段。 [中国心衰指南](https://rs.yiigle.com/cmaid/1495488) · [ECGdeli 波形标注论文](https://doi.org/10.1016/j.softx.2020.100639)

