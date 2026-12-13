"""Read verified sources only. No execution, prompts, raw patches or private task IDs."""

from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import Field

from ..domain import Name, Record, Task
from ..evidence import category, verify
from ..external.campaign import load_campaign
from ..external.core import analyze, pack_id, reopen
from ..external.dispatch import verified_records
from ..external.protocol import document
from ..fairness import template
from ..storage import fingerprint


@dataclass(frozen=True)
class Trial:
    id: str
    agent: str
    task: str
    repeat: int
    score: float | None
    reason: str


@dataclass
class Batch:
    source: dict
    tasks: dict[str, dict]
    agents: dict[str, dict]
    trials: list[Trial]
    baseline: str | None = None
    candidates: list[str] | None = None


class Label(Record):
    difficulty: Literal["easy", "medium", "hard", "unrated"] = "unrated"
    capability: Name | None = None
    cluster: Name | None = None


class Labels(Record):
    manifest_sha256: str = Field(pattern="^[0-9a-f]{64}$")
    tasks: dict[str, Label]


def _agent(agent, identity, receipt):
    return {
        "kind": agent.kind,
        "version": agent.source.commit if agent.source else agent.version,
        "identity_sha256": fingerprint(identity),
        "receipt_sha256": receipt,
        "conditions_sha256": fingerprint(agent.model_dump(include={"limits", "faults"})),
    }


def _model(seen):
    if len(seen) == 1 and not (seen & {None, fingerprint([])}):
        return next(iter(seen))
    return None


def internal(root: Path, revision=None) -> Batch:
    manifest, exp, grades = verify(root, revision)
    study = exp.study
    tasks = {}
    for key, raw in manifest["tasks"].items():
        t = Task.model_validate(raw)
        split = ("holdout" if key in study.holdout_tasks else "development") if study else "all"
        tasks[key] = dict(
            problem=t.problem,
            difficulty=t.difficulty,
            capability=t.category,
            split=split,
            cluster=fingerprint(template(t)),
            input_sha256=t.input_digest,
        )
    # Input and verifier changes must not be mistaken for an agent revision.
    controls = {
        key: manifest.get(key)
        for key in (
            "client_image",
            "engine_digest",
            "verifier_image",
            "python_version",
            "provider_url_digest",
            "input_files_sha256",
        )
    }
    controls["experiment"] = exp.model_dump(exclude={"name", "agents", "study", "cases", "tasks"})
    seal = document(root / "seal.json")[0]
    source = dict(
        kind="sealed",
        suite="atlaseval",
        metric="pass_at_1",
        samples=exp.repetitions,
        manifest_sha256=fingerprint(manifest),
        evidence_sha256=fingerprint(seal),
        selection_sha256=fingerprint([manifest["tasks"], tasks]),
        controls_sha256=fingerprint(controls),
        simulated=any(a.backend in {"lab", "fixture"} for a in exp.agents)
        or bool(exp.gateway and exp.gateway.provider == "offline"),
        model=exp.model,
        thinking=exp.gateway.thinking if exp.gateway else None,
    )
    trials = []
    receipts = defaultdict(list)
    models = defaultdict(set)
    for grade in grades:
        slot = grade.receipt.slot
        score = None if grade.verdict == "unknown" else float(grade.verdict == "pass")
        trials.append(Trial(slot.id, slot.agent, slot.task, slot.repeat, score, category(grade)))
        receipts[slot.agent].append(seal["grades"][slot.id])
        models[slot.agent].add(fingerprint(sorted(grade.receipt.telemetry.returned_models or [])))
    agents = {}
    for a in exp.agents:
        info = _agent(a, manifest["identities"][a.name], fingerprint(receipts[a.name]))
        info["models_sha256"] = _model(models[a.name])
        agents[a.name] = info
    return Batch(
        source,
        tasks,
        agents,
        trials,
        study.baseline if study else None,
        study.candidates if study else None,
    )


def _external_tasks(data, labels):
    supplied = {}
    if labels is not None:
        spec = Labels.model_validate(document(labels)[0])
        if spec.manifest_sha256 != pack_id(data) or not spec.tasks.keys() <= {
            case.handle for case in data.cases.values()
        }:
            raise ValueError("labels do not match the selection or public handles")
        supplied = spec.tasks
    tasks = {}
    for case in data.cases.values():
        key = case.handle
        label = supplied.get(key, Label())
        # For tau the public payload is only a domain. The scenario remains private.
        signature = case.digest if data.scope.domain else fingerprint(case.public)
        tasks[key] = dict(
            problem=key,
            difficulty=label.difficulty,
            capability=label.capability or data.scope.domain or data.scope.suite,
            split=data.scope.split,
            cluster=fingerprint(["label", label.cluster] if label.cluster else ["task", key]),
            input_sha256=signature,
        )
    return tasks


def _campaign(data, root, config):
    cfg = load_campaign(config)
    audit, records = verified_records(data, cfg, root)
    digest = audit["seal_sha256"]
    receipts = defaultdict(list)
    models = defaultdict(set)
    for row in records:
        receipts[row["agent"]].append(fingerprint(row))
        models[row["agent"]].add(row.get("models_sha256"))
    agents = {a.name: _agent(a, a.model_dump(), fingerprint(receipts[a.name])) for a in cfg.agents}
    for name, info in agents.items():
        info["models_sha256"] = _model(models[name])
    info = dict(
        kind="campaign",
        evidence_sha256=digest,
        controls_sha256=fingerprint(cfg.model_dump(exclude={"name", "agents"})),
        simulated=data.scope.fixture or bool(cfg.gateway and not cfg.paid),
        model=cfg.model,
        thinking=cfg.gateway.thinking if cfg.gateway else None,
    )
    return info, records, agents


def external(pack, source, *, root=None, config=None, results=None, labels=None) -> Batch:
    data = reopen(pack, source)
    tasks = _external_tasks(data, labels)
    if results:
        if root or config:
            raise ValueError("choose native result import or a verified campaign")
        report, rows = analyze(data, results)
        agents = {
            name: dict(
                identity_sha256=stats["agent_sha256"],
                receipt_sha256=stats["receipt_sha256"],
                conditions_sha256=stats["conditions_sha256"],
                version=None,
                kind="import",
            )
            for name, stats in report["agents"].items()
        }
        info = dict(
            kind="import",
            evidence_sha256=fingerprint([report, rows]),
            controls_sha256=None,
            simulated=data.scope.fixture,
            model=None,
            thinking=None,
        )
    else:
        if not root or not config:
            raise ValueError("provide both a run directory and --config for a campaign")
        info, rows, agents = _campaign(data, root, config)
    info.update(
        suite=data.scope.suite,
        samples=data.scope.samples,
        manifest_sha256=pack_id(data),
        selection_sha256=fingerprint([pack_id(data), tasks]),
        metric="native_reward",
        revision=data.scope.revision,
    )
    trials = [
        Trial(r["id"], r["agent"], r["task"], r["index"] + 1, r["reward"], r["reason"])
        for r in rows
    ]
    return Batch(info, tasks, agents, trials)
