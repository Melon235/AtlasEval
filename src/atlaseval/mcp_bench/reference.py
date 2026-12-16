"""Explicit opt-in public read. The payload is fixed and contains no local data."""

import hashlib
import re
import time

HOST = "learn.microsoft.com"
SCHEMA = "0ba81bee28db54ede813ea4f4969ce8a144c1393dbd5c0b0f76efc8aa2b29f84"
TOOL = "microsoft_docs_search"
QUERY = "Azure Functions triggers overview"


def citation_contract():
    """Require the single published URL to come from this exact Learn search."""
    import json

    from atlasos.planning.read_contract import ReadContract, ReadRule

    rule = ReadRule(
        node="documents",
        profile="research_worker",
        tool=f"mcp_learn_{TOOL}",
        arguments_json=json.dumps({"query": QUERY}),
        slot="document",
        fields=(("url", "contentUrl"),),
        url_field="url",
        url_line_label="ContentUrl",
        hosts=(HOST,),
        required_fields=("url",),
    )
    return ReadContract((rule,), "combine", "general_worker", unwrap_single=True)


def valid_reply(text):
    return (
        isinstance(text, str)
        and bool(
            re.search(
                r"https://learn\.microsoft\.com/(?:[a-z-]+/)?azure/azure-functions/", text, re.I
            )
        )
        and "trigger" in text.lower()
    )


async def check(*, managed_proxy: bool):
    from anycode.types import AgentInfo, ExecutionContext, ToolUseContext
    from atlasos.remote_mcp import RemoteMCPServer
    from atlasos.tools.mcp_governance import MCPConnection

    server = RemoteMCPServer.model_validate(
        {
            "name": "learn",
            "url": f"https://{HOST}/api/mcp",
            "allowed_hosts": [HOST],
            "allowed_agents": ["main"],
            "timeout": 20,
            "egress": "managed_proxy" if managed_proxy else "direct",
            "tools": [
                {
                    "name": TOOL,
                    "schema_sha256": SCHEMA,
                    "description": "Search public Microsoft Learn documentation",
                    "side_effecting": False,
                    "decision": "ALLOW",
                }
            ],
        }
    )
    events = []
    start = time.monotonic()
    client = MCPConnection(
        server, run_id="public-docs", agent_id="main", emit=events.append, permit=lambda: True
    )
    try:
        await client.connect()
        (tool,) = client.definitions
        args = tool.input_model.model_validate({"query": QUERY})
        context = ToolUseContext(
            agent=AgentInfo(name="main", role="main", model="no-model"),
            execution_context=ExecutionContext(
                principal="user:docs", attributes={"run_id": "public-docs", "worker_id": "main"}
            ),
        )
        invoked = time.monotonic()
        result = await tool.execute(args, context)
        end = time.monotonic()
        reply = result.data or ""
        evidence = {
            "endpoint": server.url,
            "route": server.egress,
            "agent": "main",
            "tool": TOOL,
            "schema_sha256": SCHEMA,
            "query": QUERY,
            "initialization_ms": round((invoked - start) * 1000, 2),
            "invocation_ms": round((end - invoked) * 1000, 2),
            "result_bytes": len(reply.encode()),
            "result_sha256": hashlib.sha256(reply.encode()).hexdigest(),
            "valid_public_docs": not result.is_error and valid_reply(reply),
        }
    finally:
        await client.close()
    kinds = [e["kind"] for e in events]
    evidence["event_types"] = kinds
    evidence["passed"] = evidence["valid_public_docs"] and kinds == [
        "mcp_ready",
        "mcp_dispatch",
        "mcp_completed",
        "mcp_closed",
    ]
    return evidence
