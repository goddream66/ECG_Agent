# ECG_Agent LLM Judge V1 详细设计

日期：2026-12-03  
适用范围：心衰康复场景中的房颤（AF）事件复核、Hong 上的 Qwen 8B 联调及同批报告的外部模型对照。

## 1. 系统中的职责

Judge 从已提交的 AF 复核任务派生的补充报告中，找出需要人工复核的证据冲突、缺失信息和指南适用性问题。它与现有事件规则、告警和人工复核工作流并行，产出独立的影子报告。

```text
AF Episode → Rule Engine → 已提交复核任务与报告
                               ↓
                    rehab-review 复核补充报告
          ┌─ ECG／节律观察和事件版本，固定原截止时间
          ├─ 会话／处方／症状／血压，固定本次上下文截止时间
          └─ 定向指南检索，固定语料版本和条款 ID
                               ↓
                rehab-judge-run → 门控 → 可选结果复用
                               ↓
                  Chat Completions 端点（显式配置）
                               ↓
           本地输出与引用校验 → 影子报告／保留模板
```

患者报告由 [rehab.py](../agent/reviews/rehab.py) 从同一患者和监测流的已提交任务生成。调用模型时只读保存的报告文件，数据库事务已结束。报告 ID 是内容哈希，用于检测报告被修改和固定实验输入。它提供一致性校验，可信来源由原始任务和生成流程建立。

## 2. VitalAgent 机制与迁移决策

以下对照基于本地 VitalAgent `D:/VitalAgent` 提交 `f2206e7`。

| 机制 | VitalAgent 实现 | ECG_Agent V1 |
| --- | --- | --- |
| 调用门控 | `agent/proactive/llm_judge.py::should_invoke_judge` 在每个窗口检查 HR、节律及近期心动过速占比 | 以已提交的 AF **复核报告**为调用单元。用证据冲突、旧测量引用、处方超界记录、上下文缺失与指南冲突作门控。运动场景的心率由当前处方和数据参与判断 |
| 指南取证 | `_call_llm` 将指南摘要放入提示，使用限轮的 `read_guideline_section` 取章节 | 已有定向检索先生成条款列表，模型收到定位、检索状态和适用上下文。完整释义和引用核验留在本地报告。第一个 HTTP 版本只有一轮问答 |
| 输出解析 | `_parse_judge_response` 解析干预、紧急程度、事件、理由及引用 | 复用 `run_rehab_judge()`，结果只包含结构化复核问题。每条问题附本报告可见患者证据 ID；指南适用性问题还必须附本报告条款 ID |
| 重试与缓存 | `intervention_decision.py::_maybe_invoke_judge` 用规则与生理证据签名复用有效结果，并处理窗口冷却 | HTTP 层处理有限的暂时故障重试。可选的文件缓存仅复用同一报告、同一提示和同一端点配置的有效结果 |
| 干预决策 | `_merge_results` 合并规则与模型结果，并保留较高等级 | 影子结果由人工审查，可以跟模板和其他模型对照。现有规则、Episode 与告警路径不消费该结果 |

## 3. 调用条件和结果状态

[rehab_judge.py](../agent/reviews/rehab_judge.py) 保留对旧离线响应的校验入口。[judge_workflow.py](../agent/reviews/judge_workflow.py) 为实时端点调用添加可审计门控。

| 决定 | 条件与行为 |
| --- | --- |
| `manual` | 现有 CLI 默认。操作者显式提交某份报告进行影子比较。适用于测相同样本的模型能力 |
| `targeted` | 自动判定此报告是否值得调用。需有通过验证的窗口及窗口证据，且下列复核条件至少一项成立 |
| `skipped` | 记录门控原因，模型调用次数为零。已撤回事件和无适用复核范围的报告不进入模型。定向模式还跳过缺少已核验窗口或缺少复核条件的报告 |
| `shadow_review` | 请求完成，接受满足结构和引用约束的复核问题，空列表也属有效结果 |
| `template_retained` | 接口、结构或引用校验失败。原始模板文件仍可供人工复核，失败结果会给出原因 |

定向门控使用报告中的客观字段。触发项分别为两路节律观察有分歧、观察引用上一版本测量、处方比较记录超出已提供的上限、缺少或无法使用复核所需上下文、指南来源冲突或适用条件待核对。每次调用记录版本与命中的原因。处方记录属于本次上下文，Judge 只提出复核问题。

## 4. 输入、输出和校验

- 输入保留原报告 ID、事件版本、窗口、测量和节律观察的引用，在 HTTP 传输层投影为有限的结构化值与临时编号 `e1`、`e2` 等。服务端收到的 `report_id` 是本次请求内的字面占位 `case`。患者和监测流 ID、采样波形、原始文件路径、自由文本症状、原始报告 ID 与指南释义不发送。带临床数值的输入依然需要遵守项目的数据使用范围，外部 API 联调从合成报告开始。
- `findings` 最多十条，每条含 `kind`、`question`、`patient_evidence_ids` 与 `guideline_clause_ids`。类型限缺失上下文、证据冲突、核对测量和核对指南适用性。临时 ID 在本地回映射，引用必须来自本次报告。问题正文的医学含义由人工复核，机械校验覆盖结构、来源和引用范围。
- 输出保留源报告 ID、工作流/提示版本、声明的模型和权重版本、端点配置指纹、实际模型名（服务提供时）、尝试耗时和 token 统计（服务提供时）。命中缓存时保留原调用元数据，并用 `cache_hit` 与 `model_invoked` 标明当前运行没有新增调用。空结果、跳过、失败与有效有意见是独立统计口径。
- 缓存键绑定报告 ID、提示版本、端点配置指纹及门控模式和版本。新版 ECG 测量引用、事件版本、指南语料或模型配置改变时产生新键。缓存文件以原子替换提交，读时重新校验键和结果。并行的首次请求可能各自调用模型。独立抽样对照关闭缓存。失败与跳过均不作为可复用结果。

## 5. 端点、运行和实验

运行使用兼容 `/v1/chat/completions` 的端点。已有配置支持 `json_schema`、`json_object` 和提示约束模式，均继续走本地验证。Qwen thinking 参数为服务端扩展，只有确认模型和框架支持时才启用配置项。密钥从所指定的环境变量读取。`temperature` 可选，实验对照应记录该值或服务端默认采样设置。`timeout_seconds` 配置 HTTP I/O 超时和重试剩余预算。HTTP 408、429、5xx 或连接异常可重试一次，格式错误和截断当次返回模板回退。 [Qwen vLLM](https://qwen.readthedocs.io/en/stable/deployment/vllm.html) · [vLLM 结构化输出](https://docs.vllm.ai/en/stable/features/structured_outputs/)

在 Hong 上从 `/home/gaojiajun/ECG_Agent` 运行。配置示例的端口与模型名应换成实际服务信息，模型版本可填写权重 revision 或部署版本。实验文件、缓存和结果写到 `/data/1shared/gaojiajun/ECG_Agent/`。按仓库工作流从本地验证后提交 GitHub，再在 Hong 拉取指定的提交。端点联调和实验按照实际环境进行。

```json
{
  "base_url": "http://127.0.0.1:8000/v1",
  "model": "replace-with-served-model-id",
  "model_version": "replace-with-weight-or-deployment-revision",
  "response_format": "json_schema",
  "timeout_seconds": 30,
  "max_tokens": 1024
}
```

```bash
data_root=/data/1shared/gaojiajun/ECG_Agent
experiment_dir="$data_root/experiments/llm-judge-smoke"
python -m agent.cli rehab-judge-run \
  --report "$experiment_dir/af-rehab-review.json" \
  --endpoint-profile "$experiment_dir/hong-judge.json" \
  --gate targeted \
  --cache-dir "$experiment_dir/judge-cache" \
  > "$experiment_dir/hong-qwen-result.json"
```

外部兼容 API 另外使用 HTTPS 配置，指定实际模型、版本和 `api_key_env`。使用相同的固定报告、`--gate manual` 与独立结果路径做模型对照。模板与模型结果一并评阅，至少记录调用覆盖率、有效结构率、引用越界率、复核问题覆盖与重复率、延迟和 token 使用量；记录样例与模型版本并单列失败。若需要相同输入的重复采样，每次运行都省略 `--cache-dir`。

## 6. 代码落点和验收

| 模块 | 实现与验收 |
| --- | --- |
| 已有复核输入 | [rehab.py](../agent/reviews/rehab.py) 与 [窗口工具](../agent/tools/ecg_window.py)。使用固定版本报告，核对窗口与截止时间 |
| 门控和有效结果复用 | [judge_workflow.py](../agent/reviews/judge_workflow.py)。测试无条件跳过、撤回事件、有效结果重用、报告或端点变化及失败重跑 |
| 端点和结构校验 | [judge_endpoint.py](../agent/reviews/judge_endpoint.py) 与 [rehab_judge.py](../agent/reviews/rehab_judge.py)。测试请求投影、别名回映射、拒绝越界、失败退回 |
| 正常入口 | [agent.cli](../agent/cli.py) 的 `rehab-review`、`rehab-judge-check` 与 `rehab-judge-run)。用本地模拟 HTTP 验证 CLI 路径。真实 Qwen/API 延迟与结果质量在部署联调中测量 |

