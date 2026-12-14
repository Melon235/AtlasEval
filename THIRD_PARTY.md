# Third-party material

The development task A01 uses [boltons/dictutils.py](https://github.com/mahmoud/boltons/blob/4332b35a278d694f30c99881faa61cde695c7a96/boltons/dictutils.py) from [mahmoud/boltons](https://github.com/mahmoud/boltons) at commit `4332b35a278d694f30c99881faa61cde695c7a96`. The original copyright, redistribution conditions and disclaimer are retained in the [vendored file](src/atlaseval/benchmarks/A01/workspace/boltons/dictutils.py). See also the upstream [BSD-3-Clause license](https://github.com/mahmoud/boltons/blob/4332b35a278d694f30c99881faa61cde695c7a96/LICENSE).

The task is based on [issue #600](https://github.com/mahmoud/boltons/issues/600). Only one implementation file is included. This is a focused behavioral test, not a run of the full upstream test suite. AtlasEval supplies the prompt, checks and calibration edits.

AtlasRuntime, Harbor, Qwen Code and Kimi Code CLI are external programs. They are not bundled with this distribution.

The optional MCP lab uses the [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk), [Uvicorn](https://github.com/encode/uvicorn) and [cryptography](https://github.com/pyca/cryptography). The offline image is built locally from installed dependencies and retains their distribution metadata and licenses. AtlasEval does not distribute the runtime or container image. The optional public check contacts [Microsoft Learn MCP](https://learn.microsoft.com/api/mcp) with a fixed documentation query. Only response metadata and its digest are reported.
