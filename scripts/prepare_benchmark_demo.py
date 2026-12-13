"""Create a tiny deterministic Git source for testing dispatch, never for ranking."""

import argparse
import json
import os
import subprocess
from pathlib import Path


def build(root: Path):
    repo = root / "repos/demo/total"
    root.mkdir(parents=True, exist_ok=False)
    repo.mkdir(parents=True)
    env = dict(
        PATH=os.environ["PATH"],
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
        GIT_AUTHOR_DATE="2000-01-01T00:00:00Z",
        GIT_COMMITTER_DATE="2000-01-01T00:00:00Z",
    )

    def git(*args):
        return subprocess.check_output(
            ["git", "-c", "user.name=AtlasEval", "-c", "user.email=atlas@example.invalid", *args],
            env=env,
            cwd=repo,
            text=True,
        ).strip()

    git("init", "-q", "--template=")
    (repo / "total.py").write_text("def total(a, b):\n    return a - b\n")
    git("add", "total.py")
    git("commit", "-qm", "Minimal public task")
    item = {
        "instance_id": "demo__total-1",
        "repo": "demo/total",
        "base_commit": git("rev-parse", "HEAD"),
        "problem_statement": "Fix total so it adds two integers. Edit total.py only.",
        "patch": "synthetic_reference",
        "test_patch": "synthetic_checks",
        "version": "1",
        "FAIL_TO_PASS": ["test_total"],
        "PASS_TO_PASS": [],
    }
    (root / "swe.json").write_text(json.dumps([item], indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    build(parser.parse_args().directory)
