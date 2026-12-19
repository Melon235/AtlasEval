# AtlasEval

AtlasEval 是面向完整 Agent 的评测框架。提供任务、工作区和受控服务，记录 Agent 的模型调用、工具操作与委派，独立验证最终产物和可观测副作用。可以比较多个 Agent，也可以对同一个 Agent 的版本、并发度和重试策略做回归测试。

**0.15.0** 支持 AtlasRuntime、Qwen Code、Kimi Code、外部命令、HTTP 服务和 Python 插件。Harbor 负责部分 Agent 的执行环境，AtlasEval 负责实验设计、证据、判分和统计。通过 [AtlasEval Studio](docs/studio.md) 可直接在浏览器查看实验、定位失败和离线复评。

[使用指南](docs/guide.md) · [统计、回归与盲评校准](docs/reliability.md) · [外部任务调度](docs/dispatch.md) · [外部题库与成绩核验](docs/benchmarks.md) · [能力画像与评测知识](docs/knowledge.md) · [执行轨迹与故障重放](docs/trace.md) · [配对实验](docs/study.md) · [LLM 评审与下游复用](docs/rsi.md) · [设计草案](docs/design.md) · [框架调研与源码索引](docs/research.md) · [实验协议](docs/protocol.md) · [接入与扩展](docs/integration.md) · [第三方来源](THIRD_PARTY.md)

## 复核裁判与交付证据

准备[真人与模型盲评](docs/calibration-session.md)时，可以先生成空白批次，稍后再登记人员和收票。下面两条命令不会推理、发送材料或生成模拟票。输出目录须是新目录。

```bash
uv sync --locked --extra review
.venv/bin/python scripts/calibration_session.py prepare --out runs/review-01
```

打开 `runs/review-01/initial/report.html` 查看待评状态。模型命令默认只做预检，只有显式传入 `model --execute` 与一致的计划摘要才会请求推理。

[校准、回归案例与双人评审](docs/calibration.md)从相同产物、不同终判的案例开始。运行下面的命令只会使用内置控制程序和合成票。无需模型密钥、Docker 或 AtlasRuntime。

```bash
uv sync --locked
bash scripts/calibration_demo.sh
```

打开输出目录中的 `audit/report.html` 查看盲评证据冲突，`regression/report.html` 核对 9 个回归对照，`pilot/preview-content.html` 试填离线表单。正式评审使用独立密钥和脱敏材料，详见[分发与收票](docs/calibration.md#分发与收票)。评审不会覆盖确定性原判。

## 用网页操作 AtlasEval Studio

在仓库根目录运行以下命令，然后访问 [本机工作区](http://127.0.0.1:8765/)。

```bash
uv sync --locked
.venv/bin/atlaseval studio
```

空工作区会生成 45 条编程校准试次和 40 条合成业务对照，无需模型密钥。可在“实验记录”里切换实验，从失败类型进入试次，或在“评分量表”调整权重、保存复评。

用 `--source` 指定已有的封存结果，用 `--library` 选择可浏览的结果目录。通过“导出”下载可离线查看的 HTML，也可以[从命令行生成独立快照](docs/studio.md#导出与分享)。真实 Agent 实验仍由原有 CLI 执行。

## 评测开放式交付与有状态任务

[合成报销场景](docs/office.md)允许不同的检索路线、说明和金额格式。评分器分别核对交付内容、过程合规和实际台账，再按可换权重的量表评价说明质量。取消后正确停止可以通过处置检查，报销仍记为未完成。

```bash
uv sync --locked
bash scripts/office_demo.sh
```

脚本在本机重建 6 个场景，核对两种工具协议、缺证和故障对照，再用第二版量表复评。打开输出目录中的 `base/report.html` 查看逐项证据，`alternate/report.html` 查看评分变化。全程使用内置控制程序，无需模型、沙箱或人工票。接入自己的客户端可用 [office play](docs/office.md#接入客户端)。

## 判断一次改动是否可靠

`reliability` 从封存实验、外部调度记录或原生结果重建配对比较。它按问题统计，显示跨轮波动、分层覆盖率、回归题、95% 区间和经多重比较校正的符号检验。`evaluate` 首页已包含这份报告。`judge` 可以单独校准盲评模型对独立判分的预测，原判保持不变。

用 Python 3.12 和 uv 在仓库根目录运行离线对照。下列示例只使用内置校准组，90 次执行覆盖 9 个问题。

```bash
uv sync --locked
AE=.venv/bin/atlaseval
OUT=$(mktemp -d)
"$AE" run configs/statistics.yaml --out "$OUT"
RUN=$(echo "$OUT"/statistics-*)
"$AE" reliability "$RUN" --out "$OUT/comparison"
"$AE" reliability "$RUN" --verify "$OUT/comparison"
```

打开 `$OUT/comparison/report.html` 查看结果。[使用指南](docs/reliability.md)提供跨版本检测、外部题库、CI 返回码及盲评校准示例。

## 调度外部任务

`benchmark run` 统一安排 AtlasRuntime、Qwen Code 和 Kimi Code 的任务、模型网关、思考模式、超时与费用上限。SWE-bench 以 Git 补丁交付，Terminal-Bench 可选择原生终端或工作区交接，τ²-Bench 由上游模拟用户和执行业务工具。支持范围和不同执行环境的限制见[调度指南](docs/dispatch.md)。

下面用自写示例验证 Git 工作区隔离、补丁生成和证据复核。只需 Python 3.12、uv 和 Git，检查[两个离线命令](configs/benchmark-demo.yaml)后在仓库根目录使用 Bash 运行。

```bash
uv sync --locked
OUT=$(mktemp -d)
AE=.venv/bin/atlaseval
uv run --no-sync python scripts/prepare_benchmark_demo.py "$OUT/demo"
"$AE" benchmark prepare swe-bench "$OUT/demo/swe.json" --revision demo --fixture --out "$OUT/pack"
ARGS=("$OUT/pack" "$OUT/demo/swe.json" configs/benchmark-demo.yaml)
"$AE" benchmark run "${ARGS[@]}" --dry-run
"$AE" benchmark run "${ARGS[@]}" --repo-root "$OUT/demo/repos" --allow-command --out "$OUT/run"
"$AE" benchmark verify-run "${ARGS[@]}" "$OUT/run"
```

`$OUT/run/predictions` 中一份补丁修改了加法函数，另一份为空。两份都标记为待判。要执行原生验证，请按[上游环境说明](docs/dispatch.md)准备对应的验证器和隔离环境。

## 使用外部题库对照 Agent

`atlaseval benchmark` 支持 **SWE-bench、Terminal-Bench 2.0 和 τ²-Bench 文本任务**。可锁定题目和试次、导出输入、生成原生运行参数，再从上游结果生成同题对照、缺失清单和可复核的知识记录。也可以单独导入上游已经完成的实验。外部成绩与 AtlasEval 独立判分分开保存。

以下示例在 Bash 中使用两组合成结果，每组 2 题、每题 3 次。准备 Python 3.12 和 uv 后在仓库根目录运行。全程无需模型、Docker 或第三方评测程序。

```bash
uv sync --locked
OUT=$(mktemp -d)
B=configs/benchmarks
uv run --no-sync atlaseval benchmark prepare tau2-bench "$B/retail" --domain retail \
  --samples 3 --fixture --revision synthetic-1 --out "$OUT/pack"
INPUTS=("$OUT/pack" "$B/retail" --result "alpha=$B/results/alpha.json" --result "beta=$B/results/beta.json")
uv run --no-sync atlaseval benchmark score "${INPUTS[@]}" --out "$OUT/report" --require-complete
uv run --no-sync atlaseval benchmark verify "${INPUTS[@]}" --report "$OUT/report"
```

打开 `$OUT/report/report.html` 查看平均奖励、`pass^k` 和逐次证据。接入真实题库前请阅读[原生环境、费用边界与指标口径](docs/benchmarks.md)。

## 从一次评测生成可复核的知识文档

AtlasEval 负责评测、诊断和知识导出。开发者、知识库和外部 RSI 系统可以独立读取结果。AtlasEval 不会执行改进建议、修改受评 Agent 或自动决定上线。

`evaluate` 的实验首页包含能力画像、过程指标、公平性检查和知识记录。单独运行 `knowledge` 可以在本地分析已有实验，不调用模型。每条知识均标注适用条件和证据编号，事实、重复现象、假设、复核建议分开保存。缺失证据保留为空。

```bash
uv sync --locked
OUT=$(mktemp -d)
uv run --no-sync atlaseval evaluate configs/knowledge.yaml --out "$OUT"
uv run --no-sync atlaseval knowledge "$OUT"/knowledge-study-* --anonymous --out "$OUT/share"
uv run --no-sync atlaseval verify-knowledge "$OUT"/knowledge-study-* "$OUT"/share/*
```

[离线示例](configs/knowledge.yaml) 的 32 次试验用于验证同一工具协议下的重试与写入回查。匿名知识包内含独立的 `report.html`、12 份 Markdown 文档、过程数据和可追溯的知识记录。详见[指标口径与适用范围](docs/knowledge.md)。

## 一份配置完成双版本对照

[版本对照与共享预算](docs/verified-evaluation.md) 包含可直接运行的示例。使用 `evaluate` 一次完成实验、原始证据核验、独立复判、配对分析、故障诊断和离线评审输入导出。打开输出目录的 `index.html` 查看各组成绩、回归试次和复验建议。机器可读取 `evaluation.json`。

```bash
uv sync --locked --extra tokenizer
uv run --no-sync atlaseval evaluate configs/study.yaml
```

- [Git 双版本离线验收](configs/git-smoke.yaml) 使用本机两个完整提交，各自在独立副本中运行，不切换分支。支持 AtlasRuntime 和遵循 JSON 协议的本地命令。只在信任所选代码时加 `--allow-command`。
- [PlanDAG 版本对照](configs/git-plandag.yaml) 使用高强度思考和显式共享账户。必须指定 `--live` 才会发起付费评测。可选的[评审配置](configs/git-reviewer.yaml)与执行端共用账户。
- `atlaseval verify` 离线核对封存证据。严格的 `compare` 只比较相同配置的完整记录，改动版本或选项时请预先声明配对方案。旧记录仍可以查看和诊断。

## 查看执行链和重放故障

`evaluate` 会把可交互的执行轨迹加入实验首页。也可用 `uv run atlaseval trace "$RUN"` 从完成的实验导出离线 HTML、逐试次 JSONL 和总表。AtlasRuntime、Qwen Code、Kimi Code 和通用适配器共用事件格式。记录会区分网关观测、运行时事件、ATIF 和 Agent 自报，缺失结果保留为未知。

[离线校准实验](configs/trace-study.yaml) 对比两种重试策略，覆盖模型、工具、工作节点、交接和写入故障。以下示例在独立目录复现整个实验，再去掉故障做对照。真实 Agent 的记录可以逐事件回看，`replay` 仅重跑受支持的离线模拟器。详见[故障配置与证据格式](docs/trace.md)。

```bash
OUT=$(mktemp -d)
uv run atlaseval evaluate configs/trace-study.yaml --out "$OUT"
uv run atlaseval replay "$OUT"/trace-study-*
uv run atlaseval replay "$OUT"/trace-study-* --clean
```

## 从失败试次定位故障

对已完成的实验运行 `uv run atlaseval diagnose "$RUN"`。离线报告可按阶段、Agent 和新增失败筛选，点开试次可查看工具结果、恢复状态及同题同轮的基线。Atlas PlanDAG 支持节点级事件，已有记录缺失的信息会保留为空。详见[故障诊断、沙箱对照与文件交付预检](docs/diagnosis.md)。

## PlanDAG 写节点授权复验

[P0 设计提案](docs/p0.md) 说明如何验证 PlanDAG 写节点的读写授权提示，包含 20 道题、3 个组、3 轮的配对方案。[实验规格](docs/p0-study.yaml) 保留原始设计，正式运行使用 [p0.yaml](configs/p0.yaml)。15 道留出题通过本机私有题集加载。详见[执行和复核](docs/p0-run.md)。

## 验证 Agent 的一项改动

可以先用本地故障模拟器验证重试策略。第二条命令中的路径替换为第一条命令输出的实验目录。

```bash
uv run atlaseval run configs/study.yaml
uv run atlaseval study runs/<实验目录>
```

实验前声明对照组、每个候选组唯一改变的选项和留出题。实验后查看 `study/report.html`、`study/summary.json` 和 `study/decisions.jsonl`。后者可供 Agent RSI 读取，包含证据摘要、配对试次、回归与复验建议。详见[配对实验](docs/study.md)。

## 先运行一个无需密钥的实验

在仓库根目录使用 Python 3.12 和 uv。首次安装需要依赖源或本地缓存。下列命令不启动 Docker 或真实模型。

```bash
uv sync --locked
uv run atlaseval catalog
uv run atlaseval run configs/calibration.yaml
uv run atlaseval run configs/reliability.yaml
uv run atlaseval dashboard
```

打开 `runs/index.html` 可切换实验并筛选失败线索。单独查看某组时，打开终端打印的 `runs/<实验目录>/report.html`。点开一条试次查看改动文件、失败条件和遥测。报告旁边还有 `report.md`、`summary.json` 与可回溯至每次尝试的单独文件。

下表是 calibration 的验收标准。

| 校准组 | 预期结果 | 检验意图 |
| --- | --- | --- |
| reference | 12 通过 | 参考实现能同时通过行为测试和范围检查 |
| partial | 12 失败 | 列表特判、只修编码器、为得到正确报告却改写输入，均应失败 |
| noop | 12 失败 | 空操作没有解决任务 |

上面 36 项包含 3 次重复和 4 个任务变体，只有 **3 个独立问题**。这些是预设对照，不是模型成绩。可以用以下命令重建报告或复核自己生成的校准产物。把路径替换为刚才输出的实验目录。

```bash
uv run atlaseval report runs/<实验目录>
uv run atlaseval regrade runs/<实验目录> --trust-local
```

`--trust-local` 会在本机执行候选代码，仅适用于自己生成且未被修改的离线校准记录。外部 Agent 的可执行代码必须使用 Docker 判题。自定义数据断言由评测端读取文件。省略该参数时，重评默认在无网络容器内运行。每次重评写入新的 `regrades/<ID>/`，不会再请求 Agent 或改写原判。

## 实验入口

| 配置 | 用途 | 前置条件 |
| --- | --- | --- |
| [bench](configs/bench.yaml) | 70 个编码、上下文、分片汇总与多步状态题，参考实现与空提交对照 | Python |
| [reliability](configs/reliability.yaml) | 15 道工具题和 15 道故障题，检验重试和重复写入 | 本机回环端口 |
| [curves](configs/curves.yaml) | 4 档 Token 预算与 2 种重试策略，输出归一化 AUC 和 Pareto 前沿 | 本机回环端口 |
| [portable](configs/portable.yaml) | 通过 JSON 协议运行独立程序，使用自定义断言 | 阅读配置后加 `--allow-command` |
| [calibration](configs/calibration.yaml) | 校准判题、统计与报告 | 只需 Python 环境 |
| [atlas-smoke](configs/atlas-smoke.yaml) | 实际调用 Atlas CLI 的 Direct 和 Dynamic 两种模式，验证写入与交接 | 已安装 AtlasRuntime，含持久化依赖，使用确定性脚本 |
| [harbor-smoke](configs/harbor-smoke.yaml) | Harbor 空操作与参考解共用 Docker 判题器 | Harbor 0.28.0、Docker，可拉取镜像 |
| [study](configs/study.yaml) | 本地校准配对统计和回归建议 | 本机回环端口 |
| [planner](configs/planner.yaml) | 高强度思考，Direct、Dynamic 及三种 PlanDAG 配置，每组五题 | AtlasRuntime、本机 OpenSandbox、Docker、真实模型 |
| [thinking](configs/thinking.yaml) | DeepSeek Flash 高强度思考，Atlas Planned DAG、Qwen Code、Kimi Code 各做三题 | AtlasRuntime、本机 OpenSandbox、Docker、Harbor、真实模型 |
| [pilot](configs/pilot.yaml) | Atlas Direct、Qwen Code、Kimi Code CLI 各做三题 | 真实模型、Atlas 的 OpenSandbox、Harbor、Docker |
| [ablation](configs/ablation.yaml) | Atlas Direct / Dynamic 配对比较，含过期文档干扰 | 真实模型、Atlas 的 OpenSandbox、Docker |

```bash
uv run atlaseval run configs/atlas-smoke.yaml
uv run atlaseval run configs/harbor-smoke.yaml
uv run --extra tokenizer atlaseval fetch-tokenizer
uv run --extra tokenizer atlaseval check-backends configs/pilot.yaml --probe-docker
```

`check-backends` 检查命令是否存在，并用占位密钥调用 Harbor 的 `--dry-run`。它不会验证账号、模型可用性或沙箱服务。增加 `--probe-agents` 可在容器中运行两款实际 CLI 连接模拟模型。真实执行还需要显式 `--live` 和环境变量，可能产生费用，详见[接入说明](docs/integration.md)。

推荐使用[思考模式与 Planned DAG](configs/thinking.yaml)。三款 Agent 共执行 9 次，本配置合计上限为 10 元。参见[计划与计量](docs/integration.md#planned-dag)。

早期[非思考模式对照](configs/pilot.yaml) 计划对同一组 3 道开发题执行 9 次尝试，使用 `deepseek-flash`，单次实验总预算为 90 元。每个试次上限 600 秒、40 次请求和 10 万 Token。计费依赖配置价格及供应商回执，运行前请核对[预算规则](docs/guide.md#预算与故障)。原有试跑模板各自计费。需共用总上限时，请为各次运行及评审配置相同的 `gateway.budget_account`。

## 独立判题后的 LLM 评审

`uv run atlaseval review runs/<实验目录>` 离线导出去标识的评审输入。可导入自有模型的判断，或显式指定 `--config configs/reviewer.yaml --live` 付费请求一次评审。评审只能给出带证据编号的候选建议，独立判分保持不变。适合把 `candidates.jsonl` 接入后续的 Agent 优化实验。见[接入指南](docs/rsi.md)。

## 如何解读报告

- **功能与合规分开。** 从原始输入重建工作区，只应用允许的候选改动，再运行独立的行为检查。交付物中额外修改受保护文件会导致最终失败。即便 Agent 自报成功，也必须实际提供通过检查的文件。
- **按问题配对。** 每个配置、每个变体都取得 k 个有效观测才纳入该问题。先在变体内统计，再对同一问题的变体等权平均，最后在问题间取平均。pass@1 是单次成功率，pass@k 是至少一次成功的比例，pass^k 是全部 k 次成功的比例。干扰降幅为干净版减干扰版。
- **保留未知。** Agent 超时和已知执行失败计失败。环境、判题器和证据异常记未知，未记录项也计入未知。完整配对之外的排除原因可从试次与事件文件查阅。报告中未知用量和费用不会显示成 0。
- **区分计时范围。** 耗时为执行后端调用的墙钟时间，包含其启动开销，判题时间另计于事件时间戳。计量试跑的外层时限覆盖启动和执行。不同后端的依赖预装、权限和工作区隔离仍有差异。
- **证据决定结论。** 文件差异只说明最终交付范围。当前不检测已回滚的临时改动，不推断未经记录的上下文送达。公开题目和判题代码用于开发，不能视为未泄露的留出集。

## 开发

```bash
bash scripts/ci.sh
```

代码位于 [src/atlaseval](src/atlaseval)。运行清单、工作区、判分与报告默认保留在本地 `runs/`，可能包含敏感内容。提交或分享前请检查并脱敏。
