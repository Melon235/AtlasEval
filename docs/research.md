# AtlasEval / 开源调研与源码索引

[返回方案](design.md) · [实验协议](protocol.md)　｜　检索日期 2026-12-12

通过 GitHub 搜索 Agent evaluation framework、Agent benchmark、SWE-bench、Terminal-Bench、MCP 和上下文评测等方向，按与软件工程 Agent 的相关性、开放程度、接口可复用性选取代表项目。下文链接固定到本轮查阅的提交。它们有的提供执行框架，有的提供题目和裁判，有的只提供实验方法。选取顺序不代表流行度排名或实测性能。

## 一、怎么组织执行

| 项目与一手依据 | 关键设计 | AtlasEval 的取舍 |
| --- | --- | --- |
| [Harbor 任务结构](https://github.com/harbor-framework/harbor/blob/4969b4058c2219e4cd497b468520abf828cfaffc/docs-mintlify/tasks/overview.mdx) · [Agent 基类](https://github.com/harbor-framework/harbor/blob/4969b4058c2219e4cd497b468520abf828cfaffc/src/harbor/agents/base.py#L670) · [隔离验证](https://github.com/harbor-framework/harbor/blob/4969b4058c2219e4cd497b468520abf828cfaffc/docs-mintlify/tasks/separate-verifier.mdx) | 任务自带环境、说明、参考解和验证脚本。每次尝试称为 Trial，支持将声明的产物交给单独环境评分 | 首选。复用现成 CLI 适配器、任务包、结果与重判能力。显式配置独立验证，防止遗漏配置时使用共享环境 |
| [Inspect AI 的 Task](https://github.com/UKGovernmentBEIS/inspect_ai/blob/41bccc80779ba2d7c9ad32d93f3a02277439989f/src/inspect_ai/_eval/task/task.py#L83) · [Agent Bridge](https://github.com/UKGovernmentBEIS/inspect_ai/blob/41bccc80779ba2d7c9ad32d93f3a02277439989f/docs/agents.qmd) | 将样本、Solver / Agent、Scorer、Sandbox 和重复次数组合为 Python 任务 | 适合以定制逻辑为主的实验。若要做多轮用户模拟可优先试它。使用 CLI 现有适配器的收益让 Harbor 在首轮更合适 |
| [EvalScope 外部 Agent 模式](https://github.com/modelscope/evalscope/blob/7214e2713595caed0a7b2461da24c3ecce29e781/docs/zh/user_guides/agent/bridge.md) | Runner 启动外部 CLI，Bridge 转发模型请求并记录轨迹，支持自定义 Runner | 借鉴模型路由与用量核验，尤其要发现子 Agent 或压缩请求是否绕过计量。不需要同时部署两个评测调度器 |
| [AgentBench](https://github.com/THUDM/AgentBench/blob/d1e4a10db08c87075c78972e48ecc182be03e2d5/README.md) | 将 Agent 客户端、Controller 与不同环境的任务 Worker 分离 | 题目与被测 Agent 分开注册。初期本地进程就能实现这一边界，有并发需求再拆服务 |

## 二、怎么出题和判分

| 项目与一手依据 | 可借鉴的做法 | 迁移到 AtlasEval 时的变化 |
| --- | --- | --- |
| [SWE-bench 评分代码](https://github.com/SWE-bench/SWE-bench/blob/02e7a74ffd0b707aab73d203fe87bdc7c76afc8e/swebench/harness/grading.py#L179) | 分别看本应从失败转为通过的测试（FAIL_TO_PASS）和原本就应保持通过的测试（PASS_TO_PASS） | 增加独立隐藏行为检查和改动范围检查。公开题可作外部校准，自建变体与官方分数分表 |
| [Terminal-Bench](https://github.com/harbor-framework/terminal-bench/blob/71b2c051655e09abb8e88058b4bc05d0431b89ae/README.md) | 真实终端任务，建议先多次运行 Oracle 参考解，检查环境能否稳定判分 | 开发题增加空操作和错误解反例。锁定题目版本，避免滚动数据集带来的漂移 |
| [τ²-bench 判题定义](https://github.com/sierra-research/tau2-bench/blob/d92229001ad574251e4696545abcae1e74c3edaf/docs/evaluation.md) · [统计代码](https://github.com/sierra-research/tau2-bench/blob/d92229001ad574251e4696545abcae1e74c3edaf/src/tau2/metrics/agent_metrics.py#L113) | 在指定的 DB 评分下，参考动作用于构造目标终态，等价操作路径同样有效。用 pass^k 衡量连续可靠性 | 用工作区、模拟服务终态和重复成功率判分。仅对确有顺序要求的动作检查先后关系 |
| [ToolSandbox](https://github.com/apple-aiml-research/ToolSandbox/blob/c8571d7854316d2e1c5f288e59fe1e34e53f6dd1/README.md) · [Milestone 与 Minefield](https://github.com/apple-aiml-research/ToolSandbox/blob/c8571d7854316d2e1c5f288e59fe1e34e53f6dd1/tool_sandbox/common/evaluation.py#L777) | 用状态快照表示必经里程碑和禁止出现的状态，允许多种合法路径 | “审批后才能写”“拒绝后不能写”需要过程证据。最后回滚也不能抹掉已经发生的越界操作 |
| [MCPMark](https://github.com/eval-sys/mcpmark/blob/cd45b7f57923b9b3985467f5139927575f83141c/README.md) | 工具环境版本化、重置任务状态、多次运行与聚合 | 先做可清零的本地文件和模拟服务，写操作由独立服务端记录。不要用真实生产账户做首轮测试 |
| [Toolathlon-Verified](https://github.com/hkust-nlp/Toolathlon/blob/702e7ff5a0c49c341097642e42218431fca19018/README.md) | 把多种工具与长流程组合在一个有可验证结果的任务里 | 第二阶段考虑跨工具修改和交付。先验证各工具的独立重置能力，再引入复杂链路 |

## 三、怎么验证上下文工程

[RULER](https://github.com/NVIDIA/RULER/blob/db43f92ff634bbce1c33d1fb15858aec4bba509a/README.md) 控制输入长度与任务复杂度，[NoLiMa](https://github.com/adobe-research/NoLiMa/blob/cb14780b249fecf2851127b2101a062c1b2c6430/README.md) 刻意减少题面与关键资料的字面重合。两者主要评估模型长上下文能力。Agent 可以自己搜索文件，因此在 AtlasEval 中要分别记录**仓库提供的材料规模、工具实际取回的材料、模型实际收到的输入**，不能把仓库字节数当作模型上下文长度。

例如，给解析器修复任务加入过期的 v1 文档，同时保留注明生效日期的 v2 规范。两版使用相同隐藏验收。第二组再改变术语的字面重合程度。一次只动一个条件，先查验规范仍可唯一判定。三方看完成率变化，Atlas 额外核对交付证据。

## 四、与被测项目逐项对接

| 已从仓库核实 | 影响设计的事实 |
| --- | --- |
| [AtlasRuntime 运行入口](https://github.com/Melon235/AtlasRuntime/blob/826111cedda50204191948931f4d5b14410a722e/docs/runtime-entrypoints.md) · [CLI](https://github.com/Melon235/AtlasRuntime/blob/826111cedda50204191948931f4d5b14410a722e/src/atlasos/app/cli.py#L69) · [Main 源码](https://github.com/Melon235/AtlasRuntime/blob/826111cedda50204191948931f4d5b14410a722e/src/atlasos/app/main_driven.py#L432) | Direct / Dynamic 可走 Main 入口。Main 要求原生历史策略；验证结构化材料选择要选真正经过选择器的入口。Static / Planned Coding 走 Workbench 的 Host 配置，不虚构 `--mode planned_dag` |
| [服务配置](https://github.com/Melon235/AtlasRuntime/blob/826111cedda50204191948931f4d5b14410a722e/src/atlasos/app/service.py#L581) · [DeepSeek 适配器](https://github.com/Melon235/AtlasRuntime/blob/826111cedda50204191948931f4d5b14410a722e/src/atlasos/integrations/deepseek.py#L287) · [工作区](https://github.com/Melon235/AtlasRuntime/blob/826111cedda50204191948931f4d5b14410a722e/src/atlasos/app/workspace.py#L388) · [沙箱导出](https://github.com/Melon235/AtlasRuntime/blob/826111cedda50204191948931f4d5b14410a722e/src/atlasos/app/goal_sandbox.py#L463) | 当前产品 Main 实时路径使用 DeepSeek，模型标签为 `deepseek-chat`。Host 由种子目录派生写权限，独立创建沙箱并导出工作区及补丁。先比文件清单与内容摘要，原始 Git SHA 不能单独证明交给 Agent 的文件一致 |
| [历史证据口径](https://github.com/Melon235/AtlasRuntime/blob/826111cedda50204191948931f4d5b14410a722e/docs/evaluation.md) · [工程案例](https://github.com/Melon235/AtlasRuntime/blob/826111cedda50204191948931f4d5b14410a722e/docs/product/engineering-case-study.md) · [可选依赖](https://github.com/Melon235/AtlasRuntime/blob/826111cedda50204191948931f4d5b14410a722e/pyproject.toml) | WP0 是定向复验，旧批次存在未评分及未启动项目，不能当作新横评基线。历史案例可启发开发题，正式题另留。Inspect AI 是可选评测依赖 |
| [Qwen Code 许可](https://github.com/QwenLM/qwen-code/blob/f197feea1c40acbfe6f4cceb2c209478de707f11/LICENSE) · [官方评测方案](https://github.com/QwenLM/qwen-code/blob/f197feea1c40acbfe6f4cceb2c209478de707f11/docs/evaluation.md) · [Harbor 的 Qwen 实现](https://github.com/harbor-framework/harbor/blob/4969b4058c2219e4cd497b468520abf828cfaffc/src/harbor/agents/installed/qwen_code.py#L751) | 官方按同模型、多个版本和三次重复比较，值得借鉴。Harbor 适配器的默认启动含 `--yolo`。自动批准的运行不能证明 Agent 自身会等待人工授权 |
| [新版 Kimi Code 许可](https://github.com/MoonshotAI/kimi-code/blob/23c7d20173826a4d21b6acbfdc9009143d859ade/LICENSE) · [Harbor 的 Kimi 实现](https://github.com/harbor-framework/harbor/blob/4969b4058c2219e4cd497b468520abf828cfaffc/src/harbor/agents/installed/kimi_code.py) · [旧库归档通知](https://github.com/MoonshotAI/kimi-cli/blob/9ab1286b8fe4e6bcd116949a27ce5e0ac3389c82/README.md) | 新适配器支持兼容端点和流式 JSON，包含 DeepSeek 路由。日志可能没有用量，不能把缺失的花费写成零 |
| [Harbor 适配器名](https://github.com/harbor-framework/harbor/blob/4969b4058c2219e4cd497b468520abf828cfaffc/src/harbor/models/agent/name.py) · [ATIF](https://github.com/harbor-framework/harbor/blob/4969b4058c2219e4cd497b468520abf828cfaffc/docs-mintlify/agents/atif.mdx) · [OpenSandbox](https://github.com/harbor-framework/harbor/blob/4969b4058c2219e4cd497b468520abf828cfaffc/src/harbor/environments/opensandbox.py#L113) · [许可证](https://github.com/harbor-framework/harbor/blob/4969b4058c2219e4cd497b468520abf828cfaffc/LICENSE) | 两个开源 CLI 已有适配器。轨迹可用 ATIF 交换，Atlas 独有证据另存。Harbor 的 OpenSandbox 路径要求预构建镜像。主分支存在相关功能不代表任意发行版均已包含 |

## 五、建议的复用边界

先用锁定版本的外部依赖和独立插件。需要修改上游才考虑维护分支。任务包、镜像、原仓库、数据集和参考解分别核对授权，借鉴方法无需把样本和答案复制进公开仓库。正式运行时锁定可安装的提交、CLI 版本及镜像摘要，另做兼容性验收。本轮只进行了源码与文档核对。
