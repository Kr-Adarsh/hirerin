"""Recovery/replay regressions shaped by manual attempt 2f1c34a0."""

import pytest
from conftest import answer, consent, heard, published, query
from test_reliability import socket

from backend.controller import make_controller, route_event
from backend.conversation import recovery_only
from backend.db import digest
from backend.exploration import ProgressionError, enforce_answer_decision, followup_available
from backend.models import LiveAction


def turn(identity, speaker, text, **metadata):
    return dict(
        id=identity,
        speaker=speaker,
        text=text,
        metadata=metadata,
        sequence=1,
        delivery="delivered",
        heard_text=text if speaker == "interviewer" else "",
    )


@pytest.mark.parametrize(
    "reply", ["please continue", "Please move to the next question.", "I don't want to repeat"]
)
def test_recovery_only_is_narrow_and_never_swallows_mixed_technical_answers(reply):
    assert recovery_only(reply, after_recovery=True)
    assert not recovery_only(reply + ". I use exponential backoff with jitter.", after_recovery=True)
    assert not recovery_only(
        "I continue retrying HTTP requests with exponential backoff.", after_recovery=True
    )


@pytest.mark.parametrize("event", ["candidate_answer", "generation_retry", "crash_resume"])
def test_recovery_wait_cannot_replay_even_when_answer_row_sequence_is_older(event):
    answer = turn("a", "candidate", "Use backoff with jitter.", answer_to_turn_id="q", voice_revision=4)
    recovery = turn(
        "r", "interviewer", "Some audio could not be captured.", action="wait", recovery_prompt=True
    )
    recovery["sequence"] = 99
    assert route_event(dict(event=event, conversation=[answer, recovery])) == dict(
        route="generate", replay_id=None
    )


def test_explicit_repeat_and_crash_replay_have_different_eligibility():
    q = turn("q", "interviewer", "How would you retry?", action="probe")
    q["delivery"] = "interrupted"
    a = turn("a", "candidate", "Use jitter.", answer_to_turn_id="q")
    assert route_event(dict(event="crash_resume", conversation=[q]))["replay_id"] == "q"
    assert route_event(dict(event="crash_resume", conversation=[q, a]))["replay_id"] is None
    assert route_event(dict(event="explicit_repeat", conversation=[q, a]))["replay_id"] == "q"
    q["metadata"]["source_answer"] = dict(id="a", hash=digest("old answer"), voice_revision=1)
    a["metadata"]["answer_to_turn_id"] = "older-question"
    assert route_event(dict(event="crash_resume", conversation=[a, q]))["replay_id"] is None


def test_unlinked_introduction_is_not_an_answer_to_a_delivered_question():
    intro = turn("intro", "candidate", "I am ready.", conversation_kind="introduction")
    question = turn("q", "interviewer", "How would you retry?", action="ask", replay_of=None)
    assert route_event(dict(event="crash_resume", conversation=[intro, question]))["route"] == "wait"


async def test_existing_graph_routes_events_and_terminal_decisions():
    graph = make_controller(None)
    q = turn("q", "interviewer", "Thank you.", action="finish")
    result = await graph.ainvoke(dict(event="crash_resume", conversation=[q], remaining_seconds=30))
    assert result["route"] == "replay" and result["replay_id"] == "q"
    result = await graph.ainvoke(dict(event="candidate_answer", conversation=[], remaining_seconds=0))
    assert result["permitted_actions"] == ["finish"]


def test_new_actions_cannot_bypass_structured_answer_decision():
    state = dict(require_answer_decision=True, answer_context=dict(objective_id="c"))
    with pytest.raises(ProgressionError, match="answer_decision_missing"):
        enforce_answer_decision(None, state, LiveAction(action="move_on", objective_id="c"))


def test_probe_cannot_reset_depth_by_renaming_the_proficiency_anchor():
    from types import SimpleNamespace

    state = dict(
        answer_context=dict(objective_id="c", lineage_id="root"),
        exploration_questions=[
            dict(
                objective_id="c",
                lineage_id="root",
                action="probe",
                assessment_anchor="meets",
                followup_count=2,
            )
        ],
    )
    assert not followup_available(
        SimpleNamespace(follow_up_depth=2),
        state,
        LiveAction(action="probe", objective_id="c", assessment_anchor="exceeds"),
    )


def test_checkpoint_preserves_recovery_context_before_merge_and_after_reconnect(client):
    _, share = published(client)
    attempt = consent(client, share)
    store = client.app.state.store

    async def run():
        await store.claim(attempt["id"], "owner")
        await store.start(attempt["id"], "owner")
        first, _ = await store.save_voice_answer(
            attempt["id"],
            "owner",
            "Use backoff and jitter.",
            1000,
            dict(voice_answer_id="first", voice_revision=1, answer_to_turn_id="q"),
            final=True,
        )
        prompt = await store.save_question(
            attempt["id"],
            "owner",
            "recovery",
            "Some audio was unavailable.",
            1,
            dict(action="wait", recovery_prompt=True, recovery_incident_id="incident", recovery_target="q"),
        )
        # The very first partial checkpoint must not contaminate the substantive row.
        partial, _ = await store.save_voice_answer(
            attempt["id"], "owner", "please continue", 2000, dict(voice_answer_id="repair", voice_revision=1)
        )
        assert partial["id"] != first["id"]
        assert partial["metadata"]["after_recovery"]
        assert partial["metadata"]["answer_to_turn_id"] == "q"
        assert partial["metadata"]["conversation_kind"] == "recovery"
        # Reconnect: no in-memory context supplied. Same identity/context survives.
        await store.release(attempt["id"], "owner")
        await store.claim(attempt["id"], "reconnected")
        final, _ = await store.save_voice_answer(
            attempt["id"],
            "reconnected",
            "please continue",
            2100,
            dict(voice_answer_id="repair", voice_revision=2),
            final=True,
        )
        assert final["metadata"]["recovery_incident_id"] == "incident"
        mixed, _ = await store.save_voice_answer(
            attempt["id"],
            "reconnected",
            "please continue. I also cap retries to avoid overload.",
            2200,
            dict(voice_answer_id="repair", voice_revision=3),
            final=True,
        )
        assert mixed["metadata"].get("conversation_kind") != "recovery"
        for i in range(3):
            await store.save_voice_answer(
                attempt["id"],
                "reconnected",
                "please continue",
                2300 + i,
                dict(voice_answer_id=f"repair-{i}", voice_revision=1),
                final=True,
            )
        rows = await store.transcript(attempt["id"])
        original = next(t for t in rows if t["id"] == first["id"])
        assert original["text"] == "Use backoff and jitter."
        assert route_event(dict(event="crash_resume", conversation=rows))["replay_id"] is None
        assert len([t for t in rows if t["speaker"] == "interviewer"]) == 1
        assert prompt["metadata"]["recovery_incident_id"] == "incident"

    client.portal.call(run)


def test_recovery_incident_precedes_prompt_and_stays_resolved_without_session_memory(client):
    _, share = published(client)
    attempt = consent(client, share)
    store = client.app.state.store

    async def run():
        await store.claim(attempt["id"], "owner")
        await store.start(attempt["id"], "owner")
        question = await store.save_question(
            attempt["id"], "owner", "question", "How would you retry?", 1, dict(action="ask")
        )
        original, _ = await store.save_voice_answer(
            attempt["id"],
            "owner",
            "Use jitter.",
            1000,
            dict(voice_answer_id="original", voice_revision=1, answer_to_turn_id=question["id"]),
            final=True,
        )
        incident = await store.begin_recovery(attempt["id"], "owner", question["id"])
        # Speech resumes BEFORE any recovery prompt was persisted or played.
        response, _ = await store.save_voice_answer(
            attempt["id"],
            "owner",
            "please continue",
            1100,
            dict(voice_answer_id="repair", voice_revision=1, answer_to_turn_id=question["id"]),
        )
        assert response["id"] != original["id"]
        assert response["metadata"]["recovery_incident_id"] == incident["id"]
        assert response["metadata"]["conversation_kind"] == "recovery"
        same = await store.begin_recovery(attempt["id"], "owner", question["id"])
        assert same == dict(id=incident["id"], resolved=True)
        rows = await store.transcript(attempt["id"])
        assert route_event(dict(event="speech_gap", conversation=rows))["route"] == "generate"
        assert not any(t["metadata"].get("recovery_prompt") for t in rows)

    client.portal.call(run)


def test_action_correction_reuses_provider_and_saved_answer_without_service_error(client, monkeypatch):
    calls = []

    async def stream(messages, provider="groq", metric=None):
        calls.append(provider)
        if len(calls) == 1:
            yield '{"action":"probe","spoken_text":"This invalid action must not play."}'
        else:
            yield '{"action":"probe","answer_decision":"probe","unresolved_aspect":"uncertain external outcome","decision_reason":"The external operation may have succeeded.","spoken_text":"What would you do if the external operation succeeded before your server crashed?"}'

    monkeypatch.setattr(client.app.state.models, "stream", stream)
    _, share = published(client)
    attempt = consent(client, share)
    with socket(client, share) as ws:
        heard(ws)
        answer(ws, "I enforce a database unique key.", "saved")
        events = heard(ws)
        assert not any("invalid action" in e.get("text", "") for e in events)
        ws.send_json({"type": "end"})
        while ws.receive_json()["type"] != "completed":
            pass
    assert calls == ["groq", "groq"]
    metrics = query(client, "SELECT name FROM diagnostics WHERE attempt_id=%s", (attempt["id"],))
    assert any(m["name"] == "progression_correction:answer_decision_missing" for m in metrics)
    assert not any(m["name"].startswith("response_attempt_error") for m in metrics)
