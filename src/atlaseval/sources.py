"""Resolve trusted local Git objects once. Never share a writable checkout between trials."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from .adapters.atlas import host_python
from .domain import Agent, Experiment, GitSource, relative
from .storage import fingerprint, sha

LOCKFILES = {
    "uv.lock",
    "poetry.lock",
    "requirements.txt",
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "Cargo.lock",
    "go.sum",
}


@dataclass(frozen=True)
class Tree:
    files: dict[str, tuple[str, bytes]]
    identity: dict

    def export(self, dest: Path):
        dest.mkdir()
        for name, (mode, data) in self.files.items():
            p = dest / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
            p.chmod(0o700 if mode == "100755" else 0o600)
        return dest


def resolve(source: GitSource, *, local: Path | None = None) -> Tree:
    repo = local if local is not None else os.getenv(source.repo_env)
    if not repo or not Path(repo).is_dir():
        raise ValueError(f"set {source.repo_env} to a local repository")
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT") if k in os.environ}
    env.update(
        GIT_NO_LAZY_FETCH="1",
        GIT_ALLOW_PROTOCOL="",
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
    )

    def git(*args, data=b""):
        try:
            return subprocess.run(
                ["git", "--no-replace-objects", "-C", str(Path(repo).resolve()), *args],
                input=data,
                capture_output=True,
                timeout=60,
                check=True,
                env=env,
            ).stdout
        except subprocess.SubprocessError as exc:
            raise ValueError(f"cannot resolve local commit {source.commit}") from exc

    if git("cat-file", "-t", source.commit).strip() != b"commit":
        raise ValueError("expected a full commit object ID")
    entries = []
    total = 0
    for row in git("ls-tree", "-rlz", "--full-tree", source.commit).split(b"\0"):
        if not row:
            continue
        meta, name = row.split(b"\t", 1)
        mode, kind, oid, size = meta.split()
        name = relative(name.decode())
        if kind != b"blob" or mode not in (b"100644", b"100755") or ":" in name:
            raise ValueError("Git studies require regular files without submodules or symlinks")
        total += int(size)
        if len(entries) >= 20000 or total > 128 * 1024 * 1024:
            raise ValueError("Git source exceeds the 20,000 file or 128 MiB limit")
        entries.append((name, mode.decode(), oid, int(size)))
    raw = git("cat-file", "--batch", data=b"".join(e[2] + b"\n" for e in entries))
    pos = 0
    files = {}
    for name, mode, oid, n in entries:
        header = oid + b" blob " + str(n).encode() + b"\n"
        if not raw.startswith(header, pos):
            raise ValueError("Git blob mismatch")
        pos += len(header)
        files[name] = (mode, raw[pos : pos + n])
        pos += n + 1
    if pos != len(raw) or not files:
        raise ValueError("incomplete Git snapshot")
    hashes = {k: (mode, sha(data)) for k, (mode, data) in files.items()}
    return Tree(
        files,
        dict(
            commit=source.commit,
            tree=git("rev-parse", source.commit + "^{tree}").decode().strip(),
            source_sha256=fingerprint(hashes),
            file_count=len(files),
            locks={k: h for k, (_, h) in hashes.items() if Path(k).name in LOCKFILES},
        ),
    )


def entry(agent: Agent):
    if agent.kind == "command":
        return agent.command[int(agent.command[0] == "{python}")].removeprefix("{source}/")
    return "src/atlasos/__init__.py"


def interpreter(executable: str):
    # Capture installed versions, never pip configuration, credentials or dependency URLs.
    code = """import importlib.metadata as md, json, platform
print(json.dumps([platform.python_version(), sorted((d.name, d.version) for d in md.distributions())]))"""
    try:
        version, packages = json.loads(
            subprocess.run(
                [executable, "-I", "-B", "-c", code],
                check=True,
                capture_output=True,
                timeout=20,
                env={k: os.environ[k] for k in ("PATH", "SYSTEMROOT") if k in os.environ},
            ).stdout
        )
    except subprocess.SubprocessError as exc:
        raise ValueError("cannot inspect the selected Python interpreter") from exc
    return dict(python=version, packages_sha256=fingerprint(packages))


def _digest_file(path):
    with Path(path).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def prepare(exp: Experiment, allow_command: bool):
    trees = {}
    identities = {}
    interpreters = {}
    for a in exp.agents:
        identity = {"agent_sha256": fingerprint(a.model_dump()), "source": None}
        identities[a.name] = identity
        if a.kind == "http":
            identity["endpoint_sha256"] = fingerprint(os.environ[a.endpoint_env])
        if a.backend == "atlas":
            identity["sandbox_sha256"] = fingerprint(
                [os.getenv(k) for k in ("OPEN_SANDBOX_ENDPOINT", "ATLASOS_SANDBOX_IMAGE")]
            )
        if not a.source:
            if a.kind == "command":
                exe = sys.executable if a.command[0] == "{python}" else shutil.which(a.command[0])
                if exe and Path(exe).is_file():
                    identity["executable_sha256"] = _digest_file(exe)
                if a.command[0] == "{python}" and len(a.command) > 1:
                    script = Path(a.command[1])
                    if script.is_absolute() and script.is_file():
                        identity["entry_sha256"] = _digest_file(script)
            if a.backend == "atlas":
                # The environment selects the host for an unpinned, locally installed Atlas.
                identity["host_sha256"] = fingerprint([host_python(), os.getenv("ATLAS_BIN")])
            continue
        if not allow_command:
            raise ValueError("trusted Git code requires --allow-command")
        tree = resolve(a.source)
        if entry(a) not in tree.files:
            raise ValueError(f"missing entry point at {a.source.commit}")
        trees[a.name] = tree
        identity["source"] = tree.identity
        executable = (
            host_python()
            if a.backend == "atlas"
            else sys.executable
            if a.command[0] == "{python}"
            else None
        )
        if executable:
            if executable not in interpreters:
                interpreters[executable] = interpreter(executable)
            identity["interpreter"] = interpreters[executable]
    if exp.study:
        for name in exp.study.candidates:
            other = trees.get(name)
            base = trees.get(exp.study.baseline)
            if other and base and base.identity["locks"] != other.identity["locks"]:
                raise ValueError("dependency locks changed in a single-factor study")
    return trees, identities
