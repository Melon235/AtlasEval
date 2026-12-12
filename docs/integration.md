# 接入与扩展

[回到首页](../README.md)

首版为 Python 模块化单体。实验层决定任务矩阵、随机顺序和重复次数。每个 slot 只执行一次，无自动重试。后端接收统一的 Request，返回可核验的工作区和遥测。判题器不使用 Agent 自评或 Harbor reward。各模块通过 [ports.py](../src/atlaseval/ports.py) 的 Backend、Verifier 协议解耦。

## AtlasRuntime 原生后端

在与 AtlasEval 独立的环境安装 [AtlasRuntime](https://github.com/Melon235/AtlasRuntime/tree/826111cedda50204191948931f4d5b14410a722e)。下例在两个项目的父目录开始，使用 POSIX shell。

```bash
git clone https://github.com/Melon235/AtlasRuntime.git
cd AtlasRuntime
git checkout 826111cedda50204191948931f4d5b14410a722e
uv sync --locked --extra app --extra mcp --extra dev
export ATLAS_BIN="$PWD/.venv/bin/atlas"
cd ../AtlasEval
uv run atlaseval run configs/atlas-smoke.yaml --fail-on-failure
uv run atlaseval inspect-atlas ../AtlasRuntime/src/atlasos/app/static/observability-cases.json
```

该提交的 dev extra 包含 AnyCode 持久化后端。缺失依赖时可能出现 CLI 状态为 COMPLETED 但文件未写出的情况。S01 对实际文件内容及模式约定逐项检查。仅此脚本化用例采用 `--provider deterministic --no-sandbox`，仅使用临时目录，不接触用户代码。确定性请求的 Token 为脚本记录值。

真实运行沿用 Atlas 自身的 Host、授权工作区、预检和沙箱。另行在 AtlasRuntime 环境安装 `--extra sandbox` 并按其文档配置 OpenSandbox。后端收集 `goal-app-*/workspace` 的导出内容，不读未变动的 Host 种子目录作为答案。每个临时运行结束后只保留文件和有限的指标投影，原始聊天及私有账本不进入实验目录。

`inspect-atlas` 也可读取本地 Main 的 `session.json`。对于 Observability 的公开归档，按案例统计五阶段 yes、no、unknown 以及历史判定，不能把引用条数当作全部必需材料数。没有引用时计数为零，不代表交付成功率为 100%。归档分析不计入横评。

## Harbor 执行后端

建议在独立的工具环境中运行。需要可用的本地 Docker 引擎、Docker Compose 和可访问的镜像仓库。

```bash
uv tool install 'harbor==0.28.0'
uv run atlaseval run configs/harbor-smoke.yaml
uv run atlaseval check-backends configs/pilot.yaml
```

也可以设置 `HARBOR_BIN` 指向可执行文件绝对路径。每次尝试生成 Harbor 任务包，Dockerfile 只复制公开 seed。Harbor 在容器内运行 `qwen-coder`、`kimi-code` 或 `nop`，导出 `/app`。AtlasEval 对比整棵树，通过另一无网络容器执行判题。主引擎会丢弃临时 Harbor 日志，保留可用的 ATIF 根轨迹工具名和用量，不累计未经确认的子轨迹。外部 CLI 的 `version` 字段会传入 Harbor 的安装参数。首轮试跑模板未固定两个 CLI 的发行版本，正式实验应指定并检查回执。

## 真实模型试跑

只在确认 API 可用性、费用、账号限额和隔离条件后运行。以下命令使用已在私有环境配置的 `DEEPSEEK_API_KEY`。可用 `DEEPSEEK_BASE_URL` 指定兼容服务的纯地址，勿在地址或配置里写入凭据。后端必须能从各自的执行环境访问同一服务。当前适配 Atlas 产品入口的 `deepseek-chat` 别名，别名无法保证底层权重相同。

```bash
uv run atlaseval plan configs/pilot.yaml
uv run atlaseval run configs/pilot.yaml --live
```

模板会计划 **9 次真实尝试**。首版没有统一的账单硬上限，建议先用单题和受限额度专用密钥。不要向执行环境暴露生产数据。外部 Agent 可能自动批准操作并访问网络，不能用其表现推断人工审批能力。默认日志不会写入 API 密钥，但工作区本身由 Agent 生成，分享前仍需检查。配置了相同模型只代表实验意图，报告中的版本、模型回执、耗时与权限差异需单独审阅。

## 新增任务或后端

1. 在 `src/atlaseval/benchmarks/<ID>/` 添加 `task.yaml`、`workspace/`、`check.py`。可选 `noise/` 只能添加新文件，使用 `<ID>-noise` 选择。公开题面和输出限制要一致。
2. 检查器从工作目录读取待验文件，提供与 `checks` 声明完全相同的布尔字典。先用已知正确、错误及空对照校准。检查器中导入或运行候选实现时抛出的异常计功能失败，检查器自身也应有测试覆盖。
3. 扩展 `domain.Agent` 的类型和路由，按协议实现后端，在 `engine.BACKENDS` 注册。新增外部执行路径必须使用 Docker 判题，避免让候选代码在宿主执行。
4. 运行 `uv run pytest` 和离线校准。超出试次工作区限制（1,024 个条目、4 MiB 内容、非普通文件和链接）的交付按非法产物处理。比较相对路径和内容哈希，忽略根目录 .git 和 Python 字节码缓存。暂不比较文件权限。

## 输出与退出码

每次实验记录 `manifest.json`、`inputs/`、`events.jsonl` 和 `trials/<id>/{receipt.json,submission/,grade.json}`。计时从执行适配器调用开始。重评会校验当前题目身份和交付摘要，用当前安装包内的检查器重新判定，逐条记录检查器摘要。哈希用于发现意外变化，不等价于数字签名。

命令正常结束返回 0。允许出现预期的负对照失败。使用 `--fail-on-failure` 后，有失败返回 1。有未知结果或配置错误返回 2。中断后可以对现有目录运行 `report`，缺失项保留为未知。
