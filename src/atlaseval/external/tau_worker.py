"""Run under the optional τ² interpreter. Only visible messages cross the agent boundary."""

import json
import os
import sys
from pathlib import Path

# Run with -I. Import our local handoff module, never code in the task directory.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from handoff import mailbox, turn  # noqa: E402


def main():
    from tau2.agent.base_agent import HalfDuplexAgent
    from tau2.data_model.message import AssistantMessage, ToolCall
    from tau2.evaluator.evaluator import EvaluationType
    from tau2.orchestrator.orchestrator import Orchestrator
    from tau2.runner import build_environment, build_user, get_tasks, run_simulation
    from tau2.utils import llm_utils

    params = json.loads((mailbox() / "parameters.json").read_bytes())
    domain = params["domain"]
    task = get_tasks(domain, task_split_name=params["split"], task_ids=[params["id"]])[0]
    env = build_environment(domain)
    # Route simulator and auxiliary evaluation calls through a separate
    # short-lived meter, without giving the upstream package a provider key.
    complete = llm_utils.completion

    def metered(**kwargs):
        kwargs.update(
            model="openai/" + params["model"],
            api_base=os.environ["OPENAI_BASE_URL"],
            api_key=os.environ["OPENAI_API_KEY"],
            num_retries=0,
            caching=False,
        )
        return complete(**kwargs)

    llm_utils.completion = metered

    class Bridge(HalfDuplexAgent[list]):
        ordinal = 0

        def get_init_state(self, message_history=None):
            return list(message_history or [])

        def generate_next_message(self, message, state):
            state.append(message)
            public = {
                "policy": self.domain_policy,
                "tools": [t.openai_schema for t in self.tools],
                "messages": [
                    m.model_dump(
                        mode="json",
                        include={"role", "content", "tool_calls", "tool_call_id", "name"},
                    )
                    for m in state
                ],
            }
            action = turn(self.ordinal, public)
            self.ordinal += 1
            calls = None
            if "tool" in action:
                calls = [
                    ToolCall(
                        id=f"call_{self.ordinal}",
                        name=action["tool"],
                        arguments=action["arguments"],
                        requestor="assistant",
                    )
                ]
            reply = AssistantMessage.text(action.get("message", ""), tool_calls=calls)
            state.append(reply)
            return reply, state

    agent = Bridge(tools=env.get_tools(), domain_policy=env.get_policy())
    user = build_user("user_simulator", env, task, llm="openai/" + params["model"])
    orch = Orchestrator(
        domain=domain,
        agent=agent,
        user=user,
        environment=env,
        task=task,
        max_steps=params["max_steps"],
        max_errors=5,
        seed=params["index"] + 42,
    )
    result = run_simulation(orch, evaluation_type=EvaluationType.ALL)
    record = result.model_dump(
        mode="json", include={"id", "task_id", "termination_reason", "reward_info"}
    )
    record["trial"] = params["index"]
    native = {
        "info": {
            "environment_info": {"domain_name": domain, "policy": env.get_policy()},
            "user_info": {"implementation": "user_simulator", "llm": params["model"]},
            "agent_info": {"implementation": "atlaseval-dialogue"},
            "num_trials": params["samples"],
            "max_steps": params["max_steps"],
        },
        "tasks": [task.model_dump(mode="json")],
        "simulations": [record],
    }
    (mailbox() / "result.json").write_text(json.dumps(native, allow_nan=False))


if __name__ == "__main__":
    main()
