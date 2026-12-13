# 外部题库与原生结果

[返回首页](../README.md) · [能力与知识](knowledge.md) · [独立判分协议](protocol.md)

从 0.10 起，AtlasEval 可以把同一份选题交给多个系统，再核对原生结果，适合比较真实任务表现。系统可以是不同 Agent，也可以是同一 Agent 的两个版本。先从[首页的合成示例](../README.md#使用外部题库对照-agent)运行完整流程，或用 `atlaseval benchmark list` 查看协议。

| 题库 | 本地输入 | 执行与验证 | 成绩及匹配依据 |
| --- | --- | --- | --- |
| SWE-bench | 单一 split 的 JSON 数组或 JSONL，每题一行 | 自选 Agent 产出补丁，SWE-bench harness 应用补丁并跑测试 | 按实例 ID 匹配聚合报告，保留固定分母解决率 |
| Terminal-Bench 2.0 | Harbor 单步任务目录或其上级数据集目录 | Harbor 0.28 在容器内执行 Agent 和验证器 | 按原生任务名和任务目录校验值匹配试次，读取标量 reward |
| τ²-Bench | 文本域的 `tasks.json` 和 `split_tasks.json` | τ² 管理用户模拟器、业务环境、工具与判分 | 核对域、场景、初始状态、评价条件和试次，计算平均奖励与 pass^k |

## 执行边界

- `prepare`、`predictions`、`plan`、`score`、`verify` 均在本地读写数据。无需安装上游依赖，不会运行下载的任务、执行 shell 字符串或调用模型。
- `plan` 输出原生参数数组 `argv`，标记 `executed=false`、`budget_enforced=false`。请检查选题、Agent 和隔离条件，在受控环境中使用相应的上游工具。参数可能含空格、方括号和竖线，须逐项传递，勿拼接后交给 shell。可执行文件、模型与容器可用性由上游检查。
- **手动启动的上游程序独立计费**。它们没有接入 AtlasEval 的 `--live` 开关和共享预算。模型 Agent、模拟用户、判题模型和远程容器可能各自产生费用。原生工具需单独限额。版本号和模型配置由操作者声明，导入不会得到官方榜单认证。
- 保留原始题库、原生结果、选题清单和两个校验值。给 Agent 的每次请求只取 `agent-inputs.jsonl` 的对应行和允许的环境。请隔离题库原件、其余题目、清单、验证器、模拟用户状态和日志。即使导出时使用了字段白名单，题面仍可能含不可信内容。
- 从 0.11 起，可用 [`benchmark run`](dispatch.md) 从同一份选题包调度支持的 Agent 和上游验证器，使用统一模型网关与费用上限。保留原生评分语义。内部独立判题继续使用 `evaluate`。

## 1. 锁定选题

以下 Bash 示例在仓库根目录运行，`uv sync --locked` 完成后使用 `.venv/bin/atlaseval`。将路径变量指向自己的副本。

```bash
AE=.venv/bin/atlaseval
OUT=$(mktemp -d)
SWE=/data/swe/lite-test.jsonl
TB=/data/terminal-bench-2
TAU=/data/tau2-bench/data/tau2/domains/retail

"$AE" benchmark prepare swe-bench "$SWE" --revision lite-local --split test \
  --task astropy__astropy-12907 --out "$OUT/swe"
"$AE" benchmark prepare terminal-bench "$TB" --revision 2.0 --samples 2 \
  --task adaptive-rejection-sampler --out "$OUT/tb"
"$AE" benchmark prepare tau2-bench "$TAU" --revision retail-local --domain retail \
  --split test --samples 3 --task 5 --task 9 --out "$OUT/tau"
```

`--revision` 是版本标签，建议使用上游提交号。实际内容另用 SHA-256 标识。多次指定 `--task` 可圈定子集，省略时选择该 split 的全部任务。SWE-bench 的本地文件本身须为单个 split，`--split` 记录声明。Terminal-Bench 只有 `all`，τ² 的 split 由域目录中的文件决定。所有输出目录都要新建。合成数据请显式传 `--fixture`。

`manifest.json` 记录来源、选题、指标、重复次数和输入摘要。其 SHA-256 会随命令打印，建议单独保管。每次计划、导出和导入时均从原件重新构建并核对。SWE-bench 锁定整个输入文件，τ² 锁定两份题库文件以及存在的 `policy.md` 和 `db.json`，Terminal-Bench 锁定每个选中任务的文件名和内容。环境镜像、Git 仓库、外部工具与联网资源需要另行固定。

## 2. 生成上游运行计划

### SWE-bench

原生计划、补丁导出和聚合成绩导入每次只接受一轮。多轮实验使用 [benchmark run](dispatch.md) 分轮交付，见[统计核验](reliability.md)。

读取实例 ID、仓库、完整基础提交、问题描述、版本、参考补丁、测试补丁和两组测试。测试名接受数组或 JSON 编码的数组。Agent 只接收题号、仓库、基础提交和问题描述。运行者在对应提交的隔离副本上生成补丁，避免暴露完整的后续 Git 历史。将每题的 diff 保存为 `<instance_id>.patch`，无改动时保留空文件。禁止多余文件和链接。

```bash
PATCHES=/data/candidate/patches
"$AE" benchmark predictions "$OUT/swe" "$SWE" "$PATCHES" --agent candidate --out "$OUT/export"
"$AE" benchmark plan "$OUT/swe" "$SWE" --agent candidate --run-id candidate-01 \
  --predictions "$OUT/export/predictions.jsonl"
```

原生 harness 需要 Python 包 `swebench`、Docker 和相关镜像。一次运行每实例只接收一份预测。采用标准聚合 JSON（schema 1 或 2），已验证的上游提交写入 `logs/evaluation/<run_id>/results.json`，部分旧版本使用 `logs/run_evaluation/`。导入时解析已解决、未解决、空补丁、错误和未提交集合，同时核对 ID、计数和集合之间的关系。上游只有 ID 时无法凭回执确认原始 commit、补丁作者或模型身份。

### Terminal-Bench 2.0

任务包含 `task.toml`、`instruction.md`、Docker 镜像声明或 `environment/Dockerfile` 以及 `tests/test.sh`。可保留参考解。当前支持无软硬链接和 `.harborignore` 的单步目录。使用 Harbor 0.28 的 dirhash 校验约定。每文件最多 256 MiB，每任务最多 1 GiB。扁平的多任务目录按文件夹短名选题。

```bash
"$AE" benchmark plan "$OUT/tb" "$TB" --agent nop --run-id tb-check
```

在原生 Harbor 参数末尾加 `--dry-run` 可以只验证任务与试次数。实际执行须单独审核镜像、挂载、网络与脚本。要在本机做无模型的容器验收，可用仓库中的自写加法题。下面的两条 `harbor run` 会启动 Docker，首次可能拉取 Python 镜像。

```bash
LOCAL=configs/benchmarks/terminal-bench
"$AE" benchmark prepare terminal-bench "$LOCAL" --fixture --revision synthetic-1 --out "$OUT/local"
for agent in nop oracle; do
  harbor run --path "$LOCAL" --agent "$agent" --env docker --max-retries 0 \
    --n-concurrent 1 --n-samples 1 --jobs-dir "$OUT/jobs" --job-name "$agent"
done
"$AE" benchmark score "$OUT/local" "$LOCAL" --result "nop=$OUT/jobs/nop" \
  --result "oracle=$OUT/jobs/oracle" --out "$OUT/local-report" --require-complete
```

空操作和参考解应分别得到 0 和 1。导入读取 `job/<trial>/result.json`，也接受单个试次的路径。任务校验值、试次 ID、Agent 身份和已记录的控制参数会被检查。多维奖励、禁用验证或追加题面会被拒绝。异常试次保留为未判分。完整 ATIF 和调用用量可用原有的 `inspect-harbor` 单独查看。

### τ²-Bench

```bash
"$AE" benchmark plan "$OUT/tau" "$TAU" --agent llm_agent --run-id tau-check \
  --model provider/agent-model --user-model provider/user-model
```

选择与环境匹配的上游代码及数据版本。计划使用原生 `DATA_DIR/tau2/domains/<domain>` 结构，并显式设置 `TAU2_DATA_DIR`。完整执行还要备好相应工具、数据库和策略。仅导入结果时只需要匹配域名的目录及题库文件。上游模拟器持有场景，Agent 通过环境交互。导出的单行仅含域名和匿名题号。部分原始题号本身包含场景，选题清单和原生计划应留给操作者。

导入单文件文本版 `results.json`，按从 0 开始的 `trial` 核对 `info.num_trials`、任务和模拟 ID。模拟用户配置、业务策略、运行限制或已记录的评分设置不同时暂停对照。使用 `reward_info.reward` 原值，基础设施错误不算有效分数。暂不支持语音、分目录模拟日志或本地化变体的跨版本转换。

## 3. 导入、对照和复核

```bash
ARGS=("$OUT/tau" "$TAU" --result alpha=/data/alpha/results.json --result beta=/data/beta/results.json)
"$AE" benchmark score "${ARGS[@]}" --out "$OUT/report" --require-complete
"$AE" benchmark verify "${ARGS[@]}" --report "$OUT/report"
```

多组结果共用同一个选题包。每个标签限一份原生结果，用稳定的 ASCII 别名，避免把敏感信息写入标签。仅校验题库时使用 `benchmark verify PACK SOURCE`。可向核验命令添加先前独立保存的 `--manifest-sha256` 和 `--scores-sha256`。它们可发现成套替换，无法证明原始记录由谁产生。复核需保留同一 AtlasEval 版本。

| 产物 | 用途 |
| --- | --- |
| `report.html`、`report.md` | 离线查看成绩、覆盖率、差值、每次结果与证据摘要 |
| `scores.json` | 固定口径、有效分母、条件摘要、比较状态与完整性 |
| `trials.jsonl` | 每个计划试次一行，含证据编号、匿名或公开题号、状态、原始有效奖励和来源文件摘要 |
| `knowledge.jsonl` | 兼容 `atlaseval.knowledge.v1` 的事实记录，含条件、摘要和试次引用，`auto_apply=false` |

**指标解释**

- `received` 表示收到的试次数，`scored` 表示有有效分数的试次数，`expected` 是选题数乘重复次数。缺失、无效或环境错误不会通过剔除分母产生完整的对照分。部分结果保留 `observed_mean`。所有分数必须为 0 到 1 之间的有限数。
- SWE-bench 的 `resolved_fraction` 固定使用已解决数除以所选题数。空补丁和一般未解决计 0。上游标为环境故障、执行错误或未提交的项影响固定分母，同时将完整对照分置空。
- Terminal-Bench 保留验证器的平均奖励，τ² 保留部分奖励。例如两次分别得到 1 和 0.5，平均分为 75%，满分率为 50%，两次均满分的比例为 0%。τ² 对每道题计算 `C(满分次数, k) / C(重复次数, k)` 再平均，满分容差为 0.000001。
- 仅在双方全部有效、没有复用相同结果文件且已知环境条件匹配时计算差值。各题先取各自试次均值，再按题配对。按标签排序，右减左。缺少对照信息时须人工核对模型、工具、环境与费用。不会推断同一随机种子或统计显著性。
- `score` 默认允许导出缺失记录，加 `--require-complete` 时先写报告再以 1 退出。格式、选择或核验错误返回 2。重复 ID、越界试次、未知任务和矛盾计数直接报错。所有命令成功返回 0。

## 扩展新基准

在 [external/protocol.py](../src/atlaseval/external/protocol.py) 的 `BenchmarkAdapter` 协议下实现三步。用 `load` 验证并隔离题目与环境，用 `command` 生成参数数组，用 `results` 将原生记录映射为带证据摘要的 `Run` 与 `Observation`。在 [注册表](../src/atlaseval/external/core.py) 显式接入。基准有特殊分母或奖励定义时，补充统计、显示口径与回归用例。来源文件不会动态加载可执行插件。

适配依据包括 [SWE-bench 的聚合报告](https://github.com/SWE-bench/SWE-bench/blob/02e7a74ffd0b707aab73d203fe87bdc7c76afc8e/swebench/harness/reporting.py)、[Terminal-Bench 2.0](https://github.com/harbor-framework/terminal-bench-2/tree/2fd12b88aafdd04a52c298e3940bcb189f9766d6)、[Harbor 任务定义](https://github.com/harbor-framework/harbor/blob/4969b4058c2219e4cd497b468520abf828cfaffc/src/harbor/models/task/task.py)、[dirhash 规则](https://github.com/andhus/dirhash#specification)、[τ² 任务模型](https://github.com/sierra-research/tau2-bench/blob/d92229001ad574251e4696545abcae1e74c3edaf/src/tau2/data_model/tasks.py)和[原生指标](https://github.com/sierra-research/tau2-bench/blob/d92229001ad574251e4696545abcae1e74c3edaf/src/tau2/metrics/agent_metrics.py)。仓库内示例均为自写的合成数据。第三方题库、镜像与执行程序需另行获取并遵守各自的许可。
