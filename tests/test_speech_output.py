import pytest

from backend.providers import ProviderError
from backend.voice import SpeechOutput


@pytest.mark.parametrize("failure", ["empty", "partial", "unavailable"])
async def test_tts_retries_only_empty_audio_before_any_playback(monkeypatch, failure):
    speech = SpeechOutput(type("Settings", (), {"tts_streams": 1})())
    calls, metrics, played = [], [], []

    async def stream(text, metric):
        calls.append(text)
        if len(calls) == 1:
            if failure == "partial":
                yield b"\x01\x00"
            raise ProviderError("tts_failed" if failure == "unavailable" else "tts_empty_audio")
        yield b"\x02\x00"

    async def metric(name, value):
        metrics.append((name, value))

    monkeypatch.setattr(speech, "_stream", stream)
    if failure == "empty":
        played = [pcm async for pcm in speech.stream("A question?", metric)]
        assert played == [b"\x02\x00"]
        assert len(calls) == 2
        assert metrics == [("tts_empty_retry", 1)]
    else:
        with pytest.raises(ProviderError):
            async for pcm in speech.stream("A question?", metric):
                played.append(pcm)
        assert len(calls) == 1
        assert played == ([b"\x01\x00"] if failure == "partial" else [])


async def test_empty_tts_retry_is_bounded(monkeypatch):
    speech = SpeechOutput(type("Settings", (), {"tts_streams": 1})())
    calls = []

    async def stream(text, metric):
        calls.append(text)
        raise ProviderError("tts_empty_audio")
        yield

    async def metric(name, value):
        pass

    monkeypatch.setattr(speech, "_stream", stream)
    with pytest.raises(ProviderError):
        _ = [pcm async for pcm in speech.stream("Question?", metric)]
    assert len(calls) == 2


async def test_tts_requests_24khz_pcm_and_preserves_frames(monkeypatch):
    import base64
    import json

    requests = []
    pcm = b"\x01\x02" * 4800

    class Socket:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def send(self, payload):
            requests.append(json.loads(payload))

        async def recv(self):
            return json.dumps({"data": {"audio": base64.b64encode(pcm).decode(), "is_final": True}})

    monkeypatch.setattr("backend.voice.connect", lambda *args, **kwargs: Socket())
    speech = SpeechOutput(
        type("Settings", (), {"tts_streams": 1, "gnani_key": "fixture", "gnani_voice": "fixture"})()
    )

    async def metric(name, value):
        pass

    chunks = [chunk async for chunk in speech.stream("A complete question?", metric)]
    assert requests[0]["audio_config"]["sample_rate"] == 24000
    assert requests[0]["speed"] == 1.0
    assert len(chunks) == 2 and all(len(chunk) == 4800 for chunk in chunks)
    assert b"".join(chunks) == pcm
    assert speech.slots._value == 1
