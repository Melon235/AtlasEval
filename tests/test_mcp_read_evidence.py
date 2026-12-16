"""Offline checks with the Runtime MCP extra installed alongside AtlasEval."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from atlaseval.mcp_bench import reference


def test_unseen_link_cannot_pass_by_consensus():
    pytest.importorskip("atlasos")
    from atlasos.planning.delivery import DeliveryError
    from atlasos.planning.read_receipts import ReadReceipts

    policy = reference.citation_contract()
    rule = policy.rules[0]
    book = ReadReceipts("offline-evidence", policy)
    call = SimpleNamespace(name=rule.tool, input={"query": reference.QUERY}, id="call")
    book.request(rule.node, [call])
    book.begin(rule.node, rule.tool, call.input)
    observed = "https://learn.microsoft.com/en-us/azure/azure-functions/observed"
    source = json.dumps([{"contentUrl": observed}])
    book.returned(rule.node, SimpleNamespace(data=source, is_error=False))
    invented = {"url": "https://learn.microsoft.com/en-us/azure/azure-functions/unobserved"}
    with pytest.raises(DeliveryError, match="mcp_source_mismatch"):
        book.verify(rule.node, json.dumps(invented))
    with pytest.raises(DeliveryError, match="mcp_merge_mismatch"):
        book.verify(policy.final, json.dumps(invented))


@pytest.fixture
def service(monkeypatch):
    pytest.importorskip("atlasos")
    pytest.importorskip("mcp")
    import httpx
    from atlasos.remote_mcp import RemoteMCPServer
    from atlasos.tools import mcp_http

    calls = []

    def profile(names, *, agents=("main",)):
        return RemoteMCPServer.model_validate(
            {
                "name": "lab",
                "url": "https://lab.example.test/mcp",
                "allowed_hosts": ["lab.example.test"],
                "allowed_agents": list(agents),
                "private_ips": ["10.1.2.3"],
                "timeout": 3,
                "tools": [
                    {
                        "name": name,
                        "description": name,
                        "side_effecting": False,
                        "decision": "ALLOW",
                    }
                    for name in names
                ],
            }
        )

    async def resolve(server):
        return server.check_address("10.1.2.3")

    async def handle(transport, request):
        assert request.url.host == "10.1.2.3"
        item = json.loads(await request.aread())
        method = item["method"]
        if method == "initialize":
            data = {
                "protocolVersion": "2025-06-18",
                "serverInfo": {"name": "fixture", "version": "1"},
                "capabilities": {"tools": {}},
            }
        elif method == "notifications/initialized":
            return httpx.Response(202, stream=httpx.ByteStream(b""))
        elif method == "tools/list":
            data = {
                "tools": [
                    {
                        "name": name,
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                field: {"type": "integer" if field in ("a", "b") else "string"}
                                for field in fields
                            },
                            "required": list(fields),
                            "additionalProperties": False,
                        },
                    }
                    for name, fields in (
                        ("search_docs", ("rid", "title")),
                        ("calculator", ("rid", "a", "b")),
                    )
                ]
            }
        elif method == "tools/call":
            args = item["params"]["arguments"]
            calls.append(args)
            answer = args["a"] + args["b"] if "a" in args else "Atlas release 7"
            result = {"rid": args["rid"], "answer": answer, "stamp": f"{len(calls):016x}"}
            data = {"content": [{"type": "text", "text": json.dumps(result)}], "isError": False}
        else:
            raise AssertionError(method)
        body = json.dumps({"jsonrpc": "2.0", "id": item["id"], "result": data}).encode()
        return httpx.Response(
            200, headers={"Content-Type": "application/json"}, stream=httpx.ByteStream(body)
        )

    monkeypatch.setattr(mcp_http, "resolve_target", resolve)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle)
    return SimpleNamespace(session="fixture", profile=profile, calls=calls)


@pytest.mark.parametrize("case", ["success", "skip_main", "wrong_args", "omit_stamp", "merge_loss"])
def test_receipts_gate_handoff_and_note(service, tmp_path, case):
    from anycode.types import TextBlock, ToolUseBlock

    from atlaseval.mcp_bench.agent import MODEL, REQUESTS, FixtureAdapter, exercise

    class Controlled(FixtureAdapter):
        async def chat(self, messages, options):
            reply = await super().chat(messages, options)
            block = reply.content[0]
            if self.node == "main" and case == "skip_main":
                guessed = {"rid": "main_read", "answer": "Atlas release 7", "stamp": "0" * 16}
                return reply.model_copy(
                    update={
                        "stop_reason": "end_turn",
                        "content": [TextBlock(text=json.dumps(guessed))],
                    }
                )
            if (
                self.node == "documents"
                and case == "wrong_args"
                and isinstance(block, ToolUseBlock)
            ):
                block = block.model_copy(update={"input": {**block.input, "rid": "changed"}})
                return reply.model_copy(update={"content": [block]})
            if isinstance(block, TextBlock) and (
                (self.node == "combine" and case == "merge_loss")
                or (self.node == "numbers" and case == "omit_stamp")
            ):
                fields = json.loads(block.text)
                fields.pop("stamp" if self.node == "numbers" else "calculation")
                return reply.model_copy(update={"content": [TextBlock(text=json.dumps(fields))]})
            return reply

    result, note = asyncio.run(exercise(service, tmp_path, MODEL, Controlled))
    assert all(result["nodes"][node]["released"] for node in REQUESTS)
    assert not result["nodes"]["combine"]["events"]
    if case == "success":
        assert note and result["status"] == "succeeded"
        assert json.loads(note) == {
            "document": result["replies"]["documents"],
            "calculation": result["replies"]["numbers"],
        }
        assert len(service.calls) == 3
        assert all(args in service.calls for _, args in REQUESTS.values())
    else:
        assert note is None
        if case == "skip_main":
            assert not result["replies"]["main"]
        elif case == "wrong_args":
            assert len(service.calls) <= 2
            assert all(args["rid"] != "changed" for args in service.calls)
        else:
            assert result["node_status"]["combine"] != "completed"
