import copy

from conftest import answer, consent, csrf, heard, login, query
from psycopg.types.json import Jsonb
from test_reliability import socket

from backend.models import NumericEvaluation
from backend.seed import example_plan


def test_numeric_report_worker_results_and_legacy_snapshot_stay_separate(client, monkeypatch):
    login(client)
    legacy = client.post("/api/interviews", json=example_plan().model_dump(), headers=csrf(client)).json()
    share = client.post(f"/api/interviews/{legacy['id']}/publish", json={}, headers=csrf(client)).json()[
        "share_token"
    ]
    old = consent(client, share)
    historical = {
        "summary": "Historical legacy finding.",
        "strengths": [],
        "gaps": [],
        "assessments": [
            {
                "competency_id": "reliable-writes",
                "rating": "meets",
                "coverage": "covered",
                "summary": "Historical finding.",
                "evidence": [],
                "next_question": "",
            }
        ],
        "qualifications": [],
        "needs_review": [],
    }
    query(
        client,
        "UPDATE attempts SET report=%s,status='completed' WHERE id=%s RETURNING id",
        (Jsonb(historical), old["id"]),
    )
    frozen = copy.deepcopy(client.get(f"/api/attempts/{old['id']}").json()["report"])
    plan = client.get("/api/seed?version=2").json()
    draft = client.post("/api/interviews", json=plan, headers=csrf(client)).json()
    share = client.post(f"/api/interviews/{draft['id']}/publish", json={}, headers=csrf(client)).json()[
        "share_token"
    ]
    current = consent(client, share)
    with socket(client, share) as ws:
        heard(ws)
        answer(ws, "I would enforce a durable unique key before processing.", "numeric-answer")
        heard(ws)
        ws.send_json({"type": "end"})
        while ws.receive_json()["type"] != "completed":
            pass
    candidate = query(
        client, "SELECT id FROM turns WHERE attempt_id=%s AND speaker='candidate'", (current["id"],)
    )[0]["id"]

    async def model(messages, schema, **kwargs):
        from backend.models import SpanAudit, SpanEvaluation
        from tests.evaluation_fixtures import accepted_span_audit, span_eval_from_report

        if schema is SpanAudit:
            return accepted_span_audit(messages)
        assert schema is SpanEvaluation
        return span_eval_from_report(
            NumericEvaluation(
                summary="Local uniqueness demonstrated; recovery remains unresolved.",
                assessments=[
                    dict(
                        competency_id="reliable-writes",
                        status="assessed",
                        rating=2,
                        summary="Demonstrates a local safeguard.",
                        evidence=[
                            dict(
                                turn_id=candidate,
                                quote="a durable unique key",
                                supports="A stated local constraint.",
                            )
                        ],
                        next_question="How would you recover an unknown provider outcome?",
                    )
                ],
            ),
            messages,
        )

    monkeypatch.setattr(client.app.state.models, "structured", model)
    assert client.portal.call(client.app.state.worker.run_once)
    result = client.get(f"/api/attempts/{current['id']}").json()
    assert result["report"]["scoring"]["final_score"] == 50 and result["report"]["scoring"]["coverage"] == 100
    assert result["report"]["assessments"][0]["evidence"][0]["turn_id"] == candidate
    rows = client.get("/api/results").json()["items"]
    assert next(r for r in rows if r["id"] == current["id"])["scoring"]["final_score"] == 50
    assert next(r for r in rows if r["id"] == old["id"])["scoring"] is None
    assert client.get(f"/api/attempts/{old['id']}").json()["report"] == frozen
