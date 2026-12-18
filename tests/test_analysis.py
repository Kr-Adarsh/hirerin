import asyncio
import json

from conftest import answer, consent, heard, published, query
from test_reliability import socket

from backend.models import AnalysisResult


def test_late_analysis_retains_evidence_without_replaying_its_probe(client, monkeypatch):
    _, share = published(client)
    attempt = consent(client, share)
    gate = asyncio.Event()

    async def analyst(messages, schema, **kwargs):
        source = json.loads(messages[1]["content"])["input"]
        await gate.wait()
        return AnalysisResult(
            attempt_id=source["attempt_id"],
            plan_version_id=source["plan_version_id"],
            source_turn_id=source["source_turn_id"],
            revision=source["revision"],
            evidence=[
                {
                    "turn_id": source["source_turn_id"],
                    "quote": "a unique key",
                    "supports": "Candidate proposed uniqueness.",
                }
            ],
            suggested_probe="OBSOLETE PROBE MUST NOT BE SPOKEN",
        )

    monkeypatch.setattr(client.app.state.models, "structured", analyst)
    with socket(client, share) as ws:
        heard(ws)
        answer(ws, "I would use a unique key.", "one")
        heard(ws)
        source = query(
            client, "SELECT * FROM turns WHERE attempt_id=%s AND request_id='one'", (attempt["id"],)
        )[0]
        session = client.app.state.sessions[attempt["id"]]
        future = client.portal.start_task_soon(session.analyze, source)
        answer(ws, "I would use a unique provider key too.", "two")
        heard(ws)
        client.portal.call(gate.set)
        future.result(timeout=3)
        answer(ws, "I would include reconciliation.", "three")
        events = heard(ws)
        context = json.loads(client.app.state.models.calls[-1][1]["content"])
        assert context["advisory_analysis"]["suggested_probe"] is None
        assert context["advisory_analysis"]["evidence"][0]["turn_id"] == source["id"]
        assert all("OBSOLETE PROBE" not in e.get("text", "") for e in events)
        ws.send_json({"type": "end"})
        while ws.receive_json()["type"] != "completed":
            pass
    assert len(query(client, "SELECT * FROM analysis_results WHERE attempt_id=%s", (attempt["id"],))) == 1
