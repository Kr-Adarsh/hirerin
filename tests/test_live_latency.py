import asyncio
from dataclasses import replace
from types import SimpleNamespace

import pytest
from conftest import answer, consent, heard, published, query
from test_reliability import socket

from backend.db import now
from backend.providers import ProviderError
from backend.session import VoiceSession


def short_deadline(monkeypatch):
    def session(*args):
        return VoiceSession(*args[:-1], replace(args[-1], model_timeout=0.05))

    monkeypatch.setattr("backend.app.VoiceSession", session)


@pytest.mark.parametrize("prefix", ["", '{"action":', '{"action":"probe","objective_id":"reliable-writes","required_question_id":null,"input_relation":"answer","wait_seconds":null,"assessment_anchor":null,"answer_decision":"probe","unresolved_aspect":"uncertain result","decision_reason":"Failure recovery remains untested.","spoken_text":"An unfinished'])
def test_unspoken_primary_stall_falls_back_once_and_closes_stream(client, monkeypatch, prefix):
    short_deadline(monkeypatch)
    calls, closed = [], []
    client.app.state.models.pools["gemini:fixture"] = object()

    async def stream(messages, provider="groq", metric=None):
        calls.append(provider)
        try:
            if provider == "groq":
                if prefix:
                    yield prefix
                await asyncio.Event().wait()
            yield '{"action":"probe","answer_decision":"probe","unresolved_aspect":"uncertain result","decision_reason":"Failure recovery remains untested.","spoken_text":"How would you recover an uncertain result?"}'
        finally:
            closed.append(provider)

    monkeypatch.setattr(client.app.state.models, "stream", stream)
    _, share = published(client)
    attempt = consent(client, share)
    with socket(client, share) as ws:
        heard(ws)
        answer(ws, "I would use a unique database key.", "saved-before-stall")
        events = heard(ws)
        assert [e["text"] for e in events if e["type"] == "phrase"] == [
            "How would you recover an uncertain result?"
        ]
        ws.send_json({"type": "end"})
        while ws.receive_json()["type"] != "completed":
            pass
    assert calls == ["groq", "gemini"] and sorted(closed) == ["gemini", "groq"]
    assert (
        len(
            query(
                client, "SELECT id FROM turns WHERE attempt_id=%s AND speaker='candidate'", (attempt["id"],)
            )
        )
        == 1
    )
    metrics = query(client, "SELECT name FROM diagnostics WHERE attempt_id=%s", (attempt["id"],))
    assert sum(row["name"] == "live_first_phrase_timeout" for row in metrics) == 1


def test_audible_primary_response_never_switches_to_fallback(client, monkeypatch):
    short_deadline(monkeypatch)
    calls = []
    client.app.state.models.pools["gemini:fixture"] = object()

    async def stream(messages, provider="groq", metric=None):
        calls.append(provider)
        yield '{"action":"probe","objective_id":"reliable-writes","required_question_id":null,"input_relation":"answer","wait_seconds":null,"assessment_anchor":null,"continuation_question":"","answer_decision":"probe","unresolved_aspect":"uncertain result","decision_reason":"Failure recovery remains untested.","spoken_text":"What happens on retry? '
        raise ProviderError("model_stream_failed")

    monkeypatch.setattr(client.app.state.models, "stream", stream)
    _, share = published(client)
    consent(client, share)
    with socket(client, share) as ws:
        heard(ws)
        answer(ws, "A unique database key.", "partial-response")
        events = []
        saw_clear = False
        while True:
            ev = ws.receive_json()
            events.append(ev)
            if ev["type"] == "clear" and any(e["type"] == "audio" for e in events):
                saw_clear = True
            if saw_clear and ev["type"] == "state" and ev.get("state") == "listening":
                break
        assert any(e["type"] == "audio" for e in events)
        assert not any(e["type"] == "response_delay" for e in events)
        assert [e["type"] for e in events][-2:] == ["clear", "state"]
        ws.send_json({"type": "end"})
        while ws.receive_json()["type"] != "completed":
            pass
    assert calls == ["groq"]


async def test_late_answer_commit_waits_for_input_instead_of_starting_stale_generation():
    session = VoiceSession(None, None, None, None, None, None)
    session.input = SimpleNamespace(busy=True)
    started = []

    async def respond(generation, repeat):
        started.append(generation)

    session.respond = respond
    await session.launch_response()
    assert session.response is None and not started
    session.input.busy = False
    await session.launch_response()
    await session.response
    assert len(started) == 1


def test_stalled_fallback_is_also_bounded_and_keeps_saved_answer(client, monkeypatch):
    short_deadline(monkeypatch)
    calls, closed = [], []
    client.app.state.models.pools["gemini:fixture"] = object()

    async def stream(messages, provider="groq", metric=None):
        calls.append(provider)
        try:
            await asyncio.Event().wait()
            yield "unreachable"
        finally:
            closed.append(provider)

    monkeypatch.setattr(client.app.state.models, "stream", stream)
    _, share = published(client)
    attempt = consent(client, share)
    with socket(client, share) as ws:
        heard(ws)
        answer(ws, "A stable database key.", "saved-before-two-stalls")
        events = heard(ws)
        phrases = [e["text"] for e in events if e["type"] == "phrase"]
        assert phrases and not any(e["type"] in {"error", "response_delay", "completed"} for e in events)
        assert not any(e["type"] == "audio" for e in events if e.get("text") == "unreachable")
        ws.send_json({"type": "end"})
        while True:
            ev = ws.receive_json()
            if ev["type"] == "completed":
                break
    assert calls == ["groq", "gemini", "gemini"] and sorted(closed) == ["gemini", "gemini", "groq"]
    assert (
        len(
            query(
                client, "SELECT id FROM turns WHERE attempt_id=%s AND speaker='candidate'", (attempt["id"],)
            )
        )
        == 1
    )


async def test_close_flush_does_not_launch_background_work():
    async def existing(*args):
        return None

    async def attempt(*args):
        return {"status": "active", "started_at": now()}

    async def commit(*args, preserve_partial=False, pending=False):
        assert not preserve_partial and not pending
        return {"id": "saved", "request_id": args[2]}, True

    store = SimpleNamespace(one=existing, attempt=attempt, commit_answer=commit)
    settings = SimpleNamespace(max_answer_chars=16000, analyst_enabled=True)
    session = VoiceSession(None, store, None, None, None, settings)
    session.closed = True
    session.mark_addressed = existing
    calls = []

    async def analyze(turn):
        calls.append(turn)

    session.analyze = analyze
    await session.answer("A confirmed prefix.", {"input_request_id": "stable-close-id"})
    await asyncio.gather(*session.analyses)
    assert not calls and session.response is None


def test_unspoken_primary_action_cannot_mutate_coverage_before_fallback_listens(client, monkeypatch):
    import json

    interview, share = published(client)
    attempt = consent(client, share)
    plan = interview["draft"]
    plan["questions"].append(
        {
            "id": "natural",
            "text": "Explain recovery.",
            "verbatim": False,
            "expected_seconds": 30,
            "competency_ids": ["reliable-writes"],
        }
    )
    query(
        client,
        "UPDATE plan_versions SET plan=%s::jsonb WHERE id=(SELECT plan_version_id FROM attempts WHERE id=%s) RETURNING id",
        (json.dumps(plan), attempt["id"]),
    )
    client.app.state.models.pools["gemini:fixture"] = object()
    providers = []

    async def stream(messages, provider="groq", metric=None):
        providers.append(provider)
        if provider == "groq":
            yield '{"action":"move_on","objective_id":"reliable-writes","answer_decision":"advance","decision_reason":"Advance after the saved answer.","spoken_text":"Wait?"}'
            await asyncio.sleep(0.03)
            raise ProviderError("model_stream_failed")
        yield '{"action":"listen","objective_id":"reliable-writes","spoken_text":""}'

    monkeypatch.setattr(client.app.state.models, "stream", stream)
    with socket(client, share) as ws:
        heard(ws)
        answer(ws, "I would use a unique key, and then", "pending-before-fallback")
        events = []
        while True:
            event = ws.receive_json()
            events.append(event)
            assert event["type"] != "error", event
            if event["type"] == "state" and event["state"] == "collecting":
                break
        assert not any(e["type"] in {"phrase", "audio"} for e in events)
        assert (
            query(client, "SELECT covered_questions FROM attempts WHERE id=%s", (attempt["id"],))[0][
                "covered_questions"
            ]
            == []
        )
        candidate = query(
            client, "SELECT metadata FROM turns WHERE attempt_id=%s AND speaker='candidate'", (attempt["id"],)
        )[0]
        assert candidate["metadata"]["completion_state"] == "held"
        ws.send_json({"type": "end"})
        while ws.receive_json()["type"] != "completed":
            pass
    assert providers == ["groq", "gemini"]
