# v0.7 · 一次可复核的 Agent 版本对照

希望回答“改动后的 Agent 在相同条件下表现如何”时，使用 `evaluate`。如果只想检查相同配置再次运行是否退步，使用 `compare`。两者都以独立判题为准，并保留原始失败与未知项。

## 五分钟离线验收

从项目根目录运行。第一组使用自带的故障模拟器，无需 Git 外部仓库、Docker 或模型凭据，需能监听回环端口。

```bash
uv sync --locked --extra tokenizer
uv run --no-sync atlaseval evaluate configs/study.yaml
```

第二组使用本机 AtlasRuntime 仓库中的两个历史提交，分别运行确定性 Direct 模式并复判。准备好仓库和兼容的 Python 3.12 依赖环境后指定本机路径。

```bash
export ATLAS_RUNTIME_REPO=/path/to/AtlasRuntime
export ATLAS_PYTHON="$ATLAS_RUNTIME_REPO/.venv/bin/python"
uv run --no-sync atlaseval evaluate configs/git-smoke.yaml --allow-command
```

这组只验证接入。S01 是已知开发题，结果为 `development_only` 时无法推断真实任务上的收益。使用 `--fail-on-regression` 时，发现新增失败或候选越界写入会以 1 退出，证据不全、运行未知或配置错误以 2 退出。可在输出目录查看以下文件。

| 文件 | 用途 |
|---|---|
| `index.html` | 查看版本、按问题等权的分差、新增失败和建议，链接原判、复判、诊断及配对结果 |
| `evaluation.json` | 读取机器可用的判定、版本、留出集分差、回归配对和证据摘要 |
| `manifest.json` | 记录实验配置、计划顺序、评测器和每个 Agent 的身份信息 |
| `seal.json` | 校验原始成绩、清单、预算、事件、轨迹和分析导出的一致性 |
| `regrades/<ID>/study/decisions.jsonl` | 供下游 RSI 复核，始终保留人工批准 |
| `reviews/<ID>/request.json` | 仅导出匿名评审输入。付费评审或导入模型结果后才产生候选建议 |

## 接入本机 Git 版本

[确定性示例](../configs/git-smoke.yaml)和 [PlanDAG 示例](../configs/git-plandag.yaml)分别演示两条路径。也可使用返回 AtlasEval JSON 协议的任意本地 Agent。在现有的自定义数据断言配置中，将 agents 和 study 改为下列结构，替换提交号和题目编号。

```yaml
agents:
  - name: base
    kind: command
    command: ["{python}", "{source}/agent.py"]
    source: {repo_env: MY_AGENT_REPO, commit: "<基线完整提交号>"}
  - name: next
    kind: command
    command: ["{python}", "{source}/agent.py"]
    source: {repo_env: MY_AGENT_REPO, commit: "<候选完整提交号>"}
study:
  baseline: base
  candidates: [next]
  holdout_tasks: [unseen_01, unseen_02]
```

- `MY_AGENT_REPO` 指向含两个提交的可信本地仓库。可用 `git rev-parse HEAD` 获取完整小写十六进制 ID。禁止分支别名、符号链接、子模块和超过 20,000 个文件或 128 MiB 的快照。通过 Git 对象读取，无需切换分支，不纳入工作区未提交改动。每个试次从已解析的提交导出独立副本。
- `command` 可直接执行 `{source}/bin/agent` 或用当前 Python 启动 `{source}/agent.py`。命令工作目录仍为本题工作区。Atlas 使用 `ATLAS_PYTHON`，优先从本次快照的 `src/atlasos` 导入，并检查包的实际位置。
- Git 对照只能变更提交号，禁止同时更换仓库变量、模式、预算或选项。共同使用现有依赖环境，记录解释器和安装包版本摘要。常见依赖锁文件或 requirements.txt 不同会阻止单变量实验。框架不自动安装任意提交声明的依赖。提交中可能包含多处逻辑变化，版本间分差无法直接说明哪个机制生效。
- `--allow-command` 表示信任所选提交及本机执行程序。独立副本防止意外串写，本机程序仍能使用当前用户权限。只执行已审查的代码。外部可执行交付物仍需 Docker 判题。
- 非 Git 接入按可观测信息记录身份。HTTP 只记录端点摘要，无法通过 URL 证明远端实现。配置、环境、回执、原生工具及模型返回标识可能提供不同程度的证据。网关在试次回执中记录系统消息和工具声明组合的摘要，不留原文。不同输入可能自然改变摘要，不将所有动态提示变化都视为协议冲突。

## 共享预算与可选评审

每个实验的 `gateway.run_cost` 仍然有效。设置 `gateway.budget_account` 后，同一台计算机上使用相同数据库目录、相同账户名的所有实验和评审还要遵守共同上限。原有未配置账户的 YAML 保持独立计费。请在所有相关配置中显式指定同一个账户。

```bash
# 仅首次建账。已有历史支出时使用 --spent 金额，将其计入总上限。
uv run --no-sync atlaseval budget atlas-eval --init 90 --currency CNY
uv run --no-sync atlaseval budget atlas-eval
```

默认数据库为 `~/.local/share/atlaseval/budgets.sqlite3`。可设置 `ATLAS_EVAL_BUDGET_DIR` 指定持久化的本地私有目录。请勿删除账本、跨主机共享数据库或在同一预算下随意更换目录。重复初始化、币种和 provider 不一致均会拒绝。离线模拟需单独使用 `--provider offline`。

SQLite 事务在每次运行前预留完整的 run_cost，余额不足时整轮拒绝，不自动缩小预算。按使用量和配置单价结算，释放未用余额。仅覆盖经网关的模型费用，实际费用以服务商为准。发生中断时预留会保留，用量不确定时暂停该账户的新请求。先核对进程已退出和服务商账单，确认实际金额后才能手动结算。

```bash
uv run --no-sync atlaseval budget atlas-eval
uv run --no-sync atlaseval reconcile atlas-eval "$RESERVATION_ID" --charged "$ACTUAL_CHARGE" --confirm-stopped
```

已结算记录不能再次修改。崩溃遗留的预留需要在原主机的 POSIX 系统上核验 PID，进程仍活跃时拒绝释放。没有可信账单时保留预留。

## 真实 PlanDAG 对照

按[接入说明](integration.md)准备环境。确认两个版本、模型计价和预算。预检使用占位凭据，不发起真实评测。

```bash
uv run --no-sync atlaseval check-backends configs/git-plandag.yaml --allow-command
```

以下命令会发生模型费用。示例每版五道已公开题、各两轮，共 20 次，整轮上限 10 元。显式加上 `--reviewer configs/git-reviewer.yaml` 将额外请求一次付费评审，另有 2.20 元预留，与评测共用同一账户。缺失或未知成绩会阻止自动请求评审。评审失败仍保留独立判题和离线评审输入。

```bash
uv run --no-sync atlaseval evaluate configs/git-plandag.yaml --allow-command --live
```

新版 AtlasRuntime 若提供 json_handoff，配对报告会汇总受检、尝试纠正及实际纠正次数。旧版本没有证据时为未知。使用新留出题验证泛化收益，不能把已公开的开发题重新标成留出题。

## 校验和兼容性

```bash
uv run --no-sync atlaseval verify "$RUN" --regrade "$REVISION"
uv run --no-sync atlaseval compare "$BASELINE" "$CANDIDATE" --max-drop 0.02
```

`verify` 核对原始数据和指定复判，省略 `--regrade` 只核对原始数据。摘要可检测局部变化，不能证明整套文件的可信来源。外部记录仍应在隔离环境复判。报告页面和汇总文件可再生成，不充当判分依据。

`compare` 只接受新格式的完整证据。除实验展示名外，实验配置、Agent 身份、输入、判题器、实际回执中的模型标识集合、评测引擎与执行环境记录必须匹配。主动改变版本或参数时改用预声明的配对实验。旧版没有封存摘要的记录仍能查看和诊断，严格比较需重新建立基线。
