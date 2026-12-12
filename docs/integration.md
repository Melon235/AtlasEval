# 接入与扩展

[回到首页](../README.md)

主引擎采用 Python 模块化单体。实验层决定任务矩阵、随机顺序和重复次数。每个 slot 只执行一次，无自动重试。后端接收统一的 Request，返回可核验的工作区和遥测。判题器不使用 Agent 自评或 Harbor reward。各模块通过 [ports.py](../src/atlaseval/ports.py) 的 Backend、Verifier 协议解耦。

## AtlasRuntime 原生后端

在与 AtlasEval 独立的环境安装 [AtlasRuntime](https://github.com/Melon235/AtlasRuntime/tree/826111cedda50204191948931f4d5b14410a722e)。下例在两个项目的父目录开始，使用 POSIX shell。

```bash
git clone https://github.com/Melon235/AtlasRuntime.git
cd AtlasRuntime
git checkout 826111cedda50204191948931f4d5b14410a722e
uv sync --locked --extra app --extra mcp --extra dev --extra sandbox
export ATLAS_BIN="$PWD/.venv/bin/atlas"
export ATLAS_PYTHON="$PWD/.venv/bin/python"
cd ../AtlasEval
uv run atlaseval run configs/atlas-smoke.yaml --fail-on-failure
uv run atlaseval inspect-atlas ../AtlasRuntime/src/atlasos/app/static/observability-cases.json
```

该提交的 dev extra 包含 AnyCode 持久化后端。缺失依赖时可能出现 CLI 状态为 COMPLETED 但文件未写出的情况。S01 对实际文件内容及模式约定逐项检查。仅此脚本化用例采用 `--provider deterministic --no-sandbox`，仅使用临时目录，不接触用户代码。确定性请求的 Token 为脚本记录值。

真实运行沿用 Atlas 自身的 Host、授权工作区、预检和沙箱。计量运行使用同一 AtlasRuntime 环境的 `GoalRunOptions` 和 `run_goal`，显式传递模型、委派额度、沙箱和写入授权。需要 OpenSandbox 服务及其可以使用的 Atlas 镜像。后端收集 `goal-app-*/workspace` 的导出内容，不读未变动的 Host 种子目录作为答案。每个临时运行结束后只保留文件和有限的指标投影，原始聊天及私有账本不进入实验目录。

`inspect-atlas` 也可读取本地 Main 的 `session.json`。对于 Observability 的公开归档，按案例统计五阶段 yes、no、unknown 以及历史判定，不能把引用条数当作全部必需材料数。没有引用时计数为零，不代表交付成功率为 100%。归档分析不计入横评。

## Harbor 执行后端

建议在独立的工具环境中运行。需要可用的本地 Docker 引擎、Docker Compose 和可访问的镜像仓库。

```bash
uv tool install 'harbor==0.28.0'
uv run atlaseval run configs/harbor-smoke.yaml
uv run atlaseval check-backends configs/pilot.yaml
```

也可以设置 `HARBOR_BIN` 指向可执行文件绝对路径。每次尝试生成 Harbor 任务包，Dockerfile 只复制公开 seed。Harbor 在容器内运行 `qwen-coder`、`kimi-code` 或 `nop`，导出 `/app`。AtlasEval 对比整棵树，通过另一无网络容器执行判题。主引擎会丢弃临时 Harbor 日志，保留可用的 ATIF 根轨迹工具名和用量，不累计未经确认的子轨迹。外部 CLI 的 `version` 字段会传入 Harbor 的安装参数。试跑模板固定 Qwen Code 0.29.9 与 Kimi Code 2.10.0，核对实际回执。

## 真实模型试跑

在运行 AtlasEval 的机器上设置 `DEEPSEEK_API_KEY` 和 `OPEN_SANDBOX_ENDPOINT`（`https://host:port` 或 `host:port`）。本地自托管的 OpenSandbox 仅在启用了鉴权时才需要 `OPEN_SANDBOX_API_KEY`。例如，Windows 主机连接本机 WSL2 中使用默认端口的服务时，设置 `OPEN_SANDBOX_ENDPOINT=localhost:8080`。Cloud 中的 localhost 指向 Cloud 实例，运行时请使用该实例上的实际服务端口。可用 `ATLASOS_SANDBOX_IMAGE` 选择带有 Git 和 Python 的沙箱镜像。

DeepSeek 默认使用官方地址，`DEEPSEEK_BASE_URL` 可指向受信任的兼容 HTTPS 服务。Cloud 上应通过私密环境变量提供模型凭据。本地可以把凭据写入仅自己可读的 `.env.local`，再用 `uv run --env-file .env.local` 运行下面的命令。不要把密钥写进实验 YAML、日志或 Git。启动前应核对服务价格和专用账户限额。

Cloud 上的本机验证使用 OpenSandbox Server 1.3.0、Python SDK 1.2.0、`opensandbox/execd:v1.1.0`、`opensandbox/egress:v1.1.7` 与 rootless Docker。控制服务和映射端口绑定回环地址，设置 `docker.publish_host = "127.0.0.1"`、`proxy.resolve_internal = false`、`egress.mode = "dns+nft"`。Atlas 的网络策略为默认拒绝。每条 Atlas 回执会记录网关用量、沙箱网络探测、主机隔离与销毁结果，缺失证据保留为空。运行期间避免把本地沙箱服务发布到公网。

Linux 上若容器不能在线安装客户端，可把 Node 22+ 的 Linux glibc 二进制和 npm 安装目录打包成本地镜像。此过程会下载公开软件包，镜像仅供本机使用。不要把个人 npm 凭据复制进镜像。

```bash
bash scripts/build-clients.sh
export ATLAS_EVAL_CLIENT_IMAGE=atlaseval-clients:0.2
uv run atlaseval plan configs/pilot.yaml
uv run --extra tokenizer atlaseval fetch-tokenizer
uv run --extra tokenizer atlaseval check-backends configs/pilot.yaml --probe-docker --probe-agents
```

请备好判题镜像（见 [grading.py](../src/atlaseval/grading.py) 的 `IMAGE`）。`--probe-docker` 仅使用本地镜像。默认自动选择 Docker 网桥地址或 rootless Docker 主机地址。Docker Desktop 等环境可用 `ATLAS_EVAL_DOCKER_HOST=host.docker.internal` 指定容器能访问的主机。每个试次只在运行期间开放独立端口，使用随机短期令牌。网关使用 HTTP，仅在受控主机网络内运行。

确认范围和预算后，`uv run --extra tokenizer atlaseval run configs/pilot.yaml --live` 会发起 **9 次真实尝试**。不要重复启动，重复执行会新建预算。外部 Agent 可能自动批准操作和访问网络，不能把生产数据交给这些环境。上游价格、网关控制及其限制见[使用指南](guide.md)。

## Planned DAG

执行 `uv run --extra tokenizer atlaseval check-backends configs/thinking.yaml --probe-docker --probe-agents` 做无付费预检。确认凭据、网络和预算后运行 `uv run --extra tokenizer atlaseval run configs/thinking.yaml --live`。配置固定 3 道题、3 个 Agent、每次 600 秒、10 万 Token、40 次请求、单请求最多输出 8192 Token。各次启动独立计费。

适配器使用 [AtlasRuntime 826111c](https://github.com/Melon235/AtlasRuntime/tree/826111cedda50204191948931f4d5b14410a722e) 的 GraphCodingRun。每次对题面公开文件建立干净的 Git 快照。读取权限限定在快照内，写入范围来自题目。由于原生执行器只允许写入已跟踪文件，需要新建的输出仅在临时快照中放置零字节占位文件，记入 `staged_outputs`。导出时从原始输入重建，仅叠加经封存摘要验证的变更。空占位不会自动成为提交。

使用原生 Planner、Validator、Compiler、Scheduler 和单写入节点策略。为兼容 DeepSeek JSON 模式，网关将原生 json_schema 放入系统消息，使用 json_object 响应，继续由 Atlas 校验。规划失败不会切换为 Direct。已冻结的图记录摘要、节点、调度边与波次。成功的图仍需通过独立行为与修改范围检查。切换思考模式、执行模式和输出额度的实验不能单独证明其中某项变化的因果效果。

## 新增任务或后端

1. 在 `src/atlaseval/benchmarks/<ID>/` 添加 `task.yaml`、`workspace/`、`check.py`。可选 `noise/` 只能添加新文件，使用 `<ID>-noise` 选择。公开题面和输出限制要一致。
2. 检查器从工作目录读取待验文件，提供与 `checks` 声明完全相同的布尔字典。先用已知正确、错误及空对照校准。检查器中导入或运行候选实现时抛出的异常计功能失败，检查器自身也应有测试覆盖。
3. 通用接入可直接使用 [casebook 与外部后端](guide.md)，无需修改主引擎。执行候选代码的外部路径必须使用 Docker 判题。
4. 运行 `uv run pytest` 和离线校准。超出试次工作区限制（1,024 个条目、4 MiB 内容、非普通文件和链接）的交付按非法产物处理。比较相对路径和内容哈希，忽略根目录 .git 和 Python 字节码缓存。暂不比较文件权限。

## 输出与退出码

每次实验记录 `manifest.json`、`inputs/`、`events.jsonl` 和 `trials/<id>/{receipt.json,submission/,grade.json}`。计时从执行适配器调用开始。重评会校验当前题目身份和交付摘要，用当前安装包内的检查器重新判定，逐条记录检查器摘要。哈希用于发现意外变化，不等价于数字签名。

命令正常结束返回 0。允许出现预期的负对照失败。使用 `--fail-on-failure` 后，有失败返回 1。有未知结果或配置错误返回 2。中断后可以对现有目录运行 `report`，缺失项保留为未知。
