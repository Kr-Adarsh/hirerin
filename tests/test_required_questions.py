from conftest import answer, consent, csrf, heard, published
from test_reliability import socket


def test_required_questions_do_not_prevent_an_adaptive_probe_when_time_allows(client):
    interview, share = published(client)
    plan = interview["draft"]
    plan["questions"].append(
        {
            "id": "second-required",
            "text": "Describe a production incident you owned.",
            "verbatim": True,
            "expected_seconds": 60,
        }
    )
    editable = client.post("/api/interviews", json=plan, headers=csrf(client)).json()
    share = client.post(f"/api/interviews/{editable['id']}/publish", json={}, headers=csrf(client)).json()[
        "share_token"
    ]
    consent(client, share)
    with socket(client, share) as ws:
        heard(ws)
        answer(ws, "I would check whether the order exists.", "weak")
        events = heard(ws)
        assert any("both finish" in e.get("text", "") for e in events)
        assert not any("production incident" in e.get("text", "") for e in events)
        ws.send_json({"type": "end"})
        while ws.receive_json()["type"] != "completed":
            pass
