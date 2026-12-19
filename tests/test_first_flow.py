import json

from conftest import answer, consent, csrf, heard, published, query

from backend.app import cookie_name

ORIGIN = {"origin": "http://localhost:3000"}


def test_first_interview_correction_evidence_and_diagnostics(client):
    interview, share = published(client)
    attempt = consent(client, share)
    with client.websocket_connect(f"ws://localhost:3000/api/candidate/{share}/voice", headers=ORIGIN) as ws:
        opening = heard(ws)
        assert any("checkout request" in e.get("text", "") for e in opening)
        answer(ws, "I'd check whether the order exists before charging.", "answer-one")
        events = heard(ws)
        assert any("both finish" in e.get("text", "") for e in events)
        answer(
            ws,
            "Right, that check alone isn't enough. I'd enforce a unique order key in the database.",
            "answer-two",
        )
        events = heard(ws)
        assert any("server crashed" in e.get("text", "") for e in events)
        ws.send_json({"type": "metric", "name": "interruption_to_silence_ms", "value": 8})
        ws.send_json({"type": "end"})
        while ws.receive_json()["type"] != "completed":
            pass
    report = client.get(f"/api/attempts/{attempt['id']}").json()
    assert report["status"] == "processing"
    assert len([t for t in report["turns"] if t["speaker"] == "candidate"]) == 2
    assert any(
        t["delivery"] == "delivered" and t["heard_text"]
        for t in report["turns"]
        if t["speaker"] == "interviewer"
    )
    assert any(
        d["name"] == "interruption_to_silence_ms" and d["kind"] == "client" for d in report["diagnostics"]
    )
    assert query(client, "SELECT * FROM evaluation_jobs WHERE attempt_id=%s", (attempt["id"],))


def test_two_simultaneous_sessions_are_private_and_adaptive(client):
    interview, share = published(client)
    first = consent(client, share)
    first_cookie = client.cookies.get(cookie_name(share))
    client.cookies.delete(cookie_name(share))
    second = consent(client, share)
    second_cookie = client.cookies.get(cookie_name(share))
    assert first["id"] != second["id"]
    with client.websocket_connect(
        f"/api/candidate/{share}/voice", headers={**ORIGIN, "cookie": f"{cookie_name(share)}={first_cookie}"}
    ) as a:
        with client.websocket_connect(
            f"/api/candidate/{share}/voice",
            headers={**ORIGIN, "cookie": f"{cookie_name(share)}={second_cookie}"},
        ) as b:
            heard(a)
            heard(b)
            answer(a, "ALPHA: I would check if the order exists.", "alpha")
            answer(b, "BETA: unique writes, provider idempotency and reconciliation.", "beta")
            response_a, response_b = heard(a), heard(b)
            assert any("both finish" in e.get("text", "") for e in response_a)
            assert any("trade-off" in e.get("text", "") for e in response_b)
            a.send_json({"type": "end"})
            b.send_json({"type": "end"})
            while a.receive_json()["type"] != "completed":
                pass
            while b.receive_json()["type"] != "completed":
                pass
    report_a = client.get(f"/api/attempts/{first['id']}").json()
    report_b = client.get(f"/api/attempts/{second['id']}").json()
    assert "BETA" not in json.dumps(report_a)
    assert "ALPHA" not in json.dumps(report_b)
    assert client.app.state.speech.peak >= 2


def test_second_tab_cannot_own_attempt_and_refresh_keeps_deadline(client):
    _, share = published(client)
    consent(client, share)
    with client.websocket_connect(f"ws://localhost:3000/api/candidate/{share}/voice", headers=ORIGIN) as a:
        initial = heard(a)
        deadline = next(e["deadline"] for e in initial if e["type"] == "ready")
        with client.websocket_connect(
            f"ws://localhost:3000/api/candidate/{share}/voice", headers=ORIGIN
        ) as b:
            event = b.receive_json()
            assert event["code"] == "connection_conflict"
    with client.websocket_connect(
        f"ws://localhost:3000/api/candidate/{share}/voice", headers=ORIGIN
    ) as resumed:
        events = heard(resumed)
        assert next(e["deadline"] for e in events if e["type"] == "ready") == deadline


def test_plan_versions_are_frozen_and_closing_link_preserves_resume(client):
    interview, share = published(client)
    first = consent(client, share)
    plan = interview["draft"]
    plan["role"] = "Database Engineer"
    assert (
        client.put(f"/api/interviews/{interview['id']}", json=plan, headers=csrf(client)).status_code == 409
    )
    copy = client.post(f"/api/interviews/{interview['id']}/duplicate", headers=csrf(client)).json()
    assert client.put(f"/api/interviews/{copy['id']}", json=plan, headers=csrf(client)).status_code == 200
    assert (
        client.post(
            f"/api/interviews/{copy['id']}/publish", json={"revision": 1}, headers=csrf(client)
        ).status_code
        == 200
    )
    report = client.get(f"/api/attempts/{first['id']}").json()
    assert report["plan"]["role"] == "Backend Engineer"
    assert client.get(f"/api/candidate/{share}").json()["role"] == "Backend Engineer"
    client.post(f"/api/interviews/{interview['id']}/close", headers=csrf(client))
    assert client.get(f"/api/candidate/{share}").json()["resume"]["id"] == first["id"]
    client.cookies.delete(cookie_name(share))
    assert (
        client.post(
            f"/api/candidate/{share}/consent",
            json={"accepted": True, "disclosure_version": "2026-12-v1"},
            headers=csrf(client),
        ).status_code
        == 409
    )


def test_consent_and_csrf_are_required_and_share_grants_no_report_access(client):
    _, share = published(client)
    response = client.post(
        f"/api/candidate/{share}/consent",
        json={"accepted": False, "disclosure_version": "2026-12-v1"},
        headers=csrf(client),
    )
    assert response.status_code == 422
    assert client.post("/api/interviews", json={}, headers={"x-csrf-token": "wrong"}).status_code == 403
    attempt = consent(client, share)
    client.cookies.delete("hirerin_session")
    assert client.get(f"/api/attempts/{attempt['id']}").status_code == 401
    assert "plan" not in client.get(f"/api/candidate/{share}").json()
