# 重复测评、跨版本回归与盲评校准

[返回首页](../README.md) · [外部调度](dispatch.md) · [配对实验](study.md) · [费用账户](verified-evaluation.md)

## 先做离线对照

使用 Python 3.12、uv 和 Bash。从仓库根目录执行以下命令。示例中的任务、参考解和模拟评审都在本机运行。

```bash
uv sync --locked
AE=.venv/bin/atlaseval
OUT=$(mktemp -d)
"$AE" run configs/statistics.yaml --out "$OUT"
RUN=$(echo "$OUT"/statistics-*)
"$AE" reliability "$RUN" --baseline partial --out "$OUT/comparison"
"$AE" reliability "$RUN" --baseline partial --verify "$OUT/comparison"
```

打开 `$OUT/comparison/report.html`。3 组各做 10 个任务、每题 3 轮。A02 的两个变体合并为一个问题，统计样本为 9。参考解在 9 个问题上均胜，双侧符号检验的 p 值为 0.00390625，同时比较两个候选后为 0.0078125。此例只用来核对计算。所有问题的差值完全相同时省略退化的重采样区间。

## 比较两次运行

```bash
"$AE" reliability "$OLD" --baseline atlas --against "$NEW" --candidate atlas \
  --out "$OUT/regression" --fail-on-regression
```

- 同一实验省略 `--against`。有预声明的 study 时默认使用其基线与候选，否则默认第一组对其余组。原生导入的组按标签排序，建议显式给出基线。可重复指定 `--candidate`。执行 `evaluate` 会自动挂接 `reliability/report.html`，摘要保存在 `evaluation.json` 的 `reliability_sha256`。
- 内置实验先核对封存、原判、提交文件和输入。跨运行需匹配任务、判题器、留出集、评测引擎、Python 版本、模型、网关、种子、并发和时限等记录。候选可更换版本或实现。Git 对照显示提交号，其他组显示声明版本或配置摘要。后者无法证明二进制文件完全相同。
- 外部调度先执行 `verify-run` 的全部检查。两次运行共用同一选题包和原件，若配置不同，加 `--against-config` 指定第二份配置。除活动名称与 Agent 列表外，调度配置必须一致。单组预算、故障计划不同或复用同一回执时拒绝对照。未完整记录的主机、沙箱、模型、工具和授权条件仍须人工复核。
- 按同题跨轮均分下降识别退步。使用 `--fail-on-regression` 时，一道题退步或配对不完整即返回 1，报告仍保留。仅要求数据完整时用 `--require-complete`。正常输出返回 0，条件冲突、证据或配置错误返回 2。单次波动会触发筛查，不能据此断定机制退化。
- 保留打印的 `summary_sha256`。使用相同参数，将 `--out DIR` 换成 `--verify DIR --summary-sha256 HASH`，核对原件及重建后的所有输出。验证不重跑 Agent，不能认证第三方提供的数据。

## 分析外部 Benchmark

调度后的 SWE-bench、Terminal-Bench 和 τ² 文本实验使用相同入口。重复数由选题包的 `--samples` 决定。SWE-bench 的多轮实验须使用 [benchmark run](dispatch.md)，单次原生报告无法表示每题的多份预测。

```bash
"$AE" reliability "$CAMPAIGN_RUN" --pack "$PACK" --source "$SOURCE" \
  --config "$CFG" --baseline atlas --candidate qwen --candidate kimi --out "$OUT/agents"
```

也可以直接从原生回执重建。下面的自写 τ² 示例中，beta 比 alpha 高 8.33 个百分点，同时有一道题退步。

```bash
B=configs/benchmarks
"$AE" benchmark prepare tau2-bench "$B/retail" --revision synthetic-1 \
  --domain retail --fixture --samples 3 --out "$OUT/retail"
"$AE" reliability --pack "$OUT/retail" --source "$B/retail" \
  --result "alpha=$B/results/alpha.json" --result "beta=$B/results/beta.json" \
  --labels "$B/retail-labels.json" --baseline alpha --out "$OUT/retail-comparison"
```

内置实验使用任务已有的 difficulty 和 category。外部实验可传入[分层文件](../configs/benchmarks/retail-labels.json)。其中 `manifest_sha256` 必须匹配选题包，`tasks` 使用公开题号，τ² 使用 `case-00001` 等代号。每项可指定 `difficulty`（easy、medium、hard 或 unrated）、`capability` 和 `cluster`。同模板问题应事先标为同一 cluster。未标难度归入 unrated，未标能力时按域或题库分组。标签来自实验设计，避免看过成绩后重新划分难度。

## 统计口径

| 指标 | 解释 |
| --- | --- |
| 判分覆盖率 | 有效判分数除以计划试次。待判、环境异常、原判未知均不自动填 0 |
| 完整问题均分 | 双方所有轮次与变体都有判分才纳入。先平均同题各轮，再等权平均同一问题的各变体，最后问题等权。分层在层内按同一规则计算 |
| 轮间平均差 | 每题两两比较所有轮次的分数，取绝对差的平均值，再按任务平均。二值判分时等于随机抽两轮结果不同的比例 |
| 有波动的题 | 各组自身完整且至少两轮的任务中，出现不同得分的比例。同一题的不同变体分开统计 |
| 曾获满分和始终满分 | 按各组完整任务计数，满分阈值为 1 − 10⁻⁶。分数可为小数，不改变上游指标 |
| 差值与区间 | 候选减基线。以完整问题为单位，固定种子 235，有放回重采样 1000 次，报告均值差的百分位 95% 区间。不同对照的区间未做同时覆盖校正 |
| 显著性 | 双侧精确符号检验，条件于非平局问题数，检验两侧获胜概率是否相等。平局容差 10⁻¹²。对本次全部基线对照使用 Holm 校正，阈值 0.05。无有效检验的候选仍计入对照总数 |

差值区间与符号检验分别描述变化幅度和胜负方向。少于 5 个完整问题、每题不足 2 轮、存在不完整问题、检测到跨问题输入或模板共享、缺少必要条件时，保留描述性结果，省略推断。阈值是报告的最低展示条件，不能保证检验效能。外部回执所含条件有限，题目独立性和公平性仍需审查。同题同轮只作记录对齐，不假定模型随机性共享。分层、留出集和开发集均只作描述，整体检验不能替代独立留出复验。

可读文件为 `report.md` 和 `report.html`。`summary.json` 包含逐题、分层、变体合并、排除原因及推断设置。`knowledge.jsonl` 仅记录可追溯事实，`auto_apply=false`。其中 `refs` 按 `baseline/试次` 和 `candidate/试次` 区分同名试次，对应 `trials.jsonl` 的 `id`，`trial` 保留原编号。

## 盲评模型与确定性验证器的一致性

已有盲评结果时，可另行运行 [校准证据检查](calibration.md) 查看正负样本分母、弃权、材料缺失和同一可见输入对应不同终判的情况。

`review` 读取含原判的脱敏诊断摘要，适合生成待验证建议。`judge` 向评审提供实际题面和允许提交的文本文件，隐藏组名、原判和判题器。SWE-bench 使用公开题面与提交补丁。输入本身可能暴露身份、私有代码或敏感字段，**外发前必须检查内容**。外部终端和对话实验没有保留完整可盲评的交付物。

```bash
"$AE" judge "$RUN" --out "$OUT/blind"
.venv/bin/python scripts/mock_blind_judge.py "$OUT/blind/request.json" "$OUT/votes.json"
"$AE" judge "$RUN" --response "$OUT/votes.json" --out "$OUT/calibration"
"$AE" judge "$RUN" --verify "$OUT/calibration"
```

模拟脚本只检查文件存在性和占位代码。也可以用本地模型读取 request.json，使用其中的 system 与 items，保留同一份 `evidence_sha256`，按以下格式导入。每个编号必须恰好出现一次。p_pass 表示通过概率，达到 0.5 时投 pass，低于 0.5 投 fail，弃权为 null。

```json
{
  "evidence_sha256": "<从 request.json 复制完整摘要>",
  "model": "local-judge",
  "judgments": [
    {"id": "J000001", "verdict": "pass", "p_pass": 0.8},
    {"id": "J000002", "verdict": "abstain", "p_pass": null}
  ]
}
```

对 SWE-bench 在每条 judge 命令中把 `"$RUN"` 替换为 `"$CAMPAIGN_RUN" --pack "$PACK" --source "$SOURCE" --campaign "$CFG"`。空补丁显示为空文件集。缺少交付、不可解码或单项题面加内容超过 64 KiB 的样本不提供评审。相同可见输入去重一次，计量按实际请求，指标按各自原始试次统计。

可选的付费路径使用已配置的[评审模型](../configs/git-reviewer.yaml)。核对内容、价格、账户和上限后，显式执行下列命令才会发起单次请求。共享账户必须已存在，源实验绑定账户时需匹配账户和币种。超过 512 KiB 的请求请使用离线导入。失败时先检查 `budget.json`，命令不会自动重试。

```bash
"$AE" judge "$RUN" --live --allow-content --config configs/git-reviewer.yaml --out "$OUT/paid-judge"
```

校准报告包含混淆矩阵、误放率、误拒率、Cohen’s κ、Brier 分数和十个等宽概率档的加权绝对校准误差 ECE。Brier 与 ECE 越小越好。所有指标以确定性原判为参照。覆盖率以原判已知的试次为分母，一致率等指标只计算已知且有明确投票的交集。零分母记为空，`decisions.jsonl` 保留每条判断的本地映射。评审模型无权改变成绩或执行修复。
