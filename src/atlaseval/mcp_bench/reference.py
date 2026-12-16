"""Explicit opt-in public read. The payload is fixed and contains no local data."""

import hashlib
import re
import time

HOST = "learn.microsoft.com"
SCHEMA = "b1d7589b4a6d00139f51ad373b19ce472452ff5a5f36fffa3af2217656600cc8"
TOOL = "microsoft_docs_search"
QUERY = "Azure Functions triggers overview"
FUNCTIONS_URL = re.compile(
    r"https://learn\.microsoft\.com/(?:[a-z-]+/)?azure/azure-functions/", re.I
)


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
        path=("results",),
        fields=(("url", "contentUrl"),),
        url_field="url",
        hosts=(HOST,),
        required_fields=("url",),
    )
    return ReadContract((rule,), "combine", "general_worker", unwrap_single=True)


def valid_reply(text):
    return (
        isinstance(text, str)
        and FUNCTIONS_URL.search(text) is not None
        and "trigger" in text.lower()
    )


def citation_count(text):
    """Count eligible Functions URLs only in the tool's declared result records."""
    try:
        choices = citation_contract().rules[0].choices(text)
    except (TypeError, ValueError, RecursionError):
        return 0
    return len({row["url"] for row in choices if FUNCTIONS_URL.match(row["url"])})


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
            "citation_count": 0 if result.is_error else citation_count(reply),
        }
    finally:
        await client.close()
    kinds = [e["kind"] for e in events]
    evidence["event_types"] = kinds
    evidence["passed"] = (
        evidence["valid_public_docs"]
        and evidence["citation_count"] > 0
        and kinds
        == [
            "mcp_ready",
            "mcp_dispatch",
            "mcp_completed",
            "mcp_closed",
        ]
    )
    return evidence
