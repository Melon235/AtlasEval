"""Loaded only by the native Harbor interpreter, never in the task container."""

import asyncio

from harbor.agents.base import BaseAgent

from atlaseval.external.handoff import mailbox, turn


class WorkspaceAgent(BaseAgent):
    @staticmethod
    def name():
        return "atlaseval-workspace"

    def version(self):
        return "1"

    async def setup(self, environment):
        pass

    async def run(self, instruction, environment, context):
        root = mailbox()
        seed = root / "seed"
        seed.mkdir()
        await environment.download_dir("/app", seed)
        changed = await asyncio.to_thread(turn, 0, {"instruction": instruction})
        if changed:
            await environment.upload_dir(root / "changes", "/app")
