# AtlasEval 使用指南

[快速开始](../README.md) · [安装三方后端](integration.md) · [测量协议](protocol.md) · [远程 MCP 验收](mcp-acceptance.md) · [断点续测](recovery.md)

## 新增任务

`casebook` 是相对于实验配置文件的 YAML 路径，也可直接在实验中声明 `cases`。省略 `tasks` 时使用全部自定义题。样例见 [cases.yaml](../configs/cases.yaml) 和 [portable.yaml](../configs/portable.yaml)。

```yaml
name: finance
agents:
  - {name: service-v1, kind: http, endpoint_env: AGENT_URL}
verifier: trusted
cases:
  bill:
    category: accounting
    prompt: "Return the sum of amounts.txt in answer.txt."
    inputs:
      amounts.txt: "12.50\n-2.25"
    assertions:
      total: {op: number, expected: 10.25, tolerance: 0.001}
```

每个断言有 `path`（默认 `answer.txt`）和 `op`。支持去首尾空白的字符串相等、包含、数值误差、JSON 相等、JSON 对象子集、文件存在和 SHA-256，依次写作 `equal`、`contains`、`number`、`json`、`subset`、`exists`、`sha256`。JSON 列表按顺序和长度匹配，布尔值与数字分开。断言涉及的路径构成允许修改的集合。只有全部断言通过且未越界才判通过。

`verifier: trusted` 可用于纯数据断言和可信校准。在代码题中，外部实现由无网络 Docker 容器执行。容器设置资源限制，检查器和候选代码共享 Python 解释器。检查器适合正常开发评测，不能抵御恶意篡改同进程的判分逻辑。

## 接入任意 Agent

```bash
uv run atlaseval run configs/portable.yaml --allow-command
```

- `command` 接受 argv 列表，不经 shell。首项 `{python}` 表示当前解释器。工作目录是临时工作区。标准输入和标准输出各一个 JSON 对象。可直接写文件，也可在回包里返回内容。模型网关通过 `OPENAI_BASE_URL`、`OPENAI_API_KEY` 提供给命令。
- `http` 读取 `endpoint_env` 指定的 URL 环境变量，向其 POST 相同对象。可设置同名加 `_TOKEN` 的环境变量发送 Bearer 认证。启用网关时另外提供 `gateway.url`、`gateway.token`，仅适用于能访问本机网关的可信服务。
- `chat` 把题面与文本文件发送给 Chat Completions，返回内容写入 `answer.txt`，适用于单轮对照。
- Python 后端可通过安装包的 `[project.entry-points."atlaseval.backends"]` 注册，例如 `myagent = "mypkg.adapter:run"`。实现 [Backend](../src/atlaseval/ports.py) 的 `run(request) -> Response`。用 `atlaseval catalog` 查看后端。相同名称有多个注册时拒绝启动。

命令和插件在宿主机运行。要接入不可信程序，请在独立环境提供 HTTP 服务。只有信任代码或服务后才使用 `--allow-command`。远程服务可能自行计费，评测网关只能约束经其转发的流量。不要在 YAML 的命令、选项、题面或初始文件里放入密钥。报告、原始文件和提交保存在本地。

请求只含公开任务输入。

```json
{"schema":1,"task_id":"bill","prompt":"Return the sum of amounts.txt in answer.txt.","model":null,"files":{"amounts.txt":"12.50\n-2.25"},"options":{},"timeout_seconds":120}
```

可选的 `answer` 是字符串，等价于返回 `files["answer.txt"]`。工具参数在存储前转换成摘要。第三方事件标记为自报，不能代替服务端操作记录。

```json
{"answer":"10.25","events":[{"kind":"tool","name":"sum","status":"ok","time_ms":15,"args":{"path":"amounts.txt"}}],"telemetry":{"requests":1,"tokens":180}}
```

## 能力画像与知识导出

使用 `atlaseval knowledge RUN` 离线分析已完成的实验，打开输出目录中的 `report.html` 查看每个指标的原始试次。使用 `--anonymous` 替换名称。可用 `atlaseval verify-knowledge RUN DIRECTORY` 从原证据重新核对整份导出。细节见[能力画像与评测知识](knowledge.md)。

## 题库与实验设计

执行 `atlaseval catalog` 查看内建入口。AtlasBench-100 是公开、可再生成的开发集。不同输入和故障实例会复用模板，不能把 100 个用例当作 100 个相互独立的真实工程问题。不同数据集分开报告。

| 选择器 | 数量 | 检查内容 |
| --- | ---: | --- |
| `@coding` | 30 | 30 种 Python 列表操作，检查边界、混合数据、固定种子的随机数据和输入不变性 |
| `@context` | 20 | 跨文件查表，排除旧版本和未生效版本 |
| `@tools` | 15 | 服务端验证按序的 worker 与 read 调用及返回数组 |
| `@reliability` | 15 | 工具、模型或工作进程故障后的恢复及单次写入 |
| `@delegation` | 10 | 分片计算与最终汇总。是否真正委派要看 Worker 遥测 |
| `@long` | 10 | 依时间顺序执行多步状态变更并验证余额 |

`@all` 包含上述六类。工具题要求接入试次网关的 `/tools` 协议，不会自动为任意第三方产品安装工具。工具服务接受与模型相同的临时 Bearer 令牌，向网关基址追加 `/tools`。每次提交 JSON 对象 `{"op":"read","key":"item-101"}`。可用 `worker`、`read`、`write`、`status`。写入时提交 `value` 和稳定的 `idempotency_key`，用 `commits` 判断提交次数。操作记录和写入结果按摘要核对。独立的 A01、A02、A02-noise、A03 用于工程评测，S01 仅供 Atlas 确定性接入校验。

`matrix` 按笛卡尔积展开每个配置。支持 `mode`、`requests`、`tokens`、`cost` 及 `options.<字段>`。例如在 `main_dynamic` 下使用 `matrix: {options.workers: [1, 2, 4]}`。同系列只改变 Token 预算时，按相邻点做梯形积分再除以预算跨度。只在已测区间中解释 AUC。Pareto 前沿采用通过率最大和单次成功成本最小，排除费用未知与零成功项。详见 [curves.yaml](../configs/curves.yaml)。

## 预算与故障

`gateway.provider: offline` 使用固定的模拟模型回执和本机工具服务。所有显示的合成费用只用于验证计量逻辑。网关会在转发之前模拟传输故障。配置示例为 `faults: [{target: model, at: 1, effect: rate_limit}]`。故障目标可以是 model、worker、tool 或 write，响应支持 429、503、504、403 和写入成功后丢失确认。超时注入返回 504，用来验证客户端恢复策略。真实端到端时延需另测。

[轨迹与重放](trace.md) 还支持离线模型返回内容格式错误、节点交接丢失和 JSON 围栏。支持该协议的 Atlas PlanDAG 可在评测适配器中注入一次交接格式错误。

`provider: openai` 表示兼容 Chat Completions 的付费上游。需要 `--live`、环境变量中的密钥、价格和总上限。服务端强制使用实验模型，限制单请求输出，保留实际返回的模型标识。流式帧缓冲至用量结算后再返回，不宜用来衡量首字延迟。

历史对照 `pilot` 与 `ablation` 使用 `thinking: disabled`。DeepSeek [思考模式](https://api-docs.deepseek.com/zh-cn/guides/thinking_mode)要求工具对话完整回传推理字段。[思考配置](../configs/thinking.yaml) 使用 `thinking: enabled` 和 `reasoning_effort: high`，移除客户端的温度、top_p 和惩罚参数。未配置 thinking 时保留客户端设置。

网关在当前试次内按有序工具调用 ID 暂存上游回传字段，客户端缺失时原样补回。ID 不匹配或冲突时不猜测。试次结束清空内存缓存。trace 只保存计数与摘要，`reasoning_observed` 表示返回了思考字段或正的思考用量，`reasoning_tokens` 仅来自上游用量明细，已包含在输出中。缺失明细时保持空值。客户端和外部后端自己的日志仍须独立保护。

- [试跑配置](../configs/pilot.yaml) 采用 [DeepSeek 中文价格页](https://api-docs.deepseek.com/zh-cn/quick_start/pricing) 在 2026-12-12 所列 `deepseek-flash` 高峰价。每百万 Token 的未命中输入、命中输入、输出分别按 2、0.04、8 元估算。未报告缓存拆分时全部按未命中估算。运行前请复核价格、上下文和服务商计费口径。
- 预算在同一个运行进程内共享。发往提供商之前先为整个上下文窗口的输入和本次输出上限预留费用，完成后用实际回执结算。余额不足以预留时会提前拒绝请求。出现已转发但无法确认计费的请求时，停止继续放行并保留未结算金额。当前不会跨多个独立实验共用额度。
- 选择 `token_estimator: deepseek-v4` 后，对文本请求的完整 JSON（含工具声明）使用 DeepSeek V4 分词，再预留 5% 加 64 个 Token。此估算无法精确复现上游聊天模板。未设置时通用网关继续用字节数加 64 做保守预检，长上下文可能提前触发限制。两种模式都按上游实际用量复核。总账 `budget.json` 是模型费用估算，不包含沙箱、基础设施或第三方绕过网关的独立账单。
- 每个计量试次必须有网关模型请求证据。主机执行异常、缺失用量和缺失证据会标记未知。Agent 的明确错误、超时和个人预算用尽记失败。模型、CLI、沙箱、权限和服务价格的不同都会影响可比性。

### 本地 Token 预检

试跑和消融的默认配置需要先执行 `uv run --extra tokenizer atlaseval fetch-tokenizer`，只下载一次[官方离线分词器](https://api-docs.deepseek.com/zh-cn/quick_start/token_usage)。程序只提取并核验固定 SHA-256 的 tokenizer.json，不执行上游代码。也可用 `ATLAS_EVAL_V4_TOKENIZER` 指向同一数据文件。在运行和接入检查命令中保留 `--extra tokenizer`，缺失资源会在请求前报错。

`trace.jsonl` 中模型事件的 `estimated_input` 是预留值，`sent` 是服务端回执值。预算事件记录拒绝原因、估算和仍可分配的 `remaining_tokens`。一次请求即使预估无法放行，已消耗总量仍可能小于标称上限。网关对本试次的永久拒绝返回 403，临时限流注入继续返回 429。费用放行依旧按整个上下文窗口预留，与文本估算无关。跨版本比较时请区分预检方法。

## 复核和回归

```bash
uv run atlaseval run configs/bench.yaml --jobs 4 --shard 1/2 --out parts
uv run atlaseval run configs/bench.yaml --jobs 4 --shard 2/2 --out parts
uv run atlaseval combine parts/bench-* --out runs
uv run atlaseval history --root runs
uv run atlaseval dashboard --root runs
uv run atlaseval compare runs/BASELINE runs/CANDIDATE --max-drop 0.02
```

分片独立运行，合并前核对矩阵、引擎、Python 版本、题目、试次身份、回执和交付摘要。分片应来自可信运行节点。设置总费用上限时禁止分片，以免多台机器分别分配同一笔预算。自 0.7 起，[严格回归比较](verified-evaluation.md)核对两侧的封存证据、配置及身份，匹配后计算候选减基线，下降超过 2 个百分点时退出 1。缺失配对、任务或环境不兼容会退出 2。

每个试次保留 `receipt.json`、`grade.json`、`trace.jsonl` 和 `analysis.json`。时间、工具成功、重复调用、故障恢复、缓存命中、上下文和委派指标均按可见证据计算。每个指标的 `n` 是有证据的试次数。失败标签列出观测到的事件和未通过的检查，根因需结合原始记录复核。对照重判使用 `atlaseval regrade`，不会再次调用 Agent。

在 POSIX 系统上，AtlasEval 会在 Harbor 超时或被中断时先给 Harbor 发送 SIGTERM，留出最多 30 秒回收临时容器和网络。清理期间仍按原截止时间拒绝新的计量请求，超时后返回的文件不会得分。墙钟耗时包含清理时间。若 Harbor 未及时退出，AtlasEval 会强制结束进程组。遇到 Docker 服务异常或强制终止时，仍需检查该次试验的容器与网络是否已回收。

已有 Harbor 作业可用 `atlaseval inspect-harbor JOB_DIR --output projection.json` 提取 ATIF 工具与用量，包括由外部基准产生的结果。上游 reward 独立保存，不混进 AtlasEval 自有判分。这个命令只读取本地作业，不会下载或执行 SWE-bench、Terminal-Bench 等外部题库。
