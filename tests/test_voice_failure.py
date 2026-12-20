import pytest
from conftest import TextInput, answer, consent, heard, published, query
from starlette.websockets import WebSocketDisconnect
from test_reliability import socket

from backend.providers import ProviderError


def test_partial_speech_failure_flushes_before_error_and_repeat_recovers(client, monkeypatch):
    original = client.app.state.speech.stream
    failed = False

    async def stream(text, metric):
        nonlocal failed
        if not failed:
            failed = True
            yield b"\x01\x00" * 160
            raise ProviderError("tts_failed")
        async for pcm in original(text, metric):
            yield pcm

    monkeypatch.setattr(client.app.state.speech, "stream", stream)
    _, share = published(client)
    attempt = consent(client, share)
    with socket(client, share) as ws:
        events = []
        while True:
            event = ws.receive_json()
            events.append(event)
            if event["type"] == "error":
                break
        assert [e["type"] for e in events][-2:] == ["clear", "error"]
        assert any(e["type"] == "audio" for e in events)
        ws.send_json({"type": "repeat"})
        recovered = heard(ws)
        assert any("checkout request" in e.get("text", "") for e in recovered)
        ws.send_json({"type": "end"})
        while ws.receive_json()["type"] != "completed":
            pass
    turns = query(
        client,
        "SELECT delivery,heard_text FROM turns WHERE attempt_id=%s ORDER BY sequence",
        (attempt["id"],),
    )
    assert turns[0] == {"delivery": "interrupted", "heard_text": ""}
    assert turns[1]["delivery"] == "delivered"


def test_early_stt_failure_reports_error_and_reconnects_to_the_same_attempt(client, monkeypatch):
    failed = False

    class FailOnceInput(TextInput):
        async def feed(self, pcm):
            nonlocal failed
            if not failed:
                failed = True
                raise ProviderError("stt_failed")
            await super().feed(pcm)

    monkeypatch.setattr("backend.session.SpeechInput", FailOnceInput)
    _, share = published(client)
    attempt = consent(client, share)
    with socket(client, share) as ws:
        heard(ws)
        answer(ws, "The lost fragment.", "not-saved")
        event = ws.receive_json()
        assert event["type"] == "error" and event["code"] == "stt_failed" and event["retryable"]
        with pytest.raises(WebSocketDisconnect) as error:
            ws.receive_json()
        assert error.value.code == 1011
    with socket(client, share) as ws:
        resumed = ws.receive_json()
        assert resumed["type"] == "ready" and "checkout request" in resumed["current_question"]
        answer(ws, "A unique database key.", "repeated-answer")
        heard(ws)
        ws.send_json({"type": "end"})
        while ws.receive_json()["type"] != "completed":
            pass
    turns = query(
        client, "SELECT text FROM turns WHERE attempt_id=%s AND speaker='candidate'", (attempt["id"],)
    )
    assert [row["text"] for row in turns] == ["A unique database key."]
