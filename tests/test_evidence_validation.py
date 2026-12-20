import pytest

from backend.evaluation import validate_evidence
from backend.models import Evaluation
from backend.seed import example_plan

CANDIDATE_QUOTE = "an idempotency key with a unique database constraint"
CANDIDATE_TEXT = f"I store {CANDIDATE_QUOTE} so retries do not charge twice."
INVENTED_QUOTE = "a distributed consensus lock across payment regions"


def _make_report(turn_id="candidate-1", quote=CANDIDATE_QUOTE):
    return Evaluation(
        summary="The candidate describes a durable key to prevent duplicate charges.",
        assessments=[
            {
                "competency_id": "reliable-writes",
                "rating": "meets",
                "coverage": "covered",
                "summary": "Proposes an idempotency key backed by a unique constraint.",
                "evidence": [
                    {
                        "turn_id": turn_id,
                        "quote": quote,
                        "supports": "Describes safe retry handling for checkout writes.",
                        "kind": "supporting",
                    }
                ],
            }
        ],
    )


def _candidate_turn(text=CANDIDATE_TEXT, uncertain=False):
    return {
        "id": "candidate-1",
        "speaker": "candidate",
        "text": text,
        "metadata": {"uncertain": True} if uncertain else {},
    }


def _interviewer_turn(text=CANDIDATE_QUOTE):
    return {
        "id": "interviewer-1",
        "speaker": "interviewer",
        "text": text,
        "heard_text": text,
        "metadata": {},
    }


def test_valid_exact_confirmed_candidate_quote_accepted():
    errors = validate_evidence(_make_report(), example_plan(), [_candidate_turn()])
    assert errors == []


@pytest.mark.parametrize(
    "turn_id,quote,turns",
    [
        pytest.param("missing-turn", CANDIDATE_QUOTE, [_candidate_turn()], id="missing-turn"),
        pytest.param("candidate-1", INVENTED_QUOTE, [_candidate_turn()], id="invented-quote"),
        pytest.param(
            "interviewer-1",
            CANDIDATE_QUOTE,
            [_interviewer_turn(CANDIDATE_QUOTE), _candidate_turn(text="That sounds right.")],
            id="matching-interviewer-quote",
        ),
    ],
)
def test_invalid_candidate_evidence_rejected(turn_id, quote, turns):
    errors = validate_evidence(_make_report(turn_id=turn_id, quote=quote), example_plan(), turns)
    assert errors == ["Invalid candidate evidence in reliable-writes."]


def test_uncertain_candidate_transcription_rejected():
    errors = validate_evidence(_make_report(), example_plan(), [_candidate_turn(uncertain=True)])
    assert errors == ["Unconfirmed transcription cannot support reliable-writes."]
