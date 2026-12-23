"""Compact regressions for the defects exposed by the 7a136ec8 synthetic run."""

import json
from types import SimpleNamespace

import pytest
from conftest import answer, consent, heard, published, query
from test_adaptive_completion import Provider, context, frozen_plan, three_answers
from test_reliability import socket

from backend.controller import action_stream, live_context
from backend.evaluation import (
    condition_contract_errors,
    requires_written_artifact,
    rubric_conditions,
    validate_evidence,
)
from backend.exploration import (
    ProgressionError,
    audit_completion,
    completion_targets,
    invalid_completion_target,
)
from backend.models import ConditionEvidence
from backend.providers import Models, ProviderError


def supported(description, quote="The independent explanation supports this condition."):
    return [
        ConditionEvidence(
            condition=c,
            basis="direct",
            evidence=[dict(turn_id="answer", quote=quote, supports=f"Explains {c} independently.")],
        )
        for c in rubric_conditions(description)
    ]


def test_compound_contract_rejects_the_old_full_description_single_quote_shortcut():
    description = (
        "Explains concepts with practical context, noting trade-offs between metrics or model paradigms."
    )
    assert rubric_conditions(description) == [
        "Explains concepts with practical context",
        "noting trade-offs between metrics or model paradigms",
    ]
    old = [
        ConditionEvidence(
            condition=description,
            basis="direct",
            evidence=[
                dict(turn_id="answer", quote="I train a churn model.", supports="Explains practical context.")
            ],
        )
    ]
    assert condition_contract_errors(description, old)
    assert condition_contract_errors(description, supported(description)) == []
    assert rubric_conditions("Uses a unique key or an atomic insert and reconciles uncertain outcomes.") == [
        "Uses a unique key or an atomic insert",
        "reconciles uncertain outcomes",
    ]
    assert rubric_conditions("Explains the trade-off between precision and recall.") == [
        "Explains the trade-off between precision and recall"
    ]


def test_written_code_cannot_be_certified_as_conceptual_code_but_verbal_top_anchors_remain_attainable():
    assert requires_written_artifact("Writes robust code and demonstrates error handling.")
    assert rubric_conditions("Writes robust, idiomatic Python code and explains rate limiting.") == [
        "Writes robust, idiomatic Python code",
        "explains rate limiting",
    ]
    verbal = "Explains how to write robust code and handle errors verbally."
    assert not requires_written_artifact(verbal)
    assert condition_contract_errors(verbal, supported(verbal)) == []
    assert condition_contract_errors(
        "Writes robust code and explains rate limiting.",
        supported("Writes robust code and explains rate limiting."),
    )
    from test_numeric_evaluation import plan, result, turn

    frozen = plan()
    frozen.competencies[0].exceeds = "Writes robust code and explains rate limiting."
    assert any(
        "voice-only" in e
        for e in validate_evidence(
            result(4), frozen, [turn("answer", "I would enforce a database unique key.")]
        )
    )


def test_completion_modality_limitation_cannot_waive_other_oral_conditions():
    from test_adaptive_completion import supported_audit
    plan = frozen_plan()
    plan.competencies[1].exceeds = "Writes robust, idiomatic Python code and explains rate limiting."
    turns = three_answers(plan)
    state, _ = context(plan, turns)
    audit = supported_audit(dict(
        targets=[dict(competency_id=cid, anchor=anchor, description=description,
                      mandatory_conditions=rubric_conditions(description))
                 for (cid, anchor), description in completion_targets(plan, state).items()],
        questions=state["exploration_questions"],
        candidate_answers=[dict(id=t["id"], evidence_spans=[dict(text=t["text"])])
                           for t in turns if t["speaker"] == "candidate"],
    ))
    target = next(c for c in audit.checks if c.competency_id == "python" and c.anchor == "exceeds")
    assert invalid_completion_target(audit, plan, state, turns) == ("python", "exceeds")
    target.disposition = "unavailable"
    target.conditions[0].basis = "missing"
    target.conditions[0].evidence = []
    assert invalid_completion_target(audit, plan, state, turns) is None
    target.conditions[1].basis = "missing"
    target.conditions[1].evidence = []
    assert invalid_completion_target(audit, plan, state, turns) == ("python", "exceeds")


@pytest.mark.parametrize("provider", ["groq", "gemini"])
async def test_inline_probe_is_local_and_uses_no_completion_review(provider):
    plan = frozen_plan()
    turns = three_answers(plan)
    state, messages = context(plan, turns)

    class Model:
        async def stream(self, *args, **kwargs):
            yield json.dumps(
                dict(
                    action="probe",
                    objective_id="prompt",
                    answer_decision="probe",
                    unresolved_aspect="validation when the model omits a required field",
                    decision_reason="The answer states a schema but leaves validation failure handling unexplored.",
                    spoken_text="How would your application handle an output that omits a required field?",
                )
            )

        async def structured(self, *args, **kwargs):
            raise AssertionError("A useful inline probe requires no separate review.")

    events = [e async for e in action_stream(Model(), messages, state, plan, provider=provider)]
    assert events[0][1].answer_decision == "probe"
    assert events[0][1].objective_id == "prompt"


@pytest.mark.parametrize("defect", ["topic_switch", "conflicting_action", "no_focus", "no_reason"])
async def test_contradictory_decisions_are_rejected_before_speech_with_regeneration_feedback(defect):
    plan = frozen_plan()
    state, messages = context(plan, three_answers(plan))
    fields = dict(
        action="probe",
        objective_id="prompt",
        answer_decision="probe",
        unresolved_aspect="validation failure",
        decision_reason="Validation failure handling is unexplored.",
    )
    if defect == "topic_switch":
        fields["objective_id"] = "ml"
    if defect == "conflicting_action":
        fields["answer_decision"] = "advance"
    if defect == "no_focus":
        fields["unresolved_aspect"] = ""
    if defect == "no_reason":
        fields["decision_reason"] = ""
    model = Provider(fields)
    with pytest.raises(ProgressionError):
        _ = [e async for e in action_stream(model, messages, state, plan)]
    assert state["generation_feedback"]
    assert not model.audit_calls


def test_live_context_omits_previous_audit_payload_and_retains_late_answer_evidence():
    plan = frozen_plan()
    turns = three_answers(plan)
    turns[-1]["text"] = (
        "Opening explanation. " + "elaboration " * 800 + "Late evidence: validate and retry the failed field."
    )
    state, _ = context(plan, turns)
    state["repeat_turn"] = dict(
        text="Saved question", metadata={"completion_audit": "PRIVATE_AUDIT_RECURSION" * 1000}
    )
    messages = live_context({"plan": plan.model_dump()}, turns, state)
    assert "PRIVATE_AUDIT_RECURSION" not in messages[1]["content"]
    assert "Late evidence: validate and retry the failed field." in messages[1]["content"]
    assert "repeat_turn" in state  # Backend replay keeps its authoritative source.


async def test_a_response_retry_cannot_launch_the_same_completion_review_twice():
    plan = frozen_plan()
    state, messages = context(plan, three_answers(plan))
    calls = []

    class Model:
        async def structured(self, *args, **kwargs):
            calls.append(1)
            raise ProviderError("provider_http_503")

    await audit_completion(Model(), messages, state, plan)
    await audit_completion(Model(), messages, state, plan)
    assert calls == [1]


def test_context_preflight_uses_actual_pool_budget_without_reserving_or_increasing_it():
    model = object.__new__(Models)
    model.settings = SimpleNamespace(groq_model="openai/gpt-oss-120b")
    model.pools = {"groq:production1": SimpleNamespace(tpm=7000)}
    assert model.live_context_fits("groq", [{"role": "user", "content": "Short question"}])
    assert not model.live_context_fits("groq", [{"role": "user", "content": "x" * 25000}])
    assert model.pools["groq:production1"].tpm == 7000


def test_answer_decision_is_persisted_on_the_actual_saved_answer(client, monkeypatch):
    async def stream(*args, **kwargs):
        yield '{"action":"probe","objective_id":"reliable-writes","answer_decision":"probe","unresolved_aspect":"uncertain external outcome","decision_reason":"The unique key covers local writes; the external outcome remains unexplored.","spoken_text":"What would you do if the external operation succeeded before your service crashed?"}'

    monkeypatch.setattr(client.app.state.models, "stream", stream)
    _, share = published(client)
    attempt = consent(client, share)
    with socket(client, share) as ws:
        heard(ws)
        answer(ws, "I would enforce a database unique key.", "decision-saved")
        heard(ws)
        ws.send_json({"type": "end"})
        while ws.receive_json()["type"] != "completed":
            pass
    rows = query(
        client, "SELECT metadata FROM turns WHERE attempt_id=%s AND speaker='candidate'", (attempt["id"],)
    )
    review = rows[0]["metadata"]["answer_review"]
    assert review["decision"] == "probe" and review["source"] == "model"
    assert review["question_id"] == rows[0]["metadata"]["answer_to_turn_id"]
