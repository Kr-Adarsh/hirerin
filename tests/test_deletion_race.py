from conftest import consent, csrf, published, query
from test_reliability import socket


def test_deleting_active_attempt_stops_voice_and_cannot_recreate_checkpoints(client):
    _, share = published(client)
    attempt = consent(client, share)
    with socket(client, share) as ws:
        while ws.receive_json()["type"] != "phrase":
            pass
        response = client.delete(f"/api/attempts/{attempt['id']}", headers=csrf(client))
        assert response.status_code == 200
        while True:
            event = ws.receive_json()
            if event["type"] == "unavailable":
                break
    assert not query(client, "SELECT * FROM checkpoints WHERE thread_id=%s", (attempt["id"],))
    assert not query(client, "SELECT * FROM attempts WHERE id=%s", (attempt["id"],))
    assert not client.app.state.sessions


def test_retention_sweep_purges_expired_attempt_and_graph(client):
    _, share = published(client)
    attempt = consent(client, share)
    with socket(client, share) as ws:
        while ws.receive_json()["type"] != "response_end":
            pass
    query(
        client,
        "UPDATE attempts SET expires_at=now()-interval '1 second' WHERE id=%s RETURNING id",
        (attempt["id"],),
    )
    client.portal.call(client.app.state.worker.maintain_once)
    assert not query(client, "SELECT * FROM checkpoints WHERE thread_id=%s", (attempt["id"],))
    assert not query(client, "SELECT * FROM attempts WHERE id=%s", (attempt["id"],))
