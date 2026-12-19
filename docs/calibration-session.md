# 分阶段开展真人与模型盲评

[首页](../README.md) · [评分口径与题库格式](calibration.md) · [脚本](../scripts/calibration_session.py)

现在可以只准备材料。脚本不会邀请评审人或自行填写缺席人的投票。24 个内置案例均为合成开发样本，适合检查评审流程。真人和模型两侧可分开启动，最后用同一份材料核对。

## 1　只建立空白批次

在项目根目录使用 Bash 和 Python 3.12 以上版本。首次安装依赖需要本地缓存或网络。

```bash
uv sync --locked --extra review
S="$PWD/runs/review-01"
C=(.venv/bin/python scripts/calibration_session.py)
"${C[@]}" prepare --out "$S"
"${C[@]}" collect "$S" --verify "$S/initial"
```

若已安装 wheel，可以改用 `C=(atlaseval calibration)`。若使用压缩包中已生成的空白批次，把 `S` 指向它并跳过 `prepare`。所有输出目录都须是新目录。

| 文件或目录 | 用法 |
| --- | --- |
| `initial/report.html` | 初始进度为 0/48，无模型票，参考标签为空 |
| `study/preview-content.html` 和 `study/preview-process.html` | 内置案例的练习页面，导出的练习票无法签入正式批次 |
| `study/` | 组织者保管题库、量表、匿名模型包和完整性摘要。不可整包交给评审人 |
| `public/` | 三名评审分别生成的公钥 |
| `ballots/` 和 `arbitrations/` | 只收初评和仲裁的 `*.signed.json`。其他文件会触发校验错误 |

可以使用自己的脱敏数据，创建时同时传入 `--dataset dataset.json --rubric rubric.json`，如有上一版再传 `--previous previous.json`。题库有跨集合近重复、来源冲突或未脱敏等阻断项时，先执行 `calibration dataset` 检查。测试用过的样本应放在开发集。

保存 `prepare` 输出的 `study_sha256` 和 `initial_sha256` 到独立可信位置。可在后续命令加 `--study-sha256` 核对题库、上一版与量表。发生变动请新建批次。未提供外部摘要时只能复核当前文件间的一致性。

## 2　有评审人后再分发

每位参与者在自己的设备上安装带 `review` 依赖的 AtlasEval，独立运行一次。组织者通过可信渠道确认三人身份，各自只交出 `public.json`。私钥 `reviewer.key` 留在持有人本机。

```bash
atlaseval calibration keygen --out "$HOME/atlas-review-key"
```

组织者将三份公钥分别保存为 `$S/public/first.json`、`second.json`、`arbiter.json`。在组织者的终端执行以下命令。

```bash
"${C[@]}" dispatch "$S"
"${C[@]}" dispatch "$S" --verify
```

保存 `panel_sha256`。只交付 `handouts/` 下对应人员和维度的 ZIP。建议完成内容初评后再提供过程包。每份 ZIP 只有本人的 `review.html`、`packet.json` 和操作说明。初评人看不到其他人的票、模型预测、来源和原判。三个不同的公钥仅能证明签名不同，真实身份需要单独核对。

评审人核对本人的材料和摘要，在浏览器独立填写并导出投票。根据包内说明在本机核对 JSON 后签名。下面的 `votes.json` 代表实际下载的文件。不同材料包请用不同的输出文件名。

```bash
atlaseval calibration sign packet.json votes.json \
  --private-key "$HOME/atlas-review-key/reviewer.key" --out content-first.signed.json
```

组织者把初评签名文件放入 `ballots/`，不合并或编辑文件。每人每例包含两项判断，24 例共 48 份双维度初评、96 项判断。随时可用新目录汇总。建议加 `--panel-sha256` 固定登记名单。

```bash
"${C[@]}" collect "$S" --out "$S/round-01"
```

若有分歧，只给仲裁人该轮产生的 `arbiter-content.zip` 或 `arbiter-process.zip`。仲裁人用自己的密钥签名，交回的文件放到 `arbitrations/`。初评有变化会使旧仲裁失效，建议收齐初评再发争议包。不要改写旧票。弃权、缺证和未结分歧都不能当作已确认的二元标签。

## 3　模型评审可独立准备

以下两个预检均不启动模型、不发网络请求、不预留预算。每次只选一个配置。成功预检后独立记录 `plan_sha256`，材料、提示、请求、配置、模型文件变化需重新预检。脚本不会自动切换服务商。

### 本地 llama.cpp

```bash
LOCAL=(--config configs/calibration-local.json --server "$LLAMA_SERVER" --weights "$GGUF")
"${C[@]}" model "$S" "${LOCAL[@]}"
```

提前将 `LLAMA_SERVER` 和 `GGUF` 设为可信本地可执行文件及权重的绝对路径。示例配置核对 Qwen3-4B Q4_K_M 和 llama.cpp b13269 的摘要，改用其他可信构建时请在配置副本里更新名称和摘要。执行环境需支持 Unix 域套接字及本地程序启动，示例用 4 个 CPU 线程、思考预算 384 Token 和总输出上限 768 Token。预检仅核对文件与配置，无法确认实际启动、模型正确性或设备性能。

**仅在决定实测时**，用预检返回的摘要设置 `PLAN`，然后执行下方命令。会启动本地引擎。每项使用独立会话。

```bash
"${C[@]}" model "$S" "${LOCAL[@]}" --plan-sha256 "$PLAN" --execute --out "$S/model-local"
```

### DeepSeek Flash

示例配置使用思考模式和高推理强度。费用按配置报价估算，实际以服务商账单为准。示例 3 元是单批预算配置值，不代表已有付款授权。启用前核对当前模型名、每百万 Token 的输入、命中缓存和输出单价，检查共享账户与实际可用额度。密钥只放入环境变量 `DEEPSEEK_API_KEY`，不要写入配置、命令参数或评审材料。

```bash
REMOTE=(--config configs/calibration-deepseek.json)
"${C[@]}" model "$S" "${REMOTE[@]}"
```

预检出现 `unsettled_prior_usage` 时，先用原始账单核对旧请求，保留历史预留。脚本不会建立新账户、清零或自动核账。预检通过也不保证整批能在预算内完成。每次发送前都通过既有计量网关进行准入。

**以下命令会发送脱敏后的逐项材料并产生费用。** 仅在确认材料允许发送、同意预算且已保存实际预检摘要后执行。将 `PLAN` 和 `CAP_CNY` 设置为该计划摘要及本轮允许的人民币上限，配置中的整批上限不得超过命令行上限。

```bash
"${C[@]}" model "$S" "${REMOTE[@]}" --execute --plan-sha256 "$PLAN" \
  --allow-upload --max-cost-cny "$CAP_CNY" --out "$S/model-deepseek"
```

24 个案例下共计划 48 次推理。内容只发送题面和允许交付件，过程只发送规则和事件，另附对应量表及缺证标记。请求不含评审名单、题目类别、原判、其他材料或人评票。推理过程不落盘。模型简短理由保存在组织者的 `calls.jsonl`，不要公开该目录。

发生中断、响应不完整、用量缺失、模型身份不符或无效证据时停止。已经写出的回执保留在原目录。若有 `incomplete.json`，查看失败阶段、已完成项与费用状态。中断批次不参与汇总，不自动重试。新建目录重跑可能重复计费。

## 4　复核和合并

模型执行完成后，记录 `summary_sha256` 为 `MODEL_SHA`。下面的 `RUN` 指向所选模型输出。复核与合并全程离线，不需要再次推理或访问计费账户。

```bash
RUN="$S/model-local"
"${C[@]}" verify-model "$S" "$RUN" --summary-sha256 "$MODEL_SHA"
MODEL=(--model-run "$RUN" --model-sha256 "$MODEL_SHA")
"${C[@]}" collect "$S" "${MODEL[@]}" --out "$S/combined"
```

没有模型结果时，使用 `MODEL=()`，单独收人评。只有模型结果时，可先查看逐项判断，真人一致率和模型相对真人的误放率、误拒率保留空值。同一批次后续登记公钥不改变模型输入。

保存 `collect` 返回的 `summary_sha256` 为 `REPORT_SHA`。保留原始签名文件和对应的模型目录，即使以后收到新票也可以复核该轮。

```bash
"${C[@]}" collect "$S" "${MODEL[@]}" --verify "$S/combined" --summary-sha256 "$REPORT_SHA"
```

`--require-complete` 只检查双人初评已收齐且没有待仲裁分歧。完整收票仍可能包含弃权和缺证。评审者之间的 Cohen’s κ 只使用双方明确回答的项目。模型误差只对有明确参考标签和明确模型判断的项目计算，零分母为空。摘要校验可以检查证据一致性，无法独立证明真实身份或服务商来源。

| 退出码 | 解释 |
| --- | --- |
| 0 | 命令完成，未要求完整时允许仅输出进度 |
| 1 | 预检存在阻断项，或请求完整收票时仍有待办 |
| 2 | 配置、材料、回执、签名或执行检查失败 |
