# P0 实验的执行与复核

[设计提案](p0.md) 与 [注册规格](p0-study.yaml) 保留原始研究约定。可执行配置为 [configs/p0.yaml](../configs/p0.yaml)。每个配置 60 次，只在 hint 和 writer 之间做 45 对新题、15 对开发题的同轮比较。Direct 提供额外参考。

## 私有题集

设定 `ATLAS_EVAL_TASK_ROOT` 指向受信任的本地目录。该目录的每个子目录以任务编号命名，具有和内置题相同的结构。

```text
<task-id>/
  task.yaml
  workspace/
  check.py
```

`task.yaml` 说明公开目标、允许提交的相对路径、难度、题型及检查名。可参阅[内置样例](../src/atlaseval/benchmarks/H01/task.yaml)。仅初始工作区交付给 Agent，判题脚本在隔离容器中独立执行，产生键名与检查名完全匹配的布尔字典 `checks`。内置任务优先。私有目录使用普通文件，不能覆盖内置题，也不支持以 `-noise` 结尾的覆盖层。请在仓库外保存题集、参考实现和原始回执。清单包含提示，匿名评审包与原始运行目录的分享范围不同。

正式复现实验需要原始私有题集的相同摘要。仅有公开仓库时仍可用 `configs/study.yaml` 离线校准流程，或使用 `configs/planner.yaml` 的公开题构建自己的实验。若选择新的私有题目，使用新的实验身份，不能混入同一组历史成绩。

## 运行前

按[接入文档](integration.md)配置好 AtlasRuntime、模型环境、本地 OpenSandbox 与 Docker。模型和沙箱服务的密钥由环境管理。不要在 YAML 中写入凭据。先用四类对照校准每道题，并额外测试预置空文件。以下命令不向外部模型发送请求。首次安装依赖或下载分词器需要网络。

```bash
uv sync --locked --extra tokenizer
uv run --extra tokenizer atlaseval fetch-tokenizer
uv run --extra tokenizer atlaseval plan configs/p0.yaml
uv run --extra tokenizer atlaseval check-backends configs/p0.yaml --probe-docker
uv run python scripts/planner_probe.py
PYTHONPATH=src "$ATLAS_PYTHON" scripts/graph_grants_probe.py
uv run python scripts/freeze_p0.py --runtime /path/to/AtlasRuntime --out /private/path/protocol.json
```

冻结脚本检查两个工作区的 Git 状态、题集和输入摘要，并以独占方式创建登记文件。它不扣费，也不管理其他实验的余额。启动前还需核实可用预算。使用相同代码、检查器和配置完成整个实验，运行结束后再比对登记文件。

### 路径兼容性

Atlas Direct 的文件树导出与 PlanDAG 的补丁封存走不同代码。即使文件在初始工作区出现，导出时仍可能因为路径属于构建或缓存目录而被忽略。独立判题器的参考解校准无法检测传输差异。可在付费前执行 `uv run atlaseval check-backends configs/p0.yaml --probe-exports`，对全部任务按路径做合成检查。若要定位具体路径，可对使用相同任务的本地校准记录运行以下命令。它使用固定版本 AtlasRuntime 的目录处理函数和模拟文件，原始任务内容和模型生成的文件不会被执行。

```bash
"$ATLAS_PYTHON" -I scripts/probe_atlas_exports.py /private/path/calibration-run
```

结果中的 `seed_loss` 表示初始化缺失，`export_loss` 表示导出缺失，`missing_targets` 是导出后找不到的目标。发现差异返回 1。该探针使用路径级模拟，不能推断实际 Agent 在沙箱内完成了何种编辑。若实验已开始，保留原判，在附加分析中单独报告受影响题的敏感性，不应替换正在运行的题。

## 付费执行

配置使用 DeepSeek Flash 高强度思考，单次运行共享 30 元估算上限。确认定价与总预算后再启用。两个并发任务共用一个账本。设置运行费用上限后，引擎不支持跨账本分片。

```bash
uv run --extra tokenizer atlaseval run configs/p0.yaml --out /private/path/results --live
```

`writer_read_hint` 只在 Atlas 的 `planned_dag` 模式有效，缺省关闭。它仅修改规划器提示，不补写声明、不扩大读写权限、不改变重试次数。报告单列提示是否附加、目标数量和缺读数量。旧数据中没有的字段保持为空。

## 离线复核

RUN 指运行目录，REV 指重评命令输出的目录，均为本地路径。重评需要同一私有题库和 Docker，无需再次调用模型。

```bash
uv run atlaseval regrade "$RUN"
uv run atlaseval study "$RUN" --regrade "$REV"
uv run python scripts/confirm_p0.py "$RUN" --regrade "$REV" --lock /private/path/protocol.json
uv run atlaseval review "$RUN"
```

- `REV/study/summary.json`、`report.html` 和 `decisions.jsonl` 包含判分、同题配对与通用回归检查。
- `REV/study/confirmation.json` 记录更严格的 P0 判定、逐项条件、按问题重采样的区间、分组结果和按调用核算的用量。缺失判分不会作为失败填补。登记文件、清单或重评分歧会终止确认。记录不完整时结果为 `incomplete` 并返回 2。其余状态须读取结果字段，退出 0 仅表示完成分析。
- 区间使用每题三轮的平均差值。先按问题编号排序，再按登记种子进行 1,000 次有放回抽样。这样在内存分析和从 JSON 复核时，同一随机序号始终对应同一道题。区间只描述当前题集的波动。
- 原有回归检查逐个核对同题同轮，独立问题的平均改善不能抵消某一配对失败。评审侧只接收允许列表中的匿名计数和标志，不含本地提示摘要。任何结论都需要人工复核。
