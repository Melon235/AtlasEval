"""Create an offline P0 launch record using local versioned code and private tasks."""

import argparse
import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml

from atlaseval.adapters.atlas_dag import READ_ONLY_HINT, WRITER_HINT_SHA256
from atlaseval.config import load
from atlaseval.engine import plan
from atlaseval.storage import fingerprint, sha
from atlaseval.tasks import prepare

REPO = Path(__file__).resolve().parents[1]


def revision(root):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=root, text=True, timeout=20).strip()

    if git("status", "--porcelain"):
        raise ValueError("record changes in version control before freezing the study")
    return git("rev-parse", "HEAD")


def freeze(runtime):
    config = REPO / "configs/p0.yaml"
    spec = yaml.safe_load((REPO / "docs/p0-study.yaml").read_text())
    exp = load(config)
    atlas = revision(runtime)
    if atlas != spec["revisions"]["runtime"]:
        raise ValueError("unexpected runtime revision")
    with TemporaryDirectory() as d:
        suite = [prepare(k, Path(d) / k, exp.cases) for k in exp.tasks]
        for key in ("input_digest", "checker_digest", "problem"):
            if len({getattr(t, key) for t in suite}) != len(suite):
                raise ValueError(f"duplicate {key}")
        exp.study.check_split({t.id: t.problem for t in suite})
        matrix = fingerprint([exp.model_dump(), [t.model_dump() for t in suite]])
    if len(plan(exp)) != spec["schedule"]["expected_trials"]:
        raise ValueError("unexpected number of trials")
    return dict(
        eval_commit=revision(REPO),
        atlas_commit=atlas,
        matrix_digest=matrix,
        writer_sha256=WRITER_HINT_SHA256,
        readonly_sha256=sha(READ_ONLY_HINT.encode()),
        run_limit_cny=exp.gateway.run_cost,
        config_sha256=sha(config.read_bytes()),
        protocol_sha256=fingerprint(spec),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    record = freeze(args.runtime)
    with args.out.open("x", encoding="utf-8") as handle:
        json.dump(record, handle, indent=2)
        handle.write("\n")
    print("Offline launch record", args.out)
