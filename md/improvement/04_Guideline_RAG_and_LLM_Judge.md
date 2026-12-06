# 04 心衰康复指南检索、代表性事件证据与 LLM Judge

## 1. 当前功能和本轮目标

已有 `guideline-lookup` 提供定向检索和带版本的引用；`rehab-review` 从已提交 AF 复核任务生成模板补充报告；`rehab-judge-check` 与 `rehab-judge-run` 共用本地引用验证，可选定向门控和结果缓存。当前报告只给出一个锚点窗口。本轮计划补三个缺口：**多个代表性窗口、适用场景的引用可核验性、同一报告的模型对照**。沿用现有 [心衰康复路线图](../ECG_Agent_HF_Rehab_Guideline_RAG_and_Tool_Roadmap.md) 的中英文约束名及 [Judge V1 设计](../V1_LLM_Judge_Gate_Design.md) 的边界。 [指南实现](../../agent/guidelines/index.py) · [康复报告](../../agent/reviews/rehab.py) · [Judge 工作流](../../agent/reviews/judge_workflow.py)

VitalAgent 将指南摘要和 `read_guideline_section` 交给模型，并把有效模型判断与主动规则合并。这里沿用触发门控、证据取用、结构化输出和失败回退，选择在已有事件任务之后运行。RAG 的经典设计将可更新检索资料与生成分离。长上下文研究显示信息位置会影响若干问答模型表现，故先评价少量代表窗和条款的组织，再判断是否扩大输入。 [VitalAgent](https://github.com/dksezd/VitalAgent) · [经典 RAG](https://papers.nips.cc/paper/2020/hash/6b493230205f780e1bc26945df7481e5-Abstract.html) · [Lost in the Middle](https://aclanthology.org/2024.tacl-1.9/)

## 2. 患者上下文和指南的独立版本

### 2.1 康复会话

复用 `rehab-review --context` 的结构，包含患者、监测流、会话版本、时间域以及带可用时间的阶段、处方、病史和测量来源。按下表确定模型的可见输入和缺失处理。

| 上下文 | 证据边界 | 缺失或变化 |
| --- | --- | --- |
| 训练前、监督训练、居家、运动试验、恢复和长期随访 | 情境、实际阶段、活动区间与记录来源。阶段边界沿用半开区间 | 未观测到的阶段显示未知。训练中条款与训练前禁忌保持各自适用条件 |
| 运动强度与处方 | 已录入的负荷、Borg 量表、处方版本、适用阶段及有效期 | 窗口整段跨两个阶段或跨处方变更时，保留测量与比较延迟/不可评估原因 |
| 症状、血压、血氧 | 同会话、事件时间范围和可用时间内的记录，附单位、质量与来源。空症状列表表示已明确报告无症状 | 未记录、测量无效和迟到数据分开。后补血压可进新版报告，原 ECG 参考继续固定 |
| AF 历史与设备背景 | 把「首次观察」「已知 AF」「临床确认新发」分开。设备和药物信息来自已记录上下文 | RR 和模型推断提供节律证据，临床史只取相应来源。设备上限等有处方才做限定的比较 |

### 2.2 指南条款索引

**定向 RAG 可以在 Judge 完善之前接入。** 现有 `guideline-lookup` 和模板已经能独立消费检索结果，先用人工标注的会话事实验证召回、条款适用范围和历史版本。证据包与输出验证稳定后，Judge 再读取同一批结果。这样可将漏召回、场景误配和模型解释错误分别定位。 [检索入口](../../agent/cli.py) · [模板复核](../../agent/reviews/rehab.py)

建议按条款或表格行维护 `guideline_id`、`clause_id`、位置、来源版本、发布日期、`scenario`、`phase`、`population`、`event_type`、所需前提、审核状态和来源元数据哈希。现有索引已能按条件和日期过滤，冲突由语料中的显式配对标记。后续加人工审核来源和可追溯的版本生效区间，遇到同一来源更新则记录替换关系，历史查询仍能选择旧版本。

指定 `--guideline-corpus` 后，`ask` 和 `rehab-review` 可读取有独立版本的本地语料。新语料可为指南来源声明 `effective_from`、`effective_until` 及 `supersedes`。根据指南知识日期选择有效来源，已审核的后继来源自生效日起替代前版；旧时点仍可查到前版。封存报告保留检索版本、语料哈希与条款来源。 [索引实现](../../agent/guidelines/index.py)

1. 证据事实从患者报告结构生成检索参数，筛除明确冲突的场景，例如运动试验和训练。
2. 在剩余候选内做中英文同义词排序。验证集出现可归因于词义差异的漏召回时，再对照语义与词法混合检索，并保留词法基线。
3. 结果保存 `applicable`、`context_missing`、`source_conflict` 或 `no_match`。日志还记录返回的条款 ID 和选择理由。日期与报告的知识截点分开。
4. 对规则的临床依据由已审核且冻结的 Profile 引用。RAG 提供可追溯资料和适用性线索。现有影子端点输出条款定位和匹配条件，完整正文的使用范围按发布方授权核对。 [指南代码与版本](../../agent/guidelines/index.py) · [现有来源清单及临床约束](../ECG_Agent_HF_Rehab_Guideline_RAG_and_Tool_Roadmap.md) · [ESC 发布说明](https://www.escardio.org/guidelines/clinical-practice-guidelines/all-esc-practice-guidelines/atrial-fibrillation/)

## 3. 代表性窗口证据包

运行时可用 `rehab-review --schema-version hf-rehab-review-2` 生成多窗报告。默认版本仍为 `hf-rehab-review-1`，兼容现有调用。两个 schema 都可交给 `rehab-judge-check` 或 `rehab-judge-run`；V2 使用独立的提示、门控和缓存身份。 [报告构造](../../agent/reviews/rehab.py) · [门控与缓存](../../agent/reviews/judge_workflow.py)

### 3.1 窗口选择

从固定 Episode 所列来源窗口和已引用终止/桥接证据中选取窗口。对每候选用现有 `get_ecg_window_analysis` 与 `verify()` 检查患者、监测流、事件截止时间、知识截止时间、采样域和已存在的版本。终止窗或迟到观察可能晚于原截点，留空并记录原因。拟默认最多选四个不同窗口，排序和去重可测试。

| 角色 | 选择规则 |
| --- | --- |
| 锚点 | 使用报告已锁定的 `anchor_window_id`，按现有成员回退策略处理缺失 |
| 首个阳性证据 | 在事件成员中取最早事件时间的实际支持窗，记录其可用时间和观察 ID |
| 代表性分歧 | 优先取可验证且 RR/模型标签冲突，或引用了旧测量的窗口。保持两路原始证据 |
| 结束证据 | 结束成立且原任务时间点可见时，取决定结束的已知阴性观察。右删失、活动中和未知恢复各自说明 |

同一个窗承担多个角色时合并角色与引用。选择依赖 `member_windows`、已提交的 AF Assessment/Cell 及终止引用的实际字段；在代码中已有查询满足时复用，缺少链接时明确写为当前证据无法定位。模型只接收当次证据包中的临时 ID，展示时映射回原始窗口、测量、节律观察和事件版本。 [窗口工具](../../agent/tools/ecg_window.py) · [结果校验](../../agent/core/verifier.py) · [事件生命周期](../../agent/proactive/event_lifecycle.py)

### 3.2 向后兼容与隔离

现有 `hf-rehab-review-1` 报告只有单窗字段，现有 `validate_rehab_report` 校验该版本及哈希。建议新增 `hf-rehab-review-2` 显式表达 `evidence_windows` 和组包策略，校验器按版本支持两种结构。V1 的缓存键、旧报告和 CLI 照常可用。V2 成立条件是候选角色、引用 scope、选择原因与降级可审计。患者证据使用原事件版本和截止时间；晚到的康复记录或新版事件走新的报告。 [报告构造](../../agent/reviews/rehab.py) · [Judge 结果验证](../../agent/reviews/rehab_judge.py)

## 4. Judge 门控、传输与失败处理

| 层 | 当前行为 | 改进与验收 |
| --- | --- | --- |
| 门控 | 手工请求或按锚点分歧、疑似旧测量、处方比较、缺上下文、指南冲突触发 | V2 对已验证代表窗汇总信号，按报告记录原因和参与证据。复发、窗口缺失和已撤回事件之间保留现有门控含义 |
| 传输 | `JudgeEndpoint` 支持兼容 Chat Completions，多种 JSON 选项，字段白名单和临时 ID | 保留预先检索。配置锁定模型名称、权重/部署版本、结构格式、token 和超时预算；会话/患者原始标识和文件路径继续留本地 |
| 输出验证 | 结构、类别、引用集合和回退由本地检查 | 区分引用存在、适用范围、结论是否可由证据支持。缺上下文或来源有冲突的条款可用于提出复核问题，展示其状态 |
| 缓存与试验 | 按报告、提示、门控和端点配置版本复用成功记录 | 新证据包或提示变更使缓存自然失效。进行独立重复采样时关闭缓存，并区分缓存返回和实际模型调用 |
| 人工复核 | 影子意见和模板并存，规则和通知走现有链路 | 保存人工认可、拒绝、补证据原因。评估人员盲看模板/Qwen/API，按照预设规则评分，人工反馈可追至复核报告 |

运行验收包括模拟 408/429/5xx、超时、截断、空结果、未知引用和坏缓存。失败保留模板，报告状态和调用日志分别保存。已有 V1 测试和 CLI 可直接回归。 [Judge 门控/缓存](../../agent/reviews/judge_workflow.py) · [端点适配](../../agent/reviews/judge_endpoint.py) · [本地测试](../../tests/unit/test_rehab_judge.py)

## 5. 对照用例和完成条件

| 用例 | 预期可检查结果 |
| --- | --- |
| 锚点一致、另一支持窗分歧 | V1 当时输入不包含后者。V2 选择分歧窗、记录其 ID，并能引用两路实际观察 |
| 晚到血压、实际采样在会话内 | 旧报告显示缺失，新报告引用观测与实际可用时间，ECG 证据链保持原截止时间 |
| 已确认新发与首次观察 | 同一 ECG 可对应不同适用条款。检索结果明确记录需要核对的病史 |
| 测量撤回或修订 | 显示当前窗口质量以及该节律观察用了哪个测量版本，可提出核对问题 |
| 端点故障或伪造引用 | 回退模板，现有规则和人工复核状态可继续查询。失效输出没有进入成功缓存 |
| 端点替换 | 同一报告与证据包由模板、Hong Qwen 或外部 API 消费，比较引用、问题覆盖、耗时和成本，记录实际配置 |

先用合成 AF 会话完成端到端用例。真实康复代表性、复核价值和错误类型仍需在具有同步上下文的样本上独立验证。详见 [评测与 Hong](05_Evaluation_and_Hong_Experiments.md)。

## 6. 按证据逐项接入心衰康复工具

先复用现有房颤事件和康复报告，第二阶段优先做无需新增 ECG 分类器的测量或数据导入。其他检测器先作为离线证据生产者，经各自数据验证后再评估注册为只读工具。每项能力的最低输出应包含患者/流、时间与采样范围、导联或传感器、方法版本、质量、来源引用和无法评估原因。指南检索依据工具已产出的事实做场景匹配。 [现有证据类型](../../agent/processing/observations.py) · [工具与规范来源汇总](../ECG_Agent_HF_Rehab_Guideline_RAG_and_Tool_Roadmap.md)

| 顺序 | 工具能力与案例来源 | 可验收的接入范围 |
| --- | --- | --- |
| 首批 | 心房颤动（Atrial Fibrillation, AF）事件复核、会话心室率与运动处方对照 | 由已有 Episode、心率测量和康复上下文派生；出具阶段覆盖率与缺失原因。心房扑动（Atrial Flutter, AFL）需要可区分的节律来源才作为独立类别。 [AF 生命周期](../../agent/proactive/event_lifecycle.py) · [康复报告](../../agent/reviews/rehab.py) |
| 第二批 | 疑似缓慢心律或长间歇，独立使用 NeuroKit2 作为可选检峰对照；心率恢复（Heart Rate Recovery, HRR）与阶段负荷从会话或 `spiro` 导入；生命体征可参照 FHIR R4 Vital Signs | 长间歇报告应附相邻 R 峰和质量，分别计量漏峰、缺样及长间期候选。HRR 从明确的运动结束点和恢复协议计算。血压、血氧、体重记录核对单位、真正采样时间和可用时间。 [检峰对照](../../agent/evaluation/peak_comparison.py) · [NeuroKit2](https://github.com/neuropsychology/NeuroKit) · [spiro](https://docs.ropensci.org/spiro/) · [FHIR R4 Vital Signs](https://hl7.org/fhir/R4/vitalsigns.html) |
| 专项验证后 | 室性早搏（Premature Ventricular Complexes, PVC）、非持续性室性心动过速（Nonsustained Ventricular Tachycardia, NSVT）、室性心动过速和心室颤动。可用 ecg-kit 作为逐搏离线对照 | 先验证拍点和异常搏动来源，再验证连续搏动构成的事件和高风险复核延迟。独立评价各类事件和无法判读区间。 [ecg-kit](https://github.com/marianux/ecg-kit) · [现有离线评测](05_Evaluation_and_Hong_Experiments.md) |
| 有导联与参考标注时 | 房室传导阻滞（Atrioventricular Block, AVB）、ST 段与 T 波变化、心率校正 QT 间期（Heart Rate-Corrected QT Interval, QTc）。ECGdeli 用于 P/QRS/T 波形分界对照 | 先支持导入已验证的测量报告及原始条带引用。单独核验导联、时标、测量方法和适用前提，再评价各工具的波形和事件结果。 [ECGdeli](https://github.com/KIT-IBT/ECGdeli) · [康复约束全称与来源](../ECG_Agent_HF_Rehab_Guideline_RAG_and_Tool_Roadmap.md) |
