# ECG Agent 长期监测

本地研究原型支持 WFDB 长记录回放和持续读取追加式 ECG 文件。主动监测和历史查询共用 SQLite。重启后从已提交的采样点或文件字节偏移继续。

## 安装和验证

使用 Python 3.10+，在项目目录运行。

```powershell
python -m pip install -e ".[dev]"
python -m pytest -q
python -m agent.cli --help
```

安装后的 `ecg-agent` 也可作为命令入口。

## IRIDIA-AF v1.0.1 回放

将官方元数据 CSV 和解压后的记录目录传给命令。目录需包含该记录的 `*_ecg_XX.h5` 文件。先核实波形单位，再传 `--unit`。默认使用 Lead I，保留原始文件及样本索引。时间原点由 `--start` 显式指定，输出标记为偏移时间。

```powershell
python -m agent.cli --db runtime/iridia.sqlite3 replay-iridia --metadata path/to/iridia-af-metadata-v1.0.1.csv --record record_001 --stream iridia-v1 --start 2026-01-01T00:00:00Z --unit mV path/to/record_001
python -m agent.cli --db runtime/iridia.sqlite3 query --patient <返回的内部患者ID> --stream iridia-v1 state --until 2026-01-02T00:00:00Z
```

每个逻辑记录只排除开头 30 秒校准段。窗口为 10 秒、步长 5 秒。连续文件可共享同一个窗口，来源分别记录在 SourceSpan 中。文件缺口不补值。可通过 `--visible-until` 指定右开样本水位，并用同一命令增加水位继续回放。参数和输入文件保持一致时，重复运行从数据库中的下一窗口起点恢复。

`state` 返回最近信号、最近有效 HR/RR、短中长期统计及按时间并集计算的窗口覆盖率。可用 `--available-by` 指定系统证据的墙钟截止时间，并与 `--until` 的信号时间截止分别使用。原始波形回放目前内置 HR/RR 路径。AF 参考标注转换位于独立模块，运行时回放不读取参考标签。

## AF 事件回放

先提交波形窗口，再用 `af-replay` 导入上游节律模型对这些窗口生成的 JSONL。每行包含 `observation_id`、`window_id`、`producer`、`producer_version`、`quality`，以及 `label` 或带 `score_semantics` 的 `score`。允许的标签为 `AF_suspected`、`non_AF_or_other`、`indeterminate` 和 `analysis_unavailable`。更正时使用新的 `observation_id`，并以 `supersedes` 引用同一窗口、同一生产者的当前观察。重复导入相同对象是幂等的。

```powershell
python -m agent.cli --db runtime/iridia.sqlite3 af-replay --patient PATIENT_ID --stream iridia-v1 --profile path/to/af-profile.json --observations path/to/rhythm.jsonl
python -m agent.cli --db runtime/iridia.sqlite3 query --patient PATIENT_ID --stream iridia-v1 af-events
```

AF Profile JSON 需要显式提供 `profile_id`、`version`、`activation_windows`、`activation_seconds`、`termination_windows`、`termination_seconds` 和 `stability_seconds`。分数模式额外指定 `mode=score`、生产者及版本、分数含义和阈值。实验参数应在验证集选择和冻结。可用 `--until` 指定已提交窗口范围内的信号时间水位，用查询的 `--available-by` 指定历史证据截止时间。在记录完整回放后加入 `--complete`，未观察到有效终止的末尾事件会标记为右删失。

默认合并连续、重叠或相接的候选支持区间，时长按并集计。缺失、模糊或不可评价证据会打断聚合。事件结果用于研究，保留候选、事件版本和来源。当前命令需要独立上游节律工具提供结果。

关闭事件时使用第一组满足条件的阴性证据计算水位门槛。后续阴性窗口不会推迟门槛。`allowed_lateness_seconds` 可显式配置迟到等待时间，默认 0 秒。历史证据更正后，`allow_reopen` 可控制同一事件是否允许自动重开，默认允许。事件查询返回激活与终止评估、证据 ID 和删失信息。

## 状态快照与恢复

新监测流默认使用 VitalAgent 式生理记忆。最近 5 分钟用于短期心率和节律证据，最近 1 小时用于心率、RR 和 HRV 汇总，长期心率基线根据可用的中期数据渐进更新。查询可用 `--view physiology` 返回信号定位、滚动状态和最近告警。已有监测流恢复时沿用已登记的配置。

每窗写入不可变的质量、测量及事件证据，并为相应监测流登记状态更新任务。文件回放通常每 12 窗及结束时提交快照，持续监测按窗提交。状态投影有自己的检查点。证据已入库但快照任务未完成时，可用 `project` 恢复。旧数据库可用 `project --backfill` 补建证据索引。补建时使用实际提交时间。

```powershell
python -m agent.cli --db runtime/iridia.sqlite3 query --patient PATIENT_ID --stream iridia-v1 state --state-mode recorded
python -m agent.cli --db runtime/iridia.sqlite3 query --patient PATIENT_ID --stream iridia-v1 state --view physiology
python -m agent.cli --db runtime/iridia.sqlite3 query --patient PATIENT_ID --stream iridia-v1 state --state-mode reconstructed --until 2026-01-02T00:00:00Z --available-by 2026-12-02T12:00:00Z
python -m agent.cli --db runtime/iridia.sqlite3 project --patient PATIENT_ID --stream iridia-v1
python -m agent.cli --db runtime/iridia.sqlite3 backup runtime/iridia-backup.sqlite3
```

`recorded` 返回在截止时间前实际提交的快照。`reconstructed` 是默认模式，按截止时间可用证据重新计算并单独保存。最新信号质量差时，状态仍可附上最近有效测量及其新鲜度。重叠区间的 HR 汇总按有效时间加权，每段时间由最早有效窗口贡献一次。基线版本排除不可用窗口及显式实验阈值标记的测量。状态提交同时生成本地 Outbox 通知，消费接口使用事件 ID 去重。

## 回放长程 ECG

替换下面的 WFDB 路径和录制时间原点。当前支持单段 WFDB，默认读取第一导联，可用 `--lead` 指定。对于去标识数据，可选择一致的回放时间原点。真实采集时间用 `--time-basis acquisition` 标记。

```powershell
python -m agent.cli --db runtime/state.sqlite3 replay --patient p001 --stream lead-ii --record record01 --start 2026-01-01T00:00:00Z path/to/record01.hea
python -m agent.cli --db runtime/state.sqlite3 query --patient p001 --stream lead-ii latest --until 2026-01-02T00:00:00Z
python -m agent.cli --db runtime/state.sqlite3 query --patient p001 --stream lead-ii trend --since 2026-01-01T00:00:00Z --until 2026-01-02T00:00:00Z
python -m agent.cli --db runtime/state.sqlite3 query --patient p001 --stream lead-ii events --until 2026-01-02T00:00:00Z
```

用 `query ... event --event-id <ID>` 查询单个事件及证据。时间使用带时区的 ISO 8601 格式。趋势只统计完整落入查询范围的窗口。省略 `--until` 时以当前时间为查询锚点，`latest` 返回最后一个已处理窗口距锚点的秒数。

## 持续监测

让上游程序先创建文件，再以 UTF-8 追加 JSON，每行一个完整窗口，以换行符结束。

| 字段 | 约定 |
| --- | --- |
| `record_id` | 同一录制期间保持不变，跨录制使用新 ID |
| `record_start` | 录制起点，带时区的 ISO 8601 时间 |
| `time_basis` | `acquisition` 或 `replay` |
| `sample_start` | 窗口首样本在原记录中的零基索引 |
| `fs`、`lead`、`unit` | 采样率、导联名和振幅单位，建议 `mV` |
| `samples` | 单导联数值数组，默认每窗长度为 `round(10 * fs)` |

```powershell
python -m agent.cli --db runtime/state.sqlite3 monitor --patient p001 --stream lead-ii --follow path/to/ecg-windows.jsonl
```

可用 Ctrl+C 停止，再用相同命令和数据库恢复。省略 `--follow` 会读到文件末尾并退出。保留原始文件，JSONL 只追加，WFDB 录制保持原样。输入按时间排序。完全重复的窗口会去重，冲突、迟到和重叠窗口会报错。缺口在下一窗口到达时记录。WFDB 末尾不足一整窗的样本保留在原始文件中。

两个入口均支持 `--profile path/to/profile.json`。可配置 `window_seconds`、`short_seconds`、`medium_seconds`、`baseline_min_windows`、`confirm_windows`、`recover_windows`。`memory_model: "legacy"` 可选择旧版固定回看基线，此时 `baseline_seconds` 控制回看范围。同一患者及监测流绑定同一处理配置，变更配置使用新的 stream ID。默认记录信号缺口和持续低质量事件。实验时可显式设置 `experimental_hr_min` 或 `experimental_hr_max` 来验证事件过程。测量与内部提醒用于研究。

## 代码与数据位置

在 Hong 运行时，代码放在 `/home/gaojiajun/ECG_Agent`。原始数据、SQLite 数据库和实验输出放在 `/data/1shared/gaojiajun/ECG_Agent`，并用 `--db` 指定数据库路径。项目仓库为 [goddream66/ECG_Agent](https://github.com/goddream66/ECG_Agent)。

实验工作流从本地开始。先在本地修改和测试代码，需要在 Hong 做实验时，把本次实验代码提交到 GitHub 项目，再从 Hong 上 `/home/gaojiajun` 下的代码检出中拉取并运行对应提交。记录 Git 提交号。数据集、运行数据库、检查点、日志和实验结果统一放在 `/data/1shared/gaojiajun/ECG_Agent` 下。

信号接入在 `agent/ingestion` 和 `agent/streaming`，波形测量在 `agent/processing`，主动监测在 `agent/proactive`，查询与证据验证在 `agent/core`，持久化在 `agent/repositories`。设计决策和后续验收见 [待细化设计](docs/待细化设计.md)。

## 架构与设计对照

[架构说明](docs/architecture.md) 对照 md 目录中的 13 份规范，列出了模块边界、规则回放和离线事件评价入口，以及真实数据验收前仍需核实的事项。

[分模块改进设计](md/improvement/00_Architecture_and_Roadmap.md) 将 VitalAgent 和通用 Agent 架构映射到现有代码，覆盖信号与 AF、主动监测、问答工具、指南与 Judge，以及 Hong 对照实验。

问答入口 `python -m agent.cli ask --help` 支持固定模板、模型路由和有界补查。模型只返回意图，调用方需要传入患者、流、事件时间和证据截止时间。历史告警解释也可直接使用 `query alert-detail`。

康复报告可通过 `rehab-review --schema-version hf-rehab-review-2` 选择多窗证据包，生成的报告可继续用于 `rehab-judge-run`。离线运行和评测清单见 [评测协议](md/improvement/05_Evaluation_and_Hong_Experiments.md)。

## 记忆机制

- `event-history` 回看 AF 和运行事件的历史版本，支持双时间截点和分页。 [事件账本设计](md/improvement/06_Event_Ledger_Memory.md)
- `rehab-context-add` 登记康复上下文版本，`rehab-review --session-id` 按复核知识截点读取。 [纵向患者记忆设计](md/improvement/07_Longitudinal_Patient_Memory.md)
- `stream-progress` 查看原始发布、窗口提交、状态投影和 AF 工作器的持久化进度。 [流式恢复设计](md/improvement/08_Streaming_Recovery_Memory.md)
- `ask --thread-id` 保存对话，`--follow-up same` 或 `--follow-up latest` 查询同一告警，`ask-history` 查看对话记录。 [对话与任务记忆设计](md/improvement/09_Conversation_and_Task_Memory.md)
