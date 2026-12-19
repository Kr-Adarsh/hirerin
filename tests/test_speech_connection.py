import asyncio
import base64
import json
from types import SimpleNamespace

import pytest

from backend.providers import ProviderError
from backend.voice import SpeechOutput


class Socket:
    def __init__(self, marker, failure=None):
        self.marker, self.failure = marker, failure
        self.events, self.requests = [], []
        self.closed = False
        self.waiting = asyncio.Event()

    async def send(self, payload):
        assert self.events in ([], [{"type": "complete"}])
        self.requests.append(json.loads(payload))
        if self.failure != "empty_no_start":
            self.events.append({"type": "start"})
        if self.failure not in ("empty", "empty_no_start"):
            self.events.append(
                {
                    "type": "audio",
                    "data": {
                        "audio": base64.b64encode(bytes([self.marker, 0]) * 2400).decode(),
                        "is_final": True,
                    },
                }
            )
        if self.failure not in ("partial", "blocked"):
            self.events.extend([{"type": "complete", "data": {"is_final": True}}, {"type": "complete"}])

    async def recv(self):
        if self.events:
            return json.dumps(self.events.pop(0))
        if self.failure == "partial":
            raise OSError("fixture disconnect")
        self.waiting.set()
        await asyncio.Event().wait()

    async def close(self):
        self.closed = True


async def metric(name, value):
    pass


def output(monkeypatch, failures=(), slots=2):
    sockets = []

    async def connect(*args, **kwargs):
        index = len(sockets)
        ws = Socket(index + 1, failures[index] if index < len(failures) else None)
        sockets.append(ws)
        return ws

    monkeypatch.setattr("backend.voice.connect", connect)
    speech = SpeechOutput(SimpleNamespace(tts_streams=slots, gnani_key="fixture", gnani_voice="fixture"))
    return speech, sockets


async def test_one_response_reuses_only_its_own_socket_and_drains_completion(monkeypatch):
    speech, sockets = output(monkeypatch)
    metrics = []

    async def record(name, value):
        metrics.append((name, value))

    async with speech.connection(record) as first:
        for text in ("First sentence.", "Second question?"):
            chunks = [pcm async for pcm in first.stream(text, record)]
            assert b"".join(chunks) == b"\x01\0" * 2400
        assert len(sockets) == 1 and not sockets[0].closed
        async with speech.connection(record) as second:
            assert b"".join([p async for p in second.stream("Another attempt?", record)]) == b"\x02\0" * 2400
            assert len(sockets) == 2 and speech.slots.locked()
    assert all(ws.closed for ws in sockets) and speech.slots._value == 2
    assert [v for n, v in metrics if n == "tts_reused_connection"] == [0, 1, 0]
    assert len([n for n, _ in metrics if n == "tts_connect_ms"]) == 2


@pytest.mark.parametrize("failure", ["empty", "empty_no_start"])
async def test_empty_audio_retry_retires_socket_before_retrying(monkeypatch, failure):
    speech, sockets = output(monkeypatch, (failure,))
    async with speech.connection(metric) as channel:
        pcm = b"".join([p async for p in channel.stream("Question?", metric)])
        assert pcm == b"\x02\0" * 2400
    assert len(sockets) == 2 and all(ws.closed for ws in sockets)
    assert speech.slots._value == 2


async def test_partial_audio_failure_is_never_retried_on_another_socket(monkeypatch):
    speech, sockets = output(monkeypatch, ("partial",))
    played = []
    with pytest.raises(ProviderError) as error:
        async with speech.connection(metric) as channel:
            async for pcm in channel.stream("Question?", metric):
                played.append(pcm)
    assert error.value.code == "tts_failed" and played
    assert len(sockets) == 1 and sockets[0].closed and speech.slots._value == 2


async def test_cancelled_response_closes_socket_and_next_response_starts_clean(monkeypatch):
    speech, sockets = output(monkeypatch, ("blocked",), slots=1)

    async def consume():
        async with speech.connection(metric) as channel:
            _ = [pcm async for pcm in channel.stream("Old response?", metric)]

    task = asyncio.create_task(consume())
    while not sockets:
        await asyncio.sleep(0)
    await asyncio.wait_for(sockets[0].waiting.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert sockets[0].closed and speech.slots._value == 1
    async with speech.connection(metric) as channel:
        pcm = b"".join([p async for p in channel.stream("New response?", metric)])
        assert pcm == b"\x02\0" * 2400
    assert all(ws.closed for ws in sockets) and speech.slots._value == 1
