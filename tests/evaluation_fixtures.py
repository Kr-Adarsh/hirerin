"""Explicit auditor acceptance stub for pipeline tests, not a semantic validator."""

import json

from backend.models import EvidenceAudit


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
                    "condition": item["selected_description"],
                    "basis": "direct",
                    "evidence": item.get("candidate_evidence", []),
                }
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
                    "condition": q["requirement"],
                    "basis": "direct",
                    "evidence": [
                        {
                            "turn_id": q["turn_id"],
                            "quote": q["quote"],
                            "supports": "Synthetic explicit self-report.",
                        }
                    ],
                }
            ],
        }
        for q in payload.get("qualification_checks", [])
    )
    return EvidenceAudit(checks=checks)
