"""Self-contained study reports. The interactive view uses no network or remote assets."""

from html import escape

from .report import md, number

SPLITS = {"all": "全部", "development": "开发题", "holdout": "留出题"}
ACTIONS = {
    "development_only": "仅开发题验证，需独立留出题复验",
    "incomplete": "补齐缺失或未知结果，再判断收益",
    "write_violation": "检查越界写入，暂停采用",
    "regression": "回放新增失败，暂停采用",
    "not_exercised": "未触发改动，需补测能触发的样本",
    "no_transfer": "留出题没有净胜题，暂不采用",
    "limited_transfer": "仅一题净胜，扩大留出题复验",
    "replicate": "在新问题上重复验证",
}


def _wl(row):
    return f"{row['wins']} / {row['ties']} / {row['losses']}"


def _delta(row):
    return "—" if row["delta"] is None else f"{row['delta'] * 100:+.1f} pp"


def _cost(value):
    return "—" if value is None else f"{value:.4f}"


def _exposure(d):
    e = d["exposure"]
    if not e:
        return ""
    return f" · {e['arm']} 触发 {len(e['triggered'])} / {e['observed']}"


def _seconds(ms):
    return "—" if ms is None else f"{ms / 1000:.1f}"


def _flow(d):
    if not d or not d["observed"]:
        return "—"
    return " → ".join(str(d[k]) for k in ("schema_valid", "frozen", "completed"))


def markdown(data):
    lines = [
        f"# {data['experiment']} · 配对实验",
        "",
        f"对照组为 `{data['baseline']}`，每题每组运行 {data['repetitions']} 次。"
        f"费用单位为 {data['currency'] or '未指定'}。"
        + ("已核对全部重评。" if data["regrade_verified"] else "尚未核对重评。"),
        "",
        "## 候选改动",
        "",
        "| 候选 | 单一变量 | 开发题 胜 / 平 / 负 | 留出题 胜 / 平 / 负 | 留出题通过率差 | 建议 |",
        "|---|---|---|---|---|---|",
    ]
    for d in data["decisions"]:
        p = d["comparisons"]
        lines.append(
            f"| {d['candidate']} | {md(d['factor'])}{_exposure(d)} | {_wl(p['development'])} | "
            f"{_wl(p['holdout'])} | {_delta(p['holdout'])} | {ACTIONS[d['state']]} |"
        )
    lines += [
        "",
        "按独立问题等权。任一配对未知时排除整道问题，明细见 decisions.jsonl。"
        "建议仅用于安排后续实验，不能自动发布。",
    ]
    for k, label in SPLITS.items():
        lines.extend(
            [
                "",
                f"## {label}",
                "",
                "| 组 | 通过 / 计划 | 未知 | 结构有效 → 冻结 → 图成功 | 触发修复 | Token | 总费用 | 每次通过费用 | 中位秒数 |",
                "|---|---|---|---|---|---|---|---|---|",
            ]
        )
        for name, a in data["splits"][k].items():
            d = a["dag"]
            lines.append(
                f"| {name} | {a['passed']} / {a['planned']} | {a['unknown']} | {_flow(d)} | "
                f"{d['retries'] if d else '—'} | {number(a['tokens'])} | {_cost(a['cost'])} | "
                f"{_cost(a['cost_per_pass'])} | {_seconds(a['median_ms'])} |"
            )
    lines.extend(
        [
            "",
            "## 逐次证据",
            "",
            "| 试次 | 组 | 任务 | 判定 | 类别 | 首次错误 | 诊断字段 |",
            "|---|---|---|---|---|---|---|",
        ]
    )
    for r in data["trials"]:
        fields = _fields(r)
        lines.append(
            f"| {r['id']} | {r['agent']} | {r['task']} | {r['verdict']} | {r['category']} | "
            f"{r.get('first_error') or '—'} | {fields} |"
        )
    return "\n".join(lines) + f"\n\n证据摘要 `{data['evidence_sha256']}`\n"


def _fields(row):
    names = [*row.get("first_fields", []), *row.get("last_fields", [])]
    return ", ".join(dict.fromkeys(names)) or "—"


STYLE = """
:root {font:15px/1.55 system-ui,"Noto Sans CJK SC",sans-serif;color:#16352f;background:#f6f8f6;
--muted:#526962;--line:#d9e3de;--ink:#153a34;--green:#00765e;--paper:#fff}
*{box-sizing:border-box} body{margin:0 auto;max-width:1180px;padding:36px 32px 50px}
header,.row,.top,nav,.buttons{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap}
header{font-weight:650}header span{font-size:13px;color:var(--muted)}
mark{background:var(--ink);color:white;padding:4px 8px;border-radius:5px;margin-right:8px}
h1{font-size:clamp(27px,4vw,40px);letter-spacing:-.04em;line-height:1.2;margin:10px 0}
h2{font-size:20px;letter-spacing:-.02em;margin:0} p{margin:6px 0;color:var(--muted)}
header{border-bottom:1px solid var(--line);padding-bottom:20px}
.top{margin:25px 0}.tag{color:var(--green);font-weight:700;font-size:13px;letter-spacing:.07em}
b,strong,table{font-variant-numeric:tabular-nums}
.box{border:1px solid var(--line);border-radius:13px;overflow:auto;background:var(--paper)}
.cards{display:grid;gap:12px;grid-template-columns:repeat(auto-fit,minmax(min(348px,100%),1fr))}
article{padding:19px 22px}article p{font-size:14px}
.big{font-size:25px;font-weight:650}.pair{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin:14px 0}
.note{border-top:1px solid var(--line);padding-top:12px;color:var(--ink);font-weight:600}
small,.sub,footer{font-size:13px;font-weight:400;color:var(--muted)}
nav,.section{margin:29px 0 12px}
table{border-spacing:0;border-collapse:collapse;text-align:right;width:100%;white-space:nowrap;font-size:14px}
th,td{padding:13px 15px}th{font-size:13px;color:var(--muted);background:#edf2ee;font-weight:500}
tr+tr,tbody tr:first-child{border-top:1px solid #edf1ef}td:first-child,th:first-child{text-align:left}
tr:hover td{background:#f7fbf9}.pill{display:inline-block;border-radius:6px;font-size:12px;padding:3px 8px}
.pass{color:#00634e;background:#dff6eb}.fail{color:#a13426;background:#fcece8}
.unknown{color:#835800;background:#fff3d5}button,select{border:1px solid #c8d6ce;padding:7px 14px;
border-radius:8px;background:white;color:var(--ink);font:inherit;font-size:14px;cursor:pointer}
button:hover,select:hover{border-color:var(--green)}button[aria-pressed=true]{background:var(--ink);color:white}
details{padding:0 18px}details + details{border-top:1px solid var(--line)}
summary{display:grid;grid-template-columns:75px 55px 70px 135px 1fr 22px;align-items:center;gap:8px;
padding:12px 0;cursor:pointer;font-size:14px}summary::after{content:"＋";color:var(--green)}
details[open] summary::after{content:"−"}summary b{justify-self:start}
details p{padding-bottom:9px;font-size:14px}summary span,code,.note,footer{overflow-wrap:anywhere}
summary span{color:var(--muted)}details[open]{background:#f5faf7}footer{margin:20px 0}
[hidden]{display:none!important}
@media(max-width:640px){body{padding:22px 14px}article{padding:15px}.buttons{gap:6px}
summary{grid-template-columns:60px 48px 46px 1fr 18px;gap:5px}summary span{grid-column:1/6;grid-row:2}
details{padding:0 12px}th,td{padding:11px}header span{font-size:12px}button,select{padding:6px 11px}}
"""


def _card(d):
    c = d["comparisons"]
    cells = ""
    for key in ("development", "holdout"):
        g = c[key]
        skip = f" · 排除 {len(g['excluded'])} 题" if g["excluded"] else ""
        cells += f'<div><small>{SPLITS[key]} · 胜 / 平 / 负</small><div class="big">{_wl(g)}</div><small>通过率差 {_delta(g)}{skip}</small></div>'
    return f"""<article class="box">
      <div class="row"><h2>{d["candidate"]} <small>vs {d["baseline"]}</small></h2><code>{escape(d["factor"])}</code></div>
      <div class="pair">{cells}</div><div class="note">{ACTIONS[d["state"]]}<small>{_exposure(d)}</small></div>
    </article>"""


def _table(key, arms, unit):
    rows = ""
    for name, a in arms.items():
        d = a["dag"]
        sub = f"重试 {d['retries']} 次 · 重试后通过 {d['retry_passed']}" if d else ""
        if d and d.get("handoff"):
            counts = d["handoff"]
            sub += f" · JSON 纠正 {counts['corrected']}/{counts['attempted']}（可观测 {d['handoff_observed']} 次）"
        if a["mode"] == "main_dynamic" and a["workers_observed"]:
            sub = f"实际委派 {a['with_workers']} / {a['workers_observed']}"
        rows += f"""<tr>
        <td><strong>{name}</strong><div class="sub">{a["mode"]}</div></td>
        <td><strong>{a["passed"]} / {a["planned"]}</strong><div class="sub">未知 {a["unknown"]}</div></td>
        <td>{_flow(d)}<div class="sub">{sub}</div></td>
        <td>{number(a["tokens"])}<div class="sub">思考 {number(a["reasoning_tokens"])}</div></td>
        <td>{_seconds(a["median_ms"])}</td>
        <td>{_cost(a["cost"])}</td><td>{_cost(a["cost_per_pass"])}</td></tr>"""
    return f"""<div class="box summary" data-key="{key}" {"hidden" if key != "all" else ""}>
    <table aria-label="{SPLITS[key]}"><thead><tr><th>组别</th><th>通过 / 总数</th>
    <th>结构有效 → 冻结 → 图成功</th><th>总 Token</th><th>中位秒数</th><th>总费用 {unit}</th>
    <th>每次通过费用</th></tr></thead><tbody>{rows}</tbody></table></div>"""


def _trial(r):
    v = r["verdict"]
    label = {"pass": "通过", "fail": "失败", "unknown": "未知"}[v]
    detail = (
        f"检查 {number(r.get('checks_passed'))} / {number(r.get('checks'))} · "
        f"耗时 {_seconds(r.get('duration_ms'))} 秒 · 请求 {number(r.get('requests'))} · "
        f"Token {number(r.get('tokens'))} · 思考 {number(r.get('reasoning_tokens'))} · "
        f"估算费用 {_cost(r.get('cost'))}"
    )
    if r.get("attempts") is not None:
        detail += (
            f"<br>规划调用 {r['attempts']} · 首次结构错误 {r['first_error'] or '—'} · "
            f"冻结 {'是' if r['frozen'] else '否'} · 字段 <code>{escape(_fields(r))}</code>"
        )
    if r.get("writer_targets_without_read") is not None:
        detail += f"<br>写节点未同时声明读取的目标数 {r['writer_targets_without_read']}"
    if r.get("workers_started") is not None:
        detail += f"<br>启动 {r['workers_started']} · 完成 {number(r['workers_completed'])}"
    return f"""<details data-split="{r["split"]}" data-agent="{r["agent"]}" data-verdict="{v}">
        <summary><small>{r["id"]}</small><b class="pill {v}">{label}</b>
        <strong>{r["task"]}</strong>{r["agent"]}<span>{SPLITS[r["split"]]} · {r["category"]}</span></summary>
        <p>{detail}</p></details>"""


FILTER = """
let split='all';
const select=id=>document.getElementById(id);
function update(){
  document.querySelectorAll('button').forEach(b=>b.setAttribute('aria-pressed',b.value===split));
  document.querySelectorAll('.summary').forEach(t=>t.hidden=t.dataset.key!==split);
  let n=0;
  document.querySelectorAll('details').forEach(el=>{
    const r=el.dataset;
    el.hidden=(split!=='all'&&r.split!==split)||
      (select('agent').value && select('agent').value!==r.agent)||
      (select('verdict').value && select('verdict').value!==r.verdict);
    if(!el.hidden)n++;
  });
  select('count').textContent=n+' 条';
  select('empty').hidden=n!==0;
}
document.querySelectorAll('button').forEach(b=>b.onclick=()=>{split=b.value;update()});
document.querySelectorAll('select').forEach(s=>s.onchange=update);
update();
"""


def html(data):
    all_arms = data["splits"]["all"]
    unit = data["currency"] or ""
    buttons = "".join(
        f'<button value="{k}" aria-pressed="{str(k == "all").lower()}">{v}</button>'
        for k, v in SPLITS.items()
    )
    groups = "".join(f"<option>{k}</option>" for k in all_arms)
    rows = "".join(_trial(r) for r in data["trials"])
    tables = "".join(_table(k, data["splits"][k], unit) for k in SPLITS)
    cards = "".join(_card(d) for d in data["decisions"])
    status = "原判与重评一致" if data["regrade_verified"] else "尚未核对重评"
    config = " · ".join(escape(s) for s in [data["model"], data["thinking"], data["effort"]] if s)
    n = len(data["trials"])
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'">
<title>AtlasEval · {data["experiment"]}</title><style>{STYLE}</style></head>
<body><header><div><mark>A</mark> AtlasEval &nbsp; / &nbsp; {data["experiment"]}</div><span>{config}</span></header>
<main><div class="top"><div><div class="tag">PAIRED STUDY &nbsp; / &nbsp; {status}</div>
<h1>单变量配对实验</h1>
<p>{len(all_arms)} 组 · {len(set(t["problem"] for t in data["trials"]))} 个独立问题 · 每题每组 {data["repetitions"]} 次 · 共 {n} 次</p></div>
<small>对照组 &nbsp; <b>{data["baseline"]}</b> &nbsp; · &nbsp; 仅供复核</small></div>
<section class="cards">{cards}</section>
<p><small>同题同轮配对，独立问题等权。差值按候选组减对照组计算。任一配对未知时排除该问题。建议不触发自动应用。</small></p>
<nav><h2>各组表现</h2><div class="buttons">{buttons}</div></nav>
{tables}
<p><small>按试次计数。图执行成功仍须通过独立判题。思考 Token 已包含在总量中。每次通过费用包含失败开销，费用均为估算。</small></p>
<div class="row section"><h2>试次证据 &nbsp;<small id="count" aria-live="polite">{n} 条</small></h2>
<div class="buttons"><select aria-label="组别" id="agent"><option value="">所有组别</option>{groups}</select>
<select aria-label="判定" id="verdict"><option value="">所有判定</option>
<option value="fail">失败</option><option value="unknown">未知</option><option value="pass">通过</option></select></div></div>
<section class="box">{rows}<article id="empty" hidden>没有匹配的试次</article></section>
</main><footer>证据 SHA-256 &nbsp; <code>{data["evidence_sha256"]}</code></footer><script>{FILTER}</script></body></html>"""
