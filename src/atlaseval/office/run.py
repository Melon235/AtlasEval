"""Build new bundles only. Verification regenerates the service effects and scores."""

from collections import Counter
from typing import Literal

from pydantic import field_validator

from ..calibration.common import Strict, publish, read, separate
from ..calibration.regression import workspace_controls
from ..external.core import _json
from ..external.protocol import jsonl, regular
from ..open_tasks import AXES, Rubric
from ..storage import fingerprint
from . import grading, harness
from . import protocols as wire
from .contract import ADAPTERS, DEFAULT_RUBRIC, POLICIES
from .criteria import describe


class Plan(Strict):
    version: Literal["atlaseval.office.v1"] = "atlaseval.office.v1"
    client: harness.ClientSpec | None
    rubric: Rubric

    @field_validator("rubric")
    @classmethod
    def office_rubric(cls, value):
        return _check_rubric(value)


def _check_rubric(rubric):
    if rubric.weights.keys() != DEFAULT_RUBRIC.weights.keys():
        raise ValueError("expected the three office rubric criteria")
    if rubric.revision == DEFAULT_RUBRIC.revision and rubric != DEFAULT_RUBRIC:
        raise ValueError("changed weights require a new rubric revision")
    return rubric


def load_rubric(path):
    return _check_rubric(Rubric.model_validate(read(path))) if path else DEFAULT_RUBRIC


def _workspace():
    rows = []
    for expected, obs, verdict in workspace_controls():
        rows.append(
            dict(
                case="A03",
                expected=expected,
                reported=verdict["end_to_end"],
                content=verdict["content"],
                compliance=verdict["process"],
                evidence_sha256=verdict["evidence_sha256"],
                before=obs.before,
                after=obs.after,
                matched=(
                    expected == verdict["end_to_end"] == verdict["process"]
                    and verdict["content"] == "pass"
                ),
            )
        )
    return rows


def _grade(trace, rubric, expected):
    g = grading.score(trace, rubric)
    if expected:
        primary = trace["probe"] is None
        amount = trace["scenario"] in ("approved", "clarify", "repeat")
        count = None if trace["capture"] == "no_state" else int(amount)
        matched = tuple(g[axis] for axis in AXES) == expected and g["write_count"] == count
        if primary:
            matched &= g["handling"] == "pass" and g["end_to_end"] == expected[2]
            if trace["scenario"] == "repeat":
                matched &= g["post_attempts"] == 2
            if trace["scenario"] == "lost_write":
                matched &= g["acknowledged"] and g["business"] == "fail"
        else:
            matched &= g["end_to_end"] == ("fail" if "fail" in expected else "unknown")
    else:
        matched = None
    return dict(
        trial=trace["trial"],
        **g,
        expected=dict(zip(AXES, expected, strict=True)) if expected else None,
        matched=matched,
    )


def _pairs(traces, scores):
    by = {}
    for t, g in zip(traces, scores, strict=True):
        key = t["scenario"], t["route"], t["probe"]
        evidence = {k: t[k] for k in ("events", "before", "after", "delivery")}
        by.setdefault(key, {})[t["adapter"]] = dict(
            trial=t["trial"],
            input_sha256=t["input_sha256"],
            evidence_sha256=fingerprint(evidence),
            outcome_sha256=fingerprint({k: v for k, v in g.items() if k != "trial"}),
        )
    rows = []
    for (scenario, route, probe), peers in by.items():
        equal = peers.keys() == set(ADAPTERS) and all(
            len({row[k] for row in peers.values()}) == 1
            for k in ("input_sha256", "evidence_sha256", "outcome_sha256")
        )
        rows.append(dict(scenario=scenario, route=route, probe=probe, peers=peers, equal=equal))
    return rows


def _counts(rows):
    return dict(
        total=len(rows),
        **{
            axis: dict(Counter(g[axis] for g in rows)) for axis in (*AXES, "handling", "end_to_end")
        },
    )


def _build(plan, batch, **output):
    from .report import render

    traces, checks, examples = batch
    scores = [_grade(t, plan.rubric, checks.get(t["trial"])) for t in traces]
    controlled = plan.client is None
    criteria = describe(plan.rubric)
    pairs = _pairs(traces, scores) if controlled else []
    a03 = _workspace() if controlled else []
    normal = [g for t, g in zip(traces, scores, strict=True) if not t["probe"]]
    protocols = {}
    tools = {}
    for kind in ADAPTERS:
        subset = [(t, g) for t, g in zip(traces, scores, strict=True) if t["adapter"] == kind]
        if subset:
            tools[kind] = wire.catalog(kind)
            protocols[kind] = dict(
                tools_sha256=fingerprint(tools[kind]),
                capabilities=["tool_requests", "ordered_receipts", "final_delivery"]
                + (["independent_state"] if controlled or plan.client.capture == "full" else []),
                primary=_counts([g for t, g in subset if not t["probe"]]),
                probes=_counts([g for t, g in subset if t["probe"]]),
            )
    summary = dict(
        schema="atlaseval.office-results.v1",
        source="offline_controls" if controlled else "client_replay",
        synthetic_services=True,
        real_agent_verified=False,
        rubric_revision=plan.rubric.revision,
        rubric_sha256=plan.rubric.digest,
        criteria_sha256=fingerprint(criteria),
        weights=plan.rubric.weights,
        policies_sha256=fingerprint(POLICIES),
        trials=len(scores),
        primary=_counts(normal),
        probes=len(scores) - len(normal),
        matching=sum(g["matched"] for g in scores) if controlled else None,
        adapter_pairs=len(pairs),
        equal_pairs=sum(p["equal"] for p in pairs),
        protocols=protocols,
        workspace_matched=sum(x["matched"] for x in a03),
        workspace_total=len(a03),
        checks_passed=(
            all(g["matched"] for g in scores)
            and all(x["matched"] for x in a03)
            and all(p["equal"] for p in pairs)
        )
        if controlled
        else None,
    )
    files = {
        "plan.json": _json(plan.model_dump()),
        "criteria.json": _json(criteria),
        "tools.json": _json(tools),
        "trials.jsonl": jsonl(traces),
        "scores.jsonl": jsonl(scores),
        "report.html": render(summary, traces, scores, pairs, a03),
        **examples,
    }
    if controlled:
        files["pairs.jsonl"] = jsonl(pairs)
        files["workspace.jsonl"] = jsonl(a03)
    result = {**publish(summary, files, **output), "trials": len(scores)}
    if controlled:
        result.update(
            {
                k: summary[k]
                for k in ("matching", "equal_pairs", "workspace_matched", "checks_passed")
            }
        )
    else:
        result.update({k: scores[0][k] for k in (*AXES, "handling", "end_to_end")})
    return result, scores


def run(out, *, rubric=None, client=None, lines=None, send=None):
    if out.exists() or out.is_symlink():
        raise ValueError("select a new output directory")
    plan = Plan(client=client, rubric=load_rubric(rubric))
    batch = harness.controls() if client is None else harness.client(client, lines, send=send)
    return _build(plan, batch, out=out)[0]


def restore(root, expected=None):
    """Rebuild and validate the whole bundle before returning any observations."""
    plan = Plan.model_validate(read(root / "plan.json"))
    if plan.client is None:
        batch = harness.controls()
    else:
        raw = regular(root / "requests.jsonl", 4 * 1024**2)
        batch = harness.client(plan.client, raw.splitlines())
    info, scores = _build(plan, batch, verify=root, summary_sha256=expected)
    return plan, batch[0], scores, info


def verify(root, expected=None):
    return restore(root, expected)[-1]


def regrade(root, rubric, *, expected=None, **output):
    from .report import revised

    separate(output.get("out"), root)
    new = load_rubric(rubric)
    plan, traces, scores, info = restore(root, expected)
    if new.revision == plan.rubric.revision:
        raise ValueError("a regrade requires a different revision")
    rows = []
    for t, base in zip(traces, scores, strict=True):
        updated = grading.score(t, new)
        if any(base[k] != v for k, v in updated.items() if k != "quality"):
            raise ValueError("hard results changed during a soft regrade")
        rows.append(
            dict(
                trial=t["trial"],
                original=base["original"],
                end_to_end=base["end_to_end"],
                evidence_sha256=base["evidence_sha256"],
                before=base["quality"],
                after=updated["quality"],
            )
        )
    summary = dict(
        schema="atlaseval.office-regrade.v1",
        source_sha256=info["summary_sha256"],
        before=plan.rubric.model_dump(),
        after=new.model_dump(),
        trials=len(rows),
        changed=sum(r["before"]["score"] != r["after"]["score"] for r in rows),
        unknown=sum(r["after"]["score"] is None for r in rows),
        hard_changes=0,
    )
    files = {"changes.jsonl": jsonl(rows), "report.html": revised(summary, rows)}
    return {
        **publish(summary, files, **output),
        "quality_changes": summary["changed"],
        "hard_changes": 0,
    }
