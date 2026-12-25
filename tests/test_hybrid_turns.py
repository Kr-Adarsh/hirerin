import asyncio
import json
import time

import pytest
from conftest import consent, heard, published, query
from test_reliability import socket
from test_silence import listening, tick, until

from backend.providers import ProviderError
from backend.turn_detection import Endpoint
from backend.voice import SpeechInput


class VAD:
    def probability(self, frame):
        return float(bool(frame[0]))


class Harness:
    def __init__(self, client, monkeypatch, probabilities, texts, actions):
        self.client, self.probabilities, self.texts = client, list(probabilities), list(texts)
        self.actions, self.calls, self.captures, self.tts = list(actions), [], [], []
        self.settings = client.app.state.settings
        object.__setattr__(self.settings, "thinking_seconds", 10)
        object.__setattr__(self.settings, "continuation_silence_seconds", 1.8)
        harness = self

        class Capture:
            def __init__(self, *args):
                self.text = harness.texts.pop(0)
                self.closed = False
                harness.captures.append(self)

            def feed(self, frame):
                pass

            async def finish(self):
                if isinstance(self.text, Exception):
                    raise self.text
                return self.text, {"source": "fixture", "uncertain": False}

            def partial(self):
                return (self.text if isinstance(self.text, str) else ""), {
                    "source": "fixture",
                    "uncertain": True,
                }

            async def close(self):
                self.closed = True

        class Detector:
            available = True

            async def assess(self, pcm):
                probability = harness.probabilities.pop(0)
                return Endpoint("COMPLETE" if probability > 0.5 else "WAIT", 1, probability)

        def make_input(settings, *args, **kwargs):
            self.input = SpeechInput(settings, *args, **kwargs, vad=VAD(), endpoint=Detector())
            return self.input

        async def model(messages, provider="groq", metric=None):
            self.calls.append(json.loads(messages[-1]["content"]))
            action = self.actions.pop(0)
            if isinstance(action, Exception):
                raise action
            action = dict(action)
            if action["action"] not in {"wait", "listen", "repeat"}:
                action.setdefault("answer_decision", "probe" if action["action"] == "probe" else "clarify" if action["action"] == "clarify" else "advance")
                action.setdefault("unresolved_aspect", "verification of the described outcome")
                action.setdefault("decision_reason", "The fixture tests the next local evidence opportunity.")
            if action["action"] == "listen":
                listen_obj = {
                    "action": "listen",
                    "objective_id": action.get("objective_id") or "reliable-writes",
                    "required_question_id": action.get("required_question_id"),
                    "input_relation": action.get("input_relation", "continuation"),
                    "wait_seconds": None,
                    "assessment_anchor": None,
                    "continuation_question": "",
                    "answer_decision": None,
                    "unresolved_aspect": "",
                    "decision_reason": "",
                }
                prefix = json.dumps(listen_obj)[:-1] + ', "spoken_text": "'
                yield prefix
                raise AssertionError("listen must close upstream before reading speech")
            action["spoken_text"] = (
                "Take your time." if action["action"] == "wait" else "How would you verify the outcome?"
            )
            yield json.dumps(action)

        original_speech = client.app.state.speech.stream

        async def speech(text, metric):
            self.tts.append(text)
            async for frame in original_speech(text, metric):
                yield frame

        monkeypatch.setattr("backend.voice.Capture", Capture)
        monkeypatch.setattr("backend.session.SpeechInput", make_input)
        monkeypatch.setattr(client.app.state.models, "stream", model)
        monkeypatch.setattr(client.app.state.speech, "stream", speech)

    def feed(self, session, count, voiced=False):
        async def run():
            session.last_audio = time.monotonic()
            for _ in range(count):
                await self.input.feed((b"\x01\0" if voiced else b"\0\0") * 512)
            if self.input.decision:
                await asyncio.wait_for(self.input.decision, 1)
            await asyncio.wait_for(asyncio.gather(*list(self.input.finalizers)), 1)

        self.client.portal.call(run)

    def held(self, session):
        async def run():
            await until(lambda: not session.response and self.input.waiting_reason == "semantic")

        self.client.portal.call(run)


@pytest.mark.parametrize("probability", [0.421871, 0.047724])
def test_completed_low_acoustic_score_uses_one_normal_response_without_checkin(
    client, monkeypatch, probability
):
    harness = Harness(
        client,
        monkeypatch,
        [probability],
        ["I would inspect the upstream operation status before deciding what to retry."],
        [{"action": "probe"}],
    )
    _, share = published(client)
    attempt = consent(client, share)
    with socket(client, share) as ws:
        heard(ws)
        session = listening(client, attempt["id"])
        initial_tts = len(harness.tts)
        harness.feed(session, 4, True)
        harness.feed(session, 56)
        assert not harness.calls and not session.quiet_since
        harness.feed(session, 1)
        events = heard(ws)
        listening(client, attempt["id"])
        assert len(harness.calls) == 1 and len(harness.tts) == initial_tts + 1
        assert not any("little more time" in e.get("text", "") for e in events)
        candidates = query(
            client, "SELECT * FROM turns WHERE attempt_id=%s AND speaker='candidate'", (attempt["id"],)
        )
        assert len(candidates) == 1 and candidates[0]["metadata"]["completion_state"] == "complete"
        assert not candidates[0]["metadata"].get("unfinished") and not candidates[0]["metadata"].get(
            "silence_no_response"
        )
        metrics = dict(
            (r["name"], r["value"])
            for r in query(client, "SELECT name,value FROM diagnostics WHERE attempt_id=%s", (attempt["id"],))
        )
        # Metrics are buffered in the active session; inspect the recorded phase without flushing providers.
        assert any(
            n == "acoustic_wait_release_ms" and v == pytest.approx(1824)
            for n, v, _ in session.pending_metrics
        ) or metrics.get("acoustic_wait_release_ms") == pytest.approx(1824)


@pytest.mark.parametrize("pause", [2, 4, 6, 8])
@pytest.mark.parametrize("probability", [0.421871, 0.735764])
def test_genuine_unfinished_thought_remains_silent_then_merges_correction_once(
    client, monkeypatch, pause, probability
):
    harness = Harness(
        client,
        monkeypatch,
        [probability, 0.98],
        [
            "For the upstream recovery case, my approach would be",
            "actually, inspect the recorded outcome before attempting the operation again.",
        ],
        [{"action": "listen", "covered_question_ids": ["checkout-retry"]}, {"action": "probe"}],
    )
    _, share = published(client)
    attempt = consent(client, share)
    with socket(client, share) as ws:
        heard(ws)
        session = listening(client, attempt["id"])
        initial_tts = len(harness.tts)
        harness.feed(session, 4, True)
        harness.feed(session, round(pause / 0.032))
        harness.held(session)
        assert len(harness.calls) == 1 and len(harness.tts) == initial_tts
        assert session.quiet_limit == 10 and session.quiet_stage == 0
        assert (
            query(client, "SELECT covered_questions FROM attempts WHERE id=%s", (attempt["id"],))[0][
                "covered_questions"
            ]
            == []
        )
        held = query(
            client, "SELECT * FROM turns WHERE attempt_id=%s AND speaker='candidate'", (attempt["id"],)
        )[0]
        assert held["metadata"]["completion_state"] == "held" and held["metadata"]["unfinished"]
        harness.feed(session, 4, True)
        harness.feed(session, 25)
        heard(ws)
        listening(client, attempt["id"])
        candidates = query(
            client, "SELECT * FROM turns WHERE attempt_id=%s AND speaker='candidate'", (attempt["id"],)
        )
        assert len(candidates) == 1 and candidates[0]["id"] == held["id"]
        assert (
            candidates[0]["text"]
            == "For the upstream recovery case, my approach would be actually, inspect the recorded outcome before attempting the operation again."
        )
        assert candidates[0]["metadata"]["completion_state"] == "complete" and not candidates[0][
            "metadata"
        ].get("unfinished")
        assert len(candidates[0]["metadata"]["voice_aliases"]) == 2
        assert len(harness.calls) == 2 and len(harness.tts) == initial_tts + 1


def test_normal_complete_weak_answer_has_only_the_existing_model_invocation(client, monkeypatch):
    harness = Harness(
        client, monkeypatch, [0.98], ["I would retry everything immediately."], [{"action": "probe"}]
    )
    _, share = published(client)
    attempt = consent(client, share)
    with socket(client, share) as ws:
        heard(ws)
        session = listening(client, attempt["id"])
        harness.feed(session, 4, True)
        harness.feed(session, 25)
        heard(ws)
        listening(client, attempt["id"])
        assert len(harness.calls) == 1 and not harness.probabilities
        assert not any(n == "acoustic_wait_release_ms" for n, _, _ in session.pending_metrics)
        assert (
            query(
                client,
                "SELECT metadata FROM turns WHERE attempt_id=%s AND speaker='candidate'",
                (attempt["id"],),
            )[0]["metadata"]["completion_state"]
            == "complete"
        )


def test_semantic_hold_reconnect_does_not_reconsider_unchanged_input(client, monkeypatch):
    harness = Harness(
        client, monkeypatch, [0.73], ["For that failure, I would start by"], [{"action": "listen"}]
    )
    _, share = published(client)
    attempt = consent(client, share)
    with socket(client, share) as ws:
        heard(ws)
        session = listening(client, attempt["id"])
        harness.feed(session, 4, True)
        harness.feed(session, 25)
        harness.held(session)

    async def released():
        await until(lambda: attempt["id"] not in client.app.state.sessions)

    client.portal.call(released)
    with socket(client, share) as ws:
        ready = ws.receive_json()
        assert ready["type"] == "ready" and ready["state"] == "collecting"
        assert len(harness.calls) == 1
        assert (
            len(
                query(
                    client,
                    "SELECT id FROM turns WHERE attempt_id=%s AND speaker='candidate'",
                    (attempt["id"],),
                )
            )
            == 1
        )


def test_semantically_partial_answer_after_checkin_is_preserved_without_no_response(client, monkeypatch):
    harness = Harness(
        client, monkeypatch, [0.42], ["I would first inspect"], [{"action": "listen"}, {"action": "move_on"}]
    )
    _, share = published(client)
    attempt = consent(client, share)
    with socket(client, share) as ws:
        heard(ws)
        session = listening(client, attempt["id"])
        harness.feed(session, 4, True)
        harness.feed(session, 60)
        harness.held(session)
        tick(client, session, 10.1)
        heard(ws)
        listening(client, attempt["id"])
        tick(client, session, session.settings.silence_grace_seconds + 0.1)
        heard(ws)
        listening(client, attempt["id"])
        turns = query(client, "SELECT * FROM turns WHERE attempt_id=%s ORDER BY sequence", (attempt["id"],))
        assert not any(t["metadata"].get("silence_no_response") for t in turns)
        candidate = next(t for t in turns if t["speaker"] == "candidate")
        assert (
            candidate["metadata"]["completion_state"] == "incomplete" and candidate["metadata"]["unfinished"]
        )
        assert harness.calls[-1]["state"]["silence_event"] == "partial_answer_after_checkin"
        assert (
            query(client, "SELECT covered_questions FROM attempts WHERE id=%s", (attempt["id"],))[0][
                "covered_questions"
            ]
            == []
        )


@pytest.mark.parametrize("partial", ["", "A provisional account before the recognition failure."])
def test_recognition_failure_does_not_become_candidate_silence(client, monkeypatch, partial):
    code = "stt_failed" if partial else "empty_transcript"
    harness = Harness(client, monkeypatch, [0.42], [ProviderError(code)], [])
    _, share = published(client)
    attempt = consent(client, share)
    with socket(client, share) as ws:
        heard(ws)
        session = listening(client, attempt["id"])
        harness.feed(session, 4, True)
        harness.captures[0].partial = lambda: (partial, {"source": "fixture", "uncertain": True})
        harness.feed(session, 60)

        async def blocked():
            await until(lambda: session.quiet_blocked)

        client.portal.call(blocked)
        tick(client, session, 60)
        candidates = query(
            client, "SELECT * FROM turns WHERE attempt_id=%s AND speaker='candidate'", (attempt["id"],)
        )
        assert not harness.calls
        assert len(candidates) == (1 if partial else 0)  # no phantom empty turn on empty transcript
        if partial:
            assert candidates[0]["text"] == partial and candidates[0]["metadata"]["uncertain"]
            assert candidates[0]["metadata"]["continuation_incomplete"]
            assert not candidates[0]["metadata"].get("silence_no_response")
        recorded = [name for name, _, _ in session.pending_metrics]
        recorded += [
            r["name"]
            for r in query(client, "SELECT name FROM diagnostics WHERE attempt_id=%s", (attempt["id"],))
        ]
        assert "provider_error:" + code in recorded


def test_model_failure_retries_within_budget_then_retains_input_without_silence_reconsideration(
    client, monkeypatch
):
    harness = Harness(
        client,
        monkeypatch,
        [0.42],
        ["A completed but uncertain-sounding explanation."],
        [ProviderError("minute_quota"), ProviderError("minute_quota")],
    )
    _, share = published(client)
    attempt = consent(client, share)
    with socket(client, share) as ws:
        heard(ws)
        session = listening(client, attempt["id"])
        harness.feed(session, 4, True)
        harness.feed(session, 60)

        async def settled():
            await until(
                lambda: not session.response
                and (
                    session.quiet_blocked
                    or bool(session.turn and session.turn["metadata"].get("fallback_reason"))
                )
            )

        client.portal.call(settled)
        tick(client, session, 60)
        assert len(harness.calls) == 2
        row = query(
            client, "SELECT * FROM turns WHERE attempt_id=%s AND speaker='candidate'", (attempt["id"],)
        )[0]
        assert row["metadata"]["completion_state"] in {"pending", "complete"} and not row["metadata"].get(
            "silence_no_response"
        )


def test_resumed_speech_cancels_obsolete_semantic_decision_and_merges_pending_input(client, monkeypatch):
    harness = Harness(
        client,
        monkeypatch,
        [0.42, 0.98],
        ["A short provisional account.", "A correction completing that account."],
        [],
    )
    entered, release, cancelled = asyncio.Event(), asyncio.Event(), asyncio.Event()
    calls = []

    async def stream(messages, provider="groq", metric=None):
        calls.append(json.loads(messages[-1]["content"]))
        if len(calls) == 1:
            entered.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                cancelled.set()
                await release.wait()
            yield '{"action":"probe","answer_decision":"probe","unresolved_aspect":"verification after recovery","decision_reason":"The fixture needs an outcome verification.","spoken_text":"This obsolete question must never be heard."}'
        else:
            yield '{"action":"probe","answer_decision":"probe","unresolved_aspect":"verification after recovery","decision_reason":"The fixture needs an outcome verification.","spoken_text":"What would you verify after recovery?"}'

    monkeypatch.setattr(client.app.state.models, "stream", stream)
    _, share = published(client)
    attempt = consent(client, share)
    with socket(client, share) as ws:
        heard(ws)
        session = listening(client, attempt["id"])
        initial_tts = len(harness.tts)
        harness.feed(session, 4, True)
        harness.feed(session, 60)
        client.portal.call(entered.wait)
        generation = session.generation
        harness.feed(session, 4, True)
        release.set()
        harness.feed(session, 25)
        events = heard(ws)
        listening(client, attempt["id"])
        assert cancelled.is_set() and len(calls) == 2 and len(harness.tts) == initial_tts + 1
        assert not any("obsolete question" in e.get("text", "") for e in events)
        assert not any(e["type"] == "audio" and e["generation"] == generation for e in events)
        rows = query(
            client, "SELECT * FROM turns WHERE attempt_id=%s AND speaker='candidate'", (attempt["id"],)
        )
        assert (
            len(rows) == 1
            and rows[0]["text"] == "A short provisional account. A correction completing that account."
        )


def test_explicit_thinking_request_keeps_requested_duration_and_no_extra_reconsideration(client, monkeypatch):
    harness = Harness(
        client,
        monkeypatch,
        [0.98],
        ["I need twenty seconds to consider the question."],
        [{"action": "wait", "wait_seconds": 20, "input_relation": "other"}],
    )
    _, share = published(client)
    attempt = consent(client, share)
    with socket(client, share) as ws:
        heard(ws)
        session = listening(client, attempt["id"])
        harness.feed(session, 4, True)
        harness.feed(session, 25)
        heard(ws)
        listening(client, attempt["id"])
        assert session.quiet_limit == 20 and len(harness.calls) == 1
        tick(client, session, 15)
        assert len(harness.calls) == 1 and session.silence_task is None
        row = query(
            client, "SELECT * FROM turns WHERE attempt_id=%s AND speaker='candidate'", (attempt["id"],)
        )[0]
        assert row["metadata"]["conversation_kind"] == "thinking" and not row["metadata"].get("unfinished")
        assert (
            query(client, "SELECT covered_questions FROM attempts WHERE id=%s", (attempt["id"],))[0][
                "covered_questions"
            ]
            == []
        )


def test_required_question_time_pressure_does_not_bypass_unfinished_thought(client, monkeypatch):
    from conftest import csrf, login

    harness = Harness(
        client, monkeypatch, [0.735764], ["For that case I would begin by"], [{"action": "listen"}]
    )
    login(client)
    plan = client.get("/api/seed").json()
    plan["questions"].append(
        {**plan["questions"][0], "id": "next-required", "text": "Describe a separate operational concern."}
    )
    interview = client.post("/api/interviews", json=plan, headers=csrf(client)).json()
    share = client.post(f"/api/interviews/{interview['id']}/publish", json={}, headers=csrf(client)).json()[
        "share_token"
    ]
    attempt = consent(client, share)
    with socket(client, share) as ws:
        heard(ws)
        session = listening(client, attempt["id"])
        query(
            client,
            "UPDATE attempts SET deadline=now()+interval '100 seconds' WHERE id=%s RETURNING id",
            (attempt["id"],),
        )
        spoken_before = len(harness.tts)
        harness.feed(session, 4, True)
        harness.feed(session, 25)
        harness.held(session)
        assert len(harness.calls) == 1 and len(harness.tts) == spoken_before
        assert harness.calls[0]["state"]["required_question_id"] == "next-required"


def test_continuation_supersedes_saved_unheard_response_and_cancels_its_audio(client, monkeypatch):
    harness = Harness(
        client,
        monkeypatch,
        [0.98, 0.98],
        ["The initial account.", "A correction to that account."],
        [{"action": "probe"}, {"action": "probe"}],
    )
    _, share = published(client)
    attempt = consent(client, share)
    entered = asyncio.Event()
    with socket(client, share) as ws:
        heard(ws)
        session = listening(client, attempt["id"])
        original = client.app.state.speech.stream
        first = True

        async def speech(text, metric):
            nonlocal first
            if first:
                first = False
                entered.set()
                await asyncio.Event().wait()
            async for pcm in original(text, metric):
                yield pcm

        monkeypatch.setattr(client.app.state.speech, "stream", speech)
        harness.feed(session, 4, True)
        harness.feed(session, 25)
        client.portal.call(entered.wait)
        obsolete = query(
            client, "SELECT * FROM turns WHERE attempt_id=%s ORDER BY sequence DESC LIMIT 1", (attempt["id"],)
        )[0]
        assert obsolete["speaker"] == "interviewer" and not obsolete["heard_text"]
        harness.feed(session, 4, True)
        harness.feed(session, 25)
        events = heard(ws)
        listening(client, attempt["id"])
        assert not any(e["type"] == "audio" and e["generation"] == obsolete["generation"] for e in events)
        assert query(client, "SELECT metadata FROM turns WHERE id=%s", (obsolete["id"],))[0]["metadata"][
            "superseded_by_continuation"
        ]
        candidates = query(
            client, "SELECT * FROM turns WHERE attempt_id=%s AND speaker='candidate'", (attempt["id"],)
        )
        assert (
            len(candidates) == 1
            and candidates[0]["text"] == "The initial account. A correction to that account."
        )
        assert len(harness.calls) == 2
        assert not any(t["id"] == obsolete["id"] for t in harness.calls[-1]["recent_transcript"])
