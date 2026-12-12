# 从一项改动到一次配对复验

使用 `study` 在实验开始前指定对照、候选和留出题。它和 [LLM 评审](rsi.md) 可以分开使用。人负责选择待检验的改动，评测端只读取明确写入配置的选项，不执行模型建议中的命令。

## 用本地模拟器验收

[study.yaml](../configs/study.yaml) 用同一个 lab 客户端比较不重试和重试一次。开发题覆盖正常调用与工具短时故障，留出题覆盖工作节点超时和模型限流。仅需本机回环端口，无需模型密钥。

```bash
uv run atlaseval run configs/study.yaml
uv run atlaseval study runs/<实验目录>
```

模拟器预期在开发题一胜一平，在留出题两胜。这用来检查统计实现。即使全部达标，建议也仅为复验。

## 设计自己的对照

```yaml
study:
  baseline: once
  candidates: [retry]
  holdout_tasks: [reliability03, reliability04]
```

- 若要对照两个本机提交，可将 Git 提交作为唯一变量，使用[版本实验](verified-evaluation.md)。以下规则适用于选项实验。
- 在同一实验中给每个方案取不同的 `name`。所有组预算相同，每个候选与对照的后端、版本、模式、故障等必须一致，只有一个顶层 `options` 键发生变化。对自定义适配器，显式写出两个选项值，运行者需检查实际语义和服务版本。
- 配置里可以有额外对照组。它们只参与描述性汇总，不能用多个同时改变的设置解释单项改动的效果。
- 将未用于产生或调试建议的题写入 `holdout_tasks`。同一内置问题的普通版和噪声版不能分属两组。程序无法识别改名重录的题或外部数据泄露。公开过的题可以做回归，后续做确认实验应更换留出题。
- `seed` 固定任务和配置的调度顺序，不保证模型输出相同。比较使用同题同轮的结果。单轮小样本适合找回归线索，不能区分随机波动和稳定改善。

## 复核结果

原始实验的输出在 `study/` 下。指定重评目录后，会逐项比对完整判分，输出在该重评目录的 `study/` 下。两者保留各自的报告。

```bash
uv run atlaseval regrade runs/<实验目录>
uv run atlaseval study runs/<实验目录> --regrade runs/<实验目录>/regrades/<重评目录>
```

真实提交只能隔离判题。仅对自己刚生成、确认未改动的可信本地模拟器记录，重评命令可用 `--trust-local` 以匹配其原始校验模式。报告会核对运行清单、矩阵摘要、调度顺序、回执、输入与判题器摘要及提交文件。摘要用于检查记录间的一致性，无法证明整套外部记录的来源。

- `report.html` 可离线筛选题集、组别、判定并展开试次。另有 `report.md` 和 `summary.json`。表中通过数以全部计划试次为分母，未冻结的计划也计入。未知项单列。总费用包含失败开销，如有未知判分或费用缺失则不计算每次通过费用。
- `decisions.jsonl` 每行一项 `atlaseval.rsi.study.v1`，包含改动键、证据摘要、试次配对、分问题差值、回归、排除项和适用时的实际触发记录。下游可用试次 ID 在 `summary.json` 中查到每条原判的规范化 JSON 摘要。
- 以候选通过记 1、失败记 0，减去同题同轮的对照值。先在独立问题内平均所有重复和变体，再对问题等权平均。正、零、负差分别计为胜、平、负。任一成员缺失或未知时整道问题从该对比中排除。遇到未知命令保留报告并返回 2。摘要不一致时中止。分片须先 combine。
- 筛查次序为证据不完整、候选越界写入、干预可观测性、任何一个原本通过的配对变为失败、留出题净胜数。零胜暂不采用，一胜扩大留出集，两胜及以上仍需独立复验。未触发的开关无法据此判断有效性，原始负例仍记录在 `regressions`。规则不做统计显著性判断或自动晋级。下游仍需审查资源代价、安全与复验结果。所有记录都带 `auto_apply=false`。

## AtlasRuntime 规划专项

[planner.yaml](../configs/planner.yaml) 为 5 组 × 5 题 × 1 轮。A01–A03 用于诊断，H01（区间合并）和 H02（按订单最新修订汇总）是这轮新加入的两个问题。Direct 和 Dynamic 作为描述性对照。PlanDAG 的三个版本均使用原生 GraphCodingRun，保持路径授权、限额、验证器和提交检查一致。

| 名称 | 相对 dag 改动 | 观察量 |
| --- | --- | --- |
| dag | 原始规划，无重试 | 结构、冻结、图执行、最终交付 |
| hint | `read_only_hint: true`，仅为规划器补充读写路径约束 | 是否调用带提示的规划器、权限冲突 |
| repair | `planner_repairs: 1`，启用一次原生修复 | 是否进入第二次规划、修复后能否冻结和通过 |

原生重试仅适用于空输出、JSON 语法错误、重复键与结构错误。权限冲突会保留。结构有效不代表可冻结，冻结不代表已执行，图执行成功仍要独立验证交付。方案可能在不同阶段失败，不能用早退带来的较低开销推断效率更高。Dynamic 以实际启动子任务的试次识别委派。

对有效结构，后续记录的 `writer_targets_without_read` 是写节点逐一比较 `paths` 和 `read_paths` 后求和的缺项数。它只比较声明文本，不导出文件名，不推断原生授权结果。旧回执缺失时保持为空。多个原因均可能返回 `GRAPH_PATH_DENIED`，需用新证据区分。

按[接入文档](integration.md)配置本机 OpenSandbox、Docker、AtlasRuntime 和模型环境。以下离线探针使用固定的 AtlasRuntime 版本 `826111cedda50204191948931f4d5b14410a722e`。第一项对三种规划配置分别注入四类解析错误和两类权限错误，验证拒绝与重试次数，第二项用两份只差一项读取授权的静态计划验证 H02 写入目标的约束。均不执行工作节点。

```bash
uv run python scripts/planner_probe.py
PYTHONPATH=src "$ATLAS_PYTHON" scripts/graph_grants_probe.py
```

以下 `--live` 命令产生费用。示例使用 DeepSeek Flash 高强度思考，共享 12 元估算上限。运行前核对计价、剩余预算和本机服务。该上限只管本次运行，独立的评审或其他实验分别记账。

```bash
uv run --extra tokenizer atlaseval fetch-tokenizer
uv run --extra tokenizer atlaseval check-backends configs/planner.yaml --probe-docker
uv run --extra tokenizer atlaseval run configs/planner.yaml --live
uv run atlaseval study runs/<实验目录>
uv run atlaseval review runs/<实验目录>
```

最后一条命令仅导出匿名证据供复核。发送给外部模型需要另行配置和启用。
