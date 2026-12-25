import asyncio
import json
import time
from contextlib import ExitStack

from conftest import answer, consent, heard, published, query
from test_reliability import socket

from backend.app import cookie_name
from backend.controller import question_progress
from backend.db import now
from backend.models import Plan
from backend.providers import ProviderError


async def until(predicate):
    async with asyncio.timeout(2):
        while not predicate():
            await asyncio.sleep(0.005)


def listening(client, attempt_id):
    async def ready():
        session = client.app.state.sessions[attempt_id]
        await until(lambda: session.quiet_since is not None and not session.response)
        return session

    return client.portal.call(ready)


def tick(client, session, seconds, healthy=True):
    async def run():
        session.quiet_since = time.monotonic() - seconds
        session.last_audio = time.monotonic() - (0 if healthy else 5)
        await session.silence_tick()
        if session.silence_task:
            await session.silence_task

    client.portal.call(run)


def install_model(client, monkeypatch, actions):
    states = []

    async def stream(messages, provider="groq", metric=None):
        states.append(json.loads(messages[-1]["content"]))
        value = dict(actions[min(len(states) - 1, len(actions) - 1)])
        if value["action"] not in {"wait", "listen", "repeat"}:
            if value["action"] == "clarify":
                value.setdefault("input_relation", "other")
            value.setdefault(
                "answer_decision",
                "probe"
                if value["action"] == "probe"
                else "clarify"
                if value["action"] == "clarify"
                else "advance",
            )
            value.setdefault("unresolved_aspect", "uncertain external outcome")
            value.setdefault("decision_reason", "Explore an untested recovery scenario.")
        value["spoken_text"] = (
            "Of course, take your time."
            if value["action"] == "wait"
            else "How would you recover an uncertain external result?"
        )
        yield json.dumps(value)

    monkeypatch.setattr(client.app.state.models, "stream", stream)
    return states


def test_healthy_no_start_checks_in_without_llm_then_moves_without_claiming_coverage(client, monkeypatch):
    states = install_model(client, monkeypatch, [{"action": "move_on", "objective_id": "reliable-writes"}])
    _, share = published(client)
    attempt = consent(client, share)
    with socket(client, share) as ws:
        heard(ws)
        session = listening(client, attempt["id"])
        original = session.listening_target
        tick(client, session, 10.1)
        checkin = heard(ws)
        session = listening(client, attempt["id"])
        assert session.quiet_stage == 1 and not states
        assert "little more time" in next(e["text"] for e in checkin if e["type"] == "phrase")
        tick(client, session, 9.1)
        heard(ws)
        listening(client, attempt["id"])
        assert len(states) == 1
        assert not ({"probe", "wait", "repeat", "clarify"} & set(states[0]["state"]["permitted_actions"]))
        assert states[0]["state"]["unanswered_required_ids"]
        assert states[0]["state"]["silence_event"] == "no_response_after_checkin"
        row = query(client, "SELECT covered_questions,deadline FROM attempts WHERE id=%s", (attempt["id"],))[
            0
        ]
        assert row["covered_questions"] == []
        assert query(client, "SELECT metadata FROM turns WHERE id=%s", (original,))[0]["metadata"][
            "silence_no_response"
        ]
        assert not query(
            client, "SELECT id FROM turns WHERE attempt_id=%s AND speaker='candidate'", (attempt["id"],)
        )


def test_explicit_thinking_duration_reconnect_and_continuation_keep_original_question(client, monkeypatch):
    states = install_model(
        client,
        monkeypatch,
        [
            {
                "action": "wait",
                "input_relation": "other",
                "wait_seconds": 30,
                "covered_question_ids": ["required-idempotency"],
            },
            {"action": "probe", "objective_id": "reliable-writes"},
        ],
    )
    _, share = published(client)
    attempt = consent(client, share)
    with socket(client, share) as ws:
        heard(ws)
        session = listening(client, attempt["id"])
        original = session.listening_target
        deadline = query(client, "SELECT deadline FROM attempts WHERE id=%s", (attempt["id"],))[0]["deadline"]
        answer(ws, "Please give me thirty seconds to think.", "thinking-request")
        heard(ws)
        session = listening(client, attempt["id"])
        assert session.quiet_limit == 30 and session.listening_target == original
        assert (
            query(client, "SELECT covered_questions FROM attempts WHERE id=%s", (attempt["id"],))[0][
                "covered_questions"
            ]
            == []
        )
        tick(client, session, 20)
        assert len(states) == 1 and not session.silence_task

    async def released():
        await until(lambda: attempt["id"] not in client.app.state.sessions)

    client.portal.call(released)
    with socket(client, share) as ws:
        ready = ws.receive_json()
        assert ready["type"] == "ready" and ready["state"] == "waiting"
        session = client.app.state.sessions[attempt["id"]]
        assert session.quiet_limit == 30 and session.listening_target == original
        tick(client, session, 30.1)
        heard(ws)
        listening(client, attempt["id"])
        assert len(states) == 1
        answer(
            ws,
            "I would use a unique order key; actually, the constraint must be in the database.",
            "real-answer",
        )
        heard(ws)
        listening(client, attempt["id"])
        assert len(states) == 2
        rows = query(client, "SELECT * FROM turns WHERE attempt_id=%s ORDER BY sequence", (attempt["id"],))
        request = next(t for t in rows if t["request_id"] == "thinking-request")
        assert request["metadata"]["conversation_kind"] == "thinking"
        assert (
            query(client, "SELECT deadline FROM attempts WHERE id=%s", (attempt["id"],))[0]["deadline"]
            == deadline
        )
        plan = Plan.model_validate(
            query(
                client,
                "SELECT plan FROM plan_versions WHERE id=(SELECT plan_version_id FROM attempts WHERE id=%s)",
                (attempt["id"],),
            )[0]["plan"]
        )
        assert question_progress(plan, rows)[2]["count"] == 0


def test_mute_missing_audio_and_provider_failure_do_not_become_candidate_silence(client, monkeypatch):
    states = install_model(client, monkeypatch, [{"action": "move_on"}])
    _, share = published(client)
    attempt = consent(client, share)
    with socket(client, share) as ws:
        heard(ws)
        session = listening(client, attempt["id"])
        session.muted = True
        tick(client, session, 25)
        assert not session.silence_task
        session.muted = False
        tick(client, session, 25, healthy=False)
        event = ws.receive_json()
        while event["type"] != "error":
            event = ws.receive_json()
        assert event["code"] == "audio_inactive" and session.quiet_since is None and not states
        client.portal.call(session.error, ProviderError("stt_failed"))
        tick(client, session, 25)
        assert session.quiet_blocked and not states
        assert not query(
            client,
            "SELECT id FROM turns WHERE attempt_id=%s AND metadata ? 'silence_no_response'",
            (attempt["id"],),
        )


def test_checkin_can_be_interrupted_without_stale_audio_or_consuming_probe_depth(client, monkeypatch):
    states = install_model(client, monkeypatch, [{"action": "probe", "objective_id": "reliable-writes"}])
    original_stream = client.app.state.speech.stream
    entered, cancelled = asyncio.Event(), asyncio.Event()

    async def speech(text, metric):
        if "little more time" in text:
            try:
                entered.set()
                yield b"\0\0" * 160
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        else:
            async for pcm in original_stream(text, metric):
                yield pcm

    monkeypatch.setattr(client.app.state.speech, "stream", speech)
    _, share = published(client)
    attempt = consent(client, share)
    with socket(client, share) as ws:
        heard(ws)
        session = listening(client, attempt["id"])
        tick(client, session, 10.1)
        client.portal.call(entered.wait)
        old_generation = session.generation
        answer(ws, "Actually I would use a database unique constraint.", "barge-checkin")
        events = heard(ws)
        assert cancelled.is_set() and len(states) == 1
        clear = next(
            i for i, e in enumerate(events) if e["type"] == "clear" and e["generation"] > old_generation
        )
        assert not any(e["type"] == "audio" and e["generation"] == old_generation for e in events[clear:])
        listening(client, attempt["id"])
        assert states[0]["state"]["probe_budget_remaining"] == 3
        assert (
            len(
                query(
                    client,
                    "SELECT id FROM turns WHERE attempt_id=%s AND request_id='barge-checkin'",
                    (attempt["id"],),
                )
            )
            == 1
        )


def test_waiting_and_active_interviews_keep_independent_timers_and_transcripts(client, monkeypatch):
    states = install_model(client, monkeypatch, [{"action": "probe", "objective_id": "reliable-writes"}])
    _, share = published(client)
    identities = []
    for _ in range(2):
        client.cookies.delete(cookie_name(share))
        attempt = consent(client, share)
        identities.append((attempt["id"], client.cookies.get(cookie_name(share))))
    with ExitStack() as stack:
        sockets = [stack.enter_context(socket(client, share, credential)) for _, credential in identities]
        for ws in sockets:
            heard(ws)
        waiting = listening(client, identities[0][0])
        active = listening(client, identities[1][0])
        tick(client, waiting, 10.1)
        heard(sockets[0])
        listening(client, identities[0][0])
        answer(sockets[1], "A database unique key is atomic.", "isolated-active")
        heard(sockets[1])
        listening(client, identities[1][0])
        assert waiting.quiet_stage == 1 and active.quiet_stage == 0 and len(states) == 1
        assert not query(
            client, "SELECT id FROM turns WHERE attempt_id=%s AND speaker='candidate'", (identities[0][0],)
        )


def test_deadline_preserves_confirmed_held_prefix_without_extending_interview(client):
    _, share = published(client)
    attempt = consent(client, share)
    with socket(client, share) as ws:
        heard(ws)
        session = listening(client, attempt["id"])

        async def close():
            await session.answer(
                "Confirmed before the deadline.",
                {"uncertain": True, "continuation_incomplete": True},
                "deadline-prefix",
            )

        session.input.close = close
        query(
            client,
            "UPDATE attempts SET deadline=now()-interval '1 second' WHERE id=%s RETURNING id",
            (attempt["id"],),
        )
        client.portal.call(session.finish, "deadline")
        while ws.receive_json()["type"] != "completed":
            pass
        saved = query(
            client,
            "SELECT * FROM turns WHERE attempt_id=%s AND request_id='deadline-prefix'",
            (attempt["id"],),
        )
        assert len(saved) == 1 and saved[0]["metadata"]["uncertain"]
        row = query(client, "SELECT * FROM attempts WHERE id=%s", (attempt["id"],))[0]
        assert row["finish_reason"] == "deadline" and row["deadline"] < now()
        assert saved[0]["elapsed_ms"] <= int((row["deadline"] - row["started_at"]).total_seconds() * 1000)


def test_clarification_keeps_the_required_target_and_silence_does_not_reask_it(client, monkeypatch):
    states = install_model(client, monkeypatch, [{"action": "clarify"}, {"action": "move_on"}])
    _, share = published(client)
    attempt = consent(client, share)
    with socket(client, share) as ws:
        heard(ws)
        session = listening(client, attempt["id"])
        original = session.listening_target
        answer(ws, "I could not hear the last part.", "clarify-request")
        heard(ws)
        session = listening(client, attempt["id"])
        assert session.listening_target == original
        tick(client, session, 10.1)
        heard(ws)
        listening(client, attempt["id"])
        tick(client, session, 9.1)
        heard(ws)
        listening(client, attempt["id"])
        assert states[-1]["state"]["unanswered_required_ids"] == ["checkout-retry"]
        assert (
            query(client, "SELECT covered_questions FROM attempts WHERE id=%s", (attempt["id"],))[0][
                "covered_questions"
            ]
            == []
        )


def test_next_verbatim_question_interprets_and_records_the_previous_real_answer(client, monkeypatch):
    from conftest import csrf, login

    login(client)
    plan = client.get("/api/seed").json()
    plan["questions"].append(
        {
            **plan["questions"][0],
            "id": "recovery-question",
            "text": "How would you recover an uncertain provider result?",
        }
    )
    interview = client.post("/api/interviews", json=plan, headers=csrf(client)).json()
    share = client.post(f"/api/interviews/{interview['id']}/publish", json={}, headers=csrf(client)).json()[
        "share_token"
    ]
    attempt = consent(client, share)
    with socket(client, share) as ws:
        heard(ws)
        listening(client, attempt["id"])
        states = install_model(
            client, monkeypatch, [{"action": "ask", "required_question_id": "recovery-question"}]
        )
        query(
            client,
            "UPDATE attempts SET deadline=now()+interval '100 seconds' WHERE id=%s RETURNING id",
            (attempt["id"],),
        )
        answer(ws, "I would enforce a unique key in the database.", "real-required-answer")
        events = heard(ws)
        listening(client, attempt["id"])
        assert next(e["text"] for e in events if e["type"] == "phrase") == plan["questions"][1]["text"]
        assert query(client, "SELECT covered_questions FROM attempts WHERE id=%s", (attempt["id"],))[0][
            "covered_questions"
        ] == ["checkout-retry"]
        assert len(states) == 1 and states[0]["state"]["turn_completion_required"]


def test_deadline_overlapping_end_drain_saves_prefix_once_and_finishes(client):
    _, share = published(client)
    attempt = consent(client, share)
    with socket(client, share) as ws:
        heard(ws)
        session = listening(client, attempt["id"])
        entered, closed = asyncio.Event(), asyncio.Event()

        async def pending():
            entered.set()
            await closed.wait()

        async def close():
            if not closed.is_set():
                await session.answer(
                    "A held confirmed prefix.",
                    {"uncertain": True, "continuation_incomplete": True},
                    "end-deadline-prefix",
                )
                closed.set()

        session.input.finish_pending = pending
        session.input.close = close
        ws.send_json({"type": "end"})
        client.portal.call(entered.wait)
        client.portal.call(session.finish, "deadline")
        while ws.receive_json()["type"] != "completed":
            pass
        assert (
            len(
                query(
                    client,
                    "SELECT id FROM turns WHERE attempt_id=%s AND request_id='end-deadline-prefix'",
                    (attempt["id"],),
                )
            )
            == 1
        )
        assert (
            query(client, "SELECT status FROM attempts WHERE id=%s", (attempt["id"],))[0]["status"]
            == "processing"
        )
        assert (
            len(query(client, "SELECT attempt_id FROM evaluation_jobs WHERE attempt_id=%s", (attempt["id"],)))
            == 1
        )
