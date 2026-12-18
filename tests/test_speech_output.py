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
