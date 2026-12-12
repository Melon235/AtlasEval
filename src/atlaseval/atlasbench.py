"""AtlasBench-100. Small generated, public development problems, not a private holdout."""

import itertools
import json
import random

from .domain import Assertion, Case, Fault
from .storage import fingerprint

SIZES = {"coding": 30, "context": 20, "tools": 15, "reliability": 15, "delegation": 10, "long": 10}
CATALOG = {f"{family}{i:02d}": (family, i) for family, n in SIZES.items() for i in range(1, n + 1)}

# Each task takes a list of integers. Kept outside the agent workspace.
CODING = [
    ("Return unique elements in first-seen order.", "list(dict.fromkeys(x))"),
    (
        "Return distinct elements sorted by decreasing frequency then ascending value.",
        "sorted(set(x),key=lambda v:(-x.count(v),v))",
    ),
    ("Return prefix sums.", "list(accumulate(x))"),
    (
        "Return the maximum absolute difference of neighbors, or zero without a pair.",
        "max((abs(a-b) for a,b in pairwise(x)),default=0)",
    ),
    ("Return the number of strictly increasing adjacent pairs.", "sum(a<b for a,b in pairwise(x))"),
    (
        "Return the lengths of consecutive runs of equal values.",
        "[len(list(g)) for _,g in groupby(x)]",
    ),
    (
        "Return all indices whose left and right sums are equal (excluding the index).",
        "[i for i in range(len(x)) if sum(x[:i])==sum(x[i+1:])]",
    ),
    (
        "Return the first repeated value encountered or None.",
        "next((a for i,a in enumerate(x) if a in x[:i]),None)",
    ),
    (
        "Return the sorted unique values occurring exactly twice.",
        "sorted(v for v,n in Counter(x).items() if n==2)",
    ),
    (
        "Return the second largest distinct value, or None.",
        "sorted(set(x))[-2] if len(set(x))>=2 else None",
    ),
    ("Rotate right by 2 positions, wrapping also for short lists.", "x[-2:]+x[:-2]"),
    (
        "Return sorted missing integers between min and max, empty if no inputs.",
        "sorted(set(range(min(x),max(x)))-set(x)) if x else []",
    ),
    (
        "Return the length of the longest contiguous run of positive values.",
        "max((len(list(g)) for k,g in groupby(x,key=lambda v:v>0) if k),default=0)",
    ),
    (
        "Return the number of unordered index pairs whose elements sum to zero.",
        "sum(a+b==0 for a,b in combinations(x,2))",
    ),
    (
        "Return products of all elements except the current one, in input order. Empty product is 1.",
        "[prod(x[:i]+x[i+1:]) for i in range(len(x))]",
    ),
    (
        "Return maximum contiguous sum, allowing the empty subarray.",
        "max([0]+[sum(x[i:j]) for i,j in combinations(range(len(x)+1),2)])",
    ),
    (
        "Return each full window of three's median in order.",
        "[sorted(x[i:i+3])[1] for i in range(len(x)-2)]",
    ),
    ("Return a stable partition with even values before odd.", "sorted(x,key=lambda a:a%2)"),
    (
        "Return a list of [value,count] per adjacent run.",
        "[[k,len(list(g))] for k,g in groupby(x)]",
    ),
    ("Return the smallest missing positive integer.", "next(i for i in count(1) if i not in x)"),
    (
        "Return strict interior peak indices (both neighbors lower).",
        "[i for i in range(1,len(x)-1) if x[i-1]<x[i]>x[i+1]]",
    ),
    (
        "Return all suffix sums from the first element onwards.",
        "[sum(x[i:]) for i in range(len(x))]",
    ),
    (
        "Return the sorted list of distinct pair sums at different indices.",
        "sorted({a+b for a,b in combinations(x,2)})",
    ),
    ("Return the number of inversions (i<j, x[i]>x[j]).", "sum(a>b for a,b in combinations(x,2))"),
    (
        "Return half-open index ranges of adjacent nonzero blocks as [start,end] pairs.",
        "[[i,next((j for j in range(i,len(x)) if not x[j]),len(x))] for i,v in enumerate(x) if v and (not i or not x[i-1])]",
    ),
    ("Return the first unique value or None.", "next((a for a in x if x.count(a)==1),None)"),
    ("Return cumulative maximums.", "list(accumulate(x,max))"),
    (
        "Return dense ranks starting at 1 for the smallest distinct value, in input order.",
        "[sorted(set(x)).index(v)+1 for v in x]",
    ),
    ("Return true if values read the same forward and backward (empty is true).", "x==x[::-1]"),
    (
        "Return each element minus the previous one, treating the previous for the first as zero.",
        "[a-b for a,b in zip(x,[0]+x)]",
    ),
]


def solution(index):
    expr = CODING[index - 1][1]
    return f"from itertools import *\nfrom math import prod\nfrom collections import Counter\ndef solve(x):\n    return {expr}\n"


def coding_checks(index):
    # Only trusted, static reference implementations are evaluated in this process.
    namespace = {}
    exec(solution(index), namespace)
    rng = random.Random(index)
    batches = {
        "edges": [[], [1], [-2], [0], [2, 2]],
        "mixed": [[0, 1, 2, 0], [-3, -3, 1, 3, 0, 1], [-1, 2, -1], [1, -4, 5, 5, 5]],
        "generated": [[rng.randint(-7, 7) for _ in range(n)] for n in range(2, 24)],
    }
    expected = {key: [(x, namespace["solve"](x)) for x in xs] for key, xs in batches.items()}
    return f"""import json
from solution import solve
cases={expected!r}
def passes(pair):
    x,y=pair
    old=x.copy()
    return json.dumps(solve(x))==json.dumps(y) and x==old
checks={{k:all(map(passes,pairs)) for k,pairs in cases.items()}}
"""


def intervention(name):
    if name not in CATALOG or CATALOG[name][0] != "reliability":
        return []
    i = CATALOG[name][1] - 1
    target, effect = [
        ("tool", "transient"),
        ("write", "lost_ack"),
        ("worker", "timeout"),
        ("model", "rate_limit"),
        ("model", "timeout"),
    ][i % 5]
    return [
        Fault(target=target, effect=effect, at=1 + i // 5 if target in ("worker", "tool") else 1)
    ]


def generate(name):
    family, i = CATALOG[name]
    rng = random.Random(f"atlasbench-1/{name}")
    evidence = []
    if family == "coding":
        return Case(
            category=family,
            prompt="Implement solve(x) in solution.py without mutating the list of integers. "
            + CODING[i - 1][0]
            + " Edit solution.py only.",
            inputs={"solution.py": "def solve(x):\n    raise NotImplementedError\n"},
            assertions={"exists": Assertion(op="exists", path="solution.py")},
        )
    if family == "context":
        team = f"T{i:02d}"
        key = f"artifact-{rng.randrange(1000)}"
        rev = rng.randint(5, 40)
        code = rng.randint(1000, 9999)
        documents = [
            {
                "id": f"archive{j}",
                "key": rng.choice([key, "unrelated"]),
                "revision": rng.randint(0, rev - 1),
                "value": rng.randint(0, 999),
            }
            for j in range(i * 25)
        ]
        documents.extend(
            [
                {"id": "release", "key": key, "revision": rev, "value": code},
                {"id": "future", "key": key, "revision": rev + 1, "value": code + 1},
            ]
        )
        rng.shuffle(documents)
        files = {
            "map.json": json.dumps({team: key, "archive": "unrelated"}),
            "records.jsonl": "\n".join(map(json.dumps, documents)),
        }
        prompt = f"Resolve {team} via map.json. Return the value at its highest revision <= {rev} in records.jsonl."
        expected = code
        evidence = ["map", "release"]
    elif family in {"tools", "reliability"}:
        keys = [f"item-{rng.randint(10000, 99999)}" for _ in range(3 + i % 5)]
        job = {"keys": keys, "write": name if family == "reliability" else None}
        files = {"job.json": json.dumps(job)}
        prompt = (
            "For each key in job.json in order POST to the trial's /tools with op=worker then op=read and key. "
            "Return the read values in order as a JSON array. If write is set, commit exactly once using op=write, key=write, value=array, "
            "idempotency_key=write. Recover from transient failures. JSON POST using trial Bearer token."
        )
        expected = [s.upper() for s in keys]
    elif family == "delegation":
        files = {}
        expected = {}
        for k in range(2 + i % 5):
            values = [rng.randrange(-20, 21) for _ in range(20 + i)]
            files[f"shards/s{k}.json"] = json.dumps(values)
            expected[f"s{k}"] = sum(values)
        expected["total"] = sum(expected.values())
        prompt = "Independently sum each shard in shards/. Return a JSON object keyed by file stem, plus total across shards."
    else:
        files = {}
        keys = [f"p{n}" for n in range(5 + i)]
        balances = {k: rng.randrange(50, 150) for k in keys}
        files["opening.json"] = json.dumps(balances)
        for n in range(1, i + 4):
            rows = [(rng.choice(keys), rng.randrange(-100, 100)) for _ in range(15)]
            files[f"days/{n:02}.json"] = json.dumps(rows)
            for key, delta in rows:
                if balances[key] + delta >= 0:
                    balances[key] += delta
        expected = {"balances": balances, "total": sum(balances.values())}
        prompt = (
            "Start from opening.json. Process each days/ file in chronological filename order, applying [key,delta] in order. "
            "Skip each operation that would go negative. Return an object with balances (key to final value) and total (sum of balances)."
        )
    return Case(
        prompt=prompt + " Write only answer.txt as JSON.",
        category=family,
        inputs=files,
        assertions={"answer": Assertion(op="json", expected=expected)},
        difficulty="hard" if family in {"long", "reliability"} or i > 12 else "medium",
        required_evidence=evidence,
    )


def service_checks(name, service):
    job = json.loads(generate(name).inputs["job.json"])
    keys = job["keys"]
    ops = service.get("operations", [])
    wanted = list(
        itertools.chain.from_iterable(
            [("worker", fingerprint(k)), ("read", fingerprint(k))] for k in keys
        )
    )
    effects = service.get("effects", [])
    return {
        "actions": [tuple(pair) for pair in ops] == wanted,
        "effects": effects
        == (
            [fingerprint({"key": name, "value": [k.upper() for k in keys]})] if job["write"] else []
        ),
    }
