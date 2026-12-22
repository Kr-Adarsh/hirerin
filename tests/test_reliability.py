import json
from contextlib import ExitStack

import pytest
from conftest import answer, consent, csrf, heard, published, query

from backend.app import cookie_name
from backend.db import Conflict
from backend.evaluation import validate_evidence
from backend.models import Evaluation
from backend.seed import example_plan

ORIGIN = {"origin": "http://localhost:3000"}


def socket(client, share, credential=None):
    headers = dict(ORIGIN)
    if credential:
        headers["cookie"] = f"{cookie_name(share)}={credential}"
    return client.websocket_connect(f"ws://localhost:3000/api/candidate/{share}/voice", headers=headers)


def test_five_overlapping_attempts_are_isolated(client):
    _, share = published(client)
    identities = []
    for _ in range(5):
        client.cookies.delete(cookie_name(share))
        attempt = consent(client, share)
        identities.append((attempt["id"], client.cookies.get(cookie_name(share))))
    with ExitStack() as stack:
        sockets = [stack.enter_context(socket(client, share, credential)) for _, credential in identities]
        for ws in sockets:
            heard(ws)
        for i, ws in enumerate(sockets):
            answer(ws, f"PRIVATE-MARKER-{i}: a unique order key in the database.", f"request-{i}")
        for ws in sockets:
            heard(ws)
        for ws in sockets:
            ws.send_json({"type": "end"})
        for ws in sockets:
            while ws.receive_json()["type"] != "completed":
                pass
    assert client.app.state.speech.peak >= 2
    for i, (attempt_id, _) in enumerate(identities):
        report = client.get(f"/api/attempts/{attempt_id}").json()
        text = json.dumps(report)
        assert f"PRIVATE-MARKER-{i}" in text
        assert all(f"PRIVATE-MARKER-{j}" not in text for j in range(5) if j != i)


def test_saved_answer_is_idempotent_and_survives_reconnect(client):
    _, share = published(client)
    attempt = consent(client, share)
    with socket(client, share) as ws:
        heard(ws)
        answer(ws, "A unique order key.", "stable-request")
        heard(ws)
    with socket(client, share) as ws:
        resumed = ws.receive_json()
        assert resumed["type"] == "ready" and "server crashed" in resumed["current_question"]
        answer(ws, "A unique order key.", "stable-request")
        while ws.receive_json()["type"] != "answer_saved":
            pass
        ws.send_json({"type": "end"})
        while ws.receive_json()["type"] != "completed":
            pass
    rows = query(client, "SELECT * FROM turns WHERE attempt_id=%s AND speaker='candidate'", (attempt["id"],))
    assert len(rows) == 1
    assert len(query(client, "SELECT * FROM evaluation_jobs WHERE attempt_id=%s", (attempt["id"],))) == 1


@pytest.mark.parametrize("closing", [False, True])
def test_resume_reconciles_delivered_prompt_with_pending_state(client, closing):
    _, share = published(client)
    attempt = consent(client, share)
    with socket(client, share) as ws:
        heard(ws)
    # Reproduce the historical crash window between delivery and pending-state writes.
    query(client, "UPDATE attempts SET response_state='generated' WHERE id=%s RETURNING id", (attempt["id"],))
    if closing:
        query(
            client,
            """UPDATE turns SET text='Thank you.',heard_text='Thank you.',delivery='delivered',
            metadata='{"action":"finish"}' WHERE attempt_id=%s RETURNING id""",
            (attempt["id"],),
        )
    else:
        query(
            client,
            "UPDATE turns SET heard_text=text,delivery='delivered' WHERE attempt_id=%s RETURNING id",
            (attempt["id"],),
        )
    with socket(client, share) as ws:
        if closing:
            events = heard(ws)
            assert any("Thank you." in e.get("text", "") for e in events)
        else:
            event = ws.receive_json()
            assert event["type"] == "ready" and "checkout request" in event["current_question"]
            ws.send_json({"type": "end"})
        while ws.receive_json()["type"] != "completed":
            pass
    assert len(query(client, "SELECT * FROM evaluation_jobs WHERE attempt_id=%s", (attempt["id"],))) == 1


def test_interrupt_invalidates_stale_audio_and_acknowledgements(client):
    _, share = published(client)
    consent(client, share)
    with socket(client, share) as ws:
        old_phrase = None
        while old_phrase is None:
            event = ws.receive_json()
            if event["type"] == "phrase":
                old_phrase = event
        ws.send_json({"type": "interrupt"})
        while True:
            event = ws.receive_json()
            if event["type"] == "clear":
                cancelled_generation = old_phrase["generation"]
                break
        ws.send_json(
            {"type": "played", "generation": cancelled_generation, "phrase_id": old_phrase["phrase_id"]}
        )
        ws.send_json(
            {"type": "delivered", "generation": cancelled_generation, "turn_id": old_phrase["turn_id"]}
        )
        ws.send_json({"type": "repeat"})
        events = heard(ws)
        assert not any(e["type"] == "audio" and e["generation"] == cancelled_generation for e in events)
        ws.send_json({"type": "end"})
        while ws.receive_json()["type"] != "completed":
            pass
    old = query(client, "SELECT * FROM turns WHERE id=%s", (old_phrase["turn_id"],))[0]
    assert old["delivery"] != "delivered"


def test_expired_owner_is_fenced_before_it_can_commit(client):
    _, share = published(client)
    attempt = consent(client, share)
    store = client.app.state.store
    client.portal.call(store.claim, attempt["id"], "old-owner")
    client.portal.call(store.start, attempt["id"], "old-owner")
    query(
        client,
        "UPDATE attempts SET lease_until=now()-interval '1 second' WHERE id=%s RETURNING id",
        (attempt["id"],),
    )
    client.portal.call(store.claim, attempt["id"], "new-owner")
    with pytest.raises(Conflict):
        client.portal.call(store.commit_answer, attempt["id"], "old-owner", "stale-request", "stale", 10, {})
    client.portal.call(store.release, attempt["id"], "new-owner")


def test_evaluation_job_restarts_once_and_uses_complete_transcript(client):
    _, share = published(client)
    attempt = consent(client, share)
    with socket(client, share) as ws:
        heard(ws)
        answer(ws, "At first I would check before writing.", "first")
        heard(ws)
        answer(ws, "I correct that: enforce a unique key.", "correction")
        heard(ws)
        ws.send_json({"type": "end"})
        while ws.receive_json()["type"] != "completed":
            pass
    query(
        client,
        "UPDATE evaluation_jobs SET status='running',lease_until=now()-interval '1 second' WHERE attempt_id=%s RETURNING attempt_id",
        (attempt["id"],),
    )
    assert client.portal.call(client.app.state.worker.run_once)
    assert not client.portal.call(client.app.state.worker.run_once)
    report = client.get(f"/api/attempts/{attempt['id']}").json()
    assert report["status"] == "completed"
    assert (
        report["report"]["assessments"][0]["evidence"][0]["quote"] == "I correct that: enforce a unique key."
    )


def test_deletion_purges_attempt_transcript_jobs_and_graph(client):
    _, share = published(client)
    attempt = consent(client, share)
    with socket(client, share) as ws:
        heard(ws)
    assert query(client, "SELECT * FROM checkpoints WHERE thread_id=%s", (attempt["id"],))
    assert client.delete(f"/api/attempts/{attempt['id']}", headers=csrf(client)).status_code == 200
    assert not query(client, "SELECT * FROM attempts WHERE id=%s", (attempt["id"],))
    assert not query(client, "SELECT * FROM turns WHERE attempt_id=%s", (attempt["id"],))
    assert not query(client, "SELECT * FROM checkpoints WHERE thread_id=%s", (attempt["id"],))
    assert client.get(f"/api/candidate/{share}").json()["resume"] is None


def test_other_recruiter_cannot_read_or_modify_an_attempt(client):
    interview, share = published(client)
    attempt = consent(client, share)
    query(
        client,
        "INSERT INTO recruiters(id,google_sub,email,name) VALUES('other','other','other@example.test','Other') RETURNING id",
    )
    query(client, "UPDATE interviews SET recruiter_id='other' WHERE id=%s RETURNING id", (interview["id"],))
    assert client.get(f"/api/attempts/{attempt['id']}").status_code == 404
    assert (
        client.put(
            f"/api/attempts/{attempt['id']}/decision",
            json={"outcome": "advance", "note": ""},
            headers=csrf(client),
        ).status_code
        == 404
    )
    assert client.delete(f"/api/attempts/{attempt['id']}", headers=csrf(client)).status_code == 404


def sample_report(turn_id="candidate", quote="unique key"):
    return Evaluation(
        summary="Database uniqueness discussed.",
        assessments=[
            {
                "competency_id": "reliable-writes",
                "rating": "meets",
                "coverage": "partial",
                "summary": "Database uniqueness discussed.",
                "evidence": [{"turn_id": turn_id, "quote": quote, "supports": "A uniqueness approach."}],
            }
        ],
    )


@pytest.mark.parametrize(
    "speaker,quote,turn_id,uncertain",
    [
        ("interviewer", "unique key", "candidate", False),
        ("candidate", "invented quotation", "candidate", False),
        ("candidate", "unique key", "other-attempt-turn", False),
        ("candidate", "unique key", "candidate", True),
    ],
)
def test_invalid_evidence_is_rejected(speaker, quote, turn_id, uncertain):
    turns = [
        {
            "id": "candidate",
            "speaker": speaker,
            "text": "Use a unique key",
            "metadata": {"uncertain": uncertain},
        }
    ]
    assert validate_evidence(sample_report(turn_id, quote), example_plan(), turns)


def test_missing_evidence_never_becomes_a_zero():
    report = sample_report()
    report.assessments[0].evidence = []
    report.assessments[0].coverage = "untested"
    assert validate_evidence(report, example_plan(), [])


def test_interrupted_closing_followed_by_spoken_repeat_never_reopens_questions(client, monkeypatch):
    from backend.models import CompletionAudit
    from tests.test_adaptive_completion import supported_audit

    _, share = published(client)
    attempt = consent(client, share)
    calls = []

    async def closing(messages, provider="groq", metric=None):
        calls.append(True)
        context = json.loads(messages[1]["content"])
        yield (
            json.dumps(
                {
                    "action": "finish",
                    "answer_decision": "advance",
                    "decision_reason": "All published targets are supported in the fixture.",
                    "objective_id": "reliable-writes",
                    "completion_review": [
                        {
                            "competency_id": "reliable-writes",
                            "disposition": "sufficient",
                            "answer_ids": [
                                next(
                                    t["id"]
                                    for t in reversed(context["recent_transcript"])
                                    if t["speaker"] == "candidate"
                                )
                            ],
                            "reason": "The answer covers concurrency safety, provider idempotency and uncertain-outcome reconciliation.",
                        }
                    ],
                }
            )
            + "\nThank you for your time. Your interview is complete."
        )

    monkeypatch.setattr(client.app.state.models, "stream", closing)
    original_structured = client.app.state.models.structured

    async def review_completion(messages, schema, **kwargs):
        if schema is CompletionAudit:
            return supported_audit(json.loads(messages[1]["content"]))
        return await original_structured(messages, schema, **kwargs)

    monkeypatch.setattr(client.app.state.models, "structured", review_completion)
    with socket(client, share) as ws:
        heard(ws)
        answer(
            ws,
            "An atomic unique database key prevents races, a stable provider idempotency key prevents double charges, and reconciliation resolves uncertain provider outcomes.",
            "answer-before-close",
        )
        while True:
            event = ws.receive_json()
            if event["type"] == "phrase":
                assert "Thank you" in event["text"]
                break
        ws.send_json({"type": "interrupt"})
        while ws.receive_json()["type"] != "clear":
            pass
        answer(ws, "Your voice was not audible, could you please repeat?", "audio-problem")
        resumed = heard(ws)
        assert next(e for e in resumed if e["type"] == "response_end")["finish"] is True
        assert not any("?" in e.get("text", "") for e in resumed)
        while ws.receive_json()["type"] != "completed":
            pass
    assert len(calls) == 1
    assert client.get(f"/api/attempts/{attempt['id']}").json()["finish_reason"] == "interviewer_complete"


async def test_early_stt_close_rolls_over_without_crashing_feed():
    from backend.config import Settings
    from backend.providers import ProviderError
    from backend.voice import SpeechInput

    class ClosedCapture:
        def __init__(self):
            self.ended = False

        def feed(self, frame):
            raise ProviderError("stt_closed_early")

        def partial(self):
            return "partial answer before drop", {
                "source": "gnani",
                "boundary": "isolated_capture",
                "uncertain": True,
            }

        async def finish(self):
            raise ProviderError("stt_closed_early")

        async def close(self):
            self.ended = True

    class DummyVAD:
        def probability(self, frame):
            return 0.9

    errors, states = [], []

    async def noop(*_args, **_kwargs):
        pass

    async def on_error(exc):
        errors.append(exc.code)

    async def on_state(name):
        states.append(name)

    speech = SpeechInput(Settings(), noop, noop, on_error, noop, vad=DummyVAD(), on_state=on_state)
    closed = ClosedCapture()
    speech.capture = closed
    speech.in_speech = True
    speech.voiced = 0.2
    await speech.feed(b"\x00\x00" * 512)
    assert speech.capture is None
    assert len(speech.preroll) == 1
    assert speech.transport_pending and speech.waiting_reason is None and not speech.holding
    await speech.close()
