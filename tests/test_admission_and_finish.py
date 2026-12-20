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


def test_six_simultaneous_claims_admit_five_and_release_without_starting_clocks(client):
    import asyncio

    from backend.app import cookie_name
    from backend.db import Conflict

    _, share = published(client)
    attempts = []
    for _ in range(6):
        client.cookies.delete(cookie_name(share))
        attempts.append(consent(client, share)["id"])
    store = client.app.state.store

    async def compete():
        results = await asyncio.gather(
            *(store.claim(identity, f"owner-{index}") for index, identity in enumerate(attempts)),
            return_exceptions=True,
        )
        try:
            assert sum(r is None for r in results) == 5
            assert sum(isinstance(r, Conflict) for r in results) == 1
            rows = await store.all("SELECT started_at,deadline FROM attempts")
            assert all(r["started_at"] is None and r["deadline"] is None for r in rows)
        finally:
            for index, identity in enumerate(attempts):
                await store.release(identity, f"owner-{index}")
        assert (await store.one("SELECT count(*) AS n FROM attempts WHERE owner_id IS NOT NULL"))["n"] == 0

    client.portal.call(compete)


def test_sixth_voice_start_retries_before_capture_provider_or_clock_and_reconnect_preserves_deadline(
    client, monkeypatch
):
    from contextlib import ExitStack

    from backend.app import cookie_name

    constructed, admitted = [], []

    class TrackedInput(TextInput):
        def __init__(self, *args, **kwargs):
            constructed.append(self)
            super().__init__(*args, **kwargs)

    async def admit():
        admitted.append(True)

    monkeypatch.setattr("backend.session.SpeechInput", TrackedInput)
    monkeypatch.setattr(client.app.state.models, "admit", admit)
    _, share = published(client)
    identities = []
    for _ in range(6):
        client.cookies.delete(cookie_name(share))
        attempt = consent(client, share)
        identities.append((attempt["id"], client.cookies.get(cookie_name(share))))
    with ExitStack() as all_connections:
        slots = [all_connections.enter_context(ExitStack()) for _ in range(5)]
        for slot, (_, credential) in zip(slots, identities):
            heard(slot.enter_context(socket(client, share, credential)))
        first_deadline = query(client, "SELECT deadline FROM attempts WHERE id=%s", (identities[0][0],))[0][
            "deadline"
        ]
        with socket(client, share, identities[5][1]) as ws:
            error = ws.receive_json()
            assert (
                error["code"] == "capacity_full"
                and error["retryable"]
                and "retry" in error["message"].lower()
            )
        rejected = query(
            client,
            "SELECT status,started_at,deadline,owner_id FROM attempts WHERE id=%s",
            (identities[5][0],),
        )[0]
        assert rejected == {"status": "ready", "started_at": None, "deadline": None, "owner_id": None}
        assert len(constructed) == len(admitted) == 5
        slots[0].close()
        with socket(client, share, identities[5][1]) as sixth:
            heard(sixth)
            assert len(constructed) == len(admitted) == 6
            slots[1].close()
            with socket(client, share, identities[0][1]) as resumed:
                assert resumed.receive_json()["type"] == "ready"
                assert (
                    query(client, "SELECT deadline FROM attempts WHERE id=%s", (identities[0][0],))[0][
                        "deadline"
                    ]
                    == first_deadline
                )
                with socket(client, share, identities[0][1]) as duplicate:
                    assert duplicate.receive_json()["code"] == "connection_conflict"
    assert query(client, "SELECT count(*) AS n FROM attempts WHERE owner_id IS NOT NULL")[0]["n"] == 0
    assert not client.app.state.sessions
    assert client.app.state.speech.active == 0
    assert query(client, "SELECT count(*) AS n FROM turns WHERE speaker='candidate'")[0]["n"] == 0
