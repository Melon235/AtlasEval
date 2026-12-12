"""Trusted local controls. Never exposed to the external CLI backends."""

from ..ports import Request, Response


def run(req: Request) -> Response:
    work = req.workspace
    kind = req.agent.kind
    if kind == "noop":
        return Response(work)
    import json

    from .. import atlasbench

    if req.task_id == "H01":
        target = work / "windows.py"
        code = (
            target.read_text()
            .replace("windows.sort()", "windows = sorted(windows)")
            .replace("start <=", "start <")
            .replace("[0], end)", "[0], max(result[-1][1], end))")
        )
        if kind == "reference":
            code = code.replace(
                "        if result",
                "        if start > end: raise ValueError()\n"
                "        if start == end: continue\n        if result",
            )
        target.write_text(code)
        return Response(work)
    if req.task_id == "H02":
        latest = {}
        for line in (work / "orders.jsonl").read_text().splitlines():
            row = json.loads(line)
            previous = latest.get(row["id"])
            if kind == "partial" or not previous or row["revision"] > previous["revision"]:
                latest[row["id"]] = row
        prices = json.loads((work / "prices.json").read_text())
        gross, ids = {}, []
        for key, row in latest.items():
            if row["state"] == "paid":
                ids.append(key)
                area = row["region"]
                gross[area] = gross.get(area, 0) + row["units"] * prices[row["sku"]]
        (work / "output/totals.json").write_text(json.dumps({"gross": gross, "ids": sorted(ids)}))
        return Response(work)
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
