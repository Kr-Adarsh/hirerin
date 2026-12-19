import pytest
from pydantic import ValidationError

from backend.models import (
    Competency,
    NumericAssessment,
    NumericEvaluation,
    Plan,
    Question,
    ScoreSummary,
)
from backend.scoring import summarize


def _competency(cid: str, weight: float = 1.0, critical: bool = False, **overrides) -> Competency:
    data = {
        "id": cid,
        "name": f"Criterion {cid}",
        "expectation": "Demonstrates reliable execution.",
        "below": "Lacks core fundamentals.",
        "limited": "Applies basics inconsistently.",
        "partial": "Handles standard tasks with guidance.",
        "meets": "Solves typical problems independently.",
        "exceeds": "Handles edge cases and mentors others.",
        "weight": weight,
        "critical": critical,
    }
    data.update(overrides)
    return Competency(**data)


def _plan(
    weights: tuple[float, ...],
    critical_ids: tuple[str, ...] = (),
    questions: tuple[Question, ...] = (),
    rubric_version: int = 2,
) -> Plan:
    competencies = [
        _competency(f"c{idx}", weight=w, critical=(f"c{idx}" in critical_ids))
        for idx, w in enumerate(weights, start=1)
    ]
    return Plan(
        rubric_version=rubric_version,
        role="Product Engineer",
        competencies=competencies,
        questions=list(questions),
    )


def _assessment(cid: str, rating: int | None) -> NumericAssessment:
    if rating is None:
        return NumericAssessment(
            competency_id=cid,
            status="insufficient_evidence",
            rating=None,
            summary="Insufficient evidence gathered.",
        )
    return NumericAssessment(
        competency_id=cid,
        status="assessed",
        rating=rating,
        summary=f"Observed performance at level {rating}.",
    )


def _report(assessments: list[NumericAssessment]) -> NumericEvaluation:
    return NumericEvaluation(
        summary="Synthetic evaluation summary.",
        assessments=assessments,
    )


def test_legacy_plan_defaults_and_v2_anchors_and_unique_ids() -> None:
    legacy = Plan(
        role="Operations Analyst",
        competencies=[
            Competency(
                id="c1",
                name="Execution",
                expectation="Delivers work on schedule.",
                below="Misses deadlines.",
                meets="Delivers consistently.",
                exceeds="Anticipates bottlenecks.",
            )
        ],
    )
    assert legacy.rubric_version == 1
    assert legacy.competencies[0].limited == ""
    assert legacy.competencies[0].partial == ""

    for anchor in ("below", "limited", "partial", "meets", "exceeds"):
        with pytest.raises(ValidationError):
            Plan(
                rubric_version=2,
                role="Operations Analyst",
                competencies=[_competency("c1", **{anchor: "   "})],
            )

    with pytest.raises(ValidationError):
        Plan(
            rubric_version=2,
            role="Operations Analyst",
            competencies=[_competency("dup"), _competency("dup")],
        )


@pytest.mark.parametrize(
    "bad_weight",
    [0, -1, -0.01, float("nan"), float("inf"), float("-inf"), 100.1],
)
def test_invalid_weights_rejected(bad_weight: float) -> None:
    with pytest.raises(ValidationError):
        _competency("c1", weight=bad_weight)


@pytest.mark.parametrize(
    ("status", "rating"),
    [
        ("assessed", None),
        ("insufficient_evidence", 0),
        ("insufficient_evidence", 3),
        ("assessed", True),
        ("assessed", False),
        ("assessed", 2.0),
        ("assessed", 2.5),
        ("assessed", -1),
        ("assessed", 5),
    ],
)
def test_invalid_numeric_assessment_rejected(status: str, rating: object) -> None:
    with pytest.raises(ValidationError):
        NumericAssessment(
            competency_id="c1",
            status=status,
            rating=rating,
            summary="Invalid assessment.",
        )


@pytest.mark.parametrize(
    (
        "weights",
        "ratings",
        "exp_complete",
        "exp_coverage",
        "exp_earned",
        "exp_min",
        "exp_max",
        "exp_final",
        "exp_unresolved",
    ),
    [
        ((40, 40, 20), (4, 3, 2), True, 100.0, 80.0, 80.0, 80.0, 80.0, []),
        ((40, 40, 20), (4, 3, None), False, 80.0, 70.0, 70.0, 90.0, None, ["c3"]),
        ((40, 40, 20), (None, None, None), False, 0.0, 0.0, 0.0, 100.0, None, ["c1", "c2", "c3"]),
        ((25, 50, 25), (3, 3, 3), True, 100.0, 75.0, 75.0, 75.0, 75.0, []),
    ],
)
def test_summarize_weighted_scoring_cases(
    weights: tuple[float, ...],
    ratings: tuple[int | None, ...],
    exp_complete: bool,
    exp_coverage: float,
    exp_earned: float,
    exp_min: float,
    exp_max: float,
    exp_final: float | None,
    exp_unresolved: list[str],
) -> None:
    plan = _plan(weights)
    assessments = [_assessment(f"c{idx}", rating) for idx, rating in enumerate(ratings, start=1)]
    summary = summarize(plan, _report(assessments))

    assert summary.complete is exp_complete
    assert summary.coverage == pytest.approx(exp_coverage)
    assert summary.earned == pytest.approx(exp_earned)
    assert summary.possible_min == pytest.approx(exp_min)
    assert summary.possible_max == pytest.approx(exp_max)
    if exp_final is None:
        assert summary.final_score is None
    else:
        assert summary.final_score == pytest.approx(exp_final)
    assert summary.unresolved == exp_unresolved
    assert summary.critical_flags == []


def test_fractional_weights_and_scale_invariance() -> None:
    plan = _plan((1.5, 2.5, 4.0))
    report = _report([_assessment("c1", 4), _assessment("c2", 2), _assessment("c3", 3)])
    summary = summarize(plan, report)

    assert summary.weights == pytest.approx({"c1": 18.75, "c2": 31.25, "c3": 50.0})
    assert summary.earned == pytest.approx(71.875)
    assert summary.final_score == pytest.approx(71.875)

    unscaled = summarize(
        _plan((0.3, 0.6, 0.9)),
        _report([_assessment("c1", 4), _assessment("c2", 3), _assessment("c3", 2)]),
    )
    scaled = summarize(
        _plan((1.05, 2.1, 3.15)),
        _report([_assessment("c1", 4), _assessment("c2", 3), _assessment("c3", 2)]),
    )
    assert unscaled.weights == pytest.approx({"c1": 100 / 6, "c2": 100 / 3, "c3": 50.0})
    assert unscaled.final_score == pytest.approx(200 / 3)
    assert scaled.weights == pytest.approx(unscaled.weights)
    assert scaled.final_score == pytest.approx(unscaled.final_score)


def test_critical_flags_and_completion_without_hiring_decision() -> None:
    plan = _plan((40, 30, 30), critical_ids=("c1", "c2"))

    low_critical = summarize(
        plan,
        _report([_assessment("c1", 2), _assessment("c2", 3), _assessment("c3", 0)]),
    )
    assert low_critical.complete is True
    assert low_critical.critical_flags == ["c1"]
    assert low_critical.unresolved == []
    assert low_critical.final_score == pytest.approx(42.5)

    missing_critical = summarize(
        plan,
        _report([_assessment("c1", None), _assessment("c2", 4), _assessment("c3", None)]),
    )
    assert missing_critical.complete is False
    assert missing_critical.critical_flags == ["c1"]
    assert missing_critical.unresolved == ["c1", "c3"]
    assert missing_critical.final_score is None
    assert "outcome" not in ScoreSummary.model_fields


def test_duplicate_question_text_does_not_boost_weight() -> None:
    questions = tuple(
        Question(id=f"q{i}", text="Describe a technical trade-off.", competency_ids=["c1"]) for i in range(4)
    )
    plan_single = _plan((40, 60))
    plan_repeated = _plan((40, 60), questions=questions)
    report = _report([_assessment("c1", 4), _assessment("c2", 2)])

    base = summarize(plan_single, report)
    repeated = summarize(plan_repeated, report)

    assert repeated == base
    assert repeated.weights == pytest.approx({"c1": 40.0, "c2": 60.0})
    assert repeated.earned == pytest.approx(70.0)


def test_summarize_rejects_legacy_plan() -> None:
    legacy_plan = _plan((50, 50), rubric_version=1)
    report = _report([_assessment("c1", 4), _assessment("c2", 3)])

    with pytest.raises(ValueError, match="Legacy"):
        summarize(legacy_plan, report)


@pytest.mark.parametrize(
    "assessed_ids",
    [
        ["c1", "c1"],
        ["c1", "c2", "c1"],
        ["c1", "unknown"],
    ],
)
def test_summarize_rejects_mismatched_assessments(assessed_ids: list[str]) -> None:
    plan = _plan((50, 50))
    report = _report([_assessment(cid, 3) for cid in assessed_ids])

    with pytest.raises(ValueError):
        summarize(plan, report)


def test_numeric_evaluation_optional_report_fields() -> None:
    report = NumericEvaluation(
        summary="Minimal evaluation report.",
        assessments=[_assessment("c1", 4), _assessment("c2", 3)],
    )
    assert report.strengths == []
    assert report.gaps == []
    assert report.qualifications == []
    assert report.needs_review == []

    summary = summarize(_plan((50, 50)), report)
    assert summary.final_score == pytest.approx(87.5)


def test_omitted_assessment_is_unresolved_and_cannot_become_a_final_score():
    summary = summarize(_plan((40, 40, 20)), _report([_assessment("c1", 4), _assessment("c2", 3)]))
    assert summary.coverage == 80 and summary.earned == 70
    assert summary.possible_min == 70 and summary.possible_max == 90
    assert summary.unresolved == ["c3"] and summary.final_score is None
