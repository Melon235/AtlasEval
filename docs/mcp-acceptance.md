# 远程 MCP 验收

这套测试回答三个问题。Agent 能否从另一网络地址发现并调用工具，写入是否遵守宿主审批，远程返回的数据能否完整到达下游节点。AtlasEval 负责搭建服务、注入故障、获取独立回执和重算成绩。AtlasRuntime 负责真实的 MCP 会话、AnyCode 执行、审批和上下文交付。

公开服务只用于一次匿名文档查询。完整验收使用自建的合成服务，其中有写入、请求取消和服务进程重启。不要在生产地址上做这组故障实验。

## 快速运行

从 AtlasEval 仓库根目录开始。两个仓库使用 Python 3.12。Runtime 版本应含 `atlasos.planning.remote` 和 `atlasos.tools.remote_scope`。需要本地 Linux Docker Engine、Compose v2、Git 和 uv。当前脚本使用非 root 的工作区所有者和相同 UID/GID 的容器用户，要求本地 Docker 套接字、可用的 `172.29.244.0/24` 网段及可访问绑定挂载的 Docker 配置。

```bash
R=../AtlasRuntime
(cd "$R" && uv sync --locked --python 3.12 --extra app --extra mcp --extra dev)
uv sync --locked --python 3.12 --extra mcp-verify
docker pull python:3.12
"$R/.venv/bin/python" scripts/mcp/run_lab.py "$R" mcp-results --simulate-provider --repeat 3
.venv/bin/atlaseval mcp aggregate mcp-results
```

准备好依赖和含 Git 的本地 Python 3.12 镜像后即可断网。可用 `--base 本地镜像名` 选择已准备好的镜像。脚本读取 Runtime 锁文件，按安装记录校验每个分发包的文件摘要，离线构建镜像。宿主只读挂载两个项目的源码。服务和客户端分别拿到临时证书或信任根、独立权限目录和本轮专用令牌。服务端签名私钥只放入服务端。没有发布主机端口，也没有挂载 Docker 套接字。每轮结束后自动清理本轮容器、内部网络和临时密钥，保留镜像与脱敏结果。

| 运行方式 | 实际工作 | 是否产生模型费用 |
| --- | --- | --- |
| 默认 | 脚本适配器读取真实工具返回和汇总提示 | 否 |
| `--simulate-provider` | 真实 DeepSeek 适配器和 OpenAI 兼容 SDK 经宿主计量器处理 8 份本地合成响应，验证工具回合、思考参数与用量回执 | 否 |
| `--deepseek` | 使用已有共享账本与真实 DeepSeek Flash 服务，开启高强度思考，只允许一轮 | 是，先预留 5 元 |

每次使用新的输出目录。单轮支持 `--samples 100` 至 `150`，`--concurrency 2` 至 `10`。离线可选 `--repeat 1` 至 `10`。默认 100 次正常调用、峰值 5 路、1 轮。脚本按顺序重建每轮实验，多个并行脚本会争用同一网段。

## 验收口径

| 阶段 | 观察与判分 |
| --- | --- |
| P0 | TLS 证书和 Bearer 认证，独立客户端，初始化与发现，六个授权工具及签名契约摘要，发现阶段零业务调用，显式连接关闭。 |
| P1 | `ping` 返回服务端随机标识，`calculator` 得到 42，`search_docs` 返回指定版本。客户端结果与服务端记录逐项对应。 |
| P2 | 无效测试令牌、不受信任的 CA、未授权地址、工具契约变化、未授权身份和错误参数均按策略处理。核对批准、拒绝、审批期间授权变化和重复提交决定的实际结果。 |
| P3 | 正常负载按请求 ID 核对，至少 99% 正确且峰值符合配置。工具报错、在途取消、超时、提交后断线分别判分。服务重启后重新发现并调用，健康会话在取证时只剩当前取证连接。 |
| P4 | Main 查询，规划器提交三节点计划。文档与计算节点各自只获一个工具。无工具的汇总节点依赖两份必填 JSON 交付。校验三条引用的身份、数量、摘要和遗漏数。缺字段和未获准工具两组反例要求消费者请求数、工具派发数均为零。 |
| P5 | 三次服务端签名回执、客户端事件和写入结果一致。业务请求 ID 全覆盖且每个只出现一次，所有收到的结果都要与签名摘要相符。离线重算并核对 HTML、成绩、证据文件和封存清单。 |

服务每次查询产生新标识。即使模型猜到了 42 或版本字符串，也必须带回正确的标识才能得分。汇总结果先与新的签名快照核对，通过后由专用测试审核器调用 Workbench 的真实审阅、审批和恢复接口。它验证了审批流程，不能代表人工判断是否合理。

P4 的 Main 和两个读取节点各自使用宿主固定的读取契约。请使用提供 `atlasos.planning.read_contract` 和 `atlasos.planning.read_receipts` 的 Runtime 版本。宿主在交付时比对本次回执，评分器仍独立核对原始签名、参数与次数。公开文档任务可将 `reference.citation_contract()` 传给 `PlanningRun(read_contract=...)`。Microsoft Learn 的引用只能来自本次检索的 `results[].contentUrl`，最终回复保留单个 `url` 键。公网检查的 `citation_count` 统计可引用的 Azure Functions 文档链接，去重后至少需要一条。仅在正文中出现的链接不计入。

两个仓库并列放置时，在 AtlasEval 目录运行以下离线测试。测试只替换最后的 HTTP 传输，使用真实的 MCP SDK、AnyCode 和计划执行器。

```bash
PYTHONPATH=src:../AtlasRuntime/src ../AtlasRuntime/.venv/bin/python -m pytest tests/test_mcp_read_evidence.py
```

一轮有三条预期写入。第一条是正常审批，第二条在 SQLite 提交后、HTTP 回包前中断服务进程，第三条保存经过核对的汇总。第二条的客户端账本应保留 `UNCERTAIN`，对账必须发现恰好一次提交，无重复派发。服务签名可确认专用服务的实际记录，不会改写 Runtime 的历史状态。

默认 100 次负载的一轮共有 113 次业务派发。它们包括三次基本查询，一次正常写入，三次受控工具故障，100 次并发计算，一次提交后断线写入，一次恢复探测，三次 Agent 查询和一次汇总写入。取证请求另计。P50、P95、P99 使用客户端派发至收到响应的毫秒数，按最近秩计算，只纳入正常负载。峰值为客户端同时在途的请求数。跨轮直接汇集样本再计算。单机容器结果不能推断跨地域延迟。

## 离线复核与发布门槛

复核只需要 Python 3.12、AtlasEval 和可选依赖 `mcp-verify`。无需 Runtime、Docker、网络、模型或测试服务。安装本地 wheel 时可用 `uv pip install "./atlaseval-0.12.0-py3-none-any.whl[mcp-verify]"`。

每轮输出在 `run-01` 这样的目录。初始公钥与会话在 `identity.json`，原始评分摘要和封存 SHA-256 在 `result.json`。用独立可信渠道记录公钥、封存摘要或整批摘要，防止整个目录被替换。只运行无参数的 `verify` 能验证内部一致性。

```bash
A=.venv/bin/atlaseval
D=mcp-results/run-01
"$A" mcp verify "$D/acceptance" --key "$PUBLIC_KEY" --expected-sha256 "$SEAL"
"$A" mcp aggregate mcp-results --expected-sha256 "$BATCH_DIGEST"
"$A" mcp score "$D/acceptance/client.json" "$D/acceptance/service.json" \
    --key "$PUBLIC_KEY" --out regraded
```

验收和复核命令用 0 表示通过，1 表示有证据但未达标，2 表示输入、完整性、配置或环境阻塞。运行阶段无法完成时，仅保留脱敏 `failure.json`，此时不能计为通过。若用于真实模型验收，将 `--require-live` 添加到带公钥和摘要的 `mcp verify` 命令。脚本或模拟结果即使所有离线检查都通过也会退出 1。

- `acceptance/client.json` 包含初始和汇总写入前的服务端签名快照，客户端事件、受测连接计数、合成返回值、审批结果、节点调用摘要、上下文引用身份和模型模式。排查 P4 时先查看 `agent_evidence.main_issue` 和 `agent_evidence.node_issues`。前者记录 Main 的交付问题，后者按节点列出未完成的原因与交付错误码。早期报告可能没有这两个字段。
- `acceptance/service.json` 是最后的 Ed25519 签名快照。会话相同，三次挑战值必须各不相同。工具输入、写入正文和服务返回均用摘要见证。
- `acceptance/summary.json` 给出分项布尔值和指标，`report.html` 可离线展开。两者由评分器重建，`seal.json` 记录这四个文件的 SHA-256，校验器也会拒绝多余文件和符号链接。
- `build.json` 记录镜像、依赖锁、源码及部署脚本摘要和试次配置。每份客户端证据绑定这一构建摘要。`aggregate.json` 记录各轮封存摘要、请求统计和整批摘要。复核时要求试次完整、会话和签名公钥不重复。

其他 Agent 可按 `atlas-mcp/1` 的客户端数据格式接入 `mcp score`。以一次合成实验的 `client.json` 与 `src/atlaseval/mcp_bench/score.py` 为字段契约，保留请求 ID、工具名、状态、引用和审批语义。P4 要求与当前 Main 和 PlanDAG 一致的可观察信息。没有同等观测能力的 Agent 应报告缺项，不能把缺项填成通过。MCP 服务器只为自己的观测签名。客户端耗时、内部审批、上下文与模型回执依赖可信的执行端，服务签名不等于服务商账单。

## 连接实际公网服务

```bash
R=../AtlasRuntime
PYTHONPATH="$PWD/src" "$R/.venv/bin/python" -m atlaseval mcp reference
```

这条命令只连接 `https://learn.microsoft.com/api/mcp`，固定一个工具的名称、输入契约摘要和一条公开查询 `Azure Functions triggers overview`。报告只保留请求元数据、耗时、响应长度和摘要。若宿主必须通过可信网关访问公网，在上述命令末尾添加 `--managed-proxy`。该模式要求配置无凭据的 `HTTPS_PROXY` 或 `https_proxy`，网关负责最终 DNS 与目的地址。直连仍逐一验证地址并固定 IP。这里没有内网凭据、文件上传、写操作或故障注入。服务端更新工具契约后需重新核对。

## 使用真实 DeepSeek Flash

在 **宿主机** 私有环境中配置 `DEEPSEEK_API_KEY`，复用现有的 `atlas-eval` 共享账本。仅支持官方 HTTPS 地址。不要向容器传入密钥，不要在仓库、聊天或结果目录保存密钥。检查 `configs/p0.yaml` 与服务商最新价格是否一致，若价格改变，先同步调整 `mcp_bench/live.py` 中的计价。当前每百万 Token 输入 2 元、缓存命中 0.04 元、输出 8 元。

```bash
.venv/bin/atlaseval mcp live-check
```

预检只读，不发请求、不创建账户、不预扣费用。已有不确定用量时会返回 `unsettled_prior_usage`，先按[核账指南](recovery.md)用真实账单处理原批次。请勿用预留上限替代实际金额。通过预检并获得费用授权后，再显式执行以下命令。

```bash
../AtlasRuntime/.venv/bin/python scripts/mcp/run_lab.py ../AtlasRuntime mcp-live --deepseek
```

宿主独占模型密钥、预算和 HTTP 计量器。客户端通过私有 Unix 套接字与本轮短期授权调用计量器，测试服务看不到该套接字。模型设置为 `deepseek-flash`、`thinking=enabled`、`reasoning_effort=high`。限制为 20 次模型请求、10 万 Token，单次最大输出 8192，预算预留按整个上下文窗口保守计算。SDK 不自动重试。回执缺失时保留不确定状态并阻止继续计费。交易金额以服务商实际账单为准，测试估算不能替代账单。

## 分布在两台私有主机

若需验证物理主机之间的 DNS、路由和证书链，可以在两台受控机器分别运行服务和客户端。示例使用保留测试域名和私网示例地址，请替换为自有实验服务的内网域名和精确 IPv4。仅开放测试客户端到该端口的访问。服务端需要安装 `atlaseval[mcp]`。客户端需要含 `app` 和 `mcp` 依赖的 Runtime 及本项目源码。

```bash
# 在受信任的部署机创建一次性材料，记录输出公钥
atlaseval mcp init ./case-A --host fixture.atlas.test --address 10.20.30.40 --port 8443

# 服务机只接收 service/，这里的状态目录必须是新的
atlaseval mcp serve ./service --state ./mcp-state --restart-once

# 客户机只接收 client/，下例使用模拟响应，不需要模型密钥
PYTHONPATH="$PWD/src" ../AtlasRuntime/.venv/bin/python -m atlaseval mcp run ./client \
    --out ./mcp-acceptance --simulate-provider
```

通过私密渠道分发两份材料，保持目录权限。证书有效期为两天。若使用 IP 作为服务名，可令 `--host` 与 `--address` 相同。证书必须覆盖该名称或地址。完成后停止服务并销毁部署材料和测试状态。每轮重新生成材料，避免复用已经写入过的服务。
