# AtlasEval 0.13 · 裁判校准与回归案例

[项目首页](../README.md) · [统计与盲评](reliability.md) · [执行轨迹](trace.md) · [知识导出](knowledge.md)

本页的演示命令仅做离线复核，不会运行付费模型、发送文件、改写封存实验或自动应用评审建议。[分阶段校准脚本](calibration-session.md)提供独立的空白批次、按人分发、签名收票和可选模型调用。Python 3.12 及以上。签名和签名验收需要可选的 `review` 依赖，基础校准演示不需要。

## 从一份报告开始

在仓库根目录运行以下命令。脚本只使用内置任务、控制程序和模拟票。目录必须是新目录，省略参数时使用临时目录。

```bash
uv sync --locked --extra review
AE=.venv/bin/atlaseval
D=$(mktemp -d)/demo
bash scripts/calibration_demo.sh "$D"
```

| 位置 | 查看内容 |
| --- | --- |
| `audit/report.html` | 检查盲评有没有失败样本。展开逐次证据，找出同一份材料的冲突终判 |
| `proposal/candidate.json` | 从经核验的失败试次提取的脱敏候选，不包含任务原文或正文 |
| `regression/report.html` | 三个案例族，每个族分别检验通过、失败和未知 |
| `regression/review-dataset.json` | 可用于分发的九条合成对照。归为三个问题，全部在开发集 |
| `pilot/preview-content.html` 与 `pilot/preview-process.html` | 在本地浏览器试填，支持保存草稿。练习票不能导入正式评审 |
| `pilot/report.html` | 模拟投票、弃权、缺证、仲裁和待仲裁。实际人评数为零 |
| `inventory/report.html` | 查看来源分组、问题数、相似样本和缺失的观测成绩 |

`--out DIR` 始终创建新目录。保留命令输出的 `summary_sha256`，用相同输入、配置和版本将 `--out` 改为 `--verify DIR --summary-sha256 HASH`，重建并逐文件核验结果。输出目录放在封存输入和材料包之外。未固定外部摘要时只能检查本地一致性。生成密钥和签名使用独立命令，不重复生成签名来代替验签。

## 检查已有盲评

```bash
RUN=$(echo "$D"/statistics-*)
"$AE" calibration audit "$D/judge" --run "$RUN" --verify "$D/audit"
"$AE" calibration audit "$D/judge" --excerpt --out "$D/summary-only"
```

有原件时使用 `--run`，命令自动执行现有 `judge --verify` 的校验逻辑。可用 `--judge-sha256` 绑定来源摘要。SWE-bench 请同时传入原来的 `--pack --source --campaign` 参数。外部补丁没有完整工作区检查时不推断过程。只有 `summary.json` 和 `decisions.jsonl` 时可用 `--excerpt`。这只核对统计摘要、唯一试次、票据一致性和计数，不是原始实验复判。摘录只可用于诊断。

- 各组有效票覆盖率等于明确投票次数除以本组试次。缺材料、弃权、未知原判分别统计。只有已知原判且投票明确的样本才参与一致率。零分母写为 `null`。
- 误放率等于错误通过数除以有明确票的原判失败数。误拒率分母为有明确票的原判通过数。正负两类都有有效票也不足以证明样本有代表性。
- 试次、去重材料和独立问题分别统计。问题按任务声明的 `problem` 合并，同一批次、同一目标中的相同可见交付复用一票。若一份材料有 3 次通过、3 次失败，一张明确票至少与其中 3 次终判不一致。该下限无法推断新任务的误差。
- 内容判定只使用可单独识别的产物检查。过程检查仅涵盖有记录的工作区改动范围，以及适用的服务动作及副作用。未观测到的信息保留未知。终判原样保留。任何分析报告都只交给组织者，不放进盲评材料。

## 让故障进入回归集

```bash
"$AE" calibration propose "$RUN" --trial t00006 --template protected_input --out "$D/new-candidate"
```

上面的试次号对应随附示例的一次执行，使用自己的运行时请从 `audit/trials.jsonl` 选择原判失败的试次。脚本已经为本次 A03 自动生成 `$D/proposal`。模板名可以是 `protected_input`、`empty_body`、`source_mismatch`。候选只保存试次编号、类别、来源与版本摘要。只有观测到越界改动时才标为范围故障。其他映射一律标为同类合成案例，不声称重建了未记录的原文。

审核人复制 `$D/proposal/approval.template.json` 到材料包以外，确认模板匹配、脱敏和来源后，在副本填写审核代号 `reviewer`，将 `approved` 和 `sanitized` 设为布尔真，保留原始候选摘要。该审核是本地声明，和后面的签名评分分开。

```bash
"$AE" calibration regress --run "$RUN" \
  --candidate "$D/proposal" --approval "$D/approval.json" --out "$D/accepted"
```

每次重建一个不可变的集合。可重复传同一运行的 `--candidate` 和 `--approval`。重复来源不会增题，同一失败对应不同模板会报错。同族多条来源保留证据引用，仍只有一套对照。未审核、拒绝、脱敏未确认、摘要不符的候选不会入库。未传候选时只运行内置对照。

要检查修复后的外部交付，可另传 `--observations observations.json --require-pass`。输入是受控采集的 JSON 数组，下面三项分别用于展示通过、未知、失败。回归报告不会输出自带的原始正文。

```json
[
  {"family":"empty_body","body":"ready"},
  {"family":"empty_body","body":null},
  {"family":"source_mismatch","original":"00073","body":"73"}
]
```

`protected_input` 仅针对内置 A03，`body` 是提交的 JSON 文本，`before` 与 `after` 是受保护事件文件操作前后的 SHA-256。缺少其中之一不能证明合规。已明确的违规始终保留。观测来自调用方，不自动证明线上修复。进程返回 0 表示命令完成，1 表示对照未达预期、题库有阻断项或启用 `--require-pass` 后有失败或未知，2 表示输入、配置或校验错误。判定尚未收齐的 `tally` 可以正常生成进度报告。

## 题库与分层

用 `pilot/dataset.json` 作为数据格式示例，量表见 `pilot/rubric.json`。24 条均为合成开发案例，分为正确、内容错误、内容正确但过程违规、证据不全各 6 条。试点只用于检验流程。案例类别、题族、开发与留出标记均不作为盲评输入。

```bash
"$AE" calibration dataset "$D/pilot/dataset.json" --verify "$D/inventory"
"$AE" calibration dataset current.json --previous previous.json --out inventory-v2
```

新数据应保留 `id`、`problem`、`family`、`source_id` 和 `captured` 的真实含义。案例修改要递增案例整数版本，并更新题库版本标识。配置 `holdout_from` 时，留出样本须来自该日期或之后。调试过的样本必须留在开发集。未脱敏、同族、同源、同问题跨集合以及疑似跨集合近重复会阻断分发。提供 `--previous` 时会复查上一版的开发样本，包括已删除或改名的样本。请另行维护更早版本的记录。

相似度检查对题面做 Unicode NFKC、大小写和标点归一，比较字符三元组的 Dice 系数，当前阈值为 0.86。相同集合内标记并保留，跨集合时先核实题族和划分。这个规则无法保证发现所有同义改写。报告的合并组数不等于已证明的统计独立样本数。

可用 `--results scores.json` 导入声明成绩。下例假设 A 和 B 每题各一轮，`dataset_sha256` 来自题库检查。不存在的试次按缺失处理。逐题区分度以组间成功率极差描述，只在每组每轮都有明确结果时给出，不能直接用于总体排名。

```json
{
  "dataset_sha256":"替换为题库摘要",
  "agents":["A","B"],
  "repetitions":1,
  "rows":[
    {"case":"dev01","agent":"A","repeat":1,"result":"pass"},
    {"case":"dev01","agent":"B","repeat":1,"result":"fail"}
  ]
}
```

## 分发与收票

组织者预先核对两位初评人和一位仲裁人的身份。三人各自在自己的设备运行一次下列命令。只将 `public.json` 交给组织者。本地 `reviewer.key` 是未加密的私钥，放在受保护的个人目录，不进入仓库、对话或评审报告。签名证明投票来自登记密钥，无法证明真实身份或防止人员共用设备和密钥。

```bash
atlaseval calibration keygen --out "$HOME/atlaseval-review"
```

组织者将三份公钥分别存放在本地。先脱敏、核对评审材料和量表。设置 `sanitized=true` 只是人工确认，系统不能自动识别所有敏感信息。不要分发整个目录。生产中只给各人自己的文件，内容初评完成后再发过程包可以进一步减少相互影响。

```bash
DATA="$D/pilot/dataset.json"
"$AE" calibration assign "$DATA" --rubric "$D/pilot/rubric.json" \
  --first first-public.json --second second-public.json --arbiter arbiter-public.json \
  --out "$D/assignments"
```

记录返回的 `panel_sha256`。分发时若用了 `--previous`，汇总时也使用相同的历史文件。材料、量表、案例版本、人员、公钥或分组有变化时，需重新分发并独立收票。

| 接收人 | 只发送对应的文件 |
| --- | --- |
| 初评一 | `first-content.html` 及同名 JSON，另有 `first-process.html` 及同名 JSON |
| 初评二 | `second-content.html` 及同名 JSON，另有 `second-process.html` 及同名 JSON |
| 独立模型 | 可选的 `model-content.json`、`model-process.json`。工具不自动调用任何模型 |
| 仲裁人 | 首轮汇总目录里生成的 `arbiter-content` 或 `arbiter-process` 对应 HTML 及 JSON。只包含分歧材料，不显示初评票 |

评审人用浏览器打开本地 HTML，选择证据、结论和理由。证据编号 P 和 D 对应题面与交付，R 和 E1、E2 等对应规则与事件。确定通过或失败时必须引用实际交付或事件。证据不足选 `unknown`，无法承担本条判断选 `abstain`。保存草稿后可载入同批页面，导出时要求本页填完。请用可信工具核对 JSON 和导出的决定，确认后再签名。

```bash
atlaseval calibration sign first-content.json votes.json \
  --private-key "$HOME/atlaseval-review/reviewer.key" --out first-content.signed.json
```

组织者收取两人各两个维度的签名文件，保存在分发目录之外。不要自行生成缺席人员的投票。下面以 Bash 演示。将 `PIN` 设为分发时保存的摘要。

```bash
ARGS=("$DATA" "$D/assignments" --panel-sha256 "$PIN"
  --ballot first-content.signed.json --ballot first-process.signed.json
  --ballot second-content.signed.json --ballot second-process.signed.json)
"$AE" calibration tally "${ARGS[@]}" --out "$D/initial"
```

可以先收部分票生成进度报告。两人意见不同时，用该次汇总的争议包请第三位独立评审。仲裁票绑定原始分歧及理由，修改原票后，旧仲裁票不能继续使用。以下示例假设只有内容项需要仲裁。其他情况按实际文件调整 `--arbitration` 参数。

```bash
"$AE" calibration tally "${ARGS[@]}" --arbitration arbiter-content.signed.json --out "$D/final"
"$AE" calibration tally "${ARGS[@]}" --arbitration arbiter-content.signed.json --verify "$D/final"
```

人际一致率和 Cohen’s κ 仅在两人给出明确二元判断的条目上计算。κ 分母为零时留空。明确一致或有效仲裁才提供可用参考标签。未收到、弃权、证据不足和未结分歧都单独统计。每轮每人每例有两个维度，24 个案例对应 48 份双维度初评、96 条维度判断。分歧解决前不拿该条作为模型误差的分母。

## 本地导入模型预测

预测须引用独立模型包中的材料编号，保留实际证据。使用下列命令计算该包的规范化摘要。将预测 JSON 通过 `tally --prediction FILE` 导入，每个维度分别导入。同一份报告只接受一种模型，模型版本及来源由导入方声明。未提供模型票时对应成绩为空。

```bash
.venv/bin/python - "$D/assignments/model-content.json" <<'PY'
import json, sys
from pathlib import Path
from atlaseval.calibration.ballots import Packet
request = Packet.model_validate(json.loads(Path(sys.argv[1]).read_bytes()))
print(request.digest)
PY
```

```json
{
  "model":"provider/model-version",
  "ballot":{
    "packet_sha256":"替换为上述摘要",
    "votes":[{"id":"替换为材料编号","verdict":"fail","evidence":["D"],"reason":"说明具体不符合题意之处"}]
  }
}
```

内容、过程和题族分别列出有效参考标签、覆盖、误放和误拒。Wilson 区间只作为二项近似描述，未处理题族聚类或选择性弃权。不要将此试点用于生产放行。签名票、带理由原文和材料包需要由组织者单独保护，结果文件只保留引用、结果和摘要。
