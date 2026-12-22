import json
import time
from datetime import datetime

import pytest
from conftest import FakeModels, answer, consent, csrf, heard, login, published, query
from test_reliability import socket

from backend.controller import INTRODUCTION, WELCOME_PREFIX, welcome_text
from backend.evaluation import reliable, validate_evidence
from backend.models import Competency, Evaluation, Plan, Question
from backend.seed import example_plan


class WelcomeReadyModels(FakeModels):
    def __init__(self, base):
        self.ready = base.ready
        self.pools = base.pools
        self.calls = base.calls
        self.welcome_contexts = []

    async def stream(self, messages, provider="groq", metric=None):
        context = json.loads(messages[-1]["content"])
        if context["phase"] == "welcome":
            self.calls.append(messages)
            self.welcome_contexts.append((messages[0]["content"], context))
            yield (
                json.dumps(
                    {
                        "action": "ask",
                        "objective_id": "reliable-writes",
                        "required_question_id": "checkout-retry",
                        "covered_question_ids": [],
                    }
                )
                + "\n"
            )
            return
        async for chunk in super().stream(messages, provider=provider, metric=metric):
            yield chunk


@pytest.mark.parametrize("repeat", [False, True])
def test_welcome_is_independent_uses_no_llm_and_repeat_preserves_required_question(client, repeat):
    _, share = published(client)
    attempt = consent(client, share)
    required = example_plan().questions[0].text
    with socket(client, share) as ws:
        welcome_events = heard(ws, begin=False)
        ready = next(e for e in welcome_events if e["type"] == "ready")
        assert ready["phase"] == "welcome"
        assert ready["state"] == "listening"
        assert ready["current_question"] == (
            "When you are ready, say so or select Begin questions." if ready["recovered"] else ""
        )
        assert ready["recovered"] is False
        welcome_phrases = [e for e in welcome_events if e["type"] == "phrase"]
        assert [e["text"] for e in welcome_phrases] == [welcome_text(example_plan())]
        assert all(e["phase"] == "welcome" for e in welcome_phrases)
        assert required not in welcome_phrases[0]["text"]
        waiting = ws.receive_json()
        assert waiting["type"] == "state" and waiting["state"] == "waiting"

        turns = query(client, "SELECT * FROM turns WHERE attempt_id=%s ORDER BY sequence", (attempt["id"],))
        assert len(turns) == 1
        assert turns[0]["delivery"] == "delivered"
        assert turns[0]["metadata"]["welcome"] is True
        assert turns[0]["metadata"]["action"] == "wait"
        assert turns[0]["metadata"]["required_question_id"] is None
        assert client.app.state.models.calls == []
        assert (
            query(client, "SELECT covered_questions FROM attempts WHERE id=%s", (attempt["id"],))[0][
                "covered_questions"
            ]
            == []
        )

        ws.send_json({"type": "begin"})
        question_events = heard(ws, begin=False)
        question_phrases = [e for e in question_events if e["type"] == "phrase"]
        assert [e["text"] for e in question_phrases] == [required]
        assert all(e["phase"] == "interview" for e in question_phrases)
        assert WELCOME_PREFIX not in question_phrases[0]["text"]
        assert INTRODUCTION not in question_phrases[0]["text"]
        assert client.app.state.models.calls == []

        row = query(client, "SELECT deadline, covered_questions FROM attempts WHERE id=%s", (attempt["id"],))[
            0
        ]
        assert row["covered_questions"] == []
        assert row["deadline"] == datetime.fromisoformat(ready["deadline"])

        if repeat:
            ws.send_json({"type": "repeat"})
            repeated = heard(ws)
            assert [e["text"] for e in repeated if e["type"] == "phrase"] == [required]

        answer(ws, "I would use a unique database key.", "opening-answer")
        next_events = heard(ws)
        assert not any(
            WELCOME_PREFIX in e.get("text", "") or INTRODUCTION in e.get("text", "") for e in next_events
        )
        assert query(client, "SELECT covered_questions FROM attempts WHERE id=%s", (attempt["id"],))[0][
            "covered_questions"
        ] == ["checkout-retry"]
        ws.send_json({"type": "end"})
        while ws.receive_json()["type"] != "completed":
            pass


def test_welcome_pauses_without_automated_checkin_or_advance_until_begin(client):
    _, share = published(client)
    attempt = consent(client, share)
    with socket(client, share) as ws:
        heard(ws, begin=False)
        assert ws.receive_json()["state"] == "waiting"
        session = client.app.state.sessions[attempt["id"]]
        session.last_audio = time.monotonic()
        session.quiet_since = time.monotonic() - 999
        client.portal.call(session.silence_tick)
        assert session.silence_task is None
        assert session.response is None
        assert session.welcoming is True

        ws.send_json({"type": "begin"})
        question_events = heard(ws, begin=False)
        assert [e["text"] for e in question_events if e["type"] == "phrase"] == [
            example_plan().questions[0].text
        ]
        ws.send_json({"type": "end"})
        while ws.receive_json()["type"] != "completed":
            pass


def test_duplicate_begin_is_ignored(client):
    _, share = published(client)
    attempt = consent(client, share)
    required = example_plan().questions[0].text
    with socket(client, share) as ws:
        heard(ws, begin=False)
        assert ws.receive_json()["state"] == "waiting"
        ws.send_json({"type": "begin"})
        ws.send_json({"type": "begin"})
        question_events = heard(ws, begin=False)
        assert [e["text"] for e in question_events if e["type"] == "phrase"] == [required]
        ws.send_json({"type": "begin"})
        answer(ws, "I would use a unique database key.", "answer-after-dup-begin")
        next_events = heard(ws)
        assert any(e["type"] == "phrase" and "The provider charged" in e["text"] for e in next_events)
        ws.send_json({"type": "end"})
        while ws.receive_json()["type"] != "completed":
            pass
    turns = query(
        client,
        "SELECT metadata FROM turns WHERE attempt_id=%s AND speaker='interviewer' ORDER BY sequence",
        (attempt["id"],),
    )
    assert sum(1 for t in turns if t["metadata"].get("welcome")) == 1
    assert sum(1 for t in turns if t["metadata"].get("required_question_id") == "checkout-retry") == 1
    assert len(client.app.state.models.calls) == 1


def test_unpublished_extra_wording_cannot_satisfy_verbatim_requirement(client):
    _, share = published(client)
    attempt = consent(client, share)
    with socket(client, share) as ws:
        heard(ws)
        query(
            client,
            """UPDATE turns SET text='A paraphrased question'
            WHERE attempt_id=%s AND metadata->>'required_question_id'='checkout-retry' RETURNING id""",
            (attempt["id"],),
        )
        answer(ws, "I would use a unique database key.", "paraphrase-answer")
        heard(ws)
        assert (
            query(client, "SELECT covered_questions FROM attempts WHERE id=%s", (attempt["id"],))[0][
                "covered_questions"
            ]
            == []
        )
        ws.send_json({"type": "end"})
        while ws.receive_json()["type"] != "completed":
            pass


def test_refresh_of_partial_opening_replays_question_without_reintroducing_rin(client):
    _, share = published(client)
    attempt = consent(client, share)
    with socket(client, share) as ws:
        heard(ws, begin=False)
        ws.send_json({"type": "begin"})
        while ws.receive_json()["type"] != "phrase":
            pass
    with socket(client, share) as ws:
        events = heard(ws)
        assert [e["text"] for e in events if e["type"] == "phrase"] == [example_plan().questions[0].text]
        ws.send_json({"type": "end"})
        while ws.receive_json()["type"] != "completed":
            pass
    rows = query(
        client,
        "SELECT heard_text, metadata FROM turns WHERE attempt_id=%s AND speaker='interviewer' ORDER BY sequence",
        (attempt["id"],),
    )
    assert rows[0]["metadata"]["welcome"] is True
    assert rows[1]["heard_text"] == ""
    assert WELCOME_PREFIX not in rows[2]["heard_text"] and INTRODUCTION not in rows[2]["heard_text"]


@pytest.mark.parametrize("delivery_stage", ["partial", "delivered"])
def test_refresh_of_partial_or_delivered_welcome_resumes_waiting_silently_with_same_deadline(
    client, delivery_stage
):
    _, share = published(client)
    attempt = consent(client, share)
    with socket(client, share) as ws:
        if delivery_stage == "partial":
            ready = None
            while True:
                event = ws.receive_json()
                if event["type"] == "ready":
                    ready = event
                if event["type"] == "phrase_end":
                    ws.send_json(
                        {
                            "type": "played",
                            "generation": event["generation"],
                            "phrase_id": event["phrase_id"],
                        }
                    )
                    break
            original_deadline = ready["deadline"]
        else:
            welcome_events = heard(ws, begin=False)
            original_deadline = next(e["deadline"] for e in welcome_events if e["type"] == "ready")
            assert ws.receive_json()["state"] == "waiting"

    before_reconnect = query(
        client, "SELECT delivery, metadata FROM turns WHERE attempt_id=%s", (attempt["id"],)
    )
    assert len(before_reconnect) == 1
    assert before_reconnect[0]["metadata"]["welcome"] is True
    if delivery_stage == "delivered":
        assert before_reconnect[0]["delivery"] == "delivered"
    else:
        assert before_reconnect[0]["delivery"] != "delivered"

    with socket(client, share) as ws:
        resumed = ws.receive_json()
        assert resumed["type"] == "ready"
        assert resumed["phase"] == "welcome"
        assert resumed["state"] == "waiting"
        assert resumed["recovered"] is True
        assert resumed["current_question"] == "When you are ready, say so or select Begin questions."
        assert datetime.fromisoformat(resumed["deadline"]) == datetime.fromisoformat(original_deadline)

        ws.send_json({"type": "begin"})
        events = heard(ws, begin=False)
        phrases = [e for e in events if e["type"] == "phrase"]
        assert [e["text"] for e in phrases] == [example_plan().questions[0].text]
        assert all(e["phase"] == "interview" for e in phrases)
        ws.send_json({"type": "end"})
        while ws.receive_json()["type"] != "completed":
            pass

    assert client.app.state.models.calls == []
    turns = query(
        client,
        "SELECT metadata FROM turns WHERE attempt_id=%s AND speaker='interviewer' ORDER BY sequence",
        (attempt["id"],),
    )
    assert sum(1 for t in turns if t["metadata"].get("welcome")) == 1
    assert sum(1 for t in turns if t["metadata"].get("required_question_id") == "checkout-retry") == 1
    deadline_row = query(client, "SELECT deadline FROM attempts WHERE id=%s", (attempt["id"],))[0]
    assert deadline_row["deadline"] == datetime.fromisoformat(original_deadline)


def test_spoken_introduction_uses_single_interviewer_call_and_cannot_satisfy_evidence_or_coverage(
    client, monkeypatch
):
    _, share = published(client)
    attempt = consent(client, share)
    models = WelcomeReadyModels(client.app.state.models)
    monkeypatch.setattr(client.app.state.models, "stream", models.stream)
    with socket(client, share) as ws:
        heard(ws, begin=False)
        assert ws.receive_json()["state"] == "waiting"
        answer(ws, "I have 5 years of checkout experience and use a unique key; I'm ready.", "intro-ready")
        question_events = heard(ws)
        assert [e["text"] for e in question_events if e["type"] == "phrase"] == [
            example_plan().questions[0].text
        ]
        ws.send_json({"type": "end"})
        while ws.receive_json()["type"] != "completed":
            pass

    assert len(models.calls) == 1
    assert len(models.welcome_contexts) == 1
    policy, context = models.welcome_contexts[0]
    assert "unscored welcome/readiness phase" in policy
    assert context["recent_transcript"][-1]["conversation_kind"] == "introduction"
    assert set(context["state"]["permitted_actions"]) <= {
        "ask",
        "clarify",
        "wait",
        "listen",
        "repeat",
        "finish",
    }

    candidate_turns = query(
        client,
        "SELECT metadata FROM turns WHERE attempt_id=%s AND speaker='candidate'",
        (attempt["id"],),
    )
    assert len(candidate_turns) == 1
    assert candidate_turns[0]["metadata"]["conversation_kind"] == "introduction"
    assert (
        query(client, "SELECT covered_questions FROM attempts WHERE id=%s", (attempt["id"],))[0][
            "covered_questions"
        ]
        == []
    )

    assert client.portal.call(client.app.state.worker.run_once)
    report = client.get(f"/api/attempts/{attempt['id']}").json()
    assert report["status"] == "completed"
    assert report["report"]["assessments"][0]["rating"] == "insufficient_evidence"
    assert report["report"]["assessments"][0]["coverage"] == "untested"
    assert report["report"]["assessments"][0]["evidence"] == []


def test_unscored_introduction_evidence_predicate():
    plan = Plan(
        role="Backend Engineer",
        competencies=[
            Competency(
                id="reliable-writes",
                name="Reliable writes",
                expectation="Explain idempotent writes.",
                below="No concurrency safety.",
                meets="Uses a unique key.",
                exceeds="Also explains recovery.",
            )
        ],
        qualifications=["5+ years backend"],
    )
    intro_turn = {
        "id": "intro-1",
        "speaker": "candidate",
        "text": "I have 5+ years backend and use a unique key.",
        "metadata": {"conversation_kind": "introduction", "completion_state": "complete"},
    }
    assert not reliable(intro_turn)
    report = Evaluation(
        summary="Attempted to score introduction.",
        assessments=[
            {
                "competency_id": "reliable-writes",
                "rating": "meets",
                "coverage": "partial",
                "summary": "Used a unique key.",
                "evidence": [{"turn_id": "intro-1", "quote": "use a unique key", "supports": "Unique key."}],
            }
        ],
        qualifications=[
            {
                "requirement": "5+ years backend",
                "status": "self_reported",
                "turn_id": "intro-1",
                "quote": "5+ years backend",
            }
        ],
    )
    errors = validate_evidence(report, plan, [intro_turn])
    assert any("Unconfirmed transcription cannot support" in err for err in errors)
    assert any("self-reported qualification" in err for err in errors)


def test_optional_brief_introduction_is_offered_before_questions(client):
    base = example_plan()
    assert "brief introduction" in welcome_text(base)
    assert "brief introduction" in welcome_text(base.model_copy(update={"duration_seconds": 599}))
    tight_long = base.model_copy(
        update={
            "duration_seconds": 600,
            "questions": [
                Question(id="q1", text=base.questions[0].text, verbatim=True, expected_seconds=541)
            ],
        }
    )
    assert "brief introduction" in welcome_text(tight_long)
    eligible_long = base.model_copy(
        update={
            "duration_seconds": 600,
            "questions": [
                Question(id="q1", text=base.questions[0].text, verbatim=True, expected_seconds=540)
            ],
        }
    )
    assert "You can skip ahead" in welcome_text(eligible_long)

    login(client)
    # New plans retain the shared conversational reserve; historical frozen
    # plans above still exercise the older, tighter welcome conditions.
    for duration, expected_seconds, expect_optional in [(600, 120, True), (600, 480, True)]:
        plan = client.get("/api/seed").json()
        plan["duration_seconds"] = duration
        plan["questions"][0]["expected_seconds"] = expected_seconds
        created = client.post("/api/interviews", json=plan, headers=csrf(client))
        assert created.status_code == 200, created.text
        published_resp = client.post(
            f"/api/interviews/{created.json()['id']}/publish", json={}, headers=csrf(client)
        )
        assert published_resp.status_code == 200, published_resp.text
        share = published_resp.json()["share_token"]
        consent(client, share)
        with socket(client, share) as ws:
            events = heard(ws, begin=False)
            text = " ".join(e["text"] for e in events if e["type"] == "phrase")
            assert ("brief introduction" in text) is expect_optional
            ws.send_json({"type": "end"})
            while ws.receive_json()["type"] != "completed":
                pass


def test_historical_opening_without_welcome_remains_compatible(client):
    _, share = published(client)
    attempt = consent(client, share)
    required = example_plan().questions[0].text
    store = client.app.state.store
    client.portal.call(store.claim, attempt["id"], "historical-owner")
    client.portal.call(store.start, attempt["id"], "historical-owner")
    client.portal.call(
        store.save_question,
        attempt["id"],
        "historical-owner",
        "historical-q1",
        f"{INTRODUCTION} {required}",
        1,
        {"action": "ask", "objective_id": "reliable-writes", "required_question_id": "checkout-retry"},
    )
    query(
        client,
        "UPDATE turns SET heard_text=text, delivery='delivered' WHERE attempt_id=%s RETURNING id",
        (attempt["id"],),
    )
    query(
        client,
        "UPDATE attempts SET response_state='idle', pending_turn_id=NULL WHERE id=%s RETURNING id",
        (attempt["id"],),
    )
    client.portal.call(store.release, attempt["id"], "historical-owner")

    with socket(client, share) as ws:
        ready = ws.receive_json()
        assert ready["type"] == "ready"
        assert ready["phase"] == "interview"
        assert ready["current_question"] == required
        answer(ws, "I would use a unique database key.", "historical-answer")
        heard(ws)
        assert query(client, "SELECT covered_questions FROM attempts WHERE id=%s", (attempt["id"],))[0][
            "covered_questions"
        ] == ["checkout-retry"]
        ws.send_json({"type": "end"})
        while ws.receive_json()["type"] != "completed":
            pass


def test_begin_without_required_questions_uses_interviewer_for_first_objective(client, monkeypatch):
    login(client)
    frozen = example_plan().model_dump()
    frozen["questions"] = []
    interview = client.post("/api/interviews", json=frozen, headers=csrf(client)).json()
    share = client.post(f"/api/interviews/{interview['id']}/publish", json={}, headers=csrf(client)).json()[
        "share_token"
    ]
    consent(client, share)

    async def stream(messages, **kwargs):
        context = json.loads(messages[1]["content"])
        assert context["phase"] == "welcome"
        yield json.dumps({"action": "ask", "objective_id": "reliable-writes"}) + "\n"
        yield "For reliable writes and retries, what reliability problem have you investigated?"

    monkeypatch.setattr(client.app.state.models, "stream", stream)
    with socket(client, share) as ws:
        heard(ws, begin=False)
        ws.send_json({"type": "begin"})
        events = heard(ws, begin=False)
        phrases = [e for e in events if e["type"] == "phrase"]
        assert [e["text"] for e in phrases] == [
            "For reliable writes and retries, what reliability problem have you investigated?"
        ]
        assert all(e["phase"] == "interview" for e in phrases)
        ws.send_json({"type": "end"})
        while ws.receive_json()["type"] != "completed":
            pass


def test_refresh_after_begin_saved_unheard_question_does_not_reopen_welcome(client):
    _, share = published(client)
    consent(client, share)
    with socket(client, share) as ws:
        heard(ws, begin=False)
        ws.send_json({"type": "begin"})
        while True:
            event = ws.receive_json()
            if event["type"] == "phrase":
                assert event["phase"] == "interview"
                break
    with socket(client, share) as ws:
        events = heard(ws, begin=False)
        assert next(e for e in events if e["type"] == "ready")["phase"] == "interview"
        assert [e["text"] for e in events if e["type"] == "phrase"] == [example_plan().questions[0].text]
        ws.send_json({"type": "end"})
        while ws.receive_json()["type"] != "completed":
            pass


def test_begin_capture_failure_can_retry_without_resetting_attempt(client, monkeypatch):
    from backend.providers import ProviderError

    _, share = published(client)
    attempt = consent(client, share)
    with socket(client, share) as ws:
        initial = heard(ws, begin=False)
        assert ws.receive_json()["state"] == "waiting"
        original_deadline = next(e["deadline"] for e in initial if e["type"] == "ready")
        session = client.app.state.sessions[attempt["id"]]
        finish_pending = session.input.finish_pending

        async def failed():
            raise ProviderError("stt_failed")

        monkeypatch.setattr(session.input, "finish_pending", failed)
        ws.send_json({"type": "begin"})
        while True:
            event = ws.receive_json()
            if event["type"] == "error":
                assert event["code"] == "introduction_capture_failed"
                break
        monkeypatch.setattr(session.input, "finish_pending", finish_pending)
        ws.send_json({"type": "begin"})
        assert [e["text"] for e in heard(ws, begin=False) if e["type"] == "phrase"] == [
            example_plan().questions[0].text
        ]
        row = query(client, "SELECT deadline FROM attempts WHERE id=%s", (attempt["id"],))[0]
        assert row["deadline"] == datetime.fromisoformat(original_deadline)
        ws.send_json({"type": "end"})
        while ws.receive_json()["type"] != "completed":
            pass


def test_post_welcome_answer_never_merges_into_introduction_turn(client):
    _, share = published(client)
    attempt = consent(client, share)
    store = client.app.state.store
    owner = "intro-merge-owner"
    client.portal.call(store.claim, attempt["id"], owner)
    client.portal.call(store.start, attempt["id"], owner)
    intro_turn, created = client.portal.call(
        lambda: store.commit_answer(
            attempt["id"],
            owner,
            "intro-1",
            "Hi, I am a final-year student building AI tools.",
            1000,
            {"conversation_kind": "introduction", "completion_state": "complete"},
            pending=True,
        )
    )
    assert created is True
    # Post-welcome technical answer arrives before any interviewer turn is heard.
    tech_turn, created = client.portal.call(
        lambda: store.commit_answer(
            attempt["id"],
            owner,
            "tech-1",
            "Traditional programming uses explicit rules while ML learns patterns from data.",
            3000,
            {"completion_state": "complete"},
            pending=False,
        )
    )
    assert created is True
    assert tech_turn["id"] != intro_turn["id"]
    assert not reliable(intro_turn)
    assert reliable(tech_turn)
    assert tech_turn["metadata"].get("conversation_kind") is None
    client.portal.call(store.release, attempt["id"], owner)


def test_unheard_superseded_required_topic_cannot_be_marked_covered(client, monkeypatch):
    login(client)
    plan = example_plan().model_dump()
    plan["questions"][0]["verbatim"] = False
    created = client.post("/api/interviews", json=plan, headers=csrf(client)).json()
    share = client.post(f"/api/interviews/{created['id']}/publish", json={}, headers=csrf(client)).json()[
        "share_token"
    ]
    attempt = consent(client, share)

    async def premature_cover_stream(messages, **kwargs):
        yield (
            json.dumps(
                {
                    "action": "ask",
                    "objective_id": "reliable-writes",
                    "required_question_id": "checkout-retry",
                    "covered_question_ids": ["checkout-retry"],
                }
            )
            + "\n"
        )
        yield "How would you make retries safe?"

    monkeypatch.setattr(client.app.state.models, "stream", premature_cover_stream)
    with socket(client, share) as ws:
        heard(ws, begin=False)
        assert ws.receive_json()["state"] == "waiting"
        # First reply during welcome must not mark the non-verbatim required topic covered.
        answer(ws, "I'm ready, let's begin.", "ready-1")
        while True:
            event = ws.receive_json()
            if event["type"] == "phrase" and event["phase"] == "interview":
                break
        ws.send_json({"type": "end"})
        while ws.receive_json()["type"] != "completed":
            pass
    assert (
        query(client, "SELECT covered_questions FROM attempts WHERE id=%s", (attempt["id"],))[0][
            "covered_questions"
        ]
        == []
    )
