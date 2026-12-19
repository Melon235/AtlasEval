"""Evidence-aware grading for tasks with multiple valid solutions.

Domain adapters produce checks and ordinal observations. Only the checks decide hard
outcomes. The descriptive rubric can be revised without changing those outcomes.
"""

from typing import Annotated, Literal

from pydantic import Field, model_validator

from .calibration.common import Label, Strict
from .domain import Name
from .storage import fingerprint

Axis = Literal["content", "compliance", "business"]
AXES: tuple[Axis, ...] = ("content", "compliance", "business")
Weight = Annotated[int, Field(ge=1, le=100)]


class Rubric(Strict):
    version: Literal["atlaseval.open-rubric.v1"]
    revision: Name
    weights: dict[Name, Weight] = Field(min_length=1, max_length=32)

    @model_validator(mode="after")
    def percentages(self):
        if sum(self.weights.values()) != 100:
            raise ValueError("rubric weights must sum to 100")
        return self

    @property
    def digest(self):
        return fingerprint(self.model_dump())


class Finding(Strict):
    name: Name
    refs: list[Name] = Field(default_factory=list)


class Check(Finding):
    axis: Axis
    result: Label


class Rating(Finding):
    level: int | None = Field(ge=0, le=2)


def combine(results):
    """A confirmed violation survives missing evidence. Empty axes remain unknown."""
    labels = set(results)
    if "fail" in labels:
        return "fail"
    return "pass" if labels == {"pass"} else "unknown"


def grade(
    *,
    checks: list[Check],
    ratings: list[Rating],
    rubric: Rubric,
    evidence: dict,
    original: Label | None = None,
):
    if original not in (None, "pass", "fail", "unknown"):
        raise ValueError("invalid original verdict")
    if len({c.name for c in checks}) != len(checks):
        raise ValueError("each hard check must have a distinct name")
    points = {r.name: r.level for r in ratings}
    if len(points) != len(ratings) or points.keys() != rubric.weights.keys():
        raise ValueError("provide exactly one observation for each rubric criterion")
    for finding in [*checks, *ratings]:
        known = (
            finding.result != "unknown" if isinstance(finding, Check) else finding.level is not None
        )
        if known and not finding.refs:
            raise ValueError("a definite result requires a reference")
        if len(set(finding.refs)) != len(finding.refs) or any(
            evidence.get(key) is None for key in finding.refs
        ):
            raise ValueError("invalid or duplicate evidence reference")
    results = {axis: combine(c.result for c in checks if c.axis == axis) for axis in AXES}
    missing = [k for k, v in points.items() if v is None]
    score = None if missing else sum(rubric.weights[k] * v for k, v in points.items()) / 2
    return dict(
        original=original,
        **results,
        end_to_end=combine(results.values()),
        unknown_axes=[axis for axis, result in results.items() if result == "unknown"],
        blocked_by=[c.name for c in checks if c.result == "fail"],
        missing_checks=[c.name for c in checks if c.result == "unknown"],
        checks=[c.model_dump() for c in checks],
        quality=dict(
            revision=rubric.revision,
            rubric_sha256=rubric.digest,
            score=score,
            missing=missing,
            observed_weight=sum(rubric.weights[k] for k, v in points.items() if v is not None),
            items=[r.model_dump() for r in ratings],
        ),
        evidence_sha256=fingerprint(evidence),
    )
