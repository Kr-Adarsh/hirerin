import copy
import json

import pytest

from backend.evaluation import evaluate, validate_evidence
from backend.models import EvidenceAudit, NumericEvaluation, Plan
from backend.seed import example_plan
from tests.evaluation_fixtures import accepted_audit


def plan():
    data = example_plan().model_dump()
    data["rubric_version"] = 2
    data["competencies"][0].update(
        limited="Identifies a key but cannot explain its safe use.",
        partial="Explains local uniqueness but not external recovery.",
        critical=True,
    )
    return Plan.model_validate(data)


def turn(identity, text, **metadata):
    return dict(
        id=identity,
        speaker="candidate",
        text=text,
        heard_text="",
        elapsed_ms=12000,
        delivery="committed",
        metadata=metadata,
    )


def result(rating=2):
    return NumericEvaluation(
        summary="Local handling was shown; the external guarantee remains unresolved.",
        assessments=[
            dict(
                competency_id="reliable-writes",
                status="assessed",
                rating=rating,
                summary="Explains local uniqueness without an independent external guarantee.",
                evidence=[
                    dict(
                        turn_id="answer",
                        quote="I would enforce a database unique key.",
                        supports="Explains local uniqueness.",
                    )
                ],
                next_question="What if the provider processes the operation before your service crashes?",
            )
        ],
    )


@pytest.mark.parametrize(
    "metadata",
    [
        {"uncertain": True},
        {"superseded_by_continuation": True},
        {"unfinished": True},
        {"completion_state": "held"},
        {"conversation_kind": "thinking"},
    ],
)
def test_unreliable_or_superseded_candidate_evidence_is_never_scored(metadata):
    assert validate_evidence(
        result(), plan(), [turn("answer", "I would enforce a database unique key.", **metadata)]
    )


@pytest.mark.parametrize("mutation", ["missing", "duplicate", "unknown", "invalid_quote", "interviewer"])
def test_numeric_evidence_fails_safely_on_broken_identity_or_citation(mutation):
    report = result()
    turns = [turn("answer", "I would enforce a database unique key.")]
    if mutation == "missing":
        report.assessments = []
    elif mutation == "duplicate":
        report.assessments *= 2
    elif mutation == "unknown":
        report.assessments[0].competency_id = "unfrozen"
    elif mutation == "invalid_quote":
        report.assessments[0].evidence[0].quote = "I demonstrated recovery."
    else:
        turns[0]["speaker"] = "interviewer"
    assert validate_evidence(report, plan(), turns)


@pytest.mark.parametrize("rating", [0, 1, 2, 3, 4])
async def test_numeric_report_math_critical_review_and_normal_finish_use_assessment_status(rating):
    class Models:
        async def structured(self, messages, schema, **kwargs):
            return accepted_audit(messages) if schema is EvidenceAudit else result(rating)

    report = await evaluate(
        Models(),
        {
            "plan": plan().model_dump(),
            "finish_reason": "interviewer_complete",
            "covered_questions": ["checkout-retry"],
        },
        [
            dict(
                id="question",
                speaker="interviewer",
                text="Explain the mechanism.",
                heard_text="Explain the mechanism.",
                elapsed_ms=1000,
                delivery="delivered",
                metadata={},
            ),
            turn("answer", "I would enforce a database unique key."),
        ],
    )
    assert report.scoring.final_score == rating * 25 and report.scoring.coverage == 100
    assert report.scoring.critical_flags == (["reliable-writes"] if rating < 3 else [])
    assert not any("incomplete time" in s for s in report.needs_review)


def test_no_heard_question_cannot_establish_a_zero_rating():
    assert validate_evidence(result(0), plan(), [turn("answer", "I would enforce a database unique key.")])


async def test_semantic_audit_rejects_hint_repetition_and_unsubstantiated_high_rating():
    calls = []

    class Models:
        async def structured(self, messages, schema, **kwargs):
            calls.append(schema)
            return (
                EvidenceAudit(
                    unsupported=["Repeats the interviewer's hint without explaining the mechanism."]
                )
                if schema is EvidenceAudit
                else result(4)
            )

    report = await evaluate(
        Models(),
        {"plan": plan().model_dump(), "finish_reason": "candidate_end"},
        [turn("answer", "I would enforce a database unique key.")],
    )
    assert report.scoring.final_score is None and report.scoring.coverage == 0
    assert report.assessments[0].status == "insufficient_evidence"
    assert calls == [NumericEvaluation, EvidenceAudit] * 2


async def test_uncertain_only_answer_needs_no_inference_and_preserves_followup():
    class Models:
        async def structured(self, *args, **kwargs):
            raise AssertionError("No reliable evidence to assess")

    report = await evaluate(
        Models(),
        {"plan": plan().model_dump(), "finish_reason": "candidate_end"},
        [turn("answer", "Unconfirmed words", uncertain=True)],
    )
    assert report.scoring.coverage == 0 and report.scoring.possible_max == 100
    assert report.assessments[0].next_question and report.scoring.critical_flags


@pytest.mark.parametrize(
    "name", ["smoke-strong", "baseline-hesitant", "baseline-gradual_partial", "baseline-corrects"]
)
def test_retained_legacy_experiments_keep_labels_without_numeric_conversion(name):
    from pathlib import Path

    path = Path("tests/artifacts/voice-experiments") / name / "assessment.json"
    if not path.exists():
        pytest.skip("Private cached synthetic artifact unavailable")
    original = json.loads(path.read_text())
    snapshot = copy.deepcopy(original)
    frozen = Plan.model_validate(original["plan"])
    assert frozen.rubric_version == 1
    assert "scoring" not in original["report"]
    assert original == snapshot


@pytest.mark.parametrize(
    "code", ["context_budget", "minute_quota", "daily_quota", "model_busy", "not_configured"]
)
async def test_independent_audit_preflight_fallback_keeps_partial_credit_and_marks_review(code):
    from backend.providers import ProviderError

    calls = []

    class Models:
        async def structured(self, messages, schema, *, provider="gemini", **kwargs):
            calls.append((schema, provider))
            if schema is NumericEvaluation:
                return result(2)
            if provider == "groq":
                raise ProviderError(code)
            return accepted_audit(messages)

    report = await evaluate(
        Models(),
        {"plan": plan().model_dump(), "finish_reason": "candidate_end"},
        [turn("answer", "I would enforce a database unique key.")],
    )
    assert report.assessments[0].rating == 2
    assert any("Independent audit capacity" in item for item in report.needs_review)
    assert calls == [(NumericEvaluation, "gemini"), (EvidenceAudit, "groq"), (EvidenceAudit, "gemini")]


async def test_independent_audit_http_failure_preserves_provider_failure_boundary():
    from backend.providers import ProviderError

    calls = []

    class Models:
        async def structured(self, messages, schema, *, provider="gemini", **kwargs):
            calls.append((schema, provider))
            if schema is NumericEvaluation:
                return result(2)
            raise ProviderError("provider_http_400")

    with pytest.raises(ProviderError, match="temporarily unavailable") as failure:
        await evaluate(
            Models(),
            {"plan": plan().model_dump(), "finish_reason": "candidate_end"},
            [turn("answer", "I would enforce a database unique key.")],
        )
    assert failure.value.code == "provider_http_400"
    assert calls == [(NumericEvaluation, "gemini"), (EvidenceAudit, "groq")]
