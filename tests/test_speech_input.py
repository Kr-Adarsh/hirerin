import asyncio
from types import SimpleNamespace

import pytest

from backend.providers import ProviderError
from backend.voice import SpeechInput


class FixtureVAD:
    def probability(self, frame):
        return float(bool(frame[0]))


@pytest.fixture
def speech_input(monkeypatch):
    captures, results, errors, metrics = [], [], [], []

    class Capture:
        def __init__(self, *args):
            self.index = len(captures)
            self.started, self.ready = asyncio.Event(), asyncio.Event()
            self.closed = False
            captures.append(self)

        def feed(self, frame):
            pass

        async def finish(self):
            self.started.set()
            await self.ready.wait()
            if getattr(self, "failure", False):
                raise ProviderError("stt_failed")
            return ["I would retry", "only the status lookup, never the charge."][self.index], {
                "source": "gnani",
                "uncertain": False,
                "boundary": "isolated_capture",
            }

        async def close(self):
            self.closed = True

    async def on_speech():
        pass

    async def on_result(text, metadata):
        results.append((text, metadata))

    async def on_error(error):
        errors.append(error.code)

    async def metric(name, value):
        metrics.append((name, value))

    monkeypatch.setattr("backend.voice.Capture", Capture)
    instance = SpeechInput(
        SimpleNamespace(gnani_key="fixture", max_answer_chars=16000),
        on_speech,
        on_result,
        on_error,
        metric,
        vad=FixtureVAD(),
    )
    return instance, captures, results, errors, metrics


async def frames(instance, count, voiced):
    for _ in range(count):
        await instance.feed((b"\x01\0" if voiced else b"\0\0") * 512)


async def test_endpoint_preserves_short_thinking_pause_without_delaying_complete_answer(speech_input):
    instance, captures, results, errors, metrics = speech_input
    try:
        await frames(instance, 4, True)
        await frames(instance, 34, False)
        assert instance.capture is captures[0] and not results
        await frames(instance, 1, False)
        await asyncio.wait_for(captures[0].started.wait(), 1)
        captures[0].ready.set()
        await asyncio.wait_for(asyncio.gather(*list(instance.finalizers)), 1)
        assert [text for text, _ in results] == ["I would retry"]
        assert not errors
        assert dict(metrics)["turn_detection_ms"] == pytest.approx(1120)
    finally:
        await instance.close()


async def test_resumed_speech_is_not_answered_by_an_older_finalizer(speech_input):
    instance, captures, results, errors, _ = speech_input
    try:
        await frames(instance, 4, True)
        await frames(instance, 35, False)
        await asyncio.wait_for(captures[0].started.wait(), 1)
        await frames(instance, 4, True)
        captures[0].ready.set()
        await asyncio.wait_for(asyncio.gather(*list(instance.finalizers)), 1)
        assert results == []
        await frames(instance, 35, False)
        captures[1].ready.set()
        await asyncio.wait_for(asyncio.gather(*list(instance.finalizers)), 1)
        assert [text for text, _ in results] == ["I would retry only the status lookup, never the charge."]
        assert results[0][1]["boundary"] == "continued_capture"
        assert not errors and all(capture.closed for capture in captures)
    finally:
        await instance.close()


async def test_failed_continuation_keeps_confirmed_prefix_for_recovery(speech_input):
    instance, captures, results, errors, _ = speech_input
    try:
        await frames(instance, 4, True)
        await frames(instance, 35, False)
        await asyncio.wait_for(captures[0].started.wait(), 1)
        await frames(instance, 4, True)
        captures[0].ready.set()
        await asyncio.wait_for(asyncio.gather(*list(instance.finalizers)), 1)
        await frames(instance, 35, False)
        captures[1].failure = True
        captures[1].ready.set()
        await asyncio.wait_for(asyncio.gather(*list(instance.finalizers)), 1)
        assert [text for text, _ in results] == ["I would retry"]
        assert results[0][1]["continuation_incomplete"] is True
        assert results[0][1]["uncertain"] is True
        assert errors == ["stt_failed"]
    finally:
        await instance.close()


async def test_disconnect_preserves_a_confirmed_prefix_while_continuation_is_unfinished(speech_input):
    instance, captures, results, errors, _ = speech_input
    await frames(instance, 4, True)
    await frames(instance, 35, False)
    await asyncio.wait_for(captures[0].started.wait(), 1)
    await frames(instance, 4, True)
    captures[0].ready.set()
    await asyncio.wait_for(asyncio.gather(*list(instance.finalizers)), 1)
    assert not results
    await instance.close()
    assert [text for text, _ in results] == ["I would retry"]
    assert results[0][1]["uncertain"] and results[0][1]["continuation_incomplete"]
    assert results[0][1]["input_request_id"]
    assert not errors and all(capture.closed for capture in captures)


async def test_cancelled_delivery_reuses_input_id_when_saving_the_prefix_on_close(speech_input):
    instance, captures, _, _, _ = speech_input
    attempts, saving = [], asyncio.Event()

    async def save(text, metadata):
        attempts.append((text, metadata["input_request_id"]))
        if len(attempts) == 1:
            saving.set()
            await asyncio.Event().wait()

    instance.on_result = save
    await frames(instance, 4, True)
    await frames(instance, 35, False)
    captures[0].ready.set()
    await asyncio.wait_for(saving.wait(), 1)
    await instance.close()
    assert len(attempts) == 2 and attempts[0] == attempts[1]


async def test_resumed_speech_is_busy_while_interruption_callback_yields(speech_input):
    instance, captures, results, _, _ = speech_input
    starting, interrupted = asyncio.Event(), asyncio.Event()

    async def on_speech():
        if captures:
            starting.set()
            await interrupted.wait()

    instance.on_speech = on_speech
    try:
        await frames(instance, 4, True)
        await frames(instance, 35, False)
        await asyncio.wait_for(captures[0].started.wait(), 1)
        continuation = asyncio.create_task(frames(instance, 4, True))
        await asyncio.wait_for(starting.wait(), 1)
        captures[0].ready.set()
        await asyncio.wait_for(asyncio.gather(*list(instance.finalizers)), 1)
        assert not results and instance.busy
        interrupted.set()
        await continuation
        await frames(instance, 35, False)
        captures[1].ready.set()
        await asyncio.wait_for(asyncio.gather(*list(instance.finalizers)), 1)
        assert [text for text, _ in results] == ["I would retry only the status lookup, never the charge."]
    finally:
        interrupted.set()
        await instance.close()


async def test_result_callback_failure_is_reported_once_without_retrying_bad_input(speech_input):
    instance, captures, _, errors, _ = speech_input
    calls = []

    async def on_result(text, metadata):
        calls.append(text)
        raise ProviderError("conflicting_retry")

    instance.on_result = on_result
    try:
        await frames(instance, 4, True)
        await frames(instance, 35, False)
        captures[0].ready.set()
        await asyncio.wait_for(asyncio.gather(*list(instance.finalizers)), 1)
        assert calls == ["I would retry"] and errors == ["conflicting_retry"]
        assert not instance.segments
    finally:
        await instance.close()
