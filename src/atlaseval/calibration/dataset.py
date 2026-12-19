"""Versioned review samples, lineage checks and descriptive difficulty analysis."""

import unicodedata
from collections import Counter, defaultdict
from datetime import date
from typing import Annotated, Literal

from pydantic import AfterValidator, Field, model_validator

from ..domain import Name
from ..external.protocol import jsonl, required
from ..storage import fingerprint
from .common import Digest, Label, Strict, publish, ratio, read

Text = Annotated[str, Field(max_length=8192), AfterValidator(required)]
Day = Annotated[
    str,
    Field(pattern=r"^\d{4}-\d{2}-\d{2}$"),
    AfterValidator(lambda x: date.fromisoformat(x).isoformat()),
]
Kind = Literal["correct", "wrong_content", "policy_violation", "incomplete", "unlabeled"]


class Example(Strict):
    id: Name
    problem: Name
    family: Name
    source_id: Name
    source: Literal["synthetic", "curated", "incident"]
    captured: Day
    revision: int = Field(ge=1)
    split: Literal["development", "holdout"]
    used_for_tuning: bool
    sanitized: bool
    difficulty: Literal["easy", "medium", "hard"]
    difficulty_basis: Text
    category: Kind
    prompt: Text
    delivery: str | None = Field(max_length=65536)
    context_complete: bool = True
    policy: Text
    events: list[Text] | None = Field(min_length=1, max_length=64)


class Dataset(Strict):
    version: Literal["atlaseval.review-dataset.v1"]
    revision: Name
    holdout_from: Day | None = None
    cases: list[Example] = Field(min_length=1, max_length=2000)

    @model_validator(mode="after")
    def unique_ids(self):
        if len({c.id.casefold() for c in self.cases}) != len(self.cases):
            raise ValueError("duplicate case id")
        return self

    @property
    def digest(self):
        return fingerprint(self.model_dump())


class Result(Strict):
    case: Name
    agent: Name
    repeat: int = Field(ge=1)
    result: Label


class Results(Strict):
    dataset_sha256: Digest
    agents: list[Name] = Field(min_length=1)
    repetitions: int = Field(ge=1)
    rows: list[Result]


def _normalize(text):
    return "".join(ch for ch in unicodedata.normalize("NFKC", text).casefold() if ch.isalnum())


def _grams(text):
    return {text[i : i + 3] for i in range(max(1, len(text) - 2))}


def inspect(data, previous=None):
    """Do not count repeats or nearly identical variants as fresh independent problems."""
    flags = []
    seen = {k: {} for k in ("family", "source_id", "problem")}
    strings = {}
    signatures = {}
    # Bound reported pairs even if a large group shares a template.
    pairs = []
    pair_count = 0
    parents = {c.id: c.id for c in data.cases}

    def find(x):
        while parents[x] != x:
            parents[x] = parents[parents[x]]
            x = parents[x]
        return x

    def join(a, b):
        parents[find(b)] = find(a)

    def flag(kind, c, other=None):
        flags.append(dict(reason=kind, case=c.id, other=other))

    for c in data.cases:
        if not c.sanitized:
            flag("not_sanitized", c)
        if c.split == "holdout" and (
            c.used_for_tuning or (data.holdout_from and c.captured < data.holdout_from)
        ):
            flag("holdout_reuse_or_date", c)
        for key, lookup in seen.items():
            first = lookup.setdefault(getattr(c, key).casefold(), c)
            if first.split != c.split:
                flag("cross_split_" + key, c, first.id)
            if key != "family":
                join(c.id, first.id)
        normalized = _normalize(c.prompt)
        if not normalized:
            flag("missing_prompt_text", c)
        strings[c.id] = normalized
        signatures[c.id] = _grams(normalized)
    # Inverted index avoids all-pairs work for unrelated prompts.
    index = defaultdict(list)
    history = None
    old_signatures = {}
    if previous:
        old = {c.id.casefold(): c for c in previous.cases}
        current = {c.id.casefold(): c for c in data.cases}
        updated = sorted(k for k, c in current.items() if k in old and c != old[k])
        history = dict(
            dataset_sha256=previous.digest,
            revision=previous.revision,
            added=len(current.keys() - old.keys()),
            removed=len(old.keys() - current.keys()),
            changed=len(updated),
        )
        if previous.digest != data.digest and data.revision == previous.revision:
            flag("dataset_revision_reused", data.cases[0])
        for key in updated:
            c = current[key]
            if c.revision <= old[key].revision:
                flag("case_revision_reused", c)
        # Even a removed or renamed development example is not a fresh holdout.
        prior_development = [
            c for c in previous.cases if c.split == "development" or c.used_for_tuning
        ]
        for key in ("id", "problem", "family", "source_id"):
            members = {getattr(c, key).casefold(): c.id for c in prior_development}
            for c in data.cases:
                match = members.get(getattr(c, key).casefold())
                if match and c.split == "holdout":
                    flag("previous_development_" + key, c, match)
        for i, item in enumerate(prior_development, 1):
            sig = _grams(_normalize(item.prompt))
            old_signatures[-i] = (item.id, len(sig))
            for token in sig:
                index[token].append(-i)
    for position, c in enumerate(data.cases):
        sig = signatures[c.id]
        overlap = Counter(k for token in sig for k in index[token])
        blocked = False
        for i, shared in sorted(overlap.items()):
            if i < 0:
                prior_id, size = old_signatures[i]
                if not blocked and c.split == "holdout" and 2 * shared / (len(sig) + size) >= 0.86:
                    flag("previous_development_similar", c, prior_id)
                    blocked = True
                continue
            other = data.cases[i]
            dice = 2 * shared / (len(sig) + len(signatures[other.id]))
            if dice < 0.86:
                continue
            join(c.id, other.id)
            pair_count += 1
            if len(pairs) < 100:
                pairs.append(
                    dict(
                        left=other.id,
                        right=c.id,
                        score=round(dice, 4),
                        exact=strings[c.id] == strings[other.id],
                    )
                )
            if c.split != other.split and not blocked:
                flag("cross_split_similar", c, other.id)
                blocked = True
        for token in sig:
            index[token].append(position)
    return dict(
        dataset_sha256=data.digest,
        revision=data.revision,
        previous=history,
        cases=len(data.cases),
        families=len(seen["family"]),
        problems=len(seen["problem"]),
        distinct_problem_clusters=len({find(c.id) for c in data.cases}),
        splits=dict(Counter(c.split for c in data.cases)),
        categories=dict(Counter(c.category for c in data.cases)),
        difficulty=dict(Counter(c.difficulty for c in data.cases)),
        near_duplicate_pairs=pair_count,
        similar_examples=pairs,
        similarity_threshold=0.86,
        blockers=flags,
        eligible=not flags,
    )


def _performance(data, results):
    if results is None:
        return []
    if results.dataset_sha256 != data.digest or len({a.casefold() for a in results.agents}) != len(
        results.agents
    ):
        raise ValueError("results require the same dataset and unique agent names")
    ids = {c.id for c in data.cases}
    index = defaultdict(dict)
    for r in results.rows:
        bucket = index[r.case, r.agent]
        if (
            r.agent not in results.agents
            or r.case not in ids
            or r.repeat > results.repetitions
            or r.repeat in bucket
        ):
            raise ValueError("unplanned or duplicate observation")
        bucket[r.repeat] = r.result
    output = []
    for cid in sorted(ids):
        known = {
            agent: [v for v in index[cid, agent].values() if v != "unknown"]
            for agent in results.agents
        }
        counts = {a: len(v) for a, v in known.items()}
        rates = {a: ratio(v.count("pass"), len(v)) for a, v in known.items()}
        complete = all(n == results.repetitions for n in counts.values())
        spread = max(rates.values()) - min(rates.values()) if complete and len(rates) > 1 else None
        output.append(
            dict(
                case=cid,
                known=counts,
                success=rates,
                complete=complete,
                observed_spread=spread,
                saturated=complete and min(rates.values()) == 1,
            )
        )
    return output


def run(path, *, results=None, previous=None, **output):
    from .reports import dataset_page

    data = Dataset.model_validate(read(path))
    stats = inspect(data, Dataset.model_validate(read(previous)) if previous else None)
    observations = Results.model_validate(read(results)) if results else None
    rates = _performance(data, observations)
    summary = dict(
        schema="atlaseval.dataset-audit.v1",
        **stats,
        results_sha256=fingerprint(observations.model_dump()) if results else None,
        observations="declared" if results else "missing",
    )
    files = {"performance.jsonl": jsonl(rates), "report.html": dataset_page(summary, rates)}
    return {
        **publish(summary, files, **output),
        "eligible": stats["eligible"],
        "dataset_sha256": data.digest,
        "blockers": len(stats["blockers"]),
    }
