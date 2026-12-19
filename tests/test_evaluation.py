import json

import pytest

from backend.evaluation import evaluate, validate_evidence
from backend.models import Evaluation, EvidenceAudit
from backend.seed import example_plan


class OverratingModel:
    def __init__(self):
        self.evaluations = 0
        self.audits = 0
        self.inputs = []

    async def structured(self, messages, schema, **kwargs):
        self.inputs.append(messages)
        if schema is EvidenceAudit:
            self.audits += 1
            return EvidenceAudit(
                unsupported=["The meets anchor also requires provider idempotency, which is untested."]
                if self.audits == 1
                else []
            )
        self.evaluations += 1
        return Evaluation(
            summary="The correction demonstrates local uniqueness; external guarantees remain untested.",
            assessments=[
                {
                    "competency_id": "reliable-writes",
                    "rating": "meets" if self.evaluations == 1 else "insufficient_evidence",
                    "coverage": "partial",
                    "summary": "Local uniqueness was demonstrated, while the full anchor remains untested.",
                    "evidence": [
                        {
                            "turn_id": "correction",
                            "quote": "a unique order key in the database",
                            "supports": "Proposes local database uniqueness.",
                        }
                    ],
                }
            ],
        )


async def test_semantic_repair_checks_full_anchor_and_preserves_correction():
    model = OverratingModel()
    turns = [
        {
            "id": "initial",
            "speaker": "candidate",
            "text": "I would check first.",
            "heard_text": "",
            "elapsed_ms": 1000,
            "delivery": "committed",
            "metadata": {},
        },
        {
            "id": "correction",
            "speaker": "candidate",
            "text": "I correct that: a unique order key in the database.",
            "heard_text": "",
            "elapsed_ms": 2000,
            "delivery": "committed",
            "metadata": {},
        },
    ]
    attempt = {
        "plan": example_plan().model_dump(),
        "finish_reason": "candidate_end",
        "covered_questions": ["checkout-retry"],
        "disruption_count": 1,
    }
    result = await evaluate(model, attempt, turns)
    assert result.assessments[0].rating == "insufficient_evidence"
    assert result.assessments[0].evidence[0].quote == "a unique order key in the database"
    assert model.evaluations == 2 and model.audits == 2
    first_request = json.loads(model.inputs[0][1]["content"])
    assert [t["id"] for t in first_request["transcript"]] == ["initial", "correction"]
    assert any("disruption" in item for item in result.needs_review)


async def test_missing_qualifications_survive_an_insufficient_report():
    plan = example_plan()
    plan.qualifications = ["Required professional certification"]
    result = await evaluate(OverratingModel(), {"plan": plan.model_dump(), "finish_reason": "abandoned"}, [])
    assert result.qualifications[0].requirement == "Required professional certification"
    assert result.qualifications[0].status == "uncertain"
    assert all(a.rating == "insufficient_evidence" for a in result.assessments)


@pytest.mark.parametrize(
    "rating,kind,valid",
    [("below", "conflicting", True), ("meets", "conflicting", False), ("exceeds", "conflicting", False)],
)
def test_evidence_direction_allows_errors_to_justify_a_below_rating(rating, kind, valid):
    report = Evaluation(
        summary="The proposed read check leaves a race unresolved.",
        assessments=[
            {
                "competency_id": "reliable-writes",
                "rating": rating,
                "coverage": "covered",
                "summary": "A read before writing does not exclude concurrent requests.",
                "evidence": [
                    {
                        "turn_id": "answer",
                        "quote": "I would check first.",
                        "supports": "The mechanism leaves concurrent writes unprotected.",
                        "kind": kind,
                    }
                ],
            }
        ],
    )
    turns = [{"id": "answer", "speaker": "candidate", "text": "I would check first.", "metadata": {}}]
    assert (not validate_evidence(report, example_plan(), turns)) is valid
    report.assessments[0].evidence = []
    assert validate_evidence(report, example_plan(), turns)
