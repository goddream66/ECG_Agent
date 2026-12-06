# 01 信号证据、RR 筛查与 AF 事件改进

## 1. 为什么先改这一部分

ECG_Agent 已有原采样率检峰、质量和测量修订、冻结 ECGFounder 分类头、RR 筛查、OR 融合和 Temporal Cell。核心问题是分清 **峰值误差、窗级判别误差、事件聚合误差和告警误差**。仓库历史 Hong 留出记录曾报告窗口子集 F1 0.971、严格事件 F1 0.014。两者口径不同，未匹配预测中大量涉及删失参考或 IoU 不足。因此优先复跑可控的聚合对照，再决定要改检测器还是合并策略。10 条验证记录上的桥接改进仍应在独立留出验证。 [历史结果与口径](../../docs/architecture.md)

## 2. 代码现状与拟改落点

| 阶段 | 当前实现 | 改进 |
| --- | --- | --- |
| 原始资格与 R 峰 | 原采样点、单位/幅度检查、频谱等质量诊断与 HR/RR，已有替代检峰评价 | 建立逐搏逐窗的对照报告。单独记录低质量、极性、运动伪影、缺峰、双检峰和左右边缘。每个检峰候选保存实际方法和版本。 [质量](../../agent/processing/quality.py) · [测量](../../agent/processing/measurements.py) · [检峰对照](../../agent/evaluation/peak_comparison.py) |
| RR 节律证据 | `vitalagent` 复现和 `gap_aware` 两条路径，记录有效 RR 掩码及相邻差分/转折点数量 | 在共同测量上对照规则，专门报告「HR 有值、节律拒判」和缺失邻接导致的证据量下降。完成验证前保持既有运行配置。 [RR 算法](../../agent/processing/rr_rhythm.py) |
| 模型推理 | 有输入资格、模型保护区、原始样本水位和版本化观察 | 在结果表里把原始资格、模型张量资格、节律可判分别统计。比较延迟时用实际可用时间，尤其包含保护区等待。 [模型入流](../../agent/streaming/waveform_rhythm.py) · [观察契约](../../agent/processing/observations.py) |
| 融合 | RR/模型 OR 可用，保留分支 ID 和冲突 | 为实验比较独立分支、OR 和保留冲突的策略。只比较一项因素时固定其它生产者和参数。 [融合提交](../../agent/streaming/rr_screening.py) |
| 事件 | 五秒 Cell、已知阴性/不确定的独立桥接设置、缺口切断和删失 | 在同一窗口输出上比较持续确认和 Cell 聚合。将碎片和未配对按原因统计，附可复核条带索引。 [Cell](../../agent/proactive/temporal_cells.py) · [生命周期](../../agent/proactive/event_lifecycle.py) |

## 3. 借鉴 VitalAgent 的具体方式

VitalAgent 默认的 RR 房颤判别使用变异系数、ΔRR 归一化熵与转折点比例。其固定 AF 实验流程先逐窗口筛查，再做进入确认和恢复计时，并公开 RR、ECGFounder、OR、OR 加 Judge 四组。该固定配置是 10 秒窗、10 秒步长、30 秒确认与 20 秒恢复。ECG_Agent 此处对照的是 IRIDIA-AF 回放的 10 秒窗、5 秒步长，聚合时需要显式处理重叠。 [VitalAgent 分类器](https://github.com/dksezd/VitalAgent/blob/f2206e7dd74572fc4df15ec99cac07f01abfcc1f/agent/proactive/rhythm_classifier.py) · [VitalAgent AF 实验](https://github.com/dksezd/VitalAgent/blob/f2206e7dd74572fc4df15ec99cac07f01abfcc1f/agent/evaluation/proactive/af_comparison.py) · [ECG_Agent IRIDIA-AF 回放](../../agent/evaluation/af_latency.py) · [既有信号改进说明](../ECG_Agent_VitalAgent_Signal_Processing_Improvement_Plan.md)

通用 Agent 层可以借用 ReAct 的「接收反馈后改下一步」、Anthropic 的「先明确工具输入和输出」思想。对本部分而言，工具应报告测量是否有证据、可以追查哪个版本和如何复核。节律算法本身保持可重现的数值处理和模型推理，模型问答消费这些已提交结果。 [ReAct](https://react-lm.github.io/) · [Anthropic 工程文章](https://www.anthropic.com/research/building-effective-agents)

## 4. 设计两个分开的问题

### 4.1 对比检峰和节律检测

固定同一导联、原采样率、窗口边界、边缘屏蔽、参考标记、匹配容差与中位 RR 心率定义。先跑已有 `native|neurokit2|fallback|agreement`。检测候选输出源样本索引，先对照逐搏匹配，再比较 RR/HR。短窗内的有效数据量、指标中的分母和每个质量拒判原因一起保存。比较规则时，从同一份已冻结的 R 峰测量生成 `vitalagent` 和 `gap_aware`，避免混进检峰差异。 [原生测量评测](../../agent/evaluation/native_measurements.py) · [噪声评测](../../agent/evaluation/noise_holter.py)

对于 RR 序列 `[760, 810, 0, 680, 720]`，在可用范围过滤中，中间占位值无效。保留掩码的策略只贡献 `810−760` 与 `720−680` 两个差分，并按实际连续样本数计算转折点。次序信息可直接保留在诊断理由中。参考实现曾将有效数组压缩，适合作为可复现基线。两种策略都按相同患者评估识别覆盖与事件误报。 [连续间期实现](../../agent/processing/rr_rhythm.py)

### 4.2 对比时间聚合和告警输出

- **对照 A：相同观测序列，不同聚合。** 输入冻结的窗口标签或分数、样本水位和来源。基线使用连续确认/恢复，候选使用现有 Cell。在 5 秒移窗上，两者按事件时间或时间并集确认，禁止直接把三个重叠的 10 秒窗累加成 30 秒的独立证据。若严格复现 VitalAgent 的原始非重叠协议，独立发布一次结果，附其网格与质量策略。
- **对照 B：相同聚合，不同检测。** 候选与对照包含 RR、冻结 ECGFounder、OR 和保留冲突的策略。整体模型版本、门槛、分数语义、候选集合在验证阶段锁定。分数若用于 `calibrated_probability` 模式，需要已有验证集校准和明确校准 ID。硬标签路径使用标签模式。
- **时间语义。** 每个窗口需要事件起止、处理结束、证据提交和输入右水位。Episode 按事件时间定义，系统何时能确认和何时告警用实际证据可用时间。对无真实起点的删失事件独立标记，延迟指标保留分母。
- **信号边界。** 不可观测、跨段、缺样或未释放的区间切断连续性。允许桥接的短区间按原因和版本保留，桥接时间从阳性支持并集剔除。报告同一参考发作匹配多个预测的情况，并区分已知阴性误报、未知区间通知、删失重叠和 IoU 不足。

## 5. 建议交换契约与样例

用于离线评测的窗口证据从已提交观察导出，保存来源 ID 和区间。下例值是合成的说明样例。

```json
{
  "window_id": "example-window",
  "record_id": "example-record",
  "stream_segment": "segment-1",
  "start_sample": 2000,
  "end_sample": 4000,
  "required_input_end_sample": 4100,
  "window_label": "indeterminate",
  "score_semantics": null,
  "observation_ids": ["rr-1", "model-1"],
  "reason": "branch_disagreement"
}
```

实际导出沿用现有 `RhythmObservation`、捕获回执与 AF Cell 数据，不替换运行时表。比较条件计算时由同一分支测量推导；模式级别的分析政策包括网格、释放、质量资格、阈值、证据组合和可评分时间。导出前只读取已提交证据，参考标签在独立评分阶段关联。当前 `af_latency --screening` 已支持 RR、ECGFounder 和融合。正式批量对照前补齐捕获工具对各生产者的模式和回执覆盖，切勿把已有单模型批量冻结入口写成已经具备四组对照。 [顺序回放](../../agent/evaluation/af_latency.py) · [捕获](../../agent/evaluation/capture_af.py) · [冻结入口](../../agent/evaluation/af_benchmark.py)

## 6. 验收与实施任务

| 任务 | 验收 |
| --- | --- |
| 快速合成回放 | 覆盖稳定节律、无效间期、重搏间隔、RR/模型分歧、低质量、短事件和记录末尾。输出状态与输入一一对应 |
| 对照病例 | 在同一帧上测试本来会跨无效点的 ΔRR/TPR。测试左右保护区等待、已知阴性与未知缺口、半开区间边界和重叠时长 |
| 真实留出评测 | 使用冻结划分和同一固定分母。报告拍点灵敏度和 PPV、窗级覆盖/F1、完整事件 F1、发作碎片、告警误报每小时和可观察起点延迟 |
| 发布与回滚 | 新候选独立 Profile/生产者，可复跑旧策略。默认配置变更前，检查覆盖、延迟、误报与主要分层结果是否满足验证阶段预设约束 |

独立数据用于回答独立问题。AFDB 等有逐搏参考的数据验证测量和节律；Noise Holter 验证质量与拒判；IRIDIA-AF 验证长程事件；NSRDB 作阴性参考并保留原队列局限。新增 PVC、VT/VF、房室传导特征或 PPG 时按照各自模态、标注和质量验证条件逐项接入。 [现有数据选择](../V1_Use_Case_and_Dataset_Selection.md) · [康复工具与外部仓库](../ECG_Agent_HF_Rehab_Guideline_RAG_and_Tool_Roadmap.md) · [评测协议](05_Evaluation_and_Hong_Experiments.md)
