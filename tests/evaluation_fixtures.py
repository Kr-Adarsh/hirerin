"""Explicit auditor acceptance stub for pipeline tests, not a semantic validator."""

import json

from backend.evaluation import rubric_conditions
from backend.models import (
    EvidenceAudit,
    SpanAssessment,
    SpanAudit,
    SpanAuditCheck,
    SpanConditionEvidence,
    SpanEvaluation,
    SpanEvidence,
    SpanQualification,
)


def _match_span_ids(quote, span_catalog, turn_id=None):
    if not quote:
        return []
    hits = [
        s["span_id"]
        for s in span_catalog
        if (turn_id is None or s["turn_id"] == turn_id) and (quote in s["text"] or s["text"] in quote)
    ]
    return hits


def span_eval_from_report(report, messages):
    """Convert a NumericEvaluation fixture into SpanEvaluation using evidence_spans from messages."""
    payload = json.loads(messages[1]["content"])
    spans = payload.get("evidence_spans", [])
    assessments = []
    for a in report.assessments:
        ev = []
        for e in a.evidence:
            ids = _match_span_ids(e.quote, spans, e.turn_id) or [f"invalid:{e.quote[:16]}"]
            ev.append(SpanEvidence(span_ids=ids, supports=e.supports, kind=e.kind))
        assessments.append(
            SpanAssessment(
                competency_id=a.competency_id,
                status=a.status,
                rating=a.rating,
                summary=a.summary,
                evidence=ev,
                next_question=a.next_question,
            )
        )
    qualifications = []
    for q in report.qualifications:
        if q.status == "self_reported":
            ids = _match_span_ids(q.quote, spans, q.turn_id) or [f"invalid:{(q.quote or '')[:16]}"]
            qualifications.append(SpanQualification(requirement=q.requirement, status=q.status, span_ids=ids))
        else:
            qualifications.append(SpanQualification(requirement=q.requirement, status=q.status))
    return SpanEvaluation(
        summary=report.summary,
        strengths=report.strengths,
        gaps=report.gaps,
        assessments=assessments,
        qualifications=qualifications,
        needs_review=report.needs_review,
    )


def accepted_span_audit(messages):
    """Return an unconditional acceptance SpanAudit fixture referencing evidence_spans IDs."""
    payload = json.loads(messages[1]["content"])
    spans = payload.get("evidence_spans", [])
    checks = []
    for item in payload.get("rating_checks", []):
        ev_ids = []
        for e in item.get("candidate_evidence", []):
            ev_ids.extend(_match_span_ids(e.get("quote", ""), spans, e.get("turn_id")))
        ev_ids = list(dict.fromkeys(ev_ids))
        conditions = [
            SpanConditionEvidence(
                condition=condition,
                basis="direct",
                span_ids=ev_ids,
                supports="Synthetic span support.",
            )
            for condition in item.get(
                "mandatory_conditions", rubric_conditions(item["selected_description"])
            )
            or [item["selected_description"]]
        ]
        check = SpanAuditCheck(
            target="criterion",
            identity=item["criterion_id"],
            description=item["selected_description"],
            conditions=conditions,
        )
        if item.get("status") == "insufficient_evidence":
            available = [
                t["id"]
                for t in payload.get("transcript", [])
                if t["speaker"] == "candidate" and t.get("evidence_spans")
            ]
            check.reviewed_turn_ids = available
            check.lower_levels_considered = [0, 1, 2, 3, 4]
            check.missing_conditions = ["Synthetic fixture: the independent safeguard is untested."]
            check.conditions[0].basis = "missing"
            check.conditions[0].span_ids = []
        checks.append(check)
    for q in payload.get("qualification_checks", []):
        ids = _match_span_ids(q.get("quote", ""), spans, q.get("turn_id"))
        checks.append(
            SpanAuditCheck(
                target="qualification",
                identity=q["requirement"],
                description=q["requirement"],
                conditions=[
                    SpanConditionEvidence(
                        condition=condition,
                        basis="direct",
                        span_ids=ids,
                        supports="Synthetic explicit self-report.",
                    )
                    for condition in rubric_conditions(q["requirement"])
                ],
            )
        )
    return SpanAudit(checks=checks)


def accepted_audit(messages):
    """Return an unconditional acceptance audit fixture; not a semantic validator."""
    payload = json.loads(messages[1]["content"])
    checks = [
        {
            "target": "criterion",
            "identity": item["criterion_id"],
            "description": item["selected_description"],
            "conditions": [
                {
                    "condition": condition,
                    "basis": "direct",
                    "evidence": item.get("candidate_evidence", []),
                }
                for condition in item.get(
                    "mandatory_conditions", rubric_conditions(item["selected_description"])
                )
                or [item["selected_description"]]
            ],
        }
        for item in payload.get("rating_checks", [])
    ]
    available = [
        t["id"]
        for t in payload.get("transcript", [])
        if t["speaker"] == "candidate" and t.get("evidence_spans")
    ]
    for check, item in zip(checks, payload.get("rating_checks", []), strict=True):
        if item.get("status") == "insufficient_evidence":
            check.update(
                reviewed_turn_ids=available,
                lower_levels_considered=[0, 1, 2, 3, 4],
                missing_conditions=["Synthetic fixture: the independent safeguard is untested."],
            )
            check["conditions"][0].update(basis="missing", evidence=[])
    checks.extend(
        {
            "target": "qualification",
            "identity": q["requirement"],
            "description": q["requirement"],
            "conditions": [
                {
                    "condition": condition,
                    "basis": "direct",
                    "evidence": [
                        {
                            "turn_id": q["turn_id"],
                            "quote": q["quote"],
                            "supports": "Synthetic explicit self-report.",
                        }
                    ],
                }
                for condition in rubric_conditions(q["requirement"])
            ],
        }
        for q in payload.get("qualification_checks", [])
    )
    return EvidenceAudit(checks=checks)
