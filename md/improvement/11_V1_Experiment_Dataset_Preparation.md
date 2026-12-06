# ECG Agent V1 首轮实验与数据抽样规范

首轮评测使用 Noise Holter、IRIDIA-AF 和 MUSIC。每条轨道使用各自能够提供的参考证据与指标。参考标注和用于挑选挑战病例的字段保存在评测侧。常规回放读取波形和原始信号元数据，Noise Holter 头文件里的质量与事件标签只在评分时读取。

## A · PVC 与信号质量

从 Hong 解包的 Noise Holter v1.0.0 选 120 条至少 5 秒的 ECG。官方 README 定义记录名的第一段为患者编号。先用固定种子给患者编号划分开发及测试集，再按下表配额选片段。同一患者的所有入选片段和导联保持在同一侧。

| 分层 | 开发 | 测试 | 参考 |
|---|---:|---:|---|
| Clean、纯正常参考搏动 | 8 | 16 | `.atr` 正常搏动 |
| Clean、孤立 PVC | 9 | 17 | `.atr` 中有 V，且参考逐搏序列中无连续 V |
| N1、孤立 PVC | 9 | 17 | 同上 |
| N1、成对室早 | 6 | 12 | `.hea` 的 V Couplet 和 `.atr` 的相邻 V 均支持 |
| N2、质量拒判 | 8 | 18 | `.hea` 的 N2 标签 |

若某一侧符合双重参考的 N1 成对条带未达到配额，保留实际数量并以同侧 N1 孤立 PVC 补足。抽样优先覆盖更多患者。

Clean/N1 使用逐搏 Sensitivity、PPV、F1 及可判读分母。成对室早按条带参考、同一来源记录和实际可观察区间核对。N2 报告拒判率和覆盖率。Noise Holter 的 `.qrs` 是自动检测输出，`.atr` 提供参考。先核对专家标注的连续覆盖和采样位置，再评分。 [数据 README](https://physionet.org/content/noise-holter-database/1.0.0/README.md) · [官方 ANNOTATORS](https://physionet.org/content/noise-holter-database/1.0.0/ANNOTATORS)

## B · 长程 Agent 端到端

从既有 IRIDIA-AF 患者级历史测试划分选 12 个不同患者的记录。优先覆盖不同参考 AF 发作数，每个已有层先取至多四位，再填足预算。另选两位不同于 12 人小队列的多文件患者做完整回放和恢复测试，优先有跨文件参考发作的长记录。准备脚本核对父划分、官方元数据和原始参考标注的校验值。

保持项目的 **10 秒窗口和 5 秒步长**，时间统计按区间并集计时。首轮留出划分没有整条零 AF 的记录，使用其中可评分的无 AF 区间做队列内误触发检查。NSRDB 独立阴性对照阶段性暂缓。

| 任务 | 参考与验收 |
|---|---|
| 窗口、AF Episode、主动任务 | 用已映射并检验覆盖的 AF 参考事件核对；并行报告窗级、事件级、告警与任务指标 |
| 本窗与历史问答 | 用可用时间截点、固定测量、AF 参考区间及独立时间并集计算构造答案；同一记录的问题改写在同一划分 |
| 完整记录的恢复 | 用同配置的不中断回放核对中断重启、跨文件连续性、事件引用、任务去重和告警去重 |

[IRIDIA-AF 官方数据](https://zenodo.org/records/8405941) · [已有 Hong 评测协议](05_Evaluation_and_Hong_Experiments.md)

## C · 心衰领域迁移

MUSIC v1.0.1 先取官方记录表、临床表和校验清单。病例必须标为有 Holter、在发布记录表中、具有室早计数和最大 RR。按室早计数经验三分位分成低、中、高三个组。每组选四个病例，优先纳入有报告停顿的窦性与其他节律，并补充最大 RR 较短与较长的记录。若某组缺少某一交叉类别，使用该组实际可用的病例。参考缺失保留为空。用于抽样的分层仅作覆盖设计。

冻结 12 位病例后，只下载这些病例的 Holter 波形。指标按整条记录分别对比 24 小时 PVC 数量、最大 RR、最长 RR 停顿及有效分析覆盖。最大 RR 与最长 RR 停顿独立保留。病例级字段不提供逐搏位置或告警时点的参考。公开表中的随访结局不进入输入清单。这个分层挑战集用于验证跨数据集执行及测量一致性。 [官方数据与文件结构](https://physionet.org/content/music-sudden-cardiac-death/1.0.1/) · [公开字段](https://physionet.org/content/music-sudden-cardiac-death/1.0.1/subject-info.csv)

## Hong 产物和复现

数据根目录为 `/data/1shared/gaojiajun/ECG_Agent/datasets`。首轮清单位于该目录的 `manifests/v1-first-round`。

首轮冻结共 146 条记录。Noise Holter 为开发 40 条、测试 80 条，其中符合双重参考的 N1 成对室早分别为 4 条和 5 条。IRIDIA-AF 为 12 条测试记录和 2 条独立的多文件可靠性记录。MUSIC 入选 12 位，其中 Holter 主节律为窦性与持续性 AF 的各 6 位，9 位有正值的停顿汇总参考。清单 SHA256 为 `b3ef9ad70ba6dab6187ee9688b362cd8ca77c4c9b1a807d27118f61759b21427`。

| 产物 | 用途 |
|---|---|
| `V1_Experiment_Dataset_Manifest.csv` | 冻结的评测病例、波形、任务、参考来源、分层和抽样理由 |
| `V1_Experiment_Dataset_Inputs.csv` | 波形路径、采样率、导联、时长、分组及划分 |
| `MUSIC_Evaluation_Reference.csv` | 独立保存的 MUSIC 整记录参考字段 |
| `selection_audit.json` | 抽样种子、上游划分校验、实际数量和冻结清单的 SHA256 |
| `materialization_audit.json` | 波形路径检查结果和 MUSIC 官方 SHA256 校验结果 |
| `music-download.log` | Hong 后台续传记录，每条完成后写入校验结果 |

[准备脚本](../../scripts/prepare_v1_evaluation_data.py)提供 `plan` 和 `fetch`。在 Hong 使用项目已有的 Python WFDB 环境运行。第一次规划可读取选中 MUSIC 病例的头文件，波形下载在冻结清单之后进行。改变数据范围或配额时使用新输出目录，以保留原名单和校验值。

根据 12 个官方 WFDB 头文件的格式、通道数和采样数，本次波形合计 1,173,134,400 字节。Noise Holter 和 IRIDIA-AF 复用已有文件。下载任务支持在同一个 `.dat.part` 文件上续传，校验通过后改为正式文件名。

```bash
root=/data/1shared/gaojiajun/ECG_Agent
python scripts/prepare_v1_evaluation_data.py plan \
  --datasets "$root/datasets" \
  --output "$root/datasets/manifests/v1-first-round" \
  --iridia-split "$root/experiments/v1-split-bbcf9c8-83fdKc/split_manifest.csv"
python scripts/prepare_v1_evaluation_data.py fetch \
  --datasets "$root/datasets" \
  --output "$root/datasets/manifests/v1-first-round" --workers 3
```

运动后心率恢复和独立正常窦律对照均在对应实验启动时再准备。
