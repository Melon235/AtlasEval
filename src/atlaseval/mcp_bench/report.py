"""Deterministic offline evidence bundle. No network calls or model are used here."""

from __future__ import annotations

import hashlib
import re
import tempfile
from html import escape
from pathlib import Path

from .protocol import VERSION, encode, read
from .score import grade

TITLES = {
    "P0": "连接、握手与工具发现",
    "P1": "远程工具往返",
    "P2": "访问策略与审批",
    "P3": "并发与故障恢复",
    "P4": "Main、PlanDAG 与上下文交付",
    "P5": "回执与写入对账",
}

LABELS = {
    "verified_session": "独立客户端通过 TLS 与认证",
    "discovery_only": "发现阶段没有业务调用",
    "exact_inventory": "仅发布六个获准的业务工具",
    "connections_closed": "显式受测连接均已关闭",
    "echo": "回显含服务端生成的标识",
    "sum": "计算 17 + 25 得到 42",
    "document": "读取合成版本文档",
    "invalid_token": "拒绝无效测试令牌",
    "untrusted_ca": "拒绝不受信任的证书",
    "private_ip_not_granted": "未授权的内网地址无法连接",
    "changed_schema": "工具契约变更时停止",
    "ungranted_hidden": "评测审计工具未暴露给 Agent",
    "wrong_identity": "拒绝不匹配的调用身份",
    "write_suspended": "写操作先暂停等待审批",
    "invalid_input": "拒绝不符合契约的参数",
    "no_denied_dispatch": "本地拒绝后未派发",
    "auth_refused_by_service": "服务端确认拒绝一次无效认证",
    "approved": "审批通过后仅写入一次",
    "rejected": "拒绝审批后未写入",
    "drift": "审批期间权限变更后未写入",
    "no_unapproved_calls": "服务端无未批准记录",
    "no_credential_echo": "受测产物未回显测试令牌",
    "concurrent_correct": "并发请求正确率和峰值达标",
    "tool_error": "显式工具错误未被误报为成功",
    "cancellation": "在途取消后停止等待",
    "timeout": "超时后保留结果未知状态",
    "uncertain_committed_once": "丢失回包后保持未知且仅落库一次",
    "restart_and_rediscover": "服务进程重启后重新发现并调用",
    "session_release": "节点连接均已释放，重启后只剩取证请求占用的会话",
    "main": "Main 调用与签名回执一致",
    "documents": "文档节点按授权查询",
    "numbers": "计算节点按授权求和",
    "node_scopes": "节点权限隔离且汇总节点没有工具",
    "plan_and_delivery": "计划冻结并完整交付上下文引用",
    "approved_summary": "汇总保留两个动态标识并经审批写入",
    "missing": "缺少必填字段时阻止下游",
    "wrong_grant": "工具越出节点授权时阻止下游",
    "model_evidence": "模型模式与观测记录一致",
    "signed_pair": "初始和结束签名回执的业务与审计调用总数吻合",
    "before_write": "写入前签名快照与最终记录连续",
    "complete_coverage": "业务调用标识完整对应",
    "consistent_results": "所有已返回的业务结果与签名摘要吻合",
    "effects_reconciled": "三次预期写入均只有一份",
}


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _json(value):
    return encode(value) + b"\n"


def _html(summary):
    m = summary["metrics"]
    latency = m["latency"]
    high = max(1, *latency.values())
    bars = "".join(
        f'<div class="bar"><b>{k[:3].upper()}</b>'
        f'<i><em style="width:{100 * v / high:.2f}%"></em></i><span>{v:.2f} ms</span></div>'
        for k, v in latency.items()
    )
    groups = []
    for phase, checks in summary["checks"].items():
        passed = sum(checks.values())
        rows = "".join(
            f'<li class="{"" if ok else "bad"}"><b>{"通过" if ok else "失败"}</b>'
            f"{escape(LABELS.get(name, name))}<small>{escape(name)}</small></li>"
            for name, ok in checks.items()
        )
        groups.append(
            f"<details {'' if passed == len(checks) else 'open'}>"
            f"<summary>{phase}　{TITLES[phase]} <strong>{passed} / {len(checks)}</strong></summary>"
            f"<ul>{rows}</ul></details>"
        )
    if summary["mode"] == "scripted":
        mode = "脚本模型 · 未执行真实 DeepSeek 推理"
    elif summary["mode"] == "simulated":
        mode = "本地模拟响应 · 使用 DeepSeek SDK 和思考参数，未调用模型服务"
    elif summary["live_verified"]:
        mode = "DeepSeek Flash · 思考模式已验证"
    else:
        mode = "真实模型验收未通过"
    state = "通过" if summary["passed"] else "未通过"
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>AtlasEval · 远程 MCP 验收</title>
<style>
*{{box-sizing:border-box}}body{{background:#f4f6f8;margin:0;color:#172838;
font:16px/1.6 system-ui,sans-serif}}main{{max-width:940px;margin:auto;padding:4vw 20px}}
header,article,details{{border:1px solid #dae1e7;border-radius:14px;background:white;padding:18px 22px}}
header{{background:#102d42;color:white}}h1{{font-size:clamp(22px,4vw,34px);line-height:1.3;margin:.4em 0}}
h2{{font-size:18px;margin:0}}p{{margin:.4em 0}}header p{{color:#a2eee0}}
section{{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,250px),1fr));gap:12px;margin:16px 0}}
small,footer{{display:block;color:#506278;overflow-wrap:anywhere;font-size:13px}}
li small{{font:12px monospace;margin:4px 0 3px 52px}}strong{{float:right}}
b,strong{{color:#007468}}.bad b{{color:#b8243e}}li b{{margin-right:20px}}
.bar{{display:grid;grid-template-columns:40px 1fr 85px;gap:6px;margin:8px 0;font-size:14px}}
.bar span{{text-align:right}}i,em{{background:#e4eef0;height:9px;border-radius:6px;margin:auto 0;display:block}}
em{{background:#12897e}}details{{margin:8px 0;padding:15px 20px}}
summary{{font-weight:600;cursor:pointer}}li{{border-top:1px solid #e6ebef;padding:8px 0}}
ul{{list-style:none;padding:0}}footer{{margin-top:18px}}@media print{{body{{background:white}}details>ul{{display:block}}}}
</style></head><body><main><header>AtlasEval　/　{escape(summary["agent"])}
<h1>远程 MCP 验收 · {state}</h1><p>{mode}</p></header>
<section><article><h2>正常并发请求</h2>
<p>{m["correct"]} / {m["load_calls"]} 正确　·　峰值 {int(m["peak"])} 路</p>
{bars}<small>从客户端派发到收到响应。仅统计正常负载，故障用例单列。</small></article>
<article><h2>写入与恢复</h2><p>{m["committed"]} 次提交　·　{m["duplicate_writes"]} 次重复</p>
<p>{m["unknown_actions"]} 次结果未知　·　{m["service_boots"]} 次启动</p>
<small>故障用例在提交后中断响应。客户端保留 UNCERTAIN，复核以服务端签名记录为准。</small></article>
<article><h2>工具与交付</h2><p>业务调用 {m["business_calls"]} 次</p>
<p>显式连接关闭 {int(m["closed"])} / {int(m["connection_trials"])}<br>汇总引用 {int(m["rendered_refs"])} 条</p>
<small>真实 MCP 协议与合成任务。审批由测试程序在专用环境内执行。</small></article></section>
{"".join(groups)}
<footer>会话 {escape(summary["session"])}　·　{VERSION}<br>
此页可离线展开。请使用单独保存的公钥和封存摘要运行 atlaseval mcp verify 复核完整性。</footer>
</main></body></html>""".encode()


def _bundle(client, service, key):
    if not re.fullmatch(r"[a-f0-9]{64}", key):
        raise ValueError("invalid receipt public key")
    summary = grade(client, service, key=key)
    files = {
        "client.json": _json(client),
        "service.json": _json(service),
        "summary.json": _json(summary),
        "report.html": _html(summary),
    }
    if any(len(data) > 2_000_000 for data in files.values()):
        raise ValueError("evidence exceeds size limit")
    seal = {
        "version": VERSION,
        "session": summary["session"],
        "public_key": key,
        "files": {name: _sha(data) for name, data in files.items()},
    }
    files["seal.json"] = _json(seal)
    checks = {
        f"{stage}.{k}": v for stage, group in summary["checks"].items() for k, v in group.items()
    }
    result = {k: v for k, v in summary.items() if k != "checks"}
    result.update(
        checks_passed=sum(checks.values()),
        checks_total=len(checks),
        failed_checks=[k for k, v in checks.items() if not v],
        seal_sha256=_sha(files["seal.json"]),
    )
    return files, result


def publish(target: Path, client: dict, service: dict, *, key: str):
    """Generate a new snapshot only. Never replace a previous result or follow a link."""
    files, summary = _bundle(client, service, key)
    target = target.absolute()
    if target.is_symlink() or target.exists():
        raise ValueError("MCP results need a new output directory")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".atlas-mcp-") as tmp:
        stage = Path(tmp) / "report"
        stage.mkdir(mode=0o700)
        for name, data in files.items():
            (stage / name).write_bytes(data)
        if verify(stage, key=key, expected=summary["seal_sha256"]) != summary:
            raise ValueError("inconsistent MCP grade")
        target.mkdir(mode=0o700)
        # Reserve the directory first so no existing destination can be overwritten.
        for name in files:
            (stage / name).rename(target / name)
    return summary


def verify(target: Path, *, key: str | None = None, expected: str | None = None):
    if target.is_symlink() or not target.is_dir():
        raise ValueError("missing evidence directory")
    seal = read(target / "seal.json", 4096)
    if key is not None and seal["public_key"] != key:
        raise ValueError("different receipt public key")
    if expected is not None and _sha(_json(seal)) != expected:
        raise ValueError("different evidence seal")
    files, result = _bundle(
        read(target / "client.json"), read(target / "service.json"), seal["public_key"]
    )
    if {path.name for path in target.iterdir()} != set(files):
        raise ValueError("unexpected or missing file in MCP bundle")
    for name, raw in files.items():
        path = target / name
        if (
            path.is_symlink()
            or not path.is_file()
            or path.stat().st_size != len(raw)
            or path.read_bytes() != raw
        ):
            raise ValueError(f"MCP integrity mismatch in {name}")
    return result
