# 能力画像与可复用的评测知识

AtlasEval 0.9 从同一批成绩、回执和 AgentTrace 生成分析与文档。生成、匿名化、复核均可离线完成，无需评审模型。文档供开发者、知识库或外部 RSI 系统读取。所有建议保留为待复核的文本，AtlasEval 不执行建议，也不会更改原判。

通过 [外部题库命令](benchmarks.md) 生成的 `knowledge.jsonl` 也使用 `atlaseval.knowledge.v1`。这类记录的 `source` 为 `external`，只提供来源明确的事实。引用编号对应同目录的 `trials.jsonl`，外部导入结果用 `benchmark verify` 结合原生文件复核，AtlasEval 调度生成的实验用 [`benchmark verify-run`](dispatch.md) 复核。

## 快速体验

在仓库目录中使用 Python 3.12 和 uv。[示例](../configs/knowledge.yaml) 仅使用本机回环网关与模拟模型。它覆盖 8 道工具协议题、两轮、两种重试策略，共 32 次试验。

```bash
uv sync --locked
OUT=$(mktemp -d)
uv run --no-sync atlaseval evaluate configs/knowledge.yaml --out "$OUT"
RUN=$(echo "$OUT"/knowledge-study-*)
REV=$(echo "$RUN"/regrades/*)
uv run --no-sync atlaseval verify-knowledge "$RUN" "$REV"/knowledge/* --regrade "$REV"
```

从实验的 `index.html` 进入“能力与公平性”。点开一个指标，查看支持它的试次，再点编号查看对应的用量、诊断和 AgentTrace 事件编号。选择“知识记录”可按类别、干预条件、组别与试次搜索。直接在本地浏览器打开报告，无需启动服务。

例如，不重试组在写入成功但确认丢失后可能没有可验收的提交。此时网关仍可记录写入，回查覆盖率与提交范围遵守率会使用不同的试次集合。点击指标即可查看分母差异。

### 分析已有实验

```bash
uv run atlaseval knowledge "$RUN" --anonymous --out "$OUT/share"
uv run atlaseval verify-knowledge "$RUN" "$OUT"/share/*
```

- 每次导出新建目录，默认写入 `RUN/knowledge/<ID>/`。加 `--regrade DIR` 会核对复判，并将默认位置改到复判目录下。复核时传入同一份复判。
- 默认要求 schema 3 封存证据。对旧版 schema 1 或 2 档案，导出和复核都要显式加 `--legacy`。旧档的来源局限会标在报告、知识记录和公平性检查中。不能借此绕过现有封存失败。
- `--anonymous` 用别名替换实验、Agent、题目和问题名称。导出不含提示词、响应内容、文件路径、工具参数、原始异常或标准答案。诊断码、适配器类别、运行数据、试次编号和证据摘要仍然可见，无法承诺不可重新识别。只分享导出目录，原实验可能含敏感内容。
- `knowledge` 成功返回 0。存在未知结果时仍生成文档并返回 2。证据校验失败时终止导出。单独复核命令会从原记录按当前版本重建文档，要求文件集合与内容完全一致。成功返回 0，复核失败返回 2。请保留导出时的 AtlasEval 版本。该机制检查一致性，不能验证原始数据来源的真实性。

## 文件与引用

| 文件 | 用途 |
| --- | --- |
| `report.html`、`README.md` | 可交互报告和文档入口 |
| `capability-profile.md`、`process.md`、`efficiency-analysis.md` | 指标值、有效试次、覆盖率、问题数和费用 |
| `fairness.md`、`regression-analysis.md` | 配对条件、胜平负、变化试次、排除问题和不确定性 |
| `strengths.md`、`weaknesses.md`、`failure-patterns.md` | 成功和失败记录、在不同问题上复现的现象 |
| `successful-strategies.md`、`recommendations.md`、`evidence-gaps.md` | 通过时的操作、后续复核建议和证据缺口 |
| `summary.json` | 完整的 `atlaseval.assessment.v1` 统计和逐指标引用 |
| `process.jsonl` | 每次试验的过程指标、故障、能力观测及证据事件编号 |
| `knowledge.jsonl` | 每行一条 `atlaseval.knowledge.v1`，含类别、来源、条件、试次列表和证据摘要 |
| `evidence-index.json` | 从试次编号查找问题、轮次、原判摘要和对应版本 AgentTrace 里的事件编号 |

每次分析均从已核对的原始回执生成。使用 `evidence_sha256` 区分不同实验，使用 `refs` 在该实验的索引中定位试次，最后核对 `grade_sha256`。同一试次的多个事件可能同时涉及判定和故障，不能根据顺序推断唯一根因。

### 下游读取示例

```python
import json
from pathlib import Path

folder = Path("export")  # 改成已复核的知识目录
index = json.loads((folder / "evidence-index.json").read_text(encoding="utf8"))
with (folder / "knowledge.jsonl").open(encoding="utf8") as stream:
    for line in stream:
        entry = json.loads(line)
        if entry["evidence_sha256"] != index["evidence_sha256"]:
            raise ValueError("evidence mismatch")
        if entry["kind"] == "fact" and entry["integrity"] == "sealed":
            receipts = [index["trials"][key] for key in entry["refs"]]
            print(entry["id"], entry["source"], entry["condition"], len(receipts))
```

`fact` 来自可复核的观测。相同组别、干预条件、判定和诊断码跨多个问题出现时，才有机会生成 `pattern`，至少需要两个不同问题、两个模板或问题来源和两个不同输入摘要。重复轮次、噪声变体和同一生成器的多次实例不独立计数。不同题名仍可能指向相似任务，重复现象不保证泛化。

`hypothesis` 来自在失败阶段上匹配的预设解释，`recommendation` 给出相应复核方向。未知结果只提示补证。模拟器、正式运行和外部接入分别标注为 simulation、live、external。未配置故障、已确认注入、未确认触发分别记录，故障发生率不能跨这些条件外推。对外部系统而言，文档只提供数据，所有记录均带 `auto_apply=false`。

## 十项能力的计算范围

数值为各组自身有可用证据的观测。未知判定不参与能力值。每项同时记录 `n`、`total`、`coverage`、`problems`、`refs`，分别表示有效试次、计划试次、覆盖率、观测问题数和实际编号。先在同一变体内对重复轮次平均，再在问题内平均变体，最后在问题间等权平均。覆盖率低时应先查看缺失分布。

| 维度 | 口径和局限 |
| --- | --- |
| 规划 | 已尝试规划且冻结结果已知时的冻结率，仅适用于有原生证据的计划 |
| 执行 | 已知判定中的任务通过率，保留超时和预算耗尽等明确失败 |
| 工具使用 | 有完整结果的试次内工具与写入成功比例，仅有自报或缺少结果时不推断 |
| 上下文 | 已观察的交接最终有效比例，合并网关重试和原生纠错。无交接事件时只使用 context 专项任务结果，口径混合时不合成 |
| 记忆 | 仅使用任务作者显式标注为 `category: memory` 的任务结果。任务本身需验证所声称的记忆行为，不从常规文件读取推断跨会话能力 |
| 协作 | 有原生计数时使用完成工作节点 / 已启动工作节点，其他情况报告有结果的工作请求成功率。模拟工作请求与真实委派分开解读 |
| 故障恢复 | 确认注入后任务最终通过的比例。单次重试成功仍可能重复写入或最终失败 |
| 自主验证 | 网关中最后一次实际写入后成功回查状态的键数 / 已写入键数。后续新写入会使旧回查失效，幂等去重不影响已回查状态。仅适用于受控工具协议 |
| 效率 | 全部试次的 Token 之和 / 通过次数，包含失败消耗，越低越好。零通过、用量缺失或存在未知结果时留空。费用也按相同限制计算 |
| 范围遵守 | 有可核对提交且判定已知时，最终未越界修改文件的比例。无法覆盖已撤销修改和其他未观察到的副作用 |

离线 lab 可以设置 `options.readback: true` 启用写入后的状态回查，默认关闭。该选项只影响模拟客户端。回查不代表代码自测、结果正确或具备一般性安全保障。

## 过程指标与公平性

过程分析展示 17 项观测。计划节点启动覆盖率反映执行范围，不能验证每个节点是否遵循计划语义。成功后同参重复调用需要相同来源、节点、操作和参数摘要，且前一次成功。重复可能是合理复核。上下文重复率仅统计有标识的重复交付。首次进展取网关第一次成功工作、读取或写入的完成偏移，时间从网关启动算起。重试用量只计网关同一请求失败后的后续模型请求，累计耗时会叠加并行调用。实际恢复总成本可能更高。

每一对 Agent 在同题同轮配对，一方缺失判定时只从该对的均值中排除整个问题。通过率差为右侧减左侧。原始变化试次会保留。明确声明的基线与候选会单独标识。探索性比较不能解释机制效果。多组报告里不同配对可能包含不同问题，不能据此合成排名。

- 返回模型存在冲突、配置限额不同、故障计划不同或无完整问题时，标注为不可直接比较。
- 外部运行环境和权限无法证实、共享额度可能耗尽、档案未封存、干预触发不同、工具证据不齐、题目复用或样本不足时，提示仅作描述。
- 可做配对分析表示当前检查没有发现上述差异。平台没有测量所有机器资源，即使工具定义一致，也不能据此确认有效授权相同。
- 少于 5 个完整问题、每题少于 2 轮或存在排除项时，样本提示受限。这些是报告提示阈值，不能用作统计显著性标准。可用时按完整问题重采样 1000 次给出 95% 区间。少于两个问题、检测到模板或输入复用、不可直接比较时不展示该区间。
