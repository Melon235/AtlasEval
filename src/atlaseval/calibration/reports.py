"""Offline, read-only operator views. Never render submission text, notes or secrets."""

from ..external.report import pct
from ..reliability.report import page, table, tiles
from ..storage import fingerprint

VERDICT = {"pass": "通过", "fail": "失败", "unknown": "未知", "abstain": "弃权", None: "无材料"}
NOTICES = {
    "no_voted_negatives": "没有有效负例，误放率不可估计。请补充有交付的错误样本。",
    "no_voted_positives": "没有有效正例，误拒率不可估计。",
    "unknown_reference": "原判未知的试次不参与一致率。",
    "incomplete_coverage": "存在弃权或材料缺失，一致率仅描述有效投票。",
    "conflicting_targets": "同一份可见材料对应不同终判。请检查不可见的状态、过程或检验条件。",
    "excerpt_only": "仅复算统计摘录，缺少完整原件校验。无法确认独立题数和过程证据。",
}


def report(title, subtitle, body, data):
    return page(title, subtitle, body, fingerprint(data), version="0.13")


def audit_page(data, rows):
    origin = {
        "control": "离线对照 · 不代表真实模型表现",
        "execution": "已校验封存和盲评原件",
        "swe_bench": "已校验 SWE-bench 盲评原件",
        "unverified_excerpt": "统计摘录 · 未核验执行记录",
    }[data["source"]]
    stats = data["overall"]
    counts = tiles(
        [
            ("试次", stats["total"]),
            ("独立问题", data["problems"] or "未知"),
            ("不同可见材料", data["visible_items"]),
            ("有效票覆盖", pct(stats["coverage"])),
            ("有票一致率", pct(stats["agreement"])),
            ("冲突涉及试次", data["affected_trials"]),
        ]
    )
    matrix = table(
        ["原判", "试次", "有效票", "弃权", "无材料", "有效票覆盖", "有票材料去重"],
        [
            [
                VERDICT[label],
                s["n"],
                s["voted"],
                s["abstain"],
                s["no_input"],
                pct(s["coverage"]),
                s["distinct_voted"],
            ]
            for label, s in data["by_reference"].items()
        ],
    )
    notices = "".join(f"<p>{NOTICES[code]}</p>" for code in data["warnings"])
    errors = table(
        ["指标", "数量", "有效分母", "比率"],
        [
            ["误放", stats["fp"], stats["tn"] + stats["fp"], pct(stats["false_accept_rate"])],
            ["误拒", stats["fn"], stats["tp"] + stats["fn"], pct(stats["false_reject_rate"])],
        ],
    )
    body = f"""<section><h2>裁判的证据范围</h2>{counts}{notices}
    <p>原判通过与失败都有投票，也不代表样本充分。请另行核对题族和抽样范围。</p></section>
    <section><h2>哪些试次有投票</h2>{matrix}
    <p>每行使用本组试次作分母。不同原判可能共用同一份材料，去重数不能直接相加。</p>{errors}</section>"""
    if data["conflicts"]:
        mixed = table(
            ["材料编号", "通过", "失败", "必然不一致下限"],
            [
                [
                    c["visible_id"],
                    c["counts"]["pass"],
                    c["counts"]["fail"],
                    c["unavoidable_if_voted"],
                ]
                for c in data["conflicts"]
            ],
        )
        body += f"""<section><h2>相同输入，不同终判</h2>{mixed}
        <p>若每组材料只能给一张明确票，至少有 {data["unavoidable_if_all_voted"]} 次与终判不一致。
        这项下限只适用于本次材料和判定目标。先复核证据范围，再分析裁判误差。</p></section>"""

    def trial_table(group):
        return table(
            ["试次", "问题", "材料", "模型票", "交付检查", "过程检查", "越界文件", "终判"],
            [
                [
                    r["trial"],
                    r["problem"] or "—",
                    r["visible_id"] or "—",
                    VERDICT[r["vote"]],
                    VERDICT[r["content"]],
                    VERDICT[r["process"]],
                    r["out_of_scope_files"] if r["out_of_scope_files"] is not None else "—",
                    VERDICT[r["end_to_end"]],
                ]
                for r in group
            ],
        )

    visible = trial_table(r for r in rows if r["conflict"]) if data["conflicts"] else ""
    body += f"""<section><h2>逐次证据</h2>
    <p>交付列仅显示可拆分的产物检查。过程列只覆盖观测到的工作区范围及适用的服务检查。
    缺失项保持未知，终判沿用独立验证器。此页仅供分析人员查看。</p>{visible}
    <details><summary>展开全部 {len(rows)} 个试次</summary>{trial_table(rows)}</details></section>"""
    return report("盲评证据检查", origin, body, data)


def regression_page(summary, controls, actual):
    families = {
        "protected_input": "越界修改",
        "empty_body": "空正文",
        "source_mismatch": "原值不符",
    }
    counts = tiles(
        [
            ("案例族", summary["cases"]),
            ("对照符合预期", f"{summary['matching']}/{len(controls)}"),
            ("审核来源", summary["source_count"]),
            ("重复导入", summary["duplicates"]),
        ]
    )
    rows = table(
        ["案例", "预期", "内容", "范围", "终判", "验收"],
        [
            [
                families[r["family"]],
                VERDICT[r["expected"]],
                VERDICT[r["content"]],
                VERDICT[r["process"]] if r["family"] == "protected_input" else "不适用",
                VERDICT[r["end_to_end"]],
                "一致" if r["matched"] else "不符",
            ]
            for r in controls
        ],
    )
    body = f"""<section><h2>独立控制实验</h2>{counts}<p>对照用于检验判定逻辑。缺少文件快照或原值时保留未知。
    空字符串与未记录正文分开判断。实际交付内容不会出现在本页。</p>{rows}</section>"""
    if actual:
        body += (
            "<section><h2>另行提供的观测</h2><p>依据本地提供的材料判定，未认证来源。</p>"
            + table(
                ["案例", "证据摘要", "终判"],
                [
                    [families[r["family"]], r["evidence_sha256"][:12], VERDICT[r["end_to_end"]]]
                    for r in actual
                ],
            )
            + "</section>"
        )
    return report("回归案例复验", "本地控制程序与合成交付回执", body, summary)


def dataset_page(summary, rates):
    counts = tiles(
        [
            ("案例", summary["cases"]),
            ("问题编号", summary["problems"]),
            ("题族", summary["families"]),
            ("按来源和相似度合并", summary["distinct_problem_clusters"]),
            ("疑似重复对", summary["near_duplicate_pairs"]),
            ("阻断项", len(summary["blockers"])),
        ]
    )
    groups = table(
        ["口径", "分组", "数量"],
        [
            [label, k, v]
            for key, label in [
                ("splits", "用途"),
                ("categories", "类别"),
                ("difficulty", "设计难度"),
            ]
            for k, v in sorted(summary[key].items())
        ],
    )
    body = f"""<section><h2>题库与来源</h2>{counts}<p>相同问题或来源、相似题面按连通分组合并。
    这只能帮助筛查重复，不能证明统计独立。难度是编题者声明的等级。</p>{groups}</section>"""
    if old := summary.get("previous"):
        body += (
            "<section><h2>与上一版本的差异</h2>"
            + table(
                ["旧版本", "新增", "移除", "变更"],
                [[old["revision"], old["added"], old["removed"], old["changed"]]],
            )
            + "</section>"
        )
    else:
        body += "<section><h2>跨版本检查</h2><p>未指定历史版本，仅检查当前数据集。</p></section>"
    if summary["blockers"]:
        body += (
            "<section><h2>需要先处理</h2>"
            + table(
                ["案例", "原因", "关联案例"],
                [[b["case"], b["reason"], b["other"] or "—"] for b in summary["blockers"]],
            )
            + "</section>"
        )
    if summary["similar_examples"]:
        body += (
            "<section><h2>相似题面，最多列出 100 对</h2>"
            + table(
                ["案例一", "案例二", "相似度"],
                [[p["left"], p["right"], pct(p["score"])] for p in summary["similar_examples"]],
            )
            + "</section>"
        )
    body += "<section><h2>观测区分度</h2>"
    if rates:
        body += "<p>根据导入成绩描述最高和最低成功率之差，不推断显著性。缺轮次或存在未知判定时不计算差距。</p>"
        body += table(
            ["案例", "各组成功率", "分差", "全组满分"],
            [
                [
                    r["case"],
                    " · ".join(f"{a} {pct(v)}" for a, v in r["success"].items()),
                    pct(r["observed_spread"]),
                    "是" if r["saturated"] else "—",
                ]
                for r in rates
            ],
        )
    else:
        body += "<p>未导入多组运行成绩，无法估计题目区分度。</p>"
    return report("数据集检查", summary["revision"], body + "</section>", summary)


def review_page(summary, rows):
    from ..reliability.report import number

    simulated = summary["origin"] == "simulation"
    names = {"content": "交付内容", "process": "过程合规"}
    labels = {
        "pending": "待初评",
        "consensus": "一致",
        "abstained": "有弃权",
        "disputed": "待仲裁",
        "adjudicated": "已仲裁",
        "insufficient": "缺少证据",
    }
    source = (
        "合成票流程演练 · 真人初评 0 份 · 未调用模型"
        if simulated
        else "已登记的独立密钥 · 身份由组织者核对"
    )
    if summary["origin"] == "awaiting_panel":
        source = "尚未登记评审人 · 当前没有签名初评 · 不生成真人一致率"
    top = tiles(
        [
            ("已收双维度初评", f"{summary['completed_reviews']}/{summary['planned_reviews']}"),
            ("有效签收维度" if not simulated else "模拟维度票", summary["primary_decisions"]),
            ("待仲裁", sum(r["status"] == "disputed" for r in rows)),
            ("明确参考标签", sum(bool(r["reference"]) for r in rows)),
        ]
    )
    body = f"<section><h2>材料与票据</h2>{top}"
    if summary.get("schema") == "atlaseval.study-results.v1":
        body += f"<p>已收模型判断 {summary['model_decisions']} 项。模型与人工分别统计，只有已确认的参考标签参与比较。</p>"
    if simulated:
        body += "<p>此页的票据和预测均为内置示例。仅检验数据处理，不能评价模型能力或真人评审一致性。</p>"
    body += "<p>每例分内容和过程两项，分别收取两份独立判断。缺票、弃权、缺证和未结分歧均不作为通过或失败标签。</p></section>"
    agreement_rows = []
    status_rows = []
    model_rows = []
    family_rows = []
    for target, s in summary["targets"].items():
        label = names[target]
        pair = s["inter_rater"]
        agreement_rows.append(
            [
                label,
                s["cases"],
                pair["compared"],
                pct(pair["coverage"]),
                pct(pair["agreement"]),
                number(pair["kappa"]),
                s["disagreements"],
                s["arbitration_received"],
            ]
        )
        status_rows.append([label, *(s["status"].get(k, 0) for k in labels)])
        if m := s["model"]:
            model_rows.append(
                [
                    label,
                    m["compared"],
                    m["eligible"],
                    pct(m["coverage"]),
                    pct(m["agreement"]),
                    m["negative_denominator"],
                    pct(m["false_accept_rate"]),
                    m["positive_denominator"],
                    pct(m["false_reject_rate"]),
                ]
            )
        for family, group in s["by_family"].items():
            model = group["model"] or {}
            family_rows.append(
                [
                    label,
                    family,
                    group["cases"],
                    group["confirmed"],
                    pct(group["inter_rater"]["agreement"]),
                    pct(model.get("false_accept_rate")),
                    pct(model.get("false_reject_rate")),
                ]
            )
    body += "<section><h2>两份初评的一致性</h2>" + table(
        ["维度", "应评", "两人均明确", "覆盖", "一致率", "κ", "分歧", "已收仲裁"], agreement_rows
    )
    body += "<p>仅在两人均明确通过或失败时计算一致性。判断与证据不足之间的分歧也可送交仲裁。</p>"
    body += table(["维度", *labels.values()], status_rows) + "</section>"
    if model_rows:
        body += "<section><h2>预测与已确认标签</h2>" + table(
            [
                "维度",
                "有票",
                "参考标签",
                "覆盖",
                "一致率",
                "负例分母",
                "误放率",
                "正例分母",
                "误拒率",
            ],
            model_rows,
        )
        body += "<p>只在有参考标签且模型明确作答时计算误放与误拒。零分母显示为横线。统计为描述性结果，未校正同族相关性。</p></section>"
    else:
        body += (
            "<section><h2>预测与已确认标签</h2><p>未提供模型预测，不计算模型成绩。</p></section>"
        )
    body += (
        "<section><h2>按题族复核</h2>"
        + table(["维度", "题族", "案例", "可用标签", "初评一致率", "误放率", "误拒率"], family_rows)
        + "</section>"
    )
    body += "<section><h2>逐项核对</h2><p>仅供组织者复查。依据引用保存在 decisions.jsonl 中，评审原文留在原始票据。</p>"
    body += (
        table(
            ["案例", "维度", "初评一", "初评二", "仲裁", "状态", "参考标签", "预测"],
            [
                [
                    r["case"],
                    names[r["target"]],
                    *[VERDICT[r[k]] if r[k] else "—" for k in ("first", "second", "arbiter")],
                    labels[r["status"]],
                    VERDICT[r["reference"]] if r["reference"] else "—",
                    VERDICT[r["model"]] if r["model"] else "—",
                ]
                for r in rows
            ],
        )
        + "</section>"
    )
    return report("校准试点" if simulated else "独立评审复核", source, body, summary)
