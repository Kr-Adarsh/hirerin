import copy
import json

import pytest

from backend.evaluation import evaluate, validate_evidence
from backend.models import NumericEvaluation, Plan, SpanAudit, SpanEvaluation
from backend.seed import example_plan
from tests.evaluation_fixtures import accepted_span_audit, span_eval_from_report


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
            return (
                accepted_span_audit(messages)
                if schema is SpanAudit
                else span_eval_from_report(result(rating), messages)
            )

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
                SpanAudit(
                    unsupported=["Repeats the interviewer's hint without explaining the mechanism."]
                )
                if schema is SpanAudit
                else span_eval_from_report(result(4), messages)
            )

    report = await evaluate(
        Models(),
        {"plan": plan().model_dump(), "finish_reason": "candidate_end"},
        [turn("answer", "I would enforce a database unique key.")],
    )
    assert report.scoring.final_score is None and report.scoring.coverage == 0
    assert report.assessments[0].status == "insufficient_evidence"
    assert calls == [SpanEvaluation, SpanAudit] * 2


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


async def test_v2_audit_uses_gemini_and_preserves_provider_failure_boundary():
    from backend.providers import ProviderError

    calls = []

    class Models:
        async def structured(self, messages, schema, *, provider="gemini", **kwargs):
            calls.append((schema, provider))
            if schema is SpanEvaluation:
                return span_eval_from_report(result(2), messages)
            raise ProviderError("provider_http_400")

    with pytest.raises(ProviderError, match="temporarily unavailable") as failure:
        await evaluate(
            Models(),
            {"plan": plan().model_dump(), "finish_reason": "candidate_end"},
            [turn("answer", "I would enforce a database unique key.")],
        )
    assert failure.value.code == "provider_http_400"
    assert calls == [(SpanEvaluation, "gemini"), (SpanAudit, "gemini")]


async def test_numbered_spans_preserve_exact_stt_and_merge_contiguous_only():
    from backend.evaluation import hydrate_span_ids, numbered_spans

    raw = (
        "So resonance of a thing is when the model is simple. "
        "Overfitting. People to. Understand things too well. "
        "Precision and recall handle class imbalance."
    )
    turns = [turn("t1", raw)]
    catalog, span_map = numbered_spans(turns)
    assert len(catalog) >= 3
    for item in catalog:
        entry = span_map[item["span_id"]]
        assert turns[0]["text"][entry["start"] : entry["end"]] == item["text"]

    # Contiguous adjacent spans merge seamlessly without ellipses.
    merged, unknown = hydrate_span_ids(["s2", "s3"], span_map, turns)
    assert not unknown and len(merged) == 1
    assert merged[0][0] == "t1" and merged[0][1] in raw

    # Non-adjacent spans stay separate (never spliced with "...").
    separate, unknown = hydrate_span_ids(["s1", catalog[-1]["span_id"]], span_map, turns)
    assert not unknown and len(separate) == 2
    assert "..." not in separate[0][1] and "..." not in separate[1][1]

    # Unknown span ID triggers safe rejection instead of inventing a quote.
    _, unknown = hydrate_span_ids(["s999"], span_map, turns)
    assert unknown == ["s999"]


async def test_noisy_stt_answer_scores_cleanly_via_span_ids_without_retyping():
    from backend.models import SpanAssessment, SpanEvaluation, SpanEvidence

    noisy = (
        "So resonance of a thing is when the model is very simple. "
        "Overfitting. People to. Understand things too well, catching noise."
    )
    turns = [turn("c1-turn", noisy)]

    class Models:
        async def structured(self, messages, schema, **kwargs):
            if schema is SpanAudit:
                return accepted_span_audit(messages)
            payload = json.loads(messages[1]["content"])
            all_ids = [s["span_id"] for s in payload["evidence_spans"]]
            return SpanEvaluation(
                summary="Demonstrates overfitting and underfitting via numbered spans.",
                assessments=[
                    SpanAssessment(
                        competency_id="reliable-writes",
                        status="assessed",
                        rating=3,
                        summary="Explains both phenomena despite rough STT phrasing.",
                        evidence=[SpanEvidence(span_ids=all_ids, supports="Covers both concepts.")],
                    )
                ],
            )

    report = await evaluate(Models(), {"plan": plan().model_dump(), "finish_reason": "candidate_end"}, turns)
    assert report.scoring.final_score == 75
    assert report.scoring.coverage == 100
    assert report.assessments[0].evidence[0].quote == noisy
