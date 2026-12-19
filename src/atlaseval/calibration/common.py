"""Strict local inputs and deterministic, independently verifiable output bundles."""

from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from ..external.core import _json
from ..external.protocol import check_files, parse, regular, save_new
from ..storage import sha

Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Label = Literal["pass", "fail", "unknown"]
Target = Literal["content", "process"]
TARGETS = ("content", "process")


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, allow_inf_nan=False)


def ratio(numerator, denominator):
    return numerator / denominator if denominator else None


def read(path: Path):
    return parse(regular(path, 32 * 1024**2))


def publish(summary, files, *, out=None, verify=None, summary_sha256=None):
    """Bind every artifact, not just the visible report. Never update in place."""
    if bool(out) == bool(verify) or (summary_sha256 and not verify):
        raise ValueError("choose --out or --verify [--summary-sha256 DIGEST]")
    data = {
        **summary,
        "auto_apply": False,
        "artifacts": {name: sha(raw) for name, raw in files.items()},
    }
    contents = {**files, "summary.json": _json(data)}
    digest = sha(contents["summary.json"])
    if verify:
        if summary_sha256 and summary_sha256 != digest:
            raise ValueError("pinned summary digest mismatch")
        check_files(verify, contents)
    else:
        save_new(out, contents)
    return {
        "summary_sha256": digest,
        "directory": str(out or verify),
        "verified": bool(verify),
    }


def separate(out, *folders):
    """Do not add new files to a verified or frozen input bundle."""
    if out and any(d and out.resolve().is_relative_to(d.resolve()) for d in folders):
        raise ValueError("use an output directory outside the sealed inputs")
