# 故障诊断与复核

## 先读一份已完成的实验

把 `RUN` 设为实验目录。以下命令仅读取已封存的材料，无需 API 密钥或模型，也不会加载被测 Agent 或运行提交代码。

```bash
uv run atlaseval diagnose "$RUN"
uv run atlaseval diagnose "$RUN" --regrade "$REV" --out ./diagnostics
```

第二条命令可选，`REV` 是已生成的重评目录。报告默认写入实验或重评目录下新的 `diagnostics/<ID>/`。指定 `--out` 会在指定目录下创建新的子目录。打开 `report.html`，或读取 `summary.json` 中的 `totals`、`agents` 和 `trials`。每条记录含原判摘要。文件有缺失、清单或排期变化、回执和成绩不匹配、提交文件摘要变化、指定重评有分歧时，命令会停止。判分为 unknown 时保留报告并返回 2。独立分片需先合并。

同一实验内有多项改动时，只有事先声明的配对才会标注新增失败。基线与候选必须同题同轮，且基线通过、候选失败。试次缺少结论时不计为回归。单独诊断某一组时无法据此推断改动效果。

## 区分终态、调用和恢复

| 字段 | 如何解释 |
| --- | --- |
| `stage`、`code` | 任务终态。网关拒绝、超时、基础设施异常与交付检查分开。单次工具失败不会推翻已通过的任务 |
| `details` | 有具体证据的细分错误码。为空时只使用阶段信息 |
| `events` | 节点与工具观测。保留来源、序号、角色或工具类别、结果、受控错误码与恢复标志 |
| `graph_observation` | 记录完整、部分缺失、不可用或未采集。完整只说明图回执可解析，不保证每种错误都有具体原因 |
| `queue_wait_ms` | 成功获准的模型请求等待共享额度结算的毫秒数合计。并行请求可能重叠，不能直接从墙钟耗时中扣除 |
| `regressed_from` | 同一实验中配对通过的基线试次编号。仅在候选发生新增失败时设置 |

通用命令、HTTP、Harbor 和其他适配器按可用的执行状态、交付结果及轨迹诊断。没有状态的调用保留为未知。自报事件标记为 `reported`，不能据此宣称主机验证过节点或失败原因。诊断统一核对原判与回执。哈希可以验证一致性，不能替代来源认证。

### Atlas PlanDAG

节点序号按计划波次生成，同一波内沿用冻结计划的顺序。它只在本次试验内有效。工具事件保存到回执和 `trace.jsonl`，通过父事件关联到节点。下游节点的 `BLOCKED_DEPENDENCY` 表示依赖未满足。

#### 回合与预算

在支持读取节点策略的 Runtime 实验版本中，`planned_dag` 的 `options.fixed_graph` 可取 `read_write`（读取、写入、汇总）或 `read_write_review`（读取、写入、复核、汇总）。两者都调用 Static Coding，跳过模型规划。目标来自任务公开要求，可写路径沿用原授权，读取节点以 JSON 传递 `findings` 和 `evidence`，交付上限为 8,192 个 UTF-8 字节。使用 `fixed_graph_sha256` 比较同一输入的提案、节点权限和依赖。运行 ID、提示和弹性预算设置不参与此摘要。原计划摘要仍独立记录。

两个布尔选项 `graph_reader_brief` 与 `graph_reader_elastic` 默认关闭。核对干预时，先查看读取节点的 `reader_brief`、`reader_preferred_tokens` 和 `reader_headroom`。对已结算请求使用 `completion_reserves` 确认预留上限，并与模型请求的 `effective_max_tokens` 核对。网关可能进一步收紧上限。不要将上限当作实际用量或将固定图试次当作规划能力评测。

支持节点轮次记录的 AtlasRuntime 会在诊断和轨迹的节点事件中提供 `worker_execution`。旧版本未记录的字段保持缺失。该记录仅辅助定位，不改变原判。

- `turns_used / max_turns` 表示已进入的 AnyCode 回合数与冻结上限。`request_attempts` 包含未获准发出的请求和同一轮内的传输回退。两者都不能直接代表计费次数。
- `stop_reason` 是节点原生停止原因，`provider_stop` 是末次已结算请求的模型停止原因。若末次请求未发出，后者为空。宿主失败码单列。只有失败节点明确报告 `max_turns`、回合数达到冻结上限且宿主记录一致时，`TASK_EXECUTION_FAILED` 才会附加 `WORKER_MAX_TURNS`。
- `phase` 表示节点最后进入的阶段。依次为 `normal`、`remind`、`finish_tools` 和 `text_only`。`closeout_issue` 标明尚有工作未完成、末轮工具调用被拦截或交付不完整。
- `WORKER_BUDGET_REJECTED` 表示宿主在模型调用前拒绝预留。`admission_rejection` 记录当时的剩余额度、输入原始估算、放大后的输入估算、输出预留及合计需求。诊断要求合计等于放大后的输入估算加输出预留且大于剩余额度。网关限额仍单独归因。

在支持该配置的 Runtime 上，可在 `kind: atlas`、`mode: planned_dag` 的 Agent 中按需设置以下选项。不指定时使用被测版本的默认值。显式配置会传给该版本的调度器，旧版本若不支持相应配置会在校验时失败。

```yaml
options:
  graph_coding_max_turns: 12
  graph_turn_closeout: true
```

上限可设为 4 到 20 的整数。做单因素比较时先在关闭收尾的条件下比较 8 与 12 轮，再固定 12 轮比较开关。保持模型、思考模式、单题预算和题集一致。

#### 交付、授权与工具事件

- 新版运行时在发布节点输出前检查交付。生产者仍用 `CONTEXT_INVALID` 或 `MISSING_REQUIRED_CONTEXT`。当节点执行记录和宿主回执给出的原因一致时，`events` 会附上受控的具体原因，例如 `CONTEXT_OUTPUT_TRUNCATED`、`CONTEXT_INVALID_JSON`、`CONTEXT_MISSING_FIELD`、`CONTEXT_MISSING_PORT`、`CONTEXT_MAX_BYTES_EXCEEDED`。只有与本次失败节点对应且尚未恢复的交付问题才进入 `details`。缺少证据时不会根据 Token 用量推断截断。
- `json_handoff` 的纠正次数只统计格式纠正。若去掉围栏后交付仍未通过，关联的事件标记为未恢复。没有 JSON 纠正器的绑定也能用 `context_delivery` 记录交付失败。诊断不会修改评分、泄露字段内容或重新执行工具。
- `GRAPH_SCOPE_DENIED` 和 `GRAPH_TOOL_NOT_GRANTED` 表示调用在执行前就被拒绝。整个计划在冻结前返回的 `GRAPH_TOOLS_DENIED` 另行统计。
- `INVALID_ARGUMENT` 需要原生动作决策唯一匹配。读取越界、编辑匹配失败等依据受控的错误结果识别，另核对节点和调用号。重复编号、未知错误或没有再发起请求时，细节可能缺失。
- `READ_OFFSET_RANGE` 表示起始行超过文件范围。已执行的失败读取只有在同一节点随后成功读取同一文件时才标记恢复。写入和编辑共享同一文件的恢复状态。另一节点或另一文件的成功不会清除失败。未执行的拒绝保留空恢复标志。
- `diagnostic_coverage` 的分母为终态 `GRAPH_TOOL_FAILED` 的试次，分子为其中至少一处具体故障能关联到失败节点且未恢复的试次。分母为零时返回 null。该指标衡量能否定位，不能评价 Agent 得分高低。
- 只在 Atlas 子进程内使用原始编号与路径配对。新增诊断字段不保留工具参数、文件内容、错误原文、思考文本、模型生成的节点名或路径。旧回执的工具名不能还原调用结果。原始评测目录仍包含任务与提交，须按私有数据管理。

### 评测端故障

网关按最大上下文和最大输出预留费用。当单个请求有足够余额，其他在途请求暂时占用余额时，等待结算后重新核对所有限制。等待受原试次截止时间约束。无法确认用量时停止放行，实际余额不足时仍会拒绝请求。网关不自动重发请求或调整单次上限。比较并发耗时前应先查看等待记录。

如果初始文件从最终提交中消失，会记录 `REMOVED_FILE`。这可能来自编辑或导出过程。对 Atlas 的 `main_direct` 或 `main_dynamic` 配置，可在付费前调用下列预检。

```bash
uv run atlaseval check-backends configs/planner.yaml --probe-exports
```

预检仅向 Atlas 解释器传入相对路径，使用合成内容模拟初始化与交付。发现丢失时列出受影响的任务编号和计数并返回 2。若要在本地查看具体路径，可用 `"$ATLAS_PYTHON" -I scripts/probe_atlas_exports.py "$RUN"`。PlanDAG 使用独立的补丁交付流程。

## 在真实沙箱中注入受控错误

按[接入指南](integration.md)配置 AtlasRuntime 的解释器与本地 OpenSandbox。这里使用固定计划和脚本化 Worker，调用真实文件工具，需要沙箱，无需模型密钥。每种场景分别在允许一次受控重读与没有重读的条件下，对照采集开启和关闭两种状态，共 4 次。断言覆盖错误码、恢复、图结果、隔离、销毁及交付摘要。

```bash
PYTHONPATH=src "$ATLAS_PYTHON" scripts/graph_fault_probe.py
PYTHONPATH=src "$ATLAS_PYTHON" scripts/graph_fault_probe.py --scenario offset
```

默认场景包含无效参数、未授权路径、未授权工具和读取越界。第二个场景仅保留正常读取后再越界读取。脚本中的重读是预设对照，正式适配器不增加重试、不扩大权限。若要验证真实 Agent 是否受益，应另做单变量配对实验，并保留未参与诊断的任务。

[评审接口](rsi.md)接收有限的匿名诊断事实。候选改动必须绑定证据、独立复验并经人工复核。
