from conftest import consent, csrf, login, published, query


def test_fresh_draft_is_empty_and_cannot_be_published(client):
    login(client)
    draft = client.post("/api/interviews", headers=csrf(client)).json()
    assert draft["draft"]["role"] == "Untitled interview"
    assert draft["draft"]["competencies"] == [] and draft["draft"]["questions"] == []
    assert draft["draft"]["rubric_version"] == 2
    assert client.get(f"/api/interviews/{draft['id']}").json()["published_version"] is None
    assert (
        client.post(f"/api/interviews/{draft['id']}/publish", json={}, headers=csrf(client)).status_code
        == 422
    )


def test_stale_save_and_publish_cannot_change_reviewed_revision(client):
    login(client)
    plan = client.get("/api/seed?version=2").json()
    draft = client.post("/api/interviews", json=plan, headers=csrf(client)).json()
    path = f"/api/interviews/{draft['id']}"
    plan["role"] = "Reviewed role"
    saved = client.put(path, json=plan, headers={**csrf(client), "if-match": "0"})
    assert saved.status_code == 200 and saved.json()["draft_revision"] == 1
    plan["role"] = "Stale unsaved role"
    assert client.put(path, json=plan, headers={**csrf(client), "if-match": "0"}).status_code == 409
    assert client.post(path + "/publish", json={"revision": 0}, headers=csrf(client)).status_code == 409
    first = client.post(path + "/publish", json={"revision": 1}, headers=csrf(client)).json()
    second = client.post(path + "/publish", json={"revision": 1}, headers=csrf(client)).json()
    assert first == second
    detail = client.get(path).json()
    assert detail["published_version"] == 1 and detail["published_plan"]["role"] == "Reviewed role"
    frozen = query(client, "SELECT plan FROM plan_versions WHERE interview_id=%s", (draft["id"],))
    assert len(frozen) == 1 and frozen[0]["plan"]["role"] == "Reviewed role"
    assert client.put(path, json=plan, headers={**csrf(client), "if-match": "1"}).status_code == 409


def test_time_infeasibility_cannot_be_overridden_on_publish(client):
    login(client)
    plan = client.get("/api/seed?version=2").json()
    plan["duration_seconds"] = 30
    draft = client.post("/api/interviews", json=plan, headers=csrf(client)).json()
    assert (
        client.post(
            f"/api/interviews/{draft['id']}/publish",
            json={"acknowledge_time_warning": True},
            headers=csrf(client),
        ).status_code
        == 422
    )


def test_duplicate_copies_only_frozen_settings_and_keeps_old_attempt_unchanged(client):
    interview, share = published(client)
    attempt = consent(client, share)
    before = client.get(f"/api/attempts/{attempt['id']}").json()
    copied = client.post(f"/api/interviews/{interview['id']}/duplicate", headers=csrf(client)).json()
    assert copied["id"] != interview["id"] and not copied["share_token"] and not copied["is_open"]
    assert copied["draft_revision"] == 0 and copied["draft"] == before["plan"]
    detail = client.get(f"/api/interviews/{copied['id']}").json()
    assert detail["attempts"] == [] and detail["versions"] == []
    assert client.get(f"/api/attempts/{attempt['id']}").json() == before


def test_other_recruiter_cannot_save_or_publish_or_duplicate(client):
    interview, _ = published(client)
    query(
        client,
        "INSERT INTO recruiters(id,google_sub,email,name) VALUES('other','other','other@example.test','Other') RETURNING id",
    )
    query(client, "UPDATE interviews SET recruiter_id='other' WHERE id=%s RETURNING id", (interview["id"],))
    for method, suffix, body in [
        ("PUT", "", interview["draft"]),
        ("POST", "/publish", {}),
        ("POST", "/duplicate", {}),
    ]:
        assert (
            client.request(
                method, f"/api/interviews/{interview['id']}" + suffix, json=body, headers=csrf(client)
            ).status_code
            == 404
        )
