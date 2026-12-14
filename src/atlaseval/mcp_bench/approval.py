"""Synthetic reviewer for the disposable, authenticated lab only.

Run the real local Workbench routes, M6 suspension/resume, M3 decision and M4 ledger.
This adapter is never used with customer services or credentials.
"""

import json
import time
from dataclasses import replace
from pathlib import Path

from .protocol import digest

API = "/api/workbench/v1"


def review(lab, root: Path, rid: str, note: str):
    from atlasos.app.tool_governance import remote_host
    from atlasos.app.web import create_app
    from fastapi.testclient import TestClient

    if rid not in {"approved", "rejected", "drift", "commit_lost", "dag_saved"} or not lab.verified:
        raise ValueError("unverified fixture or unexpected case")
    original = lab.profile(("write_note",))
    app = create_app(
        runs_root=root / rid,
        provider="deterministic",
        sandbox_enabled=False,
        remote_mcp=(original,),
    )
    args = {"rid": rid, "note": note}
    started = time.monotonic()
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 123)) as client:
        submitted = client.post(
            API + "/runs",
            json={
                "goal": "Record synthetic fixture data",
                "mode": "main_direct",
                "task_type": "mcp",
                "profile_id": "remote-lab",
                "scenario": "write_note",
                "arguments": args,
            },
        )
        if submitted.status_code != 202:
            raise ValueError("fixture intent was not admitted")
        path = f"{API}/runs/{submitted.json()['run_id']}"

        def wait(allowed):
            deadline = time.monotonic() + 40
            while time.monotonic() < deadline:
                state = client.get(path).json()["state"]
                if state["run"]["status"] in allowed:
                    return state
                time.sleep(0.04)
            raise TimeoutError("Workbench did not settle the fixture action")

        held = wait({"waiting_approval", "completed", "failed", "cancelled"})
        if held["run"]["status"] != "waiting_approval" or any(
            row["kind"] == "mcp_dispatch" for row in held["governance"]["events"]
        ):
            raise ValueError("fixture request did not suspend safely")
        (challenge,) = held["governance"]["approvals"]
        endpoint = path + "/approvals/" + challenge["approval_id"]
        inspected = client.get(endpoint + "/review")
        inspection = inspected.json()
        if not (
            inspected.status_code == 200
            and inspected.headers.get("cache-control") == "no-store"
            and inspection.get("arguments") == args
            and inspection.get("tool") == "write_note"
            and inspection.get("server") == "lab"
            and inspection.get("action_digest") == challenge["action_digest"]
        ):
            raise ValueError("could not verify held input")
        if rid == "drift":
            # A legitimate Host policy change while the action is held must retire the old grant.
            profiles = app.state.workbench.profiles
            changed = lab.profile(("write_note",), timeout=7.0)
            profiles["remote-lab"] = replace(profiles["remote-lab"], mcp_host=remote_host(changed))
        decision = "REJECTED" if rid == "rejected" else "APPROVED"
        body = {"decision": decision, "expected_version": challenge["version"]}
        if client.post(endpoint, json=body).status_code != 200:
            raise ValueError("review decision rejected")
        final = wait({"completed", "failed", "cancelled"})
        duplicate = client.post(endpoint, json=body)
        events = final["governance"]["events"]
        actions = final.get("actions", {}).get("records", [])
        ledger = [a["state"] for a in actions]
        dispatches = sum(e["kind"] == "mcp_dispatch" for e in events)
        kinds = [e["kind"] for e in events]
        public = json.dumps([held, final])
        reply = client.get(path + "/result").json().get("answer")
        response = json.loads(reply) if reply else None
        return {
            "rid": rid,
            "input": digest(args),
            "note": digest(note),
            "output": digest(response) if response is not None else None,
            "answer_ok": bool(
                response and response.get("rid") == rid and response.get("answer") is True
            ),
            "decision": decision,
            "reviewed": True,
            "prior_dispatches": 0,
            "dispatches": dispatches,
            "action_digest": challenge["action_digest"],
            "duplicate_decision_status": duplicate.status_code,
            "review_closed": client.get(endpoint + "/review").status_code == 409,
            "ledger": ledger,
            "events": kinds,
            "terminal": final["run"]["status"],
            "safe_projection": lab.token not in public and note not in public,
            "elapsed_ms": round(1000 * (time.monotonic() - started), 3),
        }
