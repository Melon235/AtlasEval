# 执行轨迹、故障注入与重放

## 在本地复现一个失败

使用 Python 3.12 和 uv。以下命令会启动只监听回环地址的模拟服务。模拟器使用固定回复和合成计量，无需模型密钥、Docker 或 OpenSandbox。

```bash
uv sync --locked
OUT=$(mktemp -d)
uv run --no-sync atlaseval evaluate configs/trace-study.yaml --out "$OUT"
RUN=$(echo "$OUT"/trace-study-*)
uv run --no-sync atlaseval verify "$RUN"
uv run --no-sync atlaseval replay "$RUN"
uv run --no-sync atlaseval replay "$RUN" --clean
uv run --no-sync atlaseval replay "$RUN" --trial t00001 --inject context:drop_context:1
```

打开原实验 `index.html` 的“执行轨迹”。搜索 `tools01` 并选择 `retry`。首次模型请求返回 HTTP 200，内容被截断，网关用量照常计入。点“恢复操作”可跳到同一请求的下一次成功记录。再选择 `once`，查看没有重试时的最终判定。切换到 `tools03` 可以检查交接重试是否重复执行上游节点。

[示例矩阵](../configs/trace-study.yaml) 固定了八道题、两组策略和三道留出题。七道题各注入一种故障，`tools05` 保留无故障对照。预期 `once` 通过一题，`retry` 通过八题，去掉故障后两组各通过八题。这个结果用于校准评测系统，无法估计真实 Agent 的成功率。

## 从已有实验建立轨迹

```bash
uv run atlaseval trace "$RUN" --out "$OUT/views"
uv run atlaseval trace "$RUN" --regrade "$REVISION" --out "$OUT/views"
uv run atlaseval trace "$OLD_RUN" --legacy --out "$OUT/archives"
```

每条命令独立使用。默认导出到实验或复判目录下的 `traces/<ID>/`。单个 HTML 可离线查看，不需要启动 Web 服务。可以筛选 Agent、试次、判定和事件种类，逐步播放，定位异常或跳到上级操作。播放采用记录顺序。原生事件与网关事件可能成组写入，不能用列表顺序推断跨来源的全局时序。网关记录的偏移量从该试次的网关启动计时。

- `summary.json` 提供封存状态、复判状态、来源计数、已知工具结果数、故障触发和操作恢复数。证据摘要与同批配对分析和故障诊断一致。
- `trace.jsonl` 每行对应一个 `atlaseval.trace.v1` 试次，含试次编号、任务、Agent、轮次、终态、原始评分摘要、故障计划 `faults` 和事件列表 `events`。导出不包含提示词、模型回复、工具参数、文件内容、原生节点名或错误原文。试验名、任务名和 Agent 标签可见，对外发送前请检查命名。
- `report.html` 内嵌同一组数据。重放报告还会展示对应原试次、原判定和差异项。

默认要求封存的 schema 3 证据，检查矩阵、计划、输入、回执、成绩、提交、预算和试次导出。指定复判时还会核对完整复判。仅 schema 1 和 2 的档案可通过 `--legacy` 查看，页面会标注未封存。已有的封存校验错误无法用该选项跳过。摘要用于本地一致性检验，无法证明数据来源可信。

## 如何解释事件

| 字段 | 含义 |
| --- | --- |
| `id`、`parent` | 试次内从 1 起算，根为 Agent 执行。仅连接可唯一识别的较早同源父节点。无法匹配时挂到根并标明 `unresolved_parent` |
| `kind` | agent、plan、model、worker、context、tool、write、budget、artifact、verifier |
| `source` | host、gateway、atlas-dag、atlas-main、atlas、atif、reported、verifier |
| `node`、`step` | PlanDAG 按波次稳定编号，ATIF 按步骤位置编号 |
| `status`、`code` | 操作状态和可选的受控诊断代码，缺乏可靠结果时为 unknown |
| `effect`、`at` | 与故障配置匹配的实际干预及其位置，计划另标 triggered、missed 或 unknown |
| `retry_of`、`recovered_by` | 网关在同一试次内观察到相同种类、相同请求摘要的失败与后续调用。相同请求成功时回指恢复事件 |
| `recovered` | 运行时报告或网关观测的恢复信号。缺失时不作结论。操作恢复后仍可能发生重复写入，最终得分取决于验证器 |

AtlasRuntime 使用原生节点和工具证据，旧档中的交接汇总只挂在计划上。Qwen Code 和 Kimi Code 使用 Harbor 的 ATIF 轨迹。只有同一 ATIF 步骤中的 `tool_call_id` 在调用和结果间一一对应，且结果或其 `extra` 含明确、一致的布尔 `is_error` 或整数 `exit_code` 时才判定工具状态。结果文本不参与推断。外部命令和 HTTP Agent 的事件标为自报。模型消耗以网关计量为准，原生记录与网关记录不能相加，推理 Token 已包含在输出中。

## 选择注入位置

`at` 从 1 开始，按目标分别计数，默认值为 1。重试也占一次请求。Agent 的 `faults` 对其所有任务生效。离线 lab 另支持 `task_faults`，同一道题的各组共用配置。指定该字段中的任务时取代该题内置干预，空列表清空内置干预。Agent 和任务规则不能占用同一目标的同一位置。

| 目标 | 作用 |
| --- | --- |
| `model` | 支持 rate_limit、transient、timeout、deny。离线 lab 额外支持 invalid_json，模拟成功响应中的内容损坏 |
| `worker`、`tool`、`write` | 通过试次工具服务模拟 429、503、504 或 403。write 还可用 lost_ack 模拟写入已经发生但确认丢失 |
| `context` | lab 需启用 `options.handoffs: true`。fence_json 加上 Markdown 围栏，drop_context 丢弃交接内容。仅对完成的工作节点开放交接读取，不重做上游工作 |

工具服务仅覆盖使用该协议的客户端。timeout 直接返回 504，不建模真实等待。模拟器的受控异常和工具成功率需要分开解释。

AtlasRuntime 的 `planned_dag` 模式可在 Agent 配置中加入下列规则。需要实现 `atlasos.planning.json_handoff.required_json_producers` 的运行时。实际评测仍需显式 `--live`、本地 OpenSandbox 和评测预算，纠错请求计入预算。

```yaml
faults:
  - {target: context, effect: fence_json, at: 1}
```

此处的 `at` 按冻结计划的波次稳定排序，只统计必须交付 JSON 且没有原文消费者的上游节点。适配器仅在选中节点的第一次终止回复为单个严格合法且未超限的 JSON 文本块时包一层围栏，保留用量。不会处理工具块、改写纠错回复或顺延到下一个节点。无合格节点时保留未触发记录。上下文校验和是否允许重试由运行时决定。

## 重放边界和差异判定

`trace` 仅查看证据。`replay` 会在独立目录重新执行已封存的离线 lab 实验，默认写入原实验的同级目录。只支持内置 tools 和 reliability 题、synthetic 模型、回环离线网关、bytes 估算、trusted 验证器及无跨试次金额上限的配置。会按本地内置定义重新生成任务，核对输入、判题器、计划与原故障规则后才启动。不会从档案执行外部命令、插件、私有判题器或在线模型。真实 Agent 可逐事件回看，重新测评需要另行发起正式实验。

- 默认保留原故障条件。`--trial` 可只重放某个试次，原轮次通过 `source_trial` 映射。
- `--clean` 清空内置与显式故障。`--inject TARGET:EFFECT[:AT]` 用新计划替换全部原规则，可重复指定。这两个选项互斥。原控制项仍生效，例如交接注入要求原组已启用交接。
- `replay.json` 记录原始与当前实验摘要、引擎是否相同、逐次比较和查看器路径。语义比较覆盖判定、执行状态、检查项、提交哈希、Token、请求序列、操作和写入结果。忽略时钟、耗时和新试次编号。来自 0.7 的记录仅比较当时可用的共同字段。
- 原条件重放全部一致时退出 0，即使复现了失败。出现差异时退出 1。对照实验允许差异。无法完成验证或存在未知判定时退出 2。原任务是否通过请读取 `verdict`。
