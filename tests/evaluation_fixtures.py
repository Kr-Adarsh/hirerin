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
                    "counterexample": None,
                    "condition": item["selected_description"],
                    "basis": "direct",
                    "evidence": item.get("citation_ids", item.get("candidate_evidence", [])),
                }
            ],
        }
        for item in payload.get("rating_checks", [])
    ]
    checks.extend(
        {
            "target": "qualification",
            "identity": q["requirement"],
            "description": q["requirement"],
            "conditions": [
                {
                    "counterexample": None,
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
