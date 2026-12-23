"""Synthetic f56ef7aa regressions; historical attempts are never mutated."""

import pytest
from conftest import answer, consent, heard, published, query
from test_adaptive_completion import Provider, context, exchange, frozen_plan, three_answers
from test_live_latency import short_deadline
from test_numeric_evaluation import plan as numeric_plan
from test_numeric_evaluation import result, turn
from test_reliability import socket

from backend.controller import action_stream, question_progress
from backend.conversation import voice_question
from backend.evaluation import eligible_quote, narrative_fairness_errors, scoped_evidence
from backend.exploration import continuation_question, followup_available, followup_lineage
from backend.models import LiveAction
from backend.providers import ProviderError


def test_saved_answer_recovers_after_primary_and_first_fallback_fail(client, monkeypatch):
    short_deadline(monkeypatch)
    client.app.state.models.pools["gemini:fixture"] = object()
    calls, snapshots = [], []

    async def stream(messages, provider="groq", metric=None):
        calls.append(provider)
        snapshots.append(messages)
        if len(calls) < 3:
            raise ProviderError("model_stream_failed")
        yield '{"action":"probe","answer_decision":"probe","unresolved_aspect":"uncertain external result","decision_reason":"External recovery remains untested.","spoken_text":"How would you recover the uncertain external result?"}'

    monkeypatch.setattr(client.app.state.models, "stream", stream)
    _, share = published(client)
    attempt = consent(client, share)
    with socket(client, share) as ws:
        heard(ws)
        answer(ws, "I would enforce a database unique key.", "saved-f56")
        events = heard(ws)
        assert not any(e["type"] in {"error", "response_delay"} for e in events)
        # A network retry of this same submission must remain idempotent.
        answer(ws, "I would enforce a database unique key.", "saved-f56")
        while ws.receive_json()["type"] != "answer_saved":
            pass
        ws.send_json({"type": "end"})
        while ws.receive_json()["type"] != "completed":
            pass
    assert calls == ["groq", "gemini", "gemini"]
    assert snapshots[0] == snapshots[1] == snapshots[2]
    rows = query(
        client, "SELECT text FROM turns WHERE attempt_id=%s AND speaker='candidate'", (attempt["id"],)
    )
    assert [r["text"] for r in rows] == ["I would enforce a database unique key."]


@pytest.mark.parametrize("provider", ["groq", "gemini"])
@pytest.mark.parametrize("remaining,redirect", [(800, False), (100, True)])
async def test_local_followup_keeps_floor_until_mandatory_time_reserve(provider, remaining, redirect):
    plan = frozen_plan()
    turns = three_answers(plan)[:2]
    state, messages = context(
        plan, turns, remaining_seconds=remaining, covered_questions=["q1"], elicited_competencies=["ml"]
    )

    class Model:
        async def stream(self, *args, **kwargs):
            yield '{"action":"probe","objective_id":"ml","spoken_text":"Could you give an example of each learning approach?"}'

    events = [e async for e in action_stream(Model(), messages, state, plan, provider=provider)]
    assert events[0][1].required_question_id == ("q2" if redirect else None)
    assert events[1][1] == (
        plan.questions[1].text if redirect else "Could you give an example of each learning approach?"
    )


@pytest.mark.parametrize("provider", ["groq", "gemini"])
async def test_useful_alternative_avoids_second_review_call(provider):
    plan = frozen_plan()
    state, messages = context(plan, three_answers(plan))
    model = Provider(
        dict(
            action="finish",
            objective_id="ml",
            continuation_question="How would false positive costs affect your choice of metric?",
        )
    )
    events = [e async for e in action_stream(model, messages, state, plan, provider=provider)]
    assert events[0][1].action == "move_on"
    assert not model.audit_calls
    assert "false positive" in events[1][1]


def test_shared_depth_and_contextual_fallback_exhaustion():
    plan = frozen_plan()
    turns = three_answers(plan)
    for i, action in enumerate(["probe", "move_on"]):
        turns += exchange(
            "ml",
            f"follow-{i}",
            f"How would you compare metric choice in case {i}?",
            "I would compare false positive costs.",
            action=action,
        )
    state, _ = context(plan, turns)
    proposal = LiveAction(action="move_on", objective_id="ml")
    assert not followup_available(plan, state, proposal)
    assert followup_lineage(state, proposal) == "q1"
    reused = LiveAction(action="move_on", objective_id="ml", required_question_id="q1")
    assert followup_lineage(state, reused) == "q1"
    assert not followup_available(plan, state, reused)
    assert state["exploration_questions"][-1]["followup_count"] == 2
    # An unconfirmed question on another anchor cannot inherit an exhausted count.
    unfinished = exchange("ml", "new-aspect", "How would you detect leakage?", "")[:1]
    unfinished[0]["metadata"].update(question_lineage_id="ml:exceeds", assessment_anchor="exceeds")
    questions, _, _ = question_progress(plan, turns + unfinished)
    assert questions[-1]["followup_count"] == 0
    state, _ = context(plan, three_answers(plan))
    bad = LiveAction(
        action="finish",
        objective_id="ml",
        continuation_question="What alternatives would you consider for Foundational AI Concepts and why?",
    )
    generated = []
    for i in range(3):
        question = continuation_question(plan, state, bad, plan.competencies[0])
        if question:
            generated.append(question)
            state["exploration_questions"].append(
                dict(state["exploration_questions"][0], turn_id=f"fallback-{i}", heard_text=question)
            )
    assert len(generated) == 1
    assert all("supervised" in q and "Foundational AI Concepts" not in q for q in generated)
    assert question is None


@pytest.mark.parametrize("provider", ["groq", "gemini"])
async def test_clarification_rephrases_current_topic_without_mandatory_redirect(provider):
    plan = frozen_plan()
    turns = three_answers(plan)[:2]
    turns[-1]["text"] = "What do you mean by that question?"
    state, messages = context(plan, turns, covered_questions=[], elicited_competencies=[])

    class Model:
        async def stream(self, *args, **kwargs):
            yield '{"action":"clarify","objective_id":"ml","input_relation":"other","spoken_text":"Could you explain how training differs when examples have labels versus when they do not?"}'

    events = [e async for e in action_stream(Model(), messages, state, plan, provider=provider)]
    assert events[0][1].action == "clarify"
    assert "labels" in events[1][1]
    assert "rephrasing the SPECIFIC" in messages[0]["content"]


def test_voice_modality_and_fairness_keep_technical_answer_without_product_complaint():
    assert "explain verbally how" in voice_question(
        "Could you write a quick code snippet showing how to handle JSON errors?"
    )
    assert (
        voice_question("Explain the complexity of this algorithm?")
        == "Explain the complexity of this algorithm?"
    )
    text = "I would enforce a database unique key. Could you clarify the question? This is a voice interview. The connection failed because TCP timed out."
    candidate = turn("answer", text)
    assert eligible_quote(candidate, "I would enforce a database unique key.")
    assert eligible_quote(candidate, "The connection failed because TCP timed out.")
    assert not eligible_quote(candidate, "Could you clarify the question?")
    assert not eligible_quote(candidate, "This is a voice interview.")
    report = result()
    report.gaps = [
        "Expressed minor friction regarding technical interview formats (coding in voice interviews)."
    ]
    assert narrative_fairness_errors(report)
    issues = scoped_evidence(report, numeric_plan(), [candidate])
    assert ("report", "narrative") in issues
    assert ("criterion", "reliable-writes") not in issues
    report.gaps = []
    report.assessments[
        0
    ].summary = "Initially requested clarification on broad technical terms before proceeding."
    assert ("criterion", "reliable-writes") in scoped_evidence(report, numeric_plan(), [candidate])
