# 07 纵向患者状态与康复上下文

## 职责

纵向记忆回答一段时间内心率、节律、信号覆盖和患者阶段是什么，以及这些信息在何时可用。当前患者快照从观测与事件推导，包括短中期状态、心率基线、AF 负担和来源引用。快照是可重建的查询视图。更正 ECG 测量时已有快照投影和历史重建能力。 [状态计算](../../agent/state/state_builder.py) · [状态投影](../../agent/trackers/health_state_tracker.py)

LangGraph 区分会话状态与按命名空间共享的持久资料。这里借鉴后者的范围意识。执行图中的任务只携带患者和会话引用，患者的事实与覆盖率由现有业务仓库提供。当前数据库继续承担持久化，查询约束沿用时间域和双截止时间。 [LangGraph 持久化](https://docs.langchain.com/oss/python/langgraph/persistence)

## 两类患者资料

| 资料 | 写入方 | 时间语义 | 查询视图 |
|---|---|---|---|
| ECG 派生状态 | 状态投影器 | 固定事件水位、证据可用时间、版本 | `query state --state-mode recorded` 看已提交快照，`reconstructed` 根据截点重建 |
| 康复上下文 | 从资料文件显式登记 | 会话版本的入库可用时间，加上单条记录的测量时间、生效时间和可用时间 | `rehab-review --session-id` 选择截点内可用的版本 |

基线、趋势和负担按患者、流、时间域及规则口径读取。数据覆盖不足时保留未知及有效分母。未来增加 PVC 负担时，以可判读心搏数或有效时长为分母，并把不满足质量要求的区间写入覆盖摘要。运动期和静息期基线需要各自定义输入范围。

## 本轮实现

用 `rehab-context-add --patient P --stream S --context PATH` 登记现有会话 JSON。登记结果返回会话 ID、版本和入库时间。相同患者与流、会话、版本和内容的重复导入复用原记录。内容变动需要新版本，原版本保留。登记和复核复用阶段、处方、症状、生命体征的字段与单位检查，查询再验证同一时点的适用性。

`rehab-review` 增加 `--session-id`，原来按文件传入的 `--context` 继续可用。用注册会话时默认以已提交复核任务的证据截止时间选择会话；事后复核可明确传入更晚的 `--available-by`。入库时间晚于原告警时，该文档不会进入原时点的复核。会话入库可用时间与单项测量自己的可用时间都参与筛选。已有文件读法用于显式离线回放，并继续要求同一时间域。

### 会话版本与资料来源

每个注册版本保存一份完整会话，包含阶段、观察、处方和既往房颤。修改血压等单个字段时，新版应包含其余仍有效的资料。行级 `available_at` 处理同一文档中先后可用的观测，`observed_at` 允许核对测量实际归属的运动阶段。患者自述可以使用专门的 `source` 与设备测量区分。

```text
python -m agent.cli rehab-context-add --patient p1 --stream holter --context session.json
python -m agent.cli rehab-review --patient p1 --stream holter --task-id TASK_ID --session-id S1 --available-by 2026-12-04T14:35:00+08:00 --guideline-as-of 2026-12-04
```

同一次训练中，事后录入的运动结束时点可以改变复核对阶段的判断。ECG 证据包固定到原任务，新增会话资料由报告内单独的上下文截止时间标识。基线变化则通过状态投影体现，问答可分别查看当时记录与按现在已知证据重建的结果。

## 验收

检查晚到血压不会早于登记或记录可用时间被引用，重复导入不会改变首个入库时间，跨患者和跨监测流读取拿不到结果。数据来源保持外部会话和明确的文件导入，未来临床接口可按相同字段写入。

## VitalAgent 式生理记忆

新监测流的 `memory_model` 默认为 `vitalagent`。生理记忆由可定位的原始信号、滚动状态和已发出的告警构成。原始波形通过已有数据源与样本区间定位，心率和节律证据仍按原时间提交。使用 `query state --view physiology` 查看三部分摘要，使用 `query state` 查看完整状态和证据索引。 [VitalAgent 架构](https://arxiv.org/html/2605.29483v3#S4.SS2) · [查询视图](../../agent/state/physiological_memory.py)

- 短期状态默认覆盖最近 5 分钟，按信号连续范围统计，并提供可用心率超过 100 bpm 的窗口比例。中期状态默认覆盖最近 1 小时，保留心率统计和 SDNN、RMSSD；重叠窗口中的相同 RR 只统计一次，RMSSD 跨缺口的项不纳入。 [状态投影](../../agent/state/state_builder.py) · [RR 汇总](../../agent/state/temporal_aggregation.py)
- 长期心率基线来自中期的可用心率。达到配置的最少有效窗口数后建立基线，每个新窗口最多更新一次，仅在中期均值偏离小于 20% 时以 0.05 进行指数平滑。既有 AF 负荷仍作为独立统计。这里保留 ECG_Agent 的质量门控和重叠区间按时间加权方式，所以数值不要求和 VitalAgent 的逐窗计数完全一致。 [基线实现](../../agent/state/physiological_memory.py) · [VitalAgent 跟踪器](https://github.com/DKSEZD/VitalAgent/blob/f2206e7dd74572fc4df15ec99cac07f01abfcc1f/agent/proactive/tracker.py#L268)
- 状态投影保存基线计算边界与证据序号，恢复时继续累积。旧测量出现更正时从可用证据重算，原已提交快照继续可查。新 CLI 数据库默认只保存锚点关联，已有数据库采用原来的模式。回放可用 `--memory-model legacy` 做旧模式对照。 [快照与重建](../../agent/repositories/projection_repository.py) · [AF 回放参数](../../agent/evaluation/af_latency.py)
