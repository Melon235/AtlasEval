# 中断隔离与断点续测

本指南适用于 AtlasEval `run` 创建的完整实验。一个位置由原任务、Agent、重复号和试次 ID 共同确定。续测会在原目录旁生成新的实验，保留原始证据。恢复的最小执行单位是试次，不能从模型输出中间位置继续生成。

## 在本轮内隔离用量缺失

默认遇到用量不明的请求时，网关停止后续模型调用。对配置了 `gateway.run_cost` 的实验，可以在启动时选择隔离模式。

```bash
atlaseval run campaign.yaml --isolate-usage --live --allow-command
```

仅在使用真实模型时传入 `--live`。仅对已经检查的本地代码、命令、端点或插件使用 `--allow-command`。付费请求建议始终配置共享预算账户。

- 提交前，网关在锁内按最大输入窗口与本次输出上限预留费用。在额度足够的情况下才发送。
- 响应不完整或用量缺失时，将本次最大费用保留在总预留内，当前试次记为未知，禁止继续调用模型。独立试次仍按已知支出、在途预留及缺失回执的预留共同判断。等待队列只等待可能释放的在途费用。
- 用量超出预留、关闭网关时还有未完成请求等情形仍会暂停其他试次。整批结束后，任何用量不确定的共享预留都要等待账单核销。隔离选项不能解冻旧账。
- `budget.json` 中的 `isolated_hold` 已包含在 `unsettled` 里。两者都不能当成实际账单。分块响应中途断开时，网关给客户端返回 502 和 `incomplete_provider_response`，不采信残缺响应中的用量。

## 已封存实验

先设置 `RUN` 指向含有 `manifest.json` 和 `seal.json` 的目录。以下两条命令只读预览，不运行 Agent、沙箱或模型，也不创建账本。

```bash
atlaseval resume "$RUN"
atlaseval resume "$RUN" --retry-interrupted
```

| 预览字段 | 判定 | 处理方式 |
| --- | --- | --- |
| keep | 已有通过或失败结论，含超时和预算耗尽 | 始终保留 |
| deferred | 主机确认尚未执行，且没有模型或工具活动 | 默认纳入续测 |
| interrupted | 已启动的基础设施中断，缺少可判定结果 | 仅在显式选择重试时纳入 |
| review | 判题异常、已记录外部副作用或其他无法安全分类的未知项 | 保留并单独复核 |
| selected | 本次会执行的 ID | 保留计划顺序和重复号 |
| blockers | 账本、版本或选择范围阻塞 | 解决后再次检查 |

不自动重发已中断请求。选择 `--retry-interrupted` 前，应检查真实服务和外部写入是否已经发生。网关只能观察受控通道，无法确认所有外部副作用。每轮会完整纳入相应类别，不能只选择对分数有利的位置。

### 有未核销费用时

参阅[共享账本说明](verified-evaluation.md)。核实原进程已经退出，按服务商确认的本批**合计**金额核销。金额包含本批有回执的部分。只有已验证账单才可作为 `ACTUAL_CHARGE`，不能用预留上限、缺失请求估算或账户余额替代。

```bash
atlaseval budget "$ACCOUNT"
atlaseval reconcile "$ACCOUNT" "$RESERVATION_ID" --charged "$ACTUAL_CHARGE" --confirm-stopped
```

续测可用额度为原实验限额扣除历次已结算或已核销金额，再由原共享账本校验。每笔原预留只能产生一个直接后继。运行遇到再次中断时，以上一次新目录为起点继续。没有原账本且用量不明的付费实验不能通过此命令恢复调用。

### 执行与核验

```bash
# 仅补尚未启动的位置
atlaseval resume "$RUN" --execute

# 或者在确认副作用后同时补测已中断的试次
atlaseval resume "$RUN" --execute --retry-interrupted --live --allow-command

# CHILD 指向命令输出的新实验目录
atlaseval verify "$CHILD" --parent "$RUN"
```

两条执行命令按场景择一。执行时仍需原有的模型和命令授权。新目录会锁定任务、输入、原计划、Agent 及源码身份、模型端点、解释器和判题镜像等条件。AtlasEval 引擎变化时，核对版本后可显式加入 `--allow-engine-change`，其他身份校验仍生效。跨引擎结果会在报告标注，避免作为严格的单版本对照。

新实验的 `manifest.json` 记录父清单与封存摘要、代次、补测 ID、复用成绩摘要等。原试次的回执、判分、轨迹和分析按原字节保留，提交文件逐一核验。`verify --parent` 检查关联和补测范围。子实验的 `budget.json` 只记录本轮新增开销，`summary.json` 的预算部分另列历史记账和累计已知费用。续测不对单个 Agent 作跨轮成本排名。仍存在未知项时，执行命令保留退出码 2。

## 进程退出且尚未封存

新版本在启动前记录进程和清单摘要，每个试次分别保存启动标记、已提交回执摘要和已判分摘要。原进程退出后，在原 POSIX 主机执行以下命令。将 `STOPPED` 设为包含 `checkpoint.json` 且缺少 `seal.json` 的目录。

```bash
atlaseval recover "$STOPPED"
atlaseval resume "${STOPPED}-checkpoint"
```

恢复会创建独立的 `-checkpoint` 目录。已判分的结果会被校验并保留，已提交回执但尚未判分的任务按原判题方式补判。只有受信任的本地校准任务需要补判时才使用 `--trust-local`。Docker 判题不会降级。仅有启动标记的试次按已中断处理，其余按未启动处理。恢复本身不会执行 Agent、调用模型或释放费用预留。

进程仍运行、主机不一致、证据损坏或输入被修改时会拒绝恢复。旧版本已经封存的完整实验可直接预览。旧版缺少检查点的未封存目录、分片实验及独立的 `benchmark run` 管线不在本次恢复范围内。
