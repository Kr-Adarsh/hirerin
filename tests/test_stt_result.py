import asyncio
import json
from types import SimpleNamespace

import pytest

from backend.providers import ProviderError
from backend.voice import Capture, SpeechInput


async def metric(name, value):
    pass


@pytest.mark.parametrize("cancel_finalizer", [False, True])
async def test_validated_result_does_not_wait_for_socket_teardown_or_release_its_permit_early(
    monkeypatch, cancel_finalizer
):
    committed, closing, closed = asyncio.Event(), asyncio.Event(), asyncio.Event()

    class Socket:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            closing.set()
            await closed.wait()

        async def recv(self):
            return json.dumps({"type": "connected", "config": {"sample_rate": 16000, "chunk_size": 512}})

        async def send(self, value):
            if isinstance(value, str):
                committed.set()

        async def __aiter__(self):
            await committed.wait()
            yield json.dumps({"type": "speech_start", "utterance_id": "fixture"})
            yield json.dumps(
                {
                    "type": "transcript",
                    "utterance_id": "fixture",
                    "segment_index": 1,
                    "text": "Only the status lookup.",
                    "is_final": True,
                }
            )
            await asyncio.Event().wait()

    monkeypatch.setattr("backend.voice.connect", lambda *args, **kwargs: Socket())
    slots = asyncio.Semaphore(1)
    capture = Capture("fixture", metric, slots)
    try:
        if cancel_finalizer:
            results, ready = [], asyncio.Event()

            async def saved(text, metadata):
                results.append((text, metadata))
                ready.set()

            async def unused(*args):
                pass

            speech = SpeechInput(
                SimpleNamespace(max_answer_chars=16000), unused, saved, unused, metric, vad=object()
            )
            finalizer = asyncio.create_task(speech._finish(capture))
            speech.finalizers.add(finalizer)
            finalizer.add_done_callback(speech.finalizers.discard)
            await asyncio.wait_for(ready.wait(), 0.8)
            text, metadata = results[0]
        else:
            text, metadata = await asyncio.wait_for(capture.finish(), 0.8)
        assert text == "Only the status lookup." and not metadata["uncertain"]
        await asyncio.wait_for(closing.wait(), 0.2)
        assert not capture.task.done() and slots.locked()
        if cancel_finalizer:
            await asyncio.wait_for(speech.close(), 1)
            assert finalizer.done() and capture.task.done() and slots._value == 1
    finally:
        closed.set()
        await capture.close()
    assert slots._value == 1 and capture.task.done()


async def test_connection_error_reaches_result_waiter_and_permit_is_released(monkeypatch):
    class Socket:
        async def __aenter__(self):
            raise OSError("fixture connect failure")

        async def __aexit__(self, *args):
            pass

    monkeypatch.setattr("backend.voice.connect", lambda *args, **kwargs: Socket())
    slots = asyncio.Semaphore(1)
    capture = Capture("fixture", metric, slots)
    try:
        with pytest.raises(ProviderError) as error:
            await asyncio.wait_for(capture.finish(), 1)
        assert error.value.code == "stt_failed"
    finally:
        await capture.close()
    assert slots._value == 1


async def test_cancelled_result_waiter_still_cancels_capture_and_releases_permit(monkeypatch):
    running = asyncio.Event()

    async def receive(capture):
        running.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(Capture, "_run", receive)
    slots = asyncio.Semaphore(1)
    capture = Capture("fixture", metric, slots)
    waiter = asyncio.create_task(capture.finish())
    await asyncio.wait_for(running.wait(), 1)
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    await asyncio.wait_for(capture.close(), 1)
    assert slots._value == 1 and capture.task.done()


async def test_waited_capture_preserves_multiple_provider_utterances_and_correction(monkeypatch):
    committed = asyncio.Event()

    class Socket:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def recv(self):
            return json.dumps({"type": "connected", "config": {"sample_rate": 16000, "chunk_size": 512}})

        async def send(self, value):
            if isinstance(value, str):
                committed.set()

        async def __aiter__(self):
            for index, text in enumerate(
                ["I would retry the charge.", "Actually, only retry the status lookup."], 1
            ):
                yield json.dumps({"type": "speech_start", "utterance_id": str(index)})
                yield json.dumps(
                    {
                        "type": "transcript",
                        "utterance_id": str(index),
                        "segment_index": index,
                        "text": text,
                        "is_final": True,
                    }
                )
            await committed.wait()
            await asyncio.Event().wait()

    monkeypatch.setattr("backend.voice.connect", lambda *args, **kwargs: Socket())
    capture = Capture("fixture", metric, asyncio.Semaphore(1))
    try:
        text, metadata = await asyncio.wait_for(capture.finish(), 1)
        assert text == "I would retry the charge. Actually, only retry the status lookup."
        assert not metadata["uncertain"]
    finally:
        await capture.close()
