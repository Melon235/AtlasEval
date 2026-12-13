# 外部 Benchmark 执行调度

[返回首页](../README.md) · [题库与原生格式](benchmarks.md) · [沙箱和 CLI 安装](integration.md) · [共享预算](verified-evaluation.md)

0.11 在已锁定的选题包上生成“试次 × 题目 × Agent”计划。每个试次都有独立工作区和编号。运行结果按选题包和执行方式汇总。先用[本地示例](../README.md#调度外部任务)检查 Git 补丁，再选择匹配的执行环境。

## 选择执行方式

| 任务与模式 | 支持的 Agent | 运行边界 |
| --- | --- | --- |
| SWE-bench 补丁交付 | AtlasRuntime、Qwen Code、Kimi Code、离线命令 | 从本地基础提交导出工作区。可选用 SWE-bench 逐题判分 |
| Terminal-Bench 原生终端 | Qwen Code、Kimi Code，另可单独跑 nop、oracle | 在 Harbor 的题目容器内运行，启用原生验证 |
| Terminal-Bench 工作区交接 | 三款 Agent 和离线命令 | Harbor 将 `/app` 文件交给独立的 Agent 工作区，再将新增和修改的文件送原容器判分 |
| τ²-Bench 文本对话 | 三款 Agent 和计量的离线命令 | 原生模拟器与业务环境保留状态，Agent 每轮基于可见历史生成下一步操作 |

**可比性限制**　AtlasRuntime 在本地 OpenSandbox 中运行，未接管 Harbor 的交互式终端。工作区交接只适用于答案完全由 `/app` 普通文件表达的题目。若依赖其他目录、删除文件、系统服务、安装软件、权限变更或容器内特定工具，请使用原生终端。两种模式分开运行和记录。τ² 每轮启动新的 Agent 进程，持续状态来自可见对话，开销包含各轮启动时间。该方式测量经过接口适配的 Agent。

## 准备与预检

命令示例使用 Bash。先按[选题说明](benchmarks.md)生成 `PACK`，保留 `SOURCE` 原件。每次运行使用新的输出目录。

```bash
uv sync --locked --extra tokenizer
AE=.venv/bin/atlaseval
CFG=configs/benchmark-swe.yaml
"$AE" benchmark run "$PACK" "$SOURCE" "$CFG" --dry-run
```

`--dry-run` 重新验证题库，检查模式兼容性，列出任务、Agent、预算、模型、时限与试次。它不启动程序或检查模型可用性。要锁定预先审批的范围，可以把清单摘要传给 `--manifest-sha256`。执行时才检查对应的本地命令、可选包和沙箱连接。先用少量题校准本地环境。

| 环境变量 | 用途 |
| --- | --- |
| `ATLAS_PYTHON`、`OPEN_SANDBOX_ENDPOINT` | 安装 AtlasRuntime 的 Python、可达的本地 OpenSandbox 服务，如 `127.0.0.1:18090`。若服务启用认证则配置 `OPEN_SANDBOX_API_KEY` |
| `ATLASOS_SANDBOX_IMAGE` | AtlasRuntime 的沙箱镜像，可使用运行时默认值 |
| `HARBOR_BIN` | Harbor 0.28.0 的可执行文件路径，默认从 PATH 查找 `harbor` |
| `ATLAS_EVAL_CLIENT_IMAGE` | 文件任务中预装 Qwen 和 Kimi 的 Docker 镜像，见 [构建脚本](../scripts/build-clients.sh)。不会替换 Terminal-Bench 原生镜像 |
| `SWE_BENCH_PYTHON` | 安装 [SWE-bench](https://github.com/SWE-bench/SWE-bench/tree/02e7a74ffd0b707aab73d203fe87bdc7c76afc8e) 的 Python |
| `TAU2_PYTHON` | 安装 [τ²-Bench](https://github.com/sierra-research/tau2-bench/tree/d92229001ad574251e4696545abcae1e74c3edaf) 的 Python。需完整数据目录，包括上游语言包、策略、工具数据库及评审配置 |
| `DEEPSEEK_API_KEY` | 使用真实 DeepSeek 模型时由网关读取。不要写进 YAML、命令参数或输出目录 |

建议各工具使用独立环境和绝对路径。SWE-bench 和 τ² 的解释器默认采用 AtlasEval 当前解释器，需能在 Python 隔离模式下导入对应包。AtlasEval 的基础安装不会拉取这些可选依赖。

## 示例和付费边界

- [命令行演练](../configs/benchmark-demo.yaml) 使用自写小仓库，不需要外部依赖。执行命令已包含在[首页](../README.md#调度外部任务)。
- [容器验收](../configs/benchmark-controls.yaml) 对[自写加法题](../configs/benchmarks/terminal-bench)运行 Harbor 空操作和参考解，预期分别为 0 和 1。只需 Harbor、Docker 和 Python 基础镜像。
- [真实客户端接线检查](../configs/benchmark-check.yaml) 使用 Atlas PlanDAG、Qwen 和 Kimi，模型响应由本机网关模拟。模拟规划只返回一个无文件访问的节点。该配置会调用 SWE-bench 验证器。用上述自写仓库检查三份空补丁时，预期都为 0。该示例只验证调度与计量。
- [三款 Agent 配置](../configs/benchmark-swe.yaml) 设为 DeepSeek Flash、高强度思考、每次 10 万 token 和 40 次模型请求，整轮预留 10 元。价格与模型由操作者核对。使用前请按[网关说明](guide.md)准备分词器和账户。

```bash
OUT=$(mktemp -d)
SOURCE=configs/benchmarks/terminal-bench
"$AE" benchmark prepare terminal-bench "$SOURCE" --revision demo --fixture --out "$OUT/pack"
"$AE" benchmark run "$OUT/pack" "$SOURCE" configs/benchmark-controls.yaml \
  --allow-command --out "$OUT/run" --require-complete
"$AE" benchmark verify-run "$OUT/pack" "$SOURCE" configs/benchmark-controls.yaml "$OUT/run"
```

仅在信任宿主程序、题库脚本和镜像后添加 `--allow-command`。模型供应商为 `openai` 时还需 `--live`、配置中的密钥、正单价、`run_cost` 和同币种的共享账户。启动时预留整轮上限，所有并发任务共用一份账本。用量无法结算时禁止继续向供应商发起请求，保留账本中的待核对项。命令类 Agent 只允许离线配置。命令在宿主机运行，只限可信程序。普通工作目录没有操作系统级隔离。

单次 Agent 模型请求通过短期凭据进入本机网关，统一模型、思考设置、请求数、token 和费用检查。τ² 的模拟用户和辅助判分使用另一份短期凭据，沿用同样的单次限制，分别记录 Agent 与模拟端用量，合用本轮总金额上限。网关只能计量经过它的请求。第三方自带凭据、绕过网关的流量、镜像拉取、容器与其他基础设施费用不在上限内。不要给受测环境注入其他密钥。仅在受控网络内使用 Docker 可访问的网关地址。

## 原生工作流

### SWE-bench

0.12 支持在 `benchmark prepare swe-bench` 中指定 `--samples 3`。调度器每轮轮换起始 Agent，启动顺序仍受并发影响。每个试次独立判分，多轮时按 `predictions/<Agent>.sample-001.jsonl` 等文件分开交付。多轮解决率按题目与轮次计数，重复不能增加独立问题数。原生聚合报告和单次导入仍要求单轮选题包。用 [reliability](reliability.md) 核对多轮结果，`judge` 可以基于题面和预测补丁做盲评校准。

`--repo-root` 下按 `owner/repo` 放置包含题目对应基础提交的本地 Git 仓库。程序只读取 Git 对象，不拉取或切换分支。每个试次仅获得该提交的文件和公开问题。基础提交需要普通文件，无子模块或链接，最多 20,000 个文件和 128 MiB，AtlasRuntime 本身还可能限制工作区大小或文件类型。命令适配器采用原有的小型文本工作区协议。单份补丁上限 8 MiB。

```bash
"$AE" benchmark run "$PACK" "$SOURCE" configs/benchmark-check.yaml \
  --repo-root "$REPOS" --allow-command --out "$OUT/clients"
```

- `grade_swe: true` 在提交后启动原生 Python harness，每个任务单独生成运行编号，保留上游解决或失败分类。真实问题需要事先准备对应环境镜像和 Docker。空补丁也交给原生程序确认。
- 默认只交付补丁，状态为 `pending_verifier`。非成功试次不会补造空补丁。单轮时可以随后将 `predictions/<Agent>.jsonl` 交给上游，按[外部导入流程](benchmarks.md)读取结果。
- `new_files` 可按题号声明 AtlasRuntime 的新增写入路径。PlanDAG 默认允许现有普通文件。声明应依据公开需求，避免从参考补丁反推范围。仅比较内容，已有文件的可执行位不参与差异。Atlas 丢失原文件时拒绝将其猜成删除操作。

### Terminal-Bench

默认 `terminal_mode: native`。使用 Qwen 或 Kimi 时，删除 SWE-bench 专属的 `grade_swe`，只保留对应的 Agent。若任务自身已安装匹配版本的客户端，可显式设 `terminal_preinstalled: true`。原生容器需要能访问模型网关。保持题目自己的网络限制，选择具备必要连通性的环境。

如需三方比较文件任务，请显式改用 `terminal_mode: workspace`，保留三款 Agent，按需配置 `new_files`，例如 `write-total: [total.txt]`。Harbor 通过宿主端交接文件。受测 Agent 在独立工作区执行。上游验证器始终在题目环境中运行。

### τ²-Bench

使用上游的 `DATA_DIR/tau2/domains/<domain>` 作为 `SOURCE`，指定 `--domain` 和匹配的 split。配置中删除 `grade_swe`、`terminal_mode` 和 `new_files`。可设 `tau_max_steps`，默认 20。将上述命令中的 `--repo-root` 去掉。每个试次从新环境开始，同一轮使用相同的初始种子。

每轮 Agent 读取 `turn.json`，包含政策、可用工具和可见会话。只接受 `action.json` 中一条回复或一个已公布的工具调用，例如 `{"message":"请提供订单号"}` 或 `{"tool":"lookup","arguments":{}}`。调用由原生模拟器执行。独立的评分环境掌握初始状态与验证条件。此版本覆盖单文件文本结果，不支持语音任务。

## 核验与知识复用

```bash
"$AE" benchmark verify-run "$PACK" "$SOURCE" "$CFG" "$RUN" --seal-sha256 "$SAVED_SEAL"
```

- `campaign.json` 包含输入、配置摘要、试次、预留编号与费用估计。`records/` 是逐次记录，可能含原始补丁。`predictions/` 保存 SWE-bench 的预测文件。请按源代码的敏感级别管理它们。
- `report/report.html` 和 `report/report.md` 可离线阅读。模拟模型结果有独立标记。判题未完成时不展示该组对照成绩。工具配置、系统提示、运行时差异仍需人工复核。
- `report/knowledge.jsonl` 只导出可追溯事实，`auto_apply=false`。记录中的 `refs` 对应 `report/trials.jsonl` 与 `records/` 的试次编号。不会改写受测 Agent 或执行优化策略。
- `seal.json` 固定计划、原生结果摘要、试次、预测文件与报告。建议单独保存命令打印的摘要。复核需要相同版本、同一配置和题库原件，无需原生程序或模型密钥。验证器私有日志与对话仅在临时目录使用。复核检查证据与报告的一致性，不会重新运行测试，也不能证明原始结果真实。
- `timeout_seconds` 限制每次 Agent 执行，Terminal-Bench 与 τ² 包含上游程序执行时间。SWE-bench 可通过 `verifier_timeout_seconds` 为判题单设上限。准备工作与清理可能增加总耗时。
- 返回码 0 表示全部判分完成或只剩主动配置的待判补丁。`--require-complete` 要求全部判分。运行失败、预算拒绝、超时、原生错误或要求完整判分而未完成时，写出可用证据并返回 1。参数或核验失败时返回 2。
