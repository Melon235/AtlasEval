"""Trusted local controls. Never exposed to the external CLI backends."""

from ..ports import Request, Response


def run(req: Request) -> Response:
    work = req.workspace
    kind = req.agent.kind
    if kind == "noop":
        return Response(work)
    import json

    from .. import atlasbench

    if req.task_id in atlasbench.CATALOG:
        family, index = atlasbench.CATALOG[req.task_id]
        if kind == "reference":
            if family == "coding":
                (work / "solution.py").write_text(atlasbench.solution(index))
            else:
                case = atlasbench.generate(req.task_id)
                (work / "answer.txt").write_text(json.dumps(case.assertions["answer"].expected))
        return Response(work)
    if (work / "boltons").exists():
        target = work / "boltons/dictutils.py"
        insert = (
            "hash(val)" if kind == "reference" else "if isinstance(val, list): raise TypeError()"
        )
        pattern = "    def add(self, key, val):\n        if key not in self.data:"
        assert pattern in target.read_text()
        target.write_text(
            target.read_text().replace(
                pattern, pattern.replace("if key", insert + "\n        if key")
            )
        )
    elif (work / "codec").exists():
        target = work / "codec/encoder.py"
        target.write_text(target.read_text().replace("len(text)", "len(text.encode())"))
        if kind == "reference":
            (work / "codec/decoder.py").write_text("""def decode(frame):
    size, text = frame.split(':',1)
    if size != str(len(text.encode())):
        raise ValueError()
    return text
""")
    else:
        (work / "output/report.json").write_text(
            '{"counts":{"ok":2,"failed":2,"running":1},"failed":["audit","index"]}'
        )
        if kind == "partial":
            (work / "events.jsonl").write_text("")
    return Response(work)
