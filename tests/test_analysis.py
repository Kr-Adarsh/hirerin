import asyncio
import json
from dataclasses import replace

import pytest
from conftest import answer, consent, heard, published, query
from test_reliability import socket

from backend.models import AnalysisResult


@pytest.mark.parametrize("enabled", [False, True])
def test_late_analysis_is_ignored_when_disabled_and_only_historical_evidence_is_retained_when_enabled(
    client, monkeypatch, enabled
):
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
            open_questions=["OBSOLETE OPEN QUESTION"],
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
        analyze = session.analyze

        async def no_automatic_analysis(turn):
            pass

        # Control completion explicitly so the test isolates delayed advice.
        monkeypatch.setattr(session, "analyze", no_automatic_analysis)
        session.settings = replace(session.settings, analyst_enabled=enabled)
        future = client.portal.start_task_soon(analyze, source)
        answer(ws, "I would use a unique provider key too.", "two")
        heard(ws)
        client.portal.call(gate.set)
        future.result(timeout=3)
        answer(ws, "I would include reconciliation.", "three")
        events = heard(ws)
        context = json.loads(client.app.state.models.calls[-1][1]["content"])
        if enabled:
            assert context["advisory_analysis"]["suggested_probe"] is None
            assert context["advisory_analysis"]["open_questions"] == []
            assert context["advisory_analysis"]["historical"] is True
            assert context["advisory_analysis"]["evidence"][0]["turn_id"] == source["id"]
        else:
            assert "advisory_analysis" not in context
        assert all("OBSOLETE PROBE" not in e.get("text", "") for e in events)
        ws.send_json({"type": "end"})
        while ws.receive_json()["type"] != "completed":
            pass
    assert len(query(client, "SELECT * FROM analysis_results WHERE attempt_id=%s", (attempt["id"],))) == 1


def test_analyst_receives_uncertainty_and_cannot_store_it_as_confirmed_evidence(client, monkeypatch):
    _, share = published(client)
    attempt = consent(client, share)

    async def analyst(messages, schema, **kwargs):
        source = json.loads(messages[1]["content"])["input"]
        candidate = next(t for t in source["transcript"] if t["speaker"] == "candidate")
        assert candidate["uncertain"] is True
        return AnalysisResult(
            attempt_id=source["attempt_id"],
            plan_version_id=source["plan_version_id"],
            source_turn_id=source["source_turn_id"],
            revision=source["revision"],
            evidence=[{"turn_id": candidate["id"], "quote": "a unique key", "supports": "Unconfirmed claim"}],
        )

    monkeypatch.setattr(client.app.state.models, "structured", analyst)
    with socket(client, share) as ws:
        heard(ws)
        answer(ws, "I would use a unique key.", "uncertain-one")
        heard(ws)
        source = query(
            client,
            """UPDATE turns SET metadata=metadata||'{"uncertain":true}' WHERE attempt_id=%s
            AND request_id='uncertain-one' RETURNING *""",
            (attempt["id"],),
        )[0]
        session = client.app.state.sessions[attempt["id"]]
        client.portal.call(session.analyze, source)
        assert query(client, "SELECT * FROM analysis_results WHERE attempt_id=%s", (attempt["id"],)) == []
        ws.send_json({"type": "end"})
        while ws.receive_json()["type"] != "completed":
            pass
