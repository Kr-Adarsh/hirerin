import asyncio
from types import SimpleNamespace

import pytest

from backend.providers import ProviderError
from backend.turn_detection import Endpoint
from backend.voice import SpeechInput


class VAD:
    def probability(self, frame):
        return float(bool(frame[0]))


def input_fixture(monkeypatch, actions):
    captures, answers, states, errors, metrics, calls = [], [], [], [], [], []

    class Capture:
        def __init__(self, *args):
            self.index = len(captures)
            self.closed = False
            captures.append(self)

        def feed(self, frame):
            pass

        async def finish(self):
            parts = ["I would retry", "only the status lookup, never the charge."]
            return parts[self.index], {"source": "fixture", "uncertain": False}

        async def close(self):
            self.closed = True

    class Detector:
        available = True

        async def assess(self, pcm):
            calls.append(len(pcm))
            action = actions.pop(0)
            return Endpoint(action, 5, 0.1 if action == "WAIT" else 0.9)

    async def result(text, metadata):
        answers.append((text, metadata))

    async def state(value):
        states.append(value)

    async def metric(name, value):
        metrics.append((name, value))

    async def error(exc):
        errors.append(exc)

    async def speech():
        pass

    monkeypatch.setattr("backend.voice.Capture", Capture)
    settings = SimpleNamespace(
        gnani_key="fixture", max_answer_chars=16000, turn_silence_seconds=0.64, vad_silence_seconds=1.1
    )
    instance = SpeechInput(
        settings, speech, result, error, metric, vad=VAD(), endpoint=Detector(), on_state=state
    )
    return instance, captures, answers, states, errors, metrics, calls


async def feed(instance, count, voiced=False):
    for _ in range(count):
        await instance.feed((b"\x01\0" if voiced else b"\0\0") * 512)
    await asyncio.sleep(0)


async def settle(instance):
    if instance.decision:
        await asyncio.wait_for(instance.decision, 1)
    await asyncio.wait_for(asyncio.gather(*list(instance.finalizers)), 1)


async def test_recognition_failure_preserves_available_partial_before_reporting_error(monkeypatch):
    instance, captures, answers, _, errors, _, _ = input_fixture(monkeypatch, ["COMPLETE"])
    try:
        await feed(instance, 4, True)

        async def failure():
            raise ProviderError("stt_failed")

        captures[0].finish = failure
        captures[0].partial = lambda: ("A provisional account", {"source": "fixture", "uncertain": True})
        await feed(instance, 21)
        await settle(instance)
        assert len(answers) == 1 and answers[0][0] == "A provisional account"
        assert answers[0][1]["uncertain"] and answers[0][1]["continuation_incomplete"]
        assert [e.code for e in errors] == ["stt_failed"]
        await instance.close()
        assert len(answers) == 1
    finally:
        await instance.close()


@pytest.mark.parametrize("pause", [0.8, 1.2, 1.7])
async def test_short_unfinished_pause_stays_one_capture_before_semantic_continuation_window(
    monkeypatch, pause
):
    instance, captures, answers, states, errors, _, calls = input_fixture(monkeypatch, ["WAIT", "COMPLETE"])
    try:
        await feed(instance, 4, True)
        await feed(instance, round(pause / 0.032))
        await settle(instance)
        assert answers == [] and len(captures) == 1 and len(calls) == 1
        assert instance.waiting and instance.busy and states == ["collecting"]
        await feed(instance, 4, True)
        await feed(instance, 21)
        await settle(instance)
        assert len(answers) == 1 and len(captures) == 1 and not errors
        assert states[-2:] == ["listening", "thinking"] and captures[0].closed
    finally:
        await instance.close()


async def test_complete_answer_ends_at_shorter_silence(monkeypatch):
    instance, captures, answers, _, _, metrics, calls = input_fixture(monkeypatch, ["COMPLETE"])
    try:
        await feed(instance, 4, True)
        await feed(instance, 20)
        await settle(instance)
        assert len(answers) == 1 and len(calls) == 1 and captures[0].closed
        assert dict(metrics)["turn_detection_ms"] == pytest.approx(640)
    finally:
        await instance.close()


async def test_inference_failure_uses_original_silence_before_publishing(monkeypatch):
    instance, _, answers, _, _, metrics, calls = input_fixture(monkeypatch, ["FALLBACK"])
    try:
        await feed(instance, 4, True)
        await feed(instance, 20)
        await settle(instance)
        assert not answers and instance.capture is not None
        await feed(instance, 15)
        await settle(instance)
        assert len(answers) == 1 and len(calls) == 1
        assert dict(metrics)["turn_detection_ms"] == pytest.approx(1120)
    finally:
        await instance.close()


async def test_checkin_holds_confirmed_prefix_and_later_continuation_is_joined_once(monkeypatch):
    instance, captures, answers, _, errors, _, _ = input_fixture(monkeypatch, ["WAIT", "COMPLETE"])
    try:
        await feed(instance, 4, True)
        await feed(instance, 25)
        await settle(instance)
        await instance.hold()
        await settle(instance)
        held_id = instance.pending_id
        assert not answers and instance.segments and held_id
        await feed(instance, 4, True)
        await feed(instance, 21)
        await settle(instance)
        assert len(captures) == 2 and not errors
        assert [text for text, _ in answers] == ["I would retry only the status lookup, never the charge."]
        assert answers[0][1]["input_request_id"] == held_id
        assert answers[0][1]["boundary"] == "continued_capture"
    finally:
        await instance.close()


async def test_expired_wait_preserves_partial_without_inventing_recognition_uncertainty(monkeypatch):
    instance, _, answers, _, _, _, _ = input_fixture(monkeypatch, ["WAIT"])
    try:
        await feed(instance, 4, True)
        await feed(instance, 21)
        await settle(instance)
        await instance.flush_waiting()
        assert len(answers) == 1
        assert answers[0][1]["unfinished"] and "silence_no_response" not in answers[0][1]
        assert not answers[0][1]["uncertain"]
    finally:
        await instance.close()


async def test_resumed_speech_fences_a_classifier_that_finishes_after_cancellation(monkeypatch):
    instance, _, answers, _, _, _, _ = input_fixture(monkeypatch, [])
    entered, release = asyncio.Event(), asyncio.Event()

    class Detector:
        available = True

        async def assess(self, pcm):
            entered.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                await release.wait()
            return Endpoint("COMPLETE", 10, 0.9)

    instance.endpoint = Detector()
    try:
        await feed(instance, 4, True)
        await feed(instance, 20)
        await asyncio.wait_for(entered.wait(), 1)
        await feed(instance, 4, True)
        release.set()
        await asyncio.wait_for(instance.decision, 1)
        assert instance.capture is not None and not answers
        await feed(instance, 21)
        await settle(instance)
        assert len(answers) == 1
    finally:
        release.set()
        await instance.close()


async def test_cancelled_silence_flush_does_not_cancel_the_held_capture(monkeypatch):
    instance, captures, answers, _, errors, _, _ = input_fixture(monkeypatch, ["WAIT"])
    entered, release = asyncio.Event(), asyncio.Event()
    try:
        await feed(instance, 4, True)
        await feed(instance, 21)
        await settle(instance)

        async def finish():
            entered.set()
            await release.wait()
            return "I would retry", {"source": "fixture", "uncertain": False}

        captures[0].finish = finish
        flushing = asyncio.create_task(instance.flush_waiting())
        await asyncio.wait_for(entered.wait(), 1)
        flushing.cancel()
        await asyncio.gather(flushing, return_exceptions=True)
        assert not next(iter(instance.finalizers)).cancelled()
        release.set()
        await settle(instance)
        assert instance.segments and not answers and not errors
    finally:
        release.set()
        await instance.close()


async def test_close_preserves_confirmed_active_and_finalizing_prefix_once(monkeypatch):
    instance, captures, answers, _, _, _, _ = input_fixture(monkeypatch, ["WAIT"])
    entered = asyncio.Event()
    try:
        await feed(instance, 4, True)
        captures[0].partial = lambda: ("Confirmed first segment.", {"uncertain": True})

        async def finish():
            entered.set()
            await asyncio.Event().wait()

        captures[0].finish = finish
        await instance.hold()
        await asyncio.wait_for(entered.wait(), 1)
        await feed(instance, 4, True)
        captures[1].partial = lambda: ("Confirmed continuation.", {"uncertain": True})
        await instance.close()
        await instance.close()
        assert len(answers) == 1
        assert answers[0][0] == "Confirmed first segment. Confirmed continuation."
        assert answers[0][1]["continuation_incomplete"] and answers[0][1]["uncertain"]
        assert all(c.closed for c in captures)
    finally:
        await instance.close()


@pytest.mark.parametrize("pause", [1.2, 1.4, 1.7])
async def test_matched_legacy_vad_publishes_before_the_semantic_continuation_window(monkeypatch, pause):
    counts = []
    for smart in [False, True]:
        instance, _, answers, _, _, _, _ = input_fixture(monkeypatch, ["WAIT"])
        instance.endpoint.available = smart
        try:
            await feed(instance, 4, True)
            await feed(instance, round(pause / 0.032))
            await settle(instance)
            counts.append(len(answers))
        finally:
            await instance.close()
    assert counts == [1, 0]


async def test_barge_in_during_durable_partial_commit_does_not_publish_it_twice(monkeypatch):
    instance, _, answers, _, _, _, _ = input_fixture(monkeypatch, ["WAIT", "COMPLETE"])
    committed, release = asyncio.Event(), asyncio.Event()
    original = instance.on_result

    async def save(text, metadata):
        await original(text, metadata)
        if len(answers) == 1:
            committed.set()
            await release.wait()

    instance.on_result = save
    try:
        await feed(instance, 4, True)
        await feed(instance, 21)
        await settle(instance)
        flushing = asyncio.create_task(instance.flush_waiting())
        await asyncio.wait_for(committed.wait(), 1)
        flushing.cancel()
        await feed(instance, 4, True)
        release.set()
        await asyncio.gather(flushing, return_exceptions=True)
        await feed(instance, 21)
        await settle(instance)
        assert len(answers) == 2
        assert answers[0][0] == "I would retry"
        assert answers[1][0] == "only the status lookup, never the charge."
        assert answers[0][1]["input_request_id"] != answers[1][1]["input_request_id"]
    finally:
        release.set()
        await instance.close()


async def test_result_callback_can_launch_response_without_treating_its_own_finalizer_as_busy(monkeypatch):
    instance, _, answers, _, _, _, _ = input_fixture(monkeypatch, ["COMPLETE"])
    original = instance.on_result

    async def save(text, metadata):
        assert not instance.busy
        await original(text, metadata)

    instance.on_result = save
    try:
        await feed(instance, 4, True)
        await feed(instance, 21)
        await settle(instance)
        assert len(answers) == 1
    finally:
        await instance.close()


async def test_close_during_speech_onset_never_creates_a_new_capture(monkeypatch):
    instance, captures, _, _, _, _, _ = input_fixture(monkeypatch, [])
    entered, release = asyncio.Event(), asyncio.Event()

    async def onset():
        entered.set()
        await release.wait()

    instance.on_speech = onset
    feeding = asyncio.create_task(feed(instance, 4, True))
    await asyncio.wait_for(entered.wait(), 1)
    await instance.close()
    release.set()
    await asyncio.wait_for(feeding, 1)
    assert not captures and instance.capture is None and not instance.decision


async def test_cancelled_unfinished_publish_has_a_bounded_reconciliation_grace(monkeypatch):
    instance, _, _, _, _, _, _ = input_fixture(monkeypatch, ["WAIT"])
    entered = asyncio.Event()

    async def save(*args):
        entered.set()
        await asyncio.Event().wait()

    instance.on_result = save
    await feed(instance, 4, True)
    await feed(instance, 21)
    await settle(instance)
    flushing = asyncio.create_task(instance.flush_waiting())
    await asyncio.wait_for(entered.wait(), 1)
    flushing.cancel()
    await asyncio.wait_for(asyncio.gather(flushing, return_exceptions=True), 1.5)
    assert instance.segments and instance.pending_id

    # Model an available store on close; stable ID is retained for reconciliation.
    async def recovered(*args):
        pass

    instance.on_result = recovered
    await asyncio.wait_for(instance.close(), 1)
