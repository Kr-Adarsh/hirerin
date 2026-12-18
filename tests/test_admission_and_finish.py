from conftest import TextInput, answer, consent, heard, published, query
from test_reliability import socket

from backend.providers import ProviderError


def test_known_provider_capacity_failure_does_not_start_clock(client, monkeypatch):
    _, share = published(client)
    attempt = consent(client, share)

    async def unavailable():
        raise ProviderError("capacity_full", "Model capacity is full. Your clock has not started.")

    monkeypatch.setattr(client.app.state.models, "admit", unavailable)
    with socket(client, share) as ws:
        assert ws.receive_json()["code"] == "capacity_full"
    row = query(client, "SELECT status,deadline,owner_id FROM attempts WHERE id=%s", (attempt["id"],))[0]
    assert row["status"] == "ready" and row["deadline"] is None and row["owner_id"] is None


def test_end_finalizes_pending_answer_before_receipt(client, monkeypatch):
    class PendingInput(TextInput):
        async def feed(self, pcm):
            self.pending = pcm

        async def finish_pending(self):
            if hasattr(self, "pending"):
                await super().feed(self.pending)

    monkeypatch.setattr("backend.session.SpeechInput", PendingInput)
    _, share = published(client)
    attempt = consent(client, share)
    with socket(client, share) as ws:
        heard(ws)
        answer(ws, "A unique database key.", "last-answer")
        ws.send_json({"type": "end"})
        while ws.receive_json()["type"] != "completed":
            pass
    turns = query(
        client, "SELECT text FROM turns WHERE attempt_id=%s AND speaker='candidate'", (attempt["id"],)
    )
    assert [t["text"] for t in turns] == ["A unique database key."]
    assert len(query(client, "SELECT * FROM evaluation_jobs WHERE attempt_id=%s", (attempt["id"],))) == 1
