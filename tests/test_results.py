import json

from conftest import answer, consent, csrf, heard, published, query
from test_reliability import socket


def test_results_are_owned_searchable_metadata_with_frozen_roles(client):
    interview, share = published(client)
    assert client.get(f"/api/candidate/{share}").json()["consent_version"] == "2026-12-v2"
    assert (
        client.post(
            f"/api/candidate/{share}/consent",
            json={"accepted": True, "disclosure_version": "2026-12-v1", "display_name": "Alex"},
            headers=csrf(client),
        ).status_code
        == 422
    )
    first = client.post(
        f"/api/candidate/{share}/consent",
        json={"accepted": True, "disclosure_version": "2026-12-v2", "display_name": "  Alex   Morgan "},
        headers=csrf(client),
    ).json()
    query(
        client,
        "UPDATE attempts SET status='completed',ended_at=now(),report='{}',reviewer_decision=%s::jsonb WHERE id=%s RETURNING id",
        (json.dumps({"outcome": "advance"}), first["id"]),
    )
    draft = interview["draft"]
    draft["role"] = "Data Engineer"
    client.put(f"/api/interviews/{interview['id']}", json=draft, headers=csrf(client))
    rows = client.get("/api/results?q=alex&status=ready&role=Backend%20Engineer").json()["items"]
    assert len(rows) == 1 and rows[0]["candidate_name"] == "Alex Morgan"
    assert rows[0]["role"] == "Backend Engineer" and rows[0]["decision"] == "advance"
    assert not set(rows[0]) & {
        "report",
        "turns",
        "consent",
        "resume_hash",
        "ip_hash",
        "owner_id",
        "diagnostics",
    }
    assert client.get("/api/results?role=Data%20Engineer").json()["items"] == []
    assert client.get("/api/results?q=%25").json()["items"] == []
    assert client.get("/api/results?status=invalid").status_code == 422
    assert client.get("/api/interviews").json()[0]["completed_count"] == 1
    query(
        client,
        "INSERT INTO recruiters(id,google_sub,email,name) VALUES('other','other','other@example.test','Other') RETURNING id",
    )
    query(client, "UPDATE interviews SET recruiter_id='other' WHERE id=%s RETURNING id", (interview["id"],))
    assert client.get("/api/results").json()["items"] == []
    assert client.get(f"/api/attempts/{first['id']}").status_code == 404
    client.cookies.delete("hirerin_session")
    assert client.get("/api/results").status_code == 401


def test_results_pagination_expiry_and_missing_names(client):
    _, share = published(client)
    first = consent(client, share)
    from backend.app import cookie_name

    client.cookies.delete(cookie_name(share))
    second = consent(client, share)
    page = client.get("/api/results?limit=1").json()
    assert page["has_more"] and page["items"][0]["id"] == second["id"]
    assert page["items"][0]["candidate_name"] is None and page["items"][0]["status"] == "not_started"
    page2 = client.get("/api/results?limit=1&offset=1").json()
    assert not page2["has_more"] and page2["items"][0]["id"] == first["id"]
    query(
        client,
        "UPDATE attempts SET expires_at=now()-interval '1 second' WHERE id=%s RETURNING id",
        (first["id"],),
    )
    assert len(client.get("/api/results").json()["items"]) == 1


def test_display_name_is_self_reported_and_never_enters_model_context(client):
    _, share = published(client)
    name = "IdentityOnlyMarkerQZ9"
    attempt = client.post(
        f"/api/candidate/{share}/consent",
        json={"accepted": True, "disclosure_version": "2026-12-v2", "display_name": name},
        headers=csrf(client),
    ).json()
    with socket(client, share) as ws:
        heard(ws)
        answer(ws, "A unique database key.", "answer")
        heard(ws)
        ws.send_json({"type": "end"})
        while ws.receive_json()["type"] != "completed":
            pass
    assert name not in json.dumps(client.app.state.models.calls)
    assert client.get(f"/api/attempts/{attempt['id']}").json()["candidate_name"] == name
    assert client.delete(f"/api/attempts/{attempt['id']}", headers=csrf(client)).status_code == 200
    assert client.get("/api/results").json()["items"] == []
