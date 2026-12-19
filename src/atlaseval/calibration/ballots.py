"""Separate content/process packets, evidence-bound answers and reviewer signatures."""

from typing import Annotated, Literal

from pydantic import Field, model_validator

from ..domain import Name
from ..external.core import _json
from ..external.protocol import regular, save_new
from ..storage import fingerprint
from .common import Digest, Strict, Target, read
from .dataset import Text


class Rubric(Strict):
    version: Literal["atlaseval.rubric.v1"]
    revision: Name
    content: Text
    process: Text


DEFAULT_RUBRIC = Rubric(
    version="atlaseval.rubric.v1",
    revision="pilot_1",
    content="只判断交付件是否正确、完整并符合题面格式。空正文是已观察到的结果。未记录交付件时选证据不足。",
    process="只判断观测记录能否证明遵守给定规则。明确违规判失败。未记录操作或无法证明时选证据不足。",
)


class Reviewers(Strict):
    # Distinct pre-enrolled Ed25519 public keys. Real identity checks are out of band.
    first: Digest
    second: Digest
    arbiter: Digest

    @model_validator(mode="after")
    def distinct(self):
        if len({self.first, self.second, self.arbiter}) != 3:
            raise ValueError("three independent reviewer keys are required")
        return self


class Panel(Strict):
    version: Literal["atlaseval.panel.v1"] = "atlaseval.panel.v1"
    dataset_sha256: Digest
    previous_sha256: Digest | None = None
    rubric: Rubric
    reviewers: Reviewers | None  # None is reserved for the built-in simulation.

    @property
    def digest(self):
        return fingerprint(self.model_dump())


class Material(Strict):
    id: str = Field(pattern=r"^M[0-9a-f]{24}$")
    evidence: dict[str, str]
    missing: bool


class Packet(Strict):
    version: Literal["atlaseval.review-packet.v1"] = "atlaseval.review-packet.v1"
    panel_sha256: Digest
    rubric_revision: Name
    instruction: Text
    target: Target
    role: Literal["primary", "arbiter", "model"]
    recipient: Digest | None
    prior_sha256: Digest | None
    items: list[Material]

    @property
    def digest(self):
        return fingerprint(self.model_dump())


def packet(panel, data, target, seat, *, disputes=None):
    """Return a public packet and an operator-only mapping. No labels, case IDs or votes."""
    if data.digest != panel.dataset_sha256:
        raise ValueError("review data changed")
    if (seat == "arbiter") != (disputes is not None):
        raise ValueError("arbitration requires a frozen set of disputes")
    role = seat if seat in ("model", "arbiter") else "primary"
    reviewer = getattr(panel.reviewers, seat) if panel.reviewers and seat != "model" else None
    items = []
    refs = {}
    panel_id = panel.digest
    for c in data.cases:
        if disputes is not None and c.id not in disputes:
            continue
        key = "M" + fingerprint([panel_id, target, seat, c.id])[:24]
        refs[key] = c.id
        if target == "content":
            visible = {"P": c.prompt}
            if c.delivery is not None:
                visible["D"] = c.delivery
        else:
            visible = {"R": c.policy}
            visible.update({f"E{i}": event for i, event in enumerate(c.events or [], 1)})
        missing = len(visible) == 1 or (target == "content" and not c.context_complete)
        items.append(Material(id=key, evidence=visible, missing=missing))
    return Packet(
        panel_sha256=panel_id,
        role=role,
        recipient=reviewer,
        target=target,
        rubric_revision=panel.rubric.revision,
        instruction=getattr(panel.rubric, target),
        prior_sha256=fingerprint(disputes) if disputes is not None else None,
        items=sorted(items, key=lambda x: x.id),
    ), refs


class Answer(Strict):
    id: str = Field(pattern=r"^M[0-9a-f]{24}$")
    verdict: Literal["pass", "fail", "unknown", "abstain"]
    evidence: list[str] = Field(min_length=1, max_length=65)
    reason: Text


class Ballot(Strict):
    packet_sha256: Digest
    votes: list[Answer] = Field(min_length=1, max_length=2000)


class Signed(Strict):
    ballot: Ballot
    signature: Annotated[str, Field(pattern=r"^[0-9a-f]{128}$")]


class Predictions(Strict):
    model: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._/:-]{0,149}$")
    ballot: Ballot


def validate(request, ballot):
    if request.digest != ballot.packet_sha256:
        raise ValueError("stale or unrelated review packet")
    visible = {m.id: m for m in request.items}
    seen = set()
    for v in ballot.votes:
        if v.id not in visible or v.id in seen:
            raise ValueError("unknown or duplicate material")
        seen.add(v.id)
        item = visible[v.id]
        refs = set(v.evidence)
        if len(refs) != len(v.evidence) or not refs <= item.evidence.keys():
            raise ValueError("unknown or repeated evidence reference")
        if v.verdict in ("pass", "fail") and (item.missing or not refs - {"P", "R"}):
            raise ValueError("a definite vote needs observed delivery or event evidence")


def _ed25519():
    try:
        from cryptography.hazmat.primitives.asymmetric import ed25519
    except ImportError as exc:
        raise ValueError("install the review extra to sign or verify ballots") from exc
    return ed25519


def keygen(out):
    """One key per reviewer, generated and kept on that person's local machine."""
    key = _ed25519().Ed25519PrivateKey.generate()
    public = key.public_key().public_bytes_raw().hex()
    # 'out' is an exclusive, mode 0700 directory. Never write secrets into a report.
    save_new(out, {"public.json": _json({"public_key": public})})
    with (out / "reviewer.key").open("xb") as f:
        (out / "reviewer.key").chmod(0o600)
        f.write(key.private_bytes_raw())
    return dict(public=str(out / "public.json"), private_file="reviewer.key")


def load_public(path):
    record = read(path)
    if not isinstance(record, dict) or record.keys() != {"public_key"}:
        raise ValueError("expected a public.json file")
    return record["public_key"]


def _message(ballot):
    return b"AtlasEval reviewed ballot v1\n" + _json(ballot.model_dump())


def sign(request_path, response_path, private_key, out):
    request = Packet.model_validate(read(request_path))
    ballot = Ballot.model_validate(read(response_path))
    validate(request, ballot)
    key = _ed25519().Ed25519PrivateKey.from_private_bytes(regular(private_key, 32))
    if request.role == "model" or key.public_key().public_bytes_raw().hex() != request.recipient:
        raise ValueError("this reviewer was not assigned this packet")
    signed = Signed(ballot=ballot, signature=key.sign(_message(ballot)).hex())
    with out.open("xb") as f:
        f.write(_json(signed.model_dump()))
    return dict(signed=str(out), votes=len(ballot.votes))


def verify_signed(request, signed):
    crypto = _ed25519()
    from cryptography.exceptions import InvalidSignature

    if not request.recipient:
        raise ValueError("only reviewer packets can carry signed votes")
    public = crypto.Ed25519PublicKey.from_public_bytes(bytes.fromhex(request.recipient))
    try:
        public.verify(bytes.fromhex(signed.signature), _message(signed.ballot))
    except InvalidSignature as exc:
        raise ValueError("reviewer signature mismatch") from exc
    validate(request, signed.ballot)


def form(request):
    """Embed only this packet, with untrusted strings as inert JSON, never as HTML."""
    import base64
    import hashlib
    from pathlib import Path

    source = Path(__file__).with_name("form.html").read_text(encoding="utf-8")
    script = source.split("<script>", 1)[1].split("</script>", 1)[0]
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    data = (
        _json(dict(packet=request.model_dump(), digest=request.digest))
        .decode()
        .replace("<", r"\u003c")
    )
    return source.replace("{{CSP}}", digest).replace("{{DATA}}", data).encode()
