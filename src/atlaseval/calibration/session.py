"""Freeze a blind study before reviewers are available. Keep all voting optional."""

from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile, ZipInfo

from ..external.core import _json
from ..external.protocol import directory, jsonl, parse, regular
from ..storage import fingerprint, sha
from . import ballots, dataset, panel, pilot
from .common import TARGETS, publish, read, separate
from .reports import review_page
from .tally import tally


@dataclass(frozen=True)
class Study:
    data: dataset.Dataset
    rubric: ballots.Rubric
    previous: dataset.Dataset | None

    def roster(self, reviewers=None):
        return ballots.Panel(
            dataset_sha256=self.data.digest,
            previous_sha256=self.previous.digest if self.previous else None,
            rubric=self.rubric,
            reviewers=reviewers,
        )

    def packet(self, target):
        # The anonymous model packet is independent of later reviewer registration.
        return ballots.packet(self.roster(), self.data, target, "model")

    def publish(self, **output):
        inventory = dataset.inspect(self.data, self.previous)
        if not inventory["eligible"]:
            raise ValueError("resolve the dataset audit blockers before freezing this study")
        files = {
            "dataset.json": _json(self.data.model_dump()),
            "rubric.json": _json(self.rubric.model_dump()),
            "inventory.json": _json(inventory),
        }
        if self.previous:
            files["previous.json"] = _json(self.previous.model_dump())
        for target in TARGETS:
            req, _ = self.packet(target)
            files[f"model-{target}.json"] = _json(req.model_dump())
            if self.data == pilot.dataset() and self.rubric == ballots.DEFAULT_RUBRIC:
                preview, _ = ballots.packet(self.roster(), self.data, target, "first")
                files[f"preview-{target}.html"] = ballots.form(preview)
        n = len(self.data.cases)
        return publish(
            dict(
                schema="atlaseval.review-study.v1",
                study_sha256=self.roster().digest,
                dataset_sha256=self.data.digest,
                rubric_revision=self.rubric.revision,
                cases=n,
                planned_reviews=n * 2,
                planned_model_calls=n * len(TARGETS),
            ),
            files,
            **output,
        )


def _load(data_path, rubric_path, previous):
    if bool(data_path) != bool(rubric_path):
        raise ValueError("supply both --dataset and --rubric, or use the built-in pilot")
    return Study(
        data=dataset.Dataset.model_validate(read(data_path)) if data_path else pilot.dataset(),
        rubric=ballots.Rubric.model_validate(read(rubric_path))
        if rubric_path
        else ballots.DEFAULT_RUBRIC,
        previous=dataset.Dataset.model_validate(read(previous)) if previous else None,
    )


def prepare(out, data_path=None, rubric_path=None, previous=None):
    study = _load(data_path, rubric_path, previous)
    panel._check(study.data, study.previous)
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    info = study.publish(out=out / "study")
    for name in ("public", "ballots", "arbitrations"):
        (out / name).mkdir(mode=0o700)
    initial = collect(out, out=out / "initial")
    return dict(
        **info,
        initial_sha256=initial["summary_sha256"],
        study_sha256=study.roster().digest,
        planned_reviews=len(study.data.cases) * 2,
        model_calls=0,
        completed_reviews=0,
        report=str(Path(initial["directory"]) / "report.html"),
    )


def load(root: Path, expected=None) -> Study:
    directory(root)
    source = root / "study"
    prior = source / "previous.json"
    study = _load(
        source / "dataset.json", source / "rubric.json", prior if prior.exists() else None
    )
    study.publish(verify=source)
    if expected is not None and expected != study.roster().digest:
        raise ValueError("expected a different frozen study")
    return study


def _kit(request):
    """One recipient, one target. No roster, labels, other packets or raw notes."""
    buf = BytesIO()
    with ZipFile(buf, "w") as archive:
        for name, content in (
            ("packet.json", _json(request.model_dump())),
            ("review.html", ballots.form(request)),
            (
                "README.txt",
                (
                    "请仅打开 review.html，按证据独立填写。保存草稿后可以在同一页面载入。\n"
                    "导出后对照 packet.json 核对材料与投票，使用本机已登记的密钥签名。\n"
                    "只交回签名文件。不要发送密钥或草稿。\n"
                    "atlaseval calibration sign packet.json votes.json --private-key "
                    "KEY_DIR/reviewer.key --out " + request.digest[:16] + ".signed.json\n"
                    "把 votes.json 替换为实际导出的文件名，KEY_DIR 替换为密钥目录。\n"
                    "材料摘要 " + request.digest + "\n"
                ).encode(),
            ),
        ):
            entry = ZipInfo(name)
            entry.create_system = 3
            entry.external_attr = 0o600 << 16
            archive.writestr(entry, content)
    return buf.getvalue()


def dispatch(root, *, expected=None, verify=False):
    study = load(root, expected)
    keys = root / "public"
    directory(keys)
    reviewers = ballots.Reviewers(
        **{
            seat: ballots.load_public(keys / f"{seat}.json")
            for seat in ("first", "second", "arbiter")
        }
    )
    roster = study.roster(reviewers)
    kits = {}
    for role in ("first", "second"):
        for target in TARGETS:
            req, _ = ballots.packet(roster, study.data, target, role)
            kits[f"{role}-{target}.zip"] = _kit(req)
    output = "verify" if verify else "out"
    if not verify and (root / "handouts").exists():
        raise ValueError("handouts already exist, use --verify")
    info = panel._assignments(roster, study.data, study.previous, **{output: root / "assignments"})
    delivery = publish(
        dict(schema="atlaseval.handouts.v1", panel_sha256=roster.digest),
        kits,
        **{output: root / "handouts"},
    )
    return {
        **info,
        "handouts": delivery["directory"],
        "handouts_sha256": delivery["summary_sha256"],
    }


def _inbox(folder, snapshot=None):
    directory(folder)
    files = sorted(folder.iterdir())
    if any(not file.name.endswith(".signed.json") for file in files):
        raise ValueError(f"{folder.name} accepts only *.signed.json files")
    if snapshot is None:
        return files
    # Pin a previous round without treating newly arrived signatures as old votes.
    wanted = set(snapshot)
    return [file for file in files if fingerprint(read(file)) in wanted]


def collect(root, *, expected=None, panel_sha256=None, model_run=None, model_sha256=None, **output):
    study = load(root, expected)
    data = study.data
    separate(
        output.get("out"),
        *(
            root / child
            for child in ("study", "assignments", "ballots", "arbitrations", "public", "handouts")
        ),
        model_run,
    )
    snapshot = {}
    if output.get("verify") and output.get("summary_sha256"):
        raw = regular(output["verify"] / "summary.json")
        if sha(raw) != output["summary_sha256"]:
            raise ValueError("pinned result digest mismatch")
        snapshot = parse(raw)
        if not isinstance(snapshot, dict) or snapshot.get("schema") != "atlaseval.study-results.v1":
            raise ValueError("expected a review session summary")
    initial = _inbox(root / "ballots", snapshot.get("initial_sha256"))
    arbitration = _inbox(root / "arbitrations", snapshot.get("arbitration_sha256"))
    before_enrollment = snapshot.get("origin") == "awaiting_panel"
    assigned = not before_enrollment and (root / "assignments").exists()
    if assigned:
        frozen = dispatch(root, expected=expected, verify=True)
        if panel_sha256 and panel_sha256 != frozen["panel_sha256"]:
            raise ValueError("panel digest mismatch")
        roster = ballots.Panel.model_validate(read(root / "assignments" / "panel.json"))
        votes, disputes, first_hashes, arb_hashes = panel.signed_votes(
            roster, data, initial, arbitration
        )
    else:
        if (
            initial
            or arbitration
            or panel_sha256
            or (not before_enrollment and (root / "handouts").exists())
        ):
            raise ValueError("register the three public keys and dispatch before collecting votes")
        votes, disputes, first_hashes, arb_hashes = {}, {}, [], []
    model, origin, targets = None, None, set()
    if bool(model_run) != bool(model_sha256):
        raise ValueError("supply both --model-run and --model-sha256")
    if model_run:
        from .judging import verify

        result = verify(study, model_run, model_sha256)
        model, origin = result["model"], result["provider"]
        for target, ballot in result["ballots"].items():
            request, refs = study.packet(target)
            panel._store(votes, "model", request, refs, ballot)
            targets.add(target)
    stats, rows = tally(data, votes, targets)
    pending = sum(r["status"] == "disputed" for r in rows)
    complete = stats["completed_reviews"] == stats["planned_reviews"] and not pending
    summary = dict(
        schema="atlaseval.study-results.v1",
        origin="signed_panel" if assigned else "awaiting_panel",
        study_sha256=study.roster().digest,
        panel_sha256=roster.digest if assigned else None,
        dataset_sha256=data.digest,
        rubric_revision=study.rubric.revision,
        initial_sha256=first_hashes,
        arbitration_sha256=arb_hashes,
        model=model,
        model_origin=origin,
        model_sha256=model_sha256,
        model_decisions=sum(r["model"] is not None for r in rows),
        pending_disputes=pending,
        collection_complete=complete,
        **stats,
    )
    files = {"decisions.jsonl": jsonl(rows), "report.html": review_page(summary, rows)}
    for _, request, _ in disputes.values():
        if any(r["target"] == request.target and r["status"] == "disputed" for r in rows):
            files["arbiter-" + request.target + ".zip"] = _kit(request)
    return {
        **publish(summary, files, **output),
        "completed_reviews": stats["completed_reviews"],
        "planned_reviews": stats["planned_reviews"],
        "pending_disputes": pending,
        "model_decisions": summary["model_decisions"],
        "collection_complete": complete,
    }
