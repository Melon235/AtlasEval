# AtlasEval

评测软件工程 Agent 交付了什么，核对运行时留下的证据。

AtlasEval 用同一组题面、初始文件和行为测试评估不同执行后端。它还可以单独分析 AtlasRuntime 的委派、上下文交付和工具调用。首版包含三个开发问题、一个干扰变体和一个独立的 Atlas 接口测试。适合接入验证与回归开发，样本规模不足以对产品排名。

[设计草案](docs/design.md) · [框架调研与源码索引](docs/research.md) · [实验协议](docs/protocol.md) · [接入与扩展](docs/integration.md) · [第三方来源](THIRD_PARTY.md)

## 先运行一个无需密钥的实验

在仓库根目录使用 Python 3.12 和 uv。首次安装需要依赖源或本地缓存。下列命令不启动 Docker 或真实模型。

```bash
uv sync --locked
uv run atlaseval plan configs/calibration.yaml
uv run atlaseval run configs/calibration.yaml
```

打开终端打印的 `runs/<实验目录>/report.html`。点开一条试次查看改动文件、失败条件和遥测。报告旁边还有 `report.md`、`summary.json` 与可回溯至每次尝试的单独文件。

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

`--trust-local` 会在本机执行候选代码，仅适用于自己生成且未被修改的离线校准记录。外部 Agent 必须使用 Docker 判题。省略该参数时，重评默认在无网络容器内运行。每次重评写入新的 `regrades/<ID>/`，不会再请求 Agent 或改写原判。

## 实验入口

| 配置 | 用途 | 前置条件 |
| --- | --- | --- |
| [calibration](configs/calibration.yaml) | 校准判题、统计与报告 | 只需 Python 环境 |
| [atlas-smoke](configs/atlas-smoke.yaml) | 实际调用 Atlas CLI 的 Direct 和 Dynamic 两种模式，验证写入与交接 | 已安装 AtlasRuntime，含持久化依赖，使用确定性脚本 |
| [harbor-smoke](configs/harbor-smoke.yaml) | Harbor 空操作与参考解共用 Docker 判题器 | Harbor 0.28.0、Docker，可拉取镜像 |
| [pilot](configs/pilot.yaml) | Atlas Direct、Qwen Code、Kimi Code CLI 各做三题 | 真实模型、Atlas 的 OpenSandbox、Harbor、Docker |
| [ablation](configs/ablation.yaml) | Atlas Direct / Dynamic 配对比较，含过期文档干扰 | 真实模型、Atlas 的 OpenSandbox、Docker |

```bash
uv run atlaseval run configs/atlas-smoke.yaml
uv run atlaseval run configs/harbor-smoke.yaml
uv run atlaseval check-backends configs/pilot.yaml
```

`check-backends` 检查命令是否存在，并用占位密钥调用 Harbor 的 `--dry-run`。它不会验证账号、模型可用性或沙箱服务。真实执行还需要显式 `--live` 和环境变量，可能产生费用，详见[接入说明](docs/integration.md)。

## 如何解读报告

- **功能与合规分开。** 从原始输入重建工作区，只应用允许的候选改动，再运行独立的行为检查。交付物中额外修改受保护文件会导致最终失败。即便 Agent 自报成功，也必须实际提供通过检查的文件。
- **按问题配对。** 每个配置、每个变体都取得 k 个有效观测才纳入该问题。先在变体内统计，再对同一问题的变体等权平均，最后在问题间取平均。pass@1 是单次成功率，pass@k 是至少一次成功的比例，pass^k 是全部 k 次成功的比例。干扰降幅为干净版减干扰版。
- **保留未知。** Agent 超时和已知执行失败计失败。环境、判题器和证据异常记未知，未记录项也计入未知。完整配对之外的排除原因可从试次与事件文件查阅。报告中未知用量和费用不会显示成 0。
- **区分计时范围。** 耗时为执行后端调用的墙钟时间，包含其启动开销，判题时间另计于事件时间戳。Harbor 的 agent 超时由其引擎控制，Atlas CLI 的超时覆盖整个进程。两者的时限和工具权限尚未严格对齐。
- **证据决定结论。** 文件差异只说明最终交付范围。当前不检测已回滚的临时改动，不推断未经记录的上下文送达。公开题目和判题代码用于开发，不能视为未泄露的留出集。

## 开发

```bash
uv run ruff check .
uv run ruff format --check .
uv run pytest -q
uv build
```

代码位于 [src/atlaseval](src/atlaseval)。运行清单、工作区、判分与报告默认保留在本地 `runs/`，可能包含敏感内容。提交或分享前请检查并脱敏。
