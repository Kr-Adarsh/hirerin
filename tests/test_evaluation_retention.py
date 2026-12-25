import copy

import pytest

from backend.evaluation import evaluate
from backend.models import AuditRejection, EvidenceAudit, NumericEvaluation, Qualification, SpanAudit
from tests.evaluation_fixtures import accepted_span_audit, span_eval_from_report
from tests.test_numeric_evaluation import plan as base_plan
from tests.test_numeric_evaluation import turn


def case():
    plan = base_plan()
    first = plan.competencies[0].model_copy(update={"critical": False})
    second = first.model_copy(update={"id": "second", "name": "Other criterion"})
    plan = plan.model_copy(update={"competencies": [first, second], "qualifications": []})
    turns = [turn("answer", "I would enforce a database unique key. I would check external status.")]
    report = NumericEvaluation(
        summary="Proposed assessment.",
        assessments=[
            dict(
                competency_id=c.id,
                status="assessed",
                rating=2,
                summary="Demonstrated partial knowledge.",
                evidence=[dict(turn_id="answer", quote=quote, supports="Demonstrated part.")],
            )
            for c, quote in zip(
                plan.competencies,
                ["I would enforce a database unique key.", "I would check external status."],
            )
        ],
    )
    return plan, turns, report


class Models:
    def __init__(self, reports, reject=None):
        self.reports = iter(reports)
        self.reject = reject
        self.calls = []
        self.providers = []

    async def structured(self, messages, schema, **kwargs):
        self.calls.append(schema)
        self.providers.append(kwargs.get("provider", "gemini"))
        if schema is not SpanAudit:
            return span_eval_from_report(copy.deepcopy(next(self.reports)), messages)
        audit = accepted_span_audit(messages)
        if self.reject:
            self.reject(audit, messages)
        return audit


async def run(models, plan, turns):
    return await evaluate(models, {"plan": plan.model_dump(), "finish_reason": "candidate_end"}, turns)


@pytest.mark.parametrize(
    "failure", ["citation", "semantic", "missing_check", "inferred_basis", "bad_quote", "duplicate"]
)
async def test_one_rejected_target_does_not_erase_audited_partial_credit(failure):
    plan, turns, report = case()
    if failure == "citation":
        report.assessments[1].evidence[0].quote = "Invented answer."
    if failure == "duplicate":
        report.assessments.append(report.assessments[1].model_copy(deep=True))

    def reject(audit, _messages):
        for check in list(audit.checks):
            if check.identity != "second":
                continue
            if failure == "semantic":
                audit.unsupported.append(
                    AuditRejection(
                        target="criterion",
                        identity="second",
                        reason="The selected level requires an unstated guarantee.",
                    )
                )
            elif failure == "missing_check":
                audit.checks.remove(check)
            elif failure == "inferred_basis":
                check.conditions[0].basis = "inferred"
            elif failure == "bad_quote":
                check.conditions[0].span_ids = ["invalid:quote"]
        # Real model output is parsed into this schema before evaluation sees it.
        parsed = SpanAudit.model_validate(audit.model_dump())
        audit.unsupported = parsed.unsupported

    models = Models([report, report], reject)
    result = await run(models, plan, turns)
    assert [a.rating for a in result.assessments] == [2, None]
    assert result.scoring.coverage == 50
    assert result.scoring.final_score is None
    assert result.assessments[0].evidence[0].quote in turns[0]["text"]
    assert any("second" in reason for reason in result.needs_review)
    assert len(models.calls) == 4


async def test_invalid_qualification_cannot_zero_valid_technical_ratings():
    plan, turns, report = case()
    plan = plan.model_copy(update={"qualifications": ["Specific experience"]})
    report.qualifications = [
        Qualification(
            requirement="Specific experience",
            status="self_reported",
            turn_id="answer",
            quote="Invented experience",
        )
    ]
    result = await run(Models([report, report]), plan, turns)
    assert [a.rating for a in result.assessments] == [2, 2]
    assert result.scoring.coverage == 100 and result.scoring.final_score == 50
    assert result.qualifications[0].status == "uncertain"
    assert any("qualification Specific experience" in reason for reason in result.needs_review)


async def test_repair_cannot_overwrite_an_independently_accepted_grade():
    plan, turns, report = case()
    repaired = report.model_copy(deep=True)
    repaired.assessments[0].evidence[0].quote = "Invented replacement."
    report.assessments[1].evidence[0].quote = "Invented first proposal."
    result = await run(Models([report, repaired]), plan, turns)
    assert [a.rating for a in result.assessments] == [2, 2]
    assert result.scoring.coverage == 100
    assert result.assessments[0].evidence[0].quote == "I would enforce a database unique key."


async def test_report_narrative_rejection_does_not_invalidate_checked_ratings():
    plan, turns, report = case()

    def reject(audit, _messages):
        audit.unsupported = EvidenceAudit(
            unsupported=[
                dict(target="report", identity="narrative", reason="Summary overstates the evidence.")
            ]
        ).unsupported

    result = await run(Models([report, report], reject), plan, turns)
    assert result.scoring.coverage == 100 and result.scoring.final_score == 50
    assert result.strengths == result.gaps == []
    assert "Validated evidence" in result.summary


async def test_genuinely_insufficient_answers_do_not_receive_forced_ratings():
    plan, turns, report = case()
    for a in report.assessments:
        a.status = "insufficient_evidence"
        a.rating = None
        a.evidence = []
        a.next_question = "Could you explain the mechanism?"
    result = await run(Models([report]), plan, [turn("answer", "I do not know.")])
    assert result.scoring.final_score is None and result.scoring.coverage == 0
    assert all(a.rating is None for a in result.assessments)


async def test_ambiguous_audit_rejection_stays_fail_closed():
    plan, turns, report = case()

    def reject(audit, _messages):
        audit.unsupported = ["An unscoped rejection cannot safely identify valid ratings."]

    result = await run(Models([report, report], reject), plan, turns)
    assert result.scoring.final_score is None and result.scoring.coverage == 0
    assert any("could not be attributed" in reason for reason in result.needs_review)


async def test_v2_evaluation_and_audit_both_run_on_gemini():
    plan, turns, report = case()
    models = Models([report])
    result = await run(models, plan, turns)
    assert [a.rating for a in result.assessments] == [2, 2]
    assert len(models.calls) == 2
    assert models.providers == ["gemini", "gemini"]


def test_exact_span_snaps_stt_punctuation_and_rejects_ellipsis_or_invention():
    from backend.evaluation import exact_span

    raw = "Absolutely, so traditional. Programming is basically writing code, while machine learning learns."
    assert (
        exact_span("traditional programming is basically writing code", raw)
        == "traditional. Programming is basically writing code"
    )
    assert exact_span("traditional. Programming", raw) == "traditional. Programming"
    assert exact_span("traditional ... machine learning", raw) is None
    assert exact_span("traditional python programming", raw) is None
    assert exact_span("gramming IS basically", raw) is None
    assert exact_span("", raw) is None
    stt_raw = "discrete options or fixed. ఆ definite choices and can make decisions."
    # Non-Latin tokens can carry meaning; mismatched words require model repair.
    assert (
        exact_span("discrete options or fixed. ఁ definite choices and can make decisions.", stt_raw) is None
    )
    assert exact_span("ఁ definite", stt_raw) is None
