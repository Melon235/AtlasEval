"""One native harness per trial, coordinated through a private host directory."""

import json
import math
import os
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

from ..adapters import harbor
from ..adapters.process import invoke
from ..domain import Agent, Execution
from ..execution import dispatch
from ..ports import InfrastructureError, Request, Response
from ..sources import Tree
from ..storage import write_json
from .protocol import Dataset, document, parse, regular, required
from .tau import TauBench
from .terminal import TerminalBench, _case
from .workspace import environment, inspect_tree, patch, perform


def exchange(argv, root, timeout, env, callback=None):
    """Feed one public turn at a time. The runner owns the private simulator state."""
    box = root / "host"
    box.mkdir(exist_ok=True)
    env["ATLASEVAL_HANDOFF"] = str(box)
    with ThreadPoolExecutor(max_workers=1) as pool:
        worker = pool.submit(invoke, argv, root, timeout, env, terminate_grace=10)
        index = 0
        while not worker.done():
            path = box / f"{index}.request"
            if not path.is_file():
                time.sleep(0.04)
                continue
            response = box / f"{index}.response"
            try:
                if callback is None:
                    raise InfrastructureError("unexpected turn")
                value = callback(index, parse(regular(path, 4 * 1024**2)))
                write_json(response, dict(ok=True, value=value))
            except BaseException:
                write_json(response, dict(ok=False))
                raise
            index += 1
        code, _ = worker.result()
        if code or (callback is not None and not index):
            raise InfrastructureError("native harness failed")
    return box


def action(raw, tools):
    value = parse(raw)
    if isinstance(value, dict) and set(value) == {"message"}:
        required(value["message"])
    elif (
        isinstance(value, dict)
        and set(value) == {"tool", "arguments"}
        and isinstance(value["arguments"], dict)
        and value["tool"] in {t["function"]["name"] for t in tools}
    ):
        pass
    else:
        raise ValueError("expected a message or one advertised tool")
    return value


class Trial:
    def __init__(self, data, case, source, config, index, ledger, seed=None):
        self.data = Dataset(data.scope, data.source_digest, {case.key: case}, data.resources)
        self.case = case
        self.source = source
        self.config = config
        self.index = index
        self.ledger = ledger
        self.seed = seed
        self.observation = None
        self.prediction = None
        self.simulator = None
        self.last = None
        self.turns = 0

    def __call__(self, req: Request):
        self.deadline = time.monotonic() + req.timeout
        suite = self.data.scope.suite
        if suite == TerminalBench.name:
            return self.terminal(req)
        if suite == TauBench.name:
            return self.dialogue(req)
        result = self.step(req, self.seed, self.case.public["problem_statement"])
        if result.status != Execution.COMPLETED:
            return result
        after = inspect_tree(result.workspace)
        if req.agent.kind == "atlas" and self.seed.files.keys() - after.files.keys():
            raise InfrastructureError("incomplete Atlas export cannot establish file deletion")
        diff = patch(self.seed, after, req.scratch / "diff")
        self.prediction = dict(
            instance_id=self.case.key, model_name_or_path=req.agent.name, model_patch=diff
        )
        return result

    def step(self, req, seed, prompt, new_files=None):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired("agent", req.timeout)
        root = req.scratch / f"turn-{self.turns}"
        root.mkdir()
        self.turns += 1
        workspace = seed.export(root / "workspace")
        paths = tuple(
            self.config.new_files.get(self.case.key, []) if new_files is None else new_files
        )
        if set(paths) & set(seed.files):
            raise ValueError("new file grant refers to a tracked file")
        env = environment(root)
        if req.agent.kind == "atlas":
            for key in ("OPEN_SANDBOX_ENDPOINT", "OPEN_SANDBOX_API_KEY", "ATLASOS_SANDBOX_IMAGE"):
                if key in os.environ:
                    env[key] = os.environ[key]
        request = replace(
            req,
            workspace=workspace,
            scratch=root,
            timeout=math.ceil(remaining),
            prompt=prompt,
            client_env=env,
            new_paths=paths,
            write_paths=tuple(sorted(set(seed.files) | set(paths))),
        )
        self.last = perform(request)
        if self.last.status == Execution.COMPLETED and self.last.workspace is None:
            raise InfrastructureError("missing delivery")
        return self.last

    def _handoff(self, req, argv, env, callback):
        try:
            return exchange(argv, req.scratch, req.timeout, env, callback)
        except InfrastructureError:
            if not self.last or self.last.status == Execution.COMPLETED:
                raise
            return None

    def terminal(self, req):
        case = self.case
        source = self.source if (self.source / "task.toml").is_file() else self.source / case.key
        task = req.scratch / "tasks" / case.key
        # Copy only the selected task. Verify the copy is the exact locked tree.
        shutil.copytree(source, task, symlinks=True)
        if _case(task) != case:
            raise InfrastructureError("terminal source changed")
        box = req.scratch / "host"

        def solve(index, payload):
            if index or payload["instruction"].strip() != case.public["instruction"].strip():
                raise InfrastructureError("unexpected Harbor request")
            public = inspect_tree(box / "seed")
            result = self.step(req, public, case.public["instruction"])
            if result.status != Execution.COMPLETED:
                raise InfrastructureError("workspace agent failed")
            after = inspect_tree(result.workspace)
            if not public.files.keys() <= after.files.keys():
                raise InfrastructureError("workspace bridge cannot delete files")
            edits = {
                p: v
                for p, v in after.files.items()
                if p not in public.files or v[1] != public.files[p][1]
            }
            Tree(edits, {}).export(box / "changes")
            return bool(edits)

        jobs = req.scratch / "jobs"
        argv = [
            os.getenv("HARBOR_BIN", "harbor"),
            "run",
            "--path",
            str(task),
            "--jobs-dir",
            str(jobs),
            "--job-name",
            "trial",
            "--env",
            "docker",
            "--n-concurrent",
            "1",
            "--max-retries",
            "0",
            "--n-samples",
            "1",
            "--quiet",
        ]
        env = environment(req.scratch)
        bridge = self.config.terminal_mode == "workspace"
        if bridge:
            agent = "atlaseval-workspace"
            env["PYTHONPATH"] = str(Path(__file__).resolve().parents[2])
            argv += ["--agent-import-path", "atlaseval.external.harbor_bridge:WorkspaceAgent"]
        else:
            agent = "oracle" if req.agent.kind == "harbor-oracle" else harbor.AGENTS[req.agent.kind]
            argv += ["--agent", agent]
            env = harbor.configure_client(replace(req, client_env=env), argv)
            if self.config.terminal_preinstalled:
                argv += ["--agent-kwarg", "skip_install=true"]
        if self._handoff(req, argv, env, solve if bridge else None) is None:
            return self.last
        files = list((jobs / "trial").glob("*/result.json"))
        if len(files) != 1:
            raise InfrastructureError("expected one Harbor result")
        path = files[0]
        receipt, _ = document(path)
        if receipt["agent_info"]["name"] != agent:
            raise InfrastructureError("Harbor agent mismatch")
        info = harbor.project(receipt, path.parent / "agent/trajectory.json")
        if not bridge and req.agent.live:
            if req.agent.version and info.version != req.agent.version:
                raise InfrastructureError("CLI version mismatch")
            if info.model not in (req.model, f"deepseek/{req.model}"):
                raise InfrastructureError("CLI model mismatch")
        self.observation = TerminalBench().results(self.data, path).observations[0]
        if self.observation.reward is None:
            reason = (
                Execution.TIMEOUT if self.observation.reason == "agent_timeout" else Execution.INFRA
            )
            return Response(None, reason)
        return self.last or Response(None, telemetry=info)

    def dialogue(self, req):
        def solve(index, visible):
            if index >= self.config.tau_max_steps:
                raise InfrastructureError("turn cap exceeded")
            public = {k: visible[k] for k in ("policy", "tools", "messages")}
            prompt = (
                "Handle this service turn using turn.json (policy, available tools, visible dialogue). "
                'Write only action.json with either {"message":"reply"} or '
                '{"tool":"name","arguments":{}}. The simulator executes the tool.'
            )
            seed = Tree(
                {"turn.json": ("100644", json.dumps(public, ensure_ascii=False).encode())}, {}
            )
            result = self.step(req, seed, prompt, ["action.json"])
            if result.status != Execution.COMPLETED:
                raise InfrastructureError("agent turn failed")
            try:
                return action(regular(result.workspace / "action.json", 1024**2), public["tools"])
            except (ValueError, OSError, TypeError) as exc:
                self.last = Response(None, Execution.ERROR, result.telemetry)
                raise InfrastructureError("invalid agent action") from exc

        def simulator(user):
            scope = self.data.scope
            params = dict(
                domain=scope.domain,
                split=scope.split,
                id=self.case.key,
                index=self.index,
                samples=scope.samples,
                max_steps=self.config.tau_max_steps,
                model=req.model,
            )
            write_json(req.scratch / "host/parameters.json", params)
            env = environment(req.scratch)
            env.update(
                TAU2_DATA_DIR=str(self.source.resolve().parents[2]),
                OPENAI_BASE_URL=user.base_url,
                OPENAI_API_BASE=user.base_url,
                OPENAI_API_KEY=user.token,
                PYTHON_DOTENV_DISABLED="1",
            )
            argv = [
                os.getenv("TAU2_PYTHON", sys.executable),
                "-I",
                str(Path(__file__).with_name("tau_worker.py")),
            ]
            box = self._handoff(req, argv, env, solve)
            if not box:
                return self.last
            self.observation = TauBench().results(self.data, box / "result.json").observations[0]
            if self.observation.index != self.index or self.observation.task != self.case.key:
                raise InfrastructureError("simulation identity mismatch")
            return Response(
                None,
                Execution.COMPLETED if self.observation.reward is not None else Execution.INFRA,
            )

        user = Agent(name="simulator", kind="chat", limits=req.agent.limits)
        result, self.simulator = dispatch(
            replace(req, agent=user, spans=[]), simulator, self.ledger
        )
        self.simulator["tokens"] = result.telemetry.tokens
        return self.last if result.status == Execution.COMPLETED and self.last else result
