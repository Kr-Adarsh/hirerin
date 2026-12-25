import json

from test_numeric_evaluation import plan, result, turn

from backend.evaluation import evaluate, rating_checks
from backend.models import SpanAudit, SpanEvaluation
from tests.evaluation_fixtures import accepted_span_audit, span_eval_from_report


def test_audit_targets_the_selected_published_description_and_preserves_evidence_roles():
    frozen = plan()
    report = result(3)
    report.assessments[0].evidence[0].kind = "conflicting"
    check = rating_checks(frozen, report)[0]
    assert check["selected_description"] == frozen.competencies[0].meets
    assert check["candidate_evidence"][0]["kind"] == "conflicting"
    report.assessments[0].rating = 2
    assert rating_checks(frozen, report)[0]["selected_description"] == frozen.competencies[0].partial


async def test_unsupported_qualification_and_corrected_conflict_use_existing_bounded_repair():
    frozen = plan()
    frozen.role = "Data Analyst"
    frozen.qualifications = ["Python experience"]
    bad, repaired = result(2), result(2)
    for report in [bad, repaired]:
        report.qualifications = []
    from backend.models import Qualification

    bad.qualifications = [
        Qualification(
            requirement="Python experience",
            status="self_reported",
            turn_id="answer",
            quote="I would enforce a database unique key.",
        )
    ]
    repaired.qualifications = [Qualification(requirement="Python experience", status="uncertain")]
    calls = []

    class Models:
        async def structured(self, messages, schema, **kwargs):
            calls.append((schema, messages))
            if schema is SpanAudit:
                payload = json.loads(messages[1]["content"])
                assert payload["rating_checks"][0]["selected_description"] == frozen.competencies[0].partial
                if len(calls) == 2:
                    return SpanAudit(
                        unsupported=[
                            "Python experience is not asserted by the candidate quote; keep it uncertain."
                        ]
                    )
                return accepted_span_audit(messages)
            return span_eval_from_report(bad if len(calls) == 1 else repaired, messages)

    report = await evaluate(
        Models(),
        {"plan": frozen.model_dump(), "finish_reason": "candidate_end"},
        [turn("answer", "I would enforce a database unique key.")],
    )
    assert [schema for schema, _ in calls] == [
        SpanEvaluation,
        SpanAudit,
        SpanEvaluation,
        SpanAudit,
    ]
    assert report.qualifications[0].status == "uncertain"
    assert report.assessments[0].rating == 2
    assert "Python experience" in calls[2][1][-1]["content"]
