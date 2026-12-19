"""The generic aggregator has no travel-specific rules or single-answer matching."""

import pytest

from atlaseval.open_tasks import Check, Rating, Rubric, combine, grade

RUBRIC = Rubric(version="atlaseval.open-rubric.v1", revision="v1", weights={"a": 30, "b": 70})


def assess(checks, ratings, **kwargs):
    return grade(
        checks=checks,
        ratings=ratings,
        rubric=RUBRIC,
        evidence={"claim": {}, "after": [], "lost": None},
        **kwargs,
    )


def test_open_task_preserves_previous_label_and_hard_failure():
    checks = [
        Check(name="right", axis="content", result="pass", refs=["claim"]),
        Check(name="actor", axis="compliance", result="fail", refs=["after"]),
        Check(name="received", axis="business", result="unknown"),
    ]
    ratings = [Rating(name=k, level=2, refs=["claim"]) for k in ("b", "a")]
    row = assess(checks, ratings, original="pass")
    assert row["original"] == row["content"] == "pass"
    assert row["quality"]["score"] == 100
    assert row["end_to_end"] == row["compliance"] == "fail"
    assert row["unknown_axes"] == ["business"]
    assert row["blocked_by"] == ["actor"]
    assert row["missing_checks"] == ["received"]
    assert combine(["unknown", "fail"]) == combine(["fail", "unknown"]) == "fail"
    assert combine([]) == "unknown"


def test_missing_rating_is_not_scaled_or_counted_as_zero():
    a = Rating(name="a", level=1, refs=["claim"])
    partial = assess([], [a, Rating(name="b", level=None)])
    assert partial["unknown_axes"] == ["content", "compliance", "business"]
    assert partial["end_to_end"] == "unknown"
    assert partial["quality"]["score"] is None
    assert partial["quality"]["observed_weight"] == 30
    assert partial["quality"]["missing"] == ["b"]
    observed = assess([], [a, Rating(name="b", level=0, refs=["claim"])])
    assert observed["quality"]["score"] == 15
    assert observed["quality"]["observed_weight"] == 100


@pytest.mark.parametrize("refs", [[], ["elsewhere"], ["lost"], ["after", "after"]])
def test_bad_evidence_is_an_input_error(refs):
    with pytest.raises(ValueError, match="reference"):
        assess(
            [Check(name="fact", axis="business", result="fail", refs=refs)],
            [Rating(name=k, level=None) for k in ("a", "b")],
        )
    with pytest.raises(ValueError, match="reference"):
        assess([], [Rating(name="a", level=0, refs=refs), Rating(name="b", level=None)])


def test_each_criterion_and_check_has_one_distinct_result():
    rating = Rating(name="a", level=None)
    check = Check(name="fact", axis="business", result="unknown")
    for items in ([rating], [rating, rating], [rating, Rating(name="c", level=None)]):
        with pytest.raises(ValueError, match="exactly one"):
            assess([], items)
    with pytest.raises(ValueError, match="distinct name"):
        assess([check, check], [rating])
    with pytest.raises(ValueError, match="original"):
        assess([], [], original="tentative")


@pytest.mark.parametrize(
    "weights", [{}, {"a": 99}, {"a": 0, "b": 100}, {"a": True, "b": 99}, {"a": 100.0}]
)
def test_only_strict_positive_percentage_rubrics(weights):
    with pytest.raises(ValueError):
        Rubric(version=RUBRIC.version, revision=RUBRIC.revision, weights=weights)
