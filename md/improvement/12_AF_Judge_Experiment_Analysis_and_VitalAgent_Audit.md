# ECG_Agent 主动房颤监测与 LLM Judge 实验复盘

核查日期 2026-12-04。实验依据为 Hong 已完成的 IRIDIA-AF 配对回放、窗口证据库和 Judge 轨迹。VitalAgent 依据为论文 v3 表 8、附录 D 和 G，以及本地仓库提交 `f2206e7dd74572fc4df15ec99cac07f01abfcc1f` 的四组评测代码。

## 1. 结论

- **50.91% 的窗口准确率主要受到融合规则影响。** 固定前缀有 789 个参考已知窗被融合层记为未知。另有 673 个参考非 AF 窗被筛为阳性，其中 612 个是 RR 阳性、ECGFounder 阴性。两类现象都发生在 Judge 之前。
- **本次 Qwen 的输出可以由固定规则完全替代。** 两批回放共 102 次有效调用，全部返回「建议复核」。用固定回复替代 Qwen 重放，逐记录指标、调用位置和新增提醒时点完全一致。固定前缀多出 9 个非 AF 告警窗，两批均未增加被覆盖的参考发作，也未提前首次 AF 告警。
- **VitalAgent 的 Judge 同样没有改善 AF 检测。** 它多覆盖的 3 次发作均来自已有告警的紧急度升级，已共同告警的 12 次发作的首报时间相同。参考非 AF 区间的告警也增加。论文据此认为该配置没有明确净收益。 [VitalAgent 表 8](https://arxiv.org/html/2605.29483v3#S6.SS2) · [附录 D](https://arxiv.org/html/2605.29483v3#A4)
- **最优先的实验是冻结同一批记录，拆开检测、确认与告警重放。** 现有数据可以先离线复测 `Other` 的融合规则、ECGFounder 与 RR 独立分支，以及告警关闭策略。经过固定门控和固定输出基线后，再判断带完整证据的 Judge 是否有增量价值。

## 2. 实验结果和评测口径

### 2.1 ECG_Agent 的两批配对回放

固定前缀取 IRIDIA-AF 六条独立留出记录的前 5,000 秒。最终有 2,982 个可评分窗，已知参考时长 8 小时 17 分钟。唯一的参考发作位于 `record_145`，评分线上从 30 秒开始，最后一个可评分窗仍是 AF。发作附近补充队列来自同六条记录，每条按一个参考起点取片段。这批数据适合检查绕发作起点的行为，两批的时长和发作数应分别报告。 [配对实验与原有报告](05_Evaluation_and_Hong_Experiments.md#74-主动告警-judge-开关对照)

| 指标 | 固定前缀 Judge 关 → 开 | 发作附近 Judge 关 → 开 |
| --- | ---: | ---: |
| 参考 AF 窗／已知参考窗 | 497／2,982 | 189／249 |
| 窗口检测准确率 | 50.91% → 50.91% | 80.72% → 80.72% |
| 满足 AF 条件的参考发作 | 1／1 → 1／1 | 6／6 → 6／6 |
| 未收到 AF 告警的参考发作 | 0／1 → 0／1 | 0／6 → 0／6 |
| 非 AF 窗告警率 | 232／2,485 → 241／2,485（9.34% → 9.70%） | 6／60 → 6／60（10.00% → 10.00%） |
| 每小时未匹配 AF 告警 | 28.01 → 29.09 | 8.67 → 8.67 |
| AF 内有告警的窗口 | 8 → 16 | 14 → 15 |
| 有效 Judge 调用 | 91／91 提议复核 | 11／11 提议复核 |

固定前缀的新增真阳性提醒最早发生于 `record_145` 的第 530 秒，规则首报已在第 50 秒发出。发作附近唯一的新增提醒发生于 `record_006` 的第 145,950 秒，规则首报为第 145,780 秒，时间均相对于原记录起点。两个子实验的规则组已覆盖全部参考发作，因此这两个样本都存在发作覆盖的天花板。较高的 80.72% 还受片段选择和类别构成影响，两个子实验使用同一检测配置。

### 2.2 VitalAgent 的四组结果

| VitalAgent v3 表 8(a) | 窗口准确率 | AF 条件覆盖 | 告警漏报 | 非 AF 窗告警率 | 未匹配 AF 告警／小时 |
| --- | ---: | ---: | ---: | ---: | ---: |
| HR-based rule baseline（窗级判别用 RR 规则） | 81.61% | 31／47 | 23／47 | 1.216% | 4.113 |
| ECGFounder | 87.37% | 33／47 | 35／47 | 0.061% | 0.207 |
| ECGFounder + RR | 79.12% | 35／47 | 35／47 | 1.003% | 3.393 |
| ECGFounder + RR + LLM Judge | 79.12% | 35／47 | 32／47 | 1.144% | 3.869 |

数据来自 25 名 Icentia11k 和 44 名 AF-PPG-ECG 参与者的 ECG，约 90.2 小时，32,475 个 10 秒窗，1,787 个 AF 窗、47 个参考发作。AF 类包含 40 个 AFIB 和 7 个 AFL 发作。表 8(b) 的 93.2% 是 ECGFounder 单独的平衡准确率，即灵敏度与特异度的均值。与本项目 50.91% 的总体准确率对应的参照是表 8(a) 的融合组。 [论文表 8 与主动评测数据](https://arxiv.org/html/2605.29483v3#S6.SS2) · [VitalAgent 四组协议](https://github.com/DKSEZD/VitalAgent/blob/f2206e7dd74572fc4df15ec99cac07f01abfcc1f/agent/evaluation/proactive/af_comparison_protocol.json)

### 2.3 五个指标对齐到了哪一层

| 指标 | 两个项目用于比较的计算单位 |
| --- | --- |
| 窗口检测准确率 | 判对的参考已知窗口 ÷ 全部参考已知窗口。预测未知计为错误。 |
| AF 条件覆盖率 | 参考发作内部至少有连续三个进入条件阳性窗的发作数 ÷ 参考发作总数。 |
| 告警漏报率 | 参考 AF 发作内没有实际收到 AF 告警的发作数 ÷ 参考发作总数。 |
| 非 AF 窗告警率 | 实际收到 AF 告警的参考非 AF 窗口数 ÷ 全部参考非 AF 窗口数。 |
| 每小时未匹配 AF 告警 | 实际收到 AF 告警的参考非 AF 窗口数 ÷ 参考已知的监测小时。 |

参考发作是数据标注投影到评分网格后的一段连续 AF。在同一次发作里提醒多次，发作覆盖仍记一次。两边均按 10 秒、参考已知时长和实际发出的 AF 告警统计。以上是窗口和告警协议，区间 IoU、事件 F1、碎片化可以另作边界诊断。参考标签生成、进入条件和告警状态机仍各自定义，因此同名指标适合比较各自的消融方向，跨队列的绝对差值需要共同输入才能归因。 [ECG_Agent 评分代码](../../agent/evaluation/af_alert_metrics.py) · [VitalAgent 四组评分代码](https://github.com/DKSEZD/VitalAgent/blob/f2206e7dd74572fc4df15ec99cac07f01abfcc1f/agent/evaluation/proactive/af_metrics.py)

## 3. ECG_Agent 指标偏低的来源

### 3.1 `Other` 的含义不同，导致大量真实非 AF 窗被记为未知

以下是固定前缀 2,982 个窗的混淆表。使用配对报告里的源日志 SHA-256 定位窗口日志，再按已提交观察 ID 从 SQLite 只读核对分支和评估原因。

| 数据集参考 | 融合 AF 阳性 | 融合非 AF | 融合未知 | 合计 |
| --- | ---: | ---: | ---: | ---: |
| AF | 479 | 2 | 16 | 497 |
| 非 AF | 673 | 1,039 | 773 | 2,485 |

准确率为 `(479 + 1,039) / 2,982 = 50.91%`。789 个未知占全部可评分窗的 26.46%，日志里都归入 `ambiguous_or_conflicting_rhythm`。追到 RR 分支，789 个都是 AF 条件未满足且没有满足规律窦律条件的 `indeterminate`，对应 VitalAgent RR 分类器的 `Other` 判定路径。其中 785 个同时具有模型非 AF，余下 4 个的模型因边界 guard 不可用。

- 在 ECG_Agent 中，融合优先级为 AF 阳性、`indeterminate`、非 AF、不可用，因而 RR 的 `indeterminate` 可以覆盖模型给出的非 AF。
- 在 VitalAgent 中，`Other` 表示有 RR 分类结果但该分支未判 AF，属于可用的非 AF 证据。融合按阳性优先，其次接受任意一路有效阴性，最后才记未知。
- 用原 2,982 个窗做一项冻结证据的局部反事实。仅在 RR 为 `indeterminate` 且 ECGFounder 明确阴性的 785 个窗上采纳模型阴性，会多判对 770 个参考非 AF 窗，15 个参考 AF 窗从未知转为阴性，官方准确率从 50.91% 变为 **76.73%（2,288／2,982）**。这项重计分保留 4 个模型不可用窗的原状态，且只涉及分类标签。告警及恢复状态的变化需要另走同一时间线重放。

这个差异能解释当前样本上很大一部分窗口准确率差距。下一步实现可在保留原始三态临床证据的同时，定义 AF 二分类视图，让「RR 未支持 AF 且模型有效阴性」与「两路证据均不可用」具有不同的评分与运行语义。 [ECG_Agent RR 分类与融合](../../agent/processing/rr_rhythm.py) · [ECG_Agent 融合优先级](../../agent/streaming/rr_screening.py) · [VitalAgent RR 分类](https://github.com/DKSEZD/VitalAgent/blob/f2206e7dd74572fc4df15ec99cac07f01abfcc1f/agent/proactive/rhythm_classifier.py) · [VitalAgent 融合](https://github.com/DKSEZD/VitalAgent/blob/f2206e7dd74572fc4df15ec99cac07f01abfcc1f/agent/proactive/af_detection.py)

### 3.2 非 AF 阳性主要出现在 RR 与 ECGFounder 冲突时

| 673 个参考非 AF 阳性窗的分支组成 | 窗数 |
| --- | ---: |
| RR 阳性、ECGFounder 阴性 | 612 |
| RR 阳性、ECGFounder 不可用 | 2 |
| 两路均阳性 | 24 |
| ECGFounder 阳性、RR 阴性 | 14 |
| ECGFounder 阳性、RR `indeterminate` | 20 |
| ECGFounder 阳性、RR 不可用 | 1 |

612／673 约为 91%。当前 OR 让 RR 阳性足以得到正式的阳性窗，而且评分投影直接令 `entry_positive = raw_positive`。这给误触发提供了可确认的入口。673 是**检测阳性窗口**数量，规则组的 232 是**实际通知过的非 AF 窗口**数量。两种数量之间还经过运行时聚合、告警发出条件和去重。误提醒集中于少数记录，例如 `record_051` 和 `record_075` 在规则组贡献了 163／232 个非 AF 告警窗。现有参考只支持 AF 或非 AF，无法从计数判断这些窗中早搏、噪声、R 峰错误分别占多少。 [入窗投影](../../agent/evaluation/af_alert_metrics.py) · [逐窗融合](../../agent/streaming/rr_screening.py)

VitalAgent 的原始模型阳性取 `max(AF,AFL) > 0.5`，模型入窗证据要求 `max(AF,AFL) ≥ 0.9`。RR 阳性在融合组仍可直接提供入窗证据，所以提高模型入窗门槛本身挡不住 RR 单路触发。其表 8 在同一队列内已经展示 OR 的代价。由 ECGFounder 单路切到融合后，条件覆盖多 2 次，准确率下降 8.25 个百分点，非 AF 窗告警率也由 0.061% 升至 1.003%。本次 ECG_Agent 回放则使用训练后冻结的单 AF logit，阈值为约 3.38877，比较时要核对标签、权重、预处理与分数含义。 [VitalAgent 附录 D](https://arxiv.org/html/2605.29483v3#A4) · [ECG_Agent 模型要求与回放](../../agent/evaluation/af_latency.py)

### 3.3 告警时钟、状态机和队列仍有差异

| 对照点 | ECG_Agent 本次 | VitalAgent v3 |
| --- | --- | --- |
| 检测与评分网格 | 内部 10 秒窗、5 秒步长，公布指标投影到 10 秒非重叠网格。模型路径在适用时需等待最多 0.5 秒右侧输入 guard。 | 完整 10 秒非重叠窗，结果按窗末可用计。 |
| 参考生成 | IRIDIA 人工区间转窗，已观测窗按 AF 覆盖严格过半标为 AF，平票、未知区间或覆盖不足归未知。 | 使用两个公开队列的节律标注，AFIB 和 AFL 合并后按连续参考窗成段。 |
| 规则告警 | 使用现有 Temporal Cell 路径的已提交基线告警，再离线叠加 Judge。Judge 回放的新触发和去重以连续的阳性支持段为限，遇到缺少阳性支持会重置。 | 以连续 30 秒进入条件确认。告警记录跨短暂间断保留，采用连续 20 秒有效非 AF 关闭，同一记录仅在首次登记或紧急度升高时再通知。 |
| 队列 | 6 条留出记录固定前缀，固定前缀有 16.67% 参考 AF 窗；另有富集的发作附近切片。 | 69 名参与者、47 次参考发作，AF 占参考已知窗约 6.06%。 |

这些因素同时变化，当前材料支持明确的融合错误归因，尚无法把两边告警率差值定量分摊给同一个模型、阈值、采样策略或记忆逻辑。尤其是每小时未匹配告警同时受非 AF 监测比例影响。 [ECG_Agent 投影与时钟](../../agent/evaluation/af_alert_metrics.py) · [ECG_Agent 回放运行时](../../agent/evaluation/af_latency.py) · [VitalAgent 附录 D](https://arxiv.org/html/2605.29483v3#A4)

## 4. 为什么加入 Judge 没带来收益

1. **Judge 接到的是经过筛选、答案方向一致的三窗证据。** 每次输入都有三个 `fused_af_positive=true`，另有窗口编号、相对时间、心率和中位 RR。提示词允许按冲突或证据不足暂缓，并把连续的融合阳性写为复核依据。两路节律、分数、RR 特征和冲突标志都存在于原始证据中，调用只投影了上述字段。引用三个有效 ID 验证的是格式和引用关系，无法核验模型是否识别了冲突。 [输入门控、提示和验证代码](../../scripts/replay_af_judge_ablation.py) · [原始分支证据](../../agent/streaming/rr_screening.py)
2. **上游未形成连续阳性证据时，Judge 无法触发。** Judge 只在三个连续、已释放的融合阳性证据齐备后才进入回放。上游漏检、持续不可判或被入窗要求挡住的发作不会进入该入口。Judge 只能叠加一次当前阳性段的复核提醒，并可能将该段后续的规则提醒去重。窗口分类和 AF 条件在两个对照组共享，所以这些指标维持相同。 [配对回放循环](../../scripts/replay_af_judge_ablation.py)
3. **错误告警能直接追到被省略的分歧。** 固定前缀发出 18 条附加提醒，其中 10 条落在参考非 AF，随后去重了 1 条非 AF 规则提醒，净增 9 个非 AF 告警窗。这 10 条新增非 AF 提醒的 30 个支持窗全部为参考非 AF，28 个是 RR 阳性、ECGFounder 阴性，另 2 个两路都阳性。仅有两窗两路同阳，意味着这 10 条提醒都至少得到了一次分支冲突的支持。
4. **常量基线复现了全部可见结果。** 固定返回 `propose_af_review`、`sustained_support` 和三个证据 ID 后，按相同证据和状态规则重放，两个子实验逐记录指标、调用位置及额外告警时点完全相同。实际 Qwen 调用均少于 10 秒，与固定响应进入同一个回放延迟桶。真实 Qwen 在固定前缀的中位调用耗时 1.52 秒、调用耗时合计 155.04 秒，发作附近分别是 1.40 秒和 17.39 秒。延迟影响与判断增量应单独计量。

VitalAgent 传给 Judge 的信息更接近真正的复核任务，有融合节律、独立 RR／ECGFounder 结果、AF／AFL 分数和证据可用性。通用提示还带指南摘要和指定章节读取工具。其 RR／ECGFounder 筛查属于确定性层，Judge 可提高紧急度，无法撤销确定性 AF 告警，筛查条件未激活时也不会放行 Judge 提议的 AF 告警。因此该系统的 Judge 可以改变提醒优先级，但同样没有机会修复上游漏检。 [VitalAgent 附录 D 和提示](https://arxiv.org/html/2605.29483v3#A4) · [VitalAgent 告警合并与状态机](https://github.com/DKSEZD/VitalAgent/blob/f2206e7dd74572fc4df15ec99cac07f01abfcc1f/agent/proactive/pipeline.py#L243)

## 5. VitalAgent 实验中的问题

1. **LLM 的收益指标容易被理解成「多检出 3 次 AF」。** 附录 D 明确显示，ECGFounder + RR 开关 Judge 时检测、确认和新登记告警相同。多覆盖来自紧急度升级，AFIB 多 2 次、AFL 多 1 次，12 次共同获报发作的首报时间相同。表 8(a) 的非 AF 窗告警率增加 0.141 个百分点。根据公开分母和表中舍入值，已知非 AF 告警窗约为 278 → 317，另有 41 → 53 个参考未知窗的告警排除在正式误报指标之外。AF 标注可以验证通知落点，紧急度是否合理需要独立的临床行动标签。 [VitalAgent 表 8](https://arxiv.org/html/2605.29483v3#S6.SS2) · [附录 D 的逐发作解释](https://arxiv.org/html/2605.29483v3#A4)
2. **告警漏报混合了确认失败与旧告警仍打开。** ECGFounder 单路的 47 次发作全部至少有一个阳性窗，14 次没有满足连续 30 秒确认，21 次达到确认但前一告警记录仍打开，12 次收到新告警。47 次中包含 11 次短于 30 秒的发作。整体漏报指标可以衡量每段是否收到通知，同时应报告「已确认但去重」「首报时延」「升级提醒」和长短分层，定位哪个环节造成漏报。 [VitalAgent 附录 D](https://arxiv.org/html/2605.29483v3#A4)
3. **RR 校准与评测有同人重叠。** 附录 G 披露 RR 阈值使用 Icentia11k 患者 `01182` 的片段 `00` 调校，评测包含同人片段 `01`。这影响依赖 RR 的三组对于全新患者的泛化解读。ECGFounder 的高分进入阈值使用外部 MIT-BIH AF 开发记录。该阈值在另外 11 条记录的独立确认中，达到较长 AF 发作覆盖目标（5／5），但附录报告未达到预先设定的未匹配告警目标（任意类型 3 次，对照 1 次）。最终实验仍采用这套冻结参数。 [VitalAgent 附录 G](https://arxiv.org/html/2605.29483v3#A7)
4. **对照同时改变 Judge 和告警关闭边界。** Judge 开启时，有效非 AF 窗还需具备有效的 Judge 决策才计入关闭所需的 20 秒。模型响应不可用时可能延长记录开放，从而影响后续通知。作者报告本次多出的发作来自紧急度升级。要评估部署中的响应失败效应，仍可增加一组以固定有效结果或固定有效性轨迹驱动同一状态机的对照。 [VitalAgent 告警恢复实现](https://github.com/DKSEZD/VitalAgent/blob/f2206e7dd74572fc4df15ec99cac07f01abfcc1f/agent/proactive/pipeline.py#L435) · [附录 D](https://arxiv.org/html/2605.29483v3#A4)
5. **结果是有限截段的回顾性 AF 基准。** Icentia11k 每条评测段 419 窗，AF-PPG-ECG 每条截至 500 窗。47 次发作里净增加 3 次覆盖，表 8(a) 提供汇总点估计。一个更强的收益判断需要按队列和患者给出配对差异、重复提示次数及不确定性。现有回顾性标注适用于 AF 通知实验，心衰康复中的症状、运动负荷、血压、用药和处置合理性还需要对应的上下文与参考标准。 [VitalAgent 实验与附录](https://arxiv.org/html/2605.29483v3#A7)
6. **仓库有两个评测入口，复现时容易误取旧口径。** 四组比较入口 `af_comparison.py` 将正式 AF 指标输出到 `metrics_summary.json`，按产生窗口、真实 AF 通知评分。三组入口 `af_screening_eval.py` 说明其原始报告沿用旧的窗起点和全类型告警匹配。本文采用论文 v3 与四组比较协议。 [四组入口](https://github.com/DKSEZD/VitalAgent/blob/f2206e7dd74572fc4df15ec99cac07f01abfcc1f/agent/evaluation/proactive/af_comparison.py#L284) · [三组入口](https://github.com/DKSEZD/VitalAgent/blob/f2206e7dd74572fc4df15ec99cac07f01abfcc1f/agent/evaluation/proactive/af_screening_eval.py#L108)

## 6. 下一轮实验的执行顺序

| 优先级 | 固定什么 | 改动和验证 |
| --- | --- | --- |
| 1．现有证据的检测消融 | 同一批 IRIDIA 窗口、留出记录、参考标签、实时可用时间 | 输出 ECGFounder-only、RR-only、现有 OR，以及采纳有效阴性的融合版。分别记 raw 和 entry，报告三态混淆表、有效输出覆盖率和 RR／模型冲突分布。将「RR 单路可进入」作为独立参数在开发集验证。 |
| 2．同一证据的告警消融 | 固定检测与入窗输出、真实可用时间和参考匹配 | 回放现有告警、确认加恢复规则。按「首报」「已确认但去重」「紧急度升级」「未知窗发报」计数，比较首报时延和每小时未匹配。用跨短缺口、有效非 AF、同发作重复提醒的案例验证状态。 |
| 3．Judge 增量消融 | 同一入窗条件、同一候选调用集合、同一告警与恢复状态机 | 依次比较规则基线（Judge 关闭）、固定提议复核、确定性冲突处理、现有提示的 Qwen、带分支证据的 Qwen。输入带 RR/模型独立标签、可用性、分数语义、证据时戳和质量。分别汇报有效回答、暂缓、首报变化、升级及额外非 AF 提醒。需要比较 API 时，用同一输入和输出约束替换提供商。 |
| 4．跨仓库与心衰任务验证 | 先用同一批实际 ECG 记录和参考网格做交叉运行，锁定患者级开发划分 | 优先用已准备的 IRIDIA 留出记录跑共同对照，若需要再用可获取的 VitalAgent ECG 记录做互验。单独维护自然时长队列与发作附近解释队列。扩大含漏报的参考发作数后，再评价 Judge 是否以可接受的误提醒代价提高通知覆盖。心衰康复上下文及指南 RAG 另设针对「行动或优先级是否合理」的对照。 |

最小的判定标准是，带分支证据的 Judge 在同一个留出评测上，比固定提议和确定性冲突处理带来可复核的首次提醒覆盖、告警优先级或误提醒改善。单独报告重复提醒和额外耗时，避免重复提醒被读成检出能力提高。现有证据支持优先验证融合语义与告警状态，再评估 Qwen 或 API 的边际收益。

## 7. 证据与复核入口

- Hong 根路径为 `/data/1shared/gaojiajun/ECG_Agent/experiments/af-judge-ablation-2026-12-04/`。固定前缀的 `paired-optimized/report.json` 和 `paired-optimized/judge-trace.jsonl` 分别保存对照指标和调用轨迹。发作附近对照位于 `around-onset/paired/`。
- `judge-mechanism-audit.json` 保存固定输出消融与 10 条新增非 AF 告警的支持窗。本次窗口复核另外使用了与配对报告 SHA-256 一致的六个 `af-alert-windows.jsonl`，核对各自 `timing.jsonl` 与报告的哈希，以观察 ID 关联 `replay.sqlite3` 的 `rhythm_observations` 和 `af_assessments`。这一只读核查覆盖原始混淆计数、RR 和模型的分支组合及未知原因。
- 本次仅分析已有冻结回放。第 3.1 节的 76.73% 是按明确条件做的局部反事实计分，后续同源数据的跨仓库重放、替换分支后的告警率及增强 Judge 的实际作用仍待实验验证。 [ECG_Agent 评测记录](05_Evaluation_and_Hong_Experiments.md) · [VitalAgent 论文 v3](https://arxiv.org/html/2605.29483v3)

## 8. 实验代码和快照存储

### 同源检测与告警

`python -m agent.evaluation.af_latency` 可在相同冻结模型和患者划分上分别跑 `--screening ecgfounder`、`--screening rr` 和 `--screening fusion`。加 `--monitoring-workflow` 后，实际运行事件确认、规则与内部告警的完整路径，输出同一参考网格上的三态混淆计数、有效输出覆盖率和实际告警指标。各对照需使用独立输出目录，并固定记录、时段、聚合和监测规则。

| 融合选项 | 在逐窗判定里的含义 |
| --- | --- |
| `--fusion-policy or` | 原规则，任一路阳性可提供支持，RR 未确定可以盖过模型阴性。 |
| `--fusion-policy or-valid-negative` | 任一路阳性仍可提供支持。两路都没有阳性时，只要有一路明确阴性就按非 AF 计。 |
| `--fusion-policy and` | 两路有效阳性才判阳性。有明确阴性就判非 AF，其余证据不足单列。 |
| `--fusion-policy model-first` | 模型可判时采用模型标签。模型不可用时由 RR 提供候选或未知。 |

现有 `--compare-screening` 仍是单路与原 OR 的冻结证据对照。通知只在运行时激活后按规则产生。独立模型入窗阈值、灰区补证和独立的 30 秒确认／20 秒恢复通知对照留待开发集确定并验证。 [回放入口](../../agent/evaluation/af_latency.py) · [融合代码](../../agent/streaming/rr_screening.py)

### Judge 小证据包

同一批带 `primary_alert_metrics` 的回放可用 `python -m scripts.replay_af_judge_ablation` 做下面四个对照。每个目录传一次 `--replay`，每个模式使用独立的 `--output`。两组模型模式使用同一个 `--endpoint` 配置。

| 模式 | 请求或控制条件 |
| --- | --- |
| `legacy` | 保留原提示和三窗融合阳性摘要，用作模型基线。 |
| `evidence` | 仍由相同的连续三窗门控调用。额外给出锁定版本的独立 RR 和 ECGFounder 结果、AF logit 及语义、质量、分支分歧、RR 特征和实际可用时间。 |
| `always-propose` | 固定提出复核，无需模型端点。 |
| `conflict-rule` | 在融合回放中，任一支持窗有显式分支冲突就暂缓，无需模型端点。 |

报告增加了逐发作的首报时间及新增覆盖、提前、延后和丢失覆盖的配对计数。轨迹保存候选窗与融合观察的 ID、实际引用和理由，评分标签留在评测侧。这是补充复核提醒实验，暂未接入独立的紧急度升级、模型工具调用或心衰临床背景。 [Judge 配对回放](../../scripts/replay_af_judge_ablation.py)

### SQLite 精简策略

新建 AF 回放数据库默认使用 `--snapshot-evidence anchors`。每版状态在关联表里只记录当前信号锚点与当前生理读数源窗的证据。逐窗观察、事件版本、告警记录、证据正文及历史状态正文继续作为评分、重建和追溯的来源。运行参数写入报告，数据库重新打开后沿用创建时的关联策略。

需要核对每版状态中展开的完整证据关系时，用 `--snapshot-evidence full` 在独立目录建立对照。普通监测数据库仍使用完整模式。存量回放数据库可以供 Judge 对照只读复用，磁盘缩减在新回放中生效。用同一短片段比较两种模式的告警和证据报告后，再测真实长程记录的空间节省。 [状态投影](../../agent/trackers/health_state_tracker.py) · [数据库策略](../../agent/repositories/sqlite_state_repository.py)

本地用同一组合成 ECG 跑了 100 个窗口的状态投影。数据库关闭后，完整模式为 9.66 MiB、20,200 条快照关联，锚点模式为 3.86 MiB、400 条关联。两组均保留 400 个证据对象及 100 版状态。这一对照测的是存储与状态投影，真实长程 AF 告警回放还需单独验证。
