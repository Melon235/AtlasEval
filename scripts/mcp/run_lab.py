"""Run the offline two-container acceptance suite from two local checkouts, on Linux."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
EVAL = HERE.parents[1]


def invoke(args, env, *, cwd=EVAL, check=True, timeout=300):
    return subprocess.run(
        args, cwd=cwd, env=env, check=check, stdout=subprocess.PIPE, text=True, timeout=timeout
    )


def prepare(runtime, base, tmp, env):
    # Check for a local base before Docker tries to pull anything.
    base_id = invoke(
        ["docker", "image", "inspect", base, "--format", "{{.Id}}"], env
    ).stdout.strip()
    lock = tmp / "requirements.txt"
    versions = invoke(
        [
            "uv",
            "export",
            "--locked",
            "--offline",
            "--extra",
            "app",
            "--extra",
            "mcp",
            "--no-dev",
            "--no-emit-project",
            "--no-hashes",
            "--no-header",
        ],
        env,
        cwd=runtime,
    ).stdout
    lock.write_text(versions)
    vendor = tmp / "context"
    staged = invoke(
        [runtime / ".venv/bin/python", HERE / "stage_deps.py", lock, vendor / "site"], env
    )
    print(staged.stdout.strip(), flush=True)
    digest = hashlib.sha256(
        base_id.encode() + versions.encode() + (HERE / "Dockerfile").read_bytes()
    ).hexdigest()
    tag = "atlas-mcp-lab:" + digest[:16]
    invoke(
        [
            "docker",
            "build",
            "--network=none",
            "--pull=false",
            "--build-arg",
            "BASE=" + base,
            "--tag",
            tag,
            "--file",
            HERE / "Dockerfile",
            vendor,
        ],
        env,
    )
    image = invoke(["docker", "image", "inspect", tag, "--format", "{{.Id}}"], env).stdout.strip()
    return {
        "image": tag,
        "image_id": image,
        "base_image_id": base_id,
        "runtime_lock_sha256": hashlib.sha256((runtime / "uv.lock").read_bytes()).hexdigest(),
        "eval_lock_sha256": hashlib.sha256((EVAL / "uv.lock").read_bytes()).hexdigest(),
    }


def write(path, value):
    with path.open("x") as f:
        print(json.dumps(value, indent=2, ensure_ascii=False, sort_keys=True), file=f)


def source_hashes(runtime):
    from atlaseval.mcp_bench.protocol import digest

    def tree(root):
        files = {}
        for path in root.rglob("*"):
            if path.is_symlink():
                raise ValueError("test sources must not contain symlinks")
            if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
                files[path.relative_to(root).as_posix()] = hashlib.sha256(
                    path.read_bytes()
                ).hexdigest()
        return digest(files)

    return {"runtime": tree(runtime / "src"), "eval": tree(EVAL / "src"), "deployment": tree(HERE)}


def client_env(env, live):
    if not live:
        return env
    allowed = (
        "DEEPSEEK_API_KEY",
        "DEEPSEEK_BASE_URL",
        "ATLAS_EVAL_BUDGET_DIR",
        "HTTPS_PROXY",
        "https_proxy",
        "NO_PROXY",
        "no_proxy",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
    )
    return {**env, **{k: os.environ[k] for k in allowed if k in os.environ}}


def run_one(args, runtime, tmp, out, env, build_id):
    from atlaseval.mcp_bench.host_meter import host_meter
    from atlaseval.mcp_bench.live import provider_receipt

    out.mkdir(mode=0o700)
    keys = tmp / "private"
    command = [runtime / ".venv/bin/python", "-m", "atlaseval", "mcp"]
    identity = json.loads(invoke([*command, "init", keys], env).stdout)
    write(out / "identity.json", identity)
    (keys / "results").mkdir()
    (keys / "state").mkdir()
    env = {**env, "ATLAS_MCP_CASE": str(keys)}
    name = "atlasmcp-" + identity["session"][:16]
    compose = [
        "docker",
        "compose",
        "--env-file",
        os.devnull,
        "--project-name",
        name,
        "--file",
        HERE / "compose.yaml",
    ]
    try:
        invoke([*compose, "up", "-d", "fixture"], env)
        enabled = args.simulate_provider or args.deepseek
        with host_meter(
            keys / "client", session=identity["session"], live=args.deepseek, enabled=enabled
        ) as meter:
            run = invoke(
                [
                    *compose,
                    "run",
                    "--no-deps",
                    "--rm",
                    "-T",
                    "--env",
                    "ATLAS_MCP_BUILD_SHA256=" + build_id,
                    "agent",
                    "run",
                    "/keys",
                    "--out",
                    "/results/acceptance",
                    "--samples",
                    str(args.samples),
                    "--concurrency",
                    str(args.concurrency),
                    *(["--host-meter"] if enabled else []),
                ],
                env,
                check=False,
                timeout=600,
            )
    finally:
        invoke([*compose, "down", "--timeout", "5"], env)
    result = keys / "results/acceptance"
    if run.returncode not in (0, 1) or not (result / "seal.json").is_file():
        failure = result / "failure.json"
        if failure.is_file() and not failure.is_symlink():
            write(out / "failure.json", json.loads(failure.read_text()))
        raise ValueError("MCP run incomplete")
    reported = json.loads(run.stdout)
    if meter is not None:
        receipt = reported["metrics"]["provider"]
        if receipt != provider_receipt(meter, receipt["roles"]):
            raise ValueError("Host metering differs from the reported usage")
        if args.deepseek and reported["passed"] and not reported["live_verified"]:
            raise ValueError("live evidence missing")
    check = [
        *command,
        "verify",
        result,
        "--key",
        identity["public_key"],
        "--expected-sha256",
        reported["seal_sha256"],
    ]
    verified = invoke(check, env, check=False)
    if (
        verified.returncode != run.returncode
        or json.loads(verified.stdout) != reported
        or reported["session"] != identity["session"]
        or reported["build_sha256"] != build_id
        or reported["passed"] != (run.returncode == 0)
    ):
        raise ValueError("independent MCP verification failed")
    shutil.copytree(result, out / "acceptance")
    write(out / "result.json", reported)
    print(
        f"{out.name}  {reported['checks_passed']}/{reported['checks_total']}  "
        f"p95 {reported['metrics']['latency'].get('p95_ms')} ms  {reported['seal_sha256']}",
        flush=True,
    )
    return reported["passed"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runtime", type=Path, help="AtlasRuntime checkout with its locked .venv")
    parser.add_argument("out", type=Path, help="new output directory")
    parser.add_argument("--base", default="python:3.12", help="local Python 3.12 image with git")
    parser.add_argument("--samples", type=int, default=100)
    parser.add_argument("--concurrency", type=int, default=5)
    parser.add_argument("--repeat", type=int, default=1)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--simulate-provider", action="store_true")
    modes.add_argument(
        "--deepseek",
        action="store_true",
        help="Opt in to one paid host-side run against the existing atlas-eval budget",
    )
    args = parser.parse_args()
    if args.deepseek and args.repeat != 1:
        parser.error("use one trial for the paid model")
    if not (100 <= args.samples <= 150 and 2 <= args.concurrency <= 10 and 1 <= args.repeat <= 10):
        parser.error("use 100–150 samples, 2–10 workers and 1–10 trials")
    if not sys.platform.startswith("linux") or os.getuid() == 0:
        parser.error("run as the non-root owner of the two Linux checkouts")
    os.umask(0o077)
    runtime = args.runtime.resolve(strict=True)
    if Path(sys.prefix).resolve() != (runtime / ".venv").resolve():
        parser.error("run this script with the AtlasRuntime .venv/bin/python interpreter")
    sys.path.insert(0, str(EVAL / "src"))
    out = args.out.absolute()
    if out.exists() or out.is_symlink():
        parser.error("use a new output directory")
    # No model key, real budget, production MCP token or .env belongs in the lab.
    env = {
        k: os.environ[k]
        for k in (
            "PATH",
            "HOME",
            "DOCKER_HOST",
            "DOCKER_CONTEXT",
            "XDG_RUNTIME_DIR",
            "UV_CACHE_DIR",
            "DOCKER_CONFIG",
        )
        if k in os.environ
    }
    target = (
        env.get("DOCKER_HOST")
        or invoke(
            ["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"], env
        ).stdout.strip()
    )
    if not target.startswith("unix:///"):
        parser.error("local Docker socket required for private bind mounts")
    env.pop("DOCKER_CONTEXT", None)
    env.update(
        DOCKER_HOST=target,
        UV_OFFLINE="1",
        PYTHONDONTWRITEBYTECODE="1",
        PYTHONPATH=str(EVAL / "src"),
        ATLAS_MCP_UID=str(os.getuid()),
        ATLAS_MCP_GID=str(os.getgid()),
        ATLAS_RUNTIME_SRC=str(runtime / "src"),
        ATLAS_EVAL_SRC=str(EVAL / "src"),
    )
    if args.deepseek:
        status = invoke(
            [runtime / ".venv/bin/python", "-m", "atlaseval", "mcp", "live-check"],
            client_env(env, True),
            check=False,
        )
        if status.returncode != 0:
            print(status.stdout, end="", file=sys.stderr)
            return 2
    out.mkdir(mode=0o700, parents=True)
    with tempfile.TemporaryDirectory(prefix="mcp-build-") as stage:
        build = prepare(runtime, args.base, Path(stage), env)
    build["client"] = "container"
    build["host_meter"] = args.deepseek or args.simulate_provider
    build["trials"] = args.repeat
    build["sources"] = source_hashes(runtime)
    build["samples"] = args.samples
    build["concurrency"] = args.concurrency
    build["mode"] = (
        "deepseek" if args.deepseek else ("simulated" if args.simulate_provider else "scripted")
    )
    from atlaseval.mcp_bench.aggregate import aggregate
    from atlaseval.mcp_bench.protocol import digest

    write(out / "build.json", build)
    env["ATLAS_MCP_IMAGE"] = build["image"]
    success = True
    for i in range(1, args.repeat + 1):
        with tempfile.TemporaryDirectory(prefix="mcp-private-") as tmp:
            passed = run_one(args, runtime, Path(tmp), out / f"run-{i:02d}", env, digest(build))
            success = success and passed
        if source_hashes(runtime) != build["sources"]:
            raise ValueError("MCP source files changed during the run")
    batch = aggregate(out)
    write(out / "aggregate.json", batch)
    print("Batch SHA-256", batch["aggregate_sha256"])
    return 0 if success else 1


if __name__ == "__main__":
    raise SystemExit(main())
