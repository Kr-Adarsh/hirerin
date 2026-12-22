import asyncio
import json
import os

import psycopg
import pytest
from fastapi.testclient import TestClient

from backend.app import create_app
from backend.config import Settings
from backend.models import CompletionAudit, Evaluation, EvidenceAudit

TEST_DATABASE = os.getenv(
    "TEST_DATABASE_URL", "postgresql://hirerin:local-test-only@127.0.0.1:55432/hirerin_test"
)


class SilentVAD:
    def probability(self, pcm):
        return 0


class TextInput:
    def __init__(self, settings, on_speech, on_result, on_error, metric, **kwargs):
        self.on_speech, self.on_result = on_speech, on_result
        self.vad = SilentVAD()

    async def feed(self, pcm):
        value = json.loads(pcm)
        await self.on_speech()
        await self.on_result(value["text"], {"source": "fixture"}, value.get("request_id"))

    async def close(self):
        pass

    async def finish_pending(self):
        pass


class FakeModels:
    def __init__(self, settings, store):
        self.ready = True
        self.pools = {"groq:fixture": object()}
        self.calls = []

    async def admit(self):
        pass

    async def close(self):
        pass

    async def stream(self, messages, provider="groq", metric=None):
        self.calls.append(messages)
        context = json.loads(messages[-1]["content"])
        latest = next(
            t["text"] for t in reversed(context["recent_transcript"]) if t["speaker"] == "candidate"
        )
        await asyncio.sleep(0.04)
        yield (
            json.dumps(
                {
                    "action": "probe",
                    "answer_decision": "probe",
                    "unresolved_aspect": "A concrete failure case in the stated approach",
                    "decision_reason": "The saved answer leaves a failure case unexplored.",
                    "objective_id": "reliable-writes",
                    "required_question_id": None,
                    "covered_question_ids": [],
                }
            )
            + "\n"
        )
        if "reconciliation" in latest:
            yield "What trade-off would you make between retry latency and operational complexity?"
        elif "unique" in latest:
            yield "The provider charged the card, but your server crashed before saving the result. What would you do on retry?"
        else:
            yield "Suppose two requests both finish that check before either writes. What happens?"

    async def structured(self, messages, schema, **kwargs):
        if schema is CompletionAudit:
            payload = json.loads(messages[1]["content"])
            target = payload["targets"][0]
            return CompletionAudit(
                decision="continue",
                competency_id=target["competency_id"],
                anchor=target["anchor"],
                question="How would you test a failure case for the specific approach you described?",
                reason="A relevant practical condition remains unexplored in this synthetic interview.",
            )
        if schema is EvidenceAudit:
            return EvidenceAudit(unsupported=[])
        payload = json.loads(messages[1]["content"])
        candidate = next(t for t in reversed(payload["transcript"]) if t["speaker"] == "candidate")
        return Evaluation(
            summary="The candidate described a database-level uniqueness guarantee.",
            strengths=["Discussed unique writes."],
            gaps=["External provider recovery remains untested."],
            assessments=[
                {
                    "competency_id": "reliable-writes",
                    "rating": "meets",
                    "coverage": "partial",
                    "summary": "Discussed a database uniqueness guarantee.",
                    "evidence": [
                        {
                            "turn_id": candidate["id"],
                            "quote": candidate["text"],
                            "supports": "Candidate's stated approach.",
                        }
                    ],
                    "next_question": "How would you reconcile an uncertain provider result?",
                }
            ],
        )


class FakeSpeech:
    def __init__(self, settings):
        self.active = self.peak = 0

    async def stream(self, text, metric):
        self.active += 1
        self.peak = max(self.peak, self.active)
        try:
            await asyncio.sleep(0.03)
            await metric("tts_first_audio_ms", 30)
            yield b"\0\0" * 160
        finally:
            self.active -= 1


@pytest.fixture
def client(monkeypatch):
    if not TEST_DATABASE.rsplit("/", 1)[-1].startswith("hirerin_test"):
        raise RuntimeError("Tests may reset only a dedicated hirerin_test database.")
    with psycopg.connect(TEST_DATABASE, autocommit=True) as conn:
        conn.execute("DROP SCHEMA public CASCADE")
        conn.execute("CREATE SCHEMA public")
    monkeypatch.setattr("backend.session.SpeechInput", TextInput)
    settings = Settings(
        database_url=TEST_DATABASE,
        jwt_secret="offline-test-secret-with-at-least-32-characters",
        public_origin="http://localhost:3000",
        cookie_secure=False,
        local_login=True,
        analyst_enabled=False,
    )
    app = create_app(settings, FakeModels, FakeSpeech, run_workers=False)
    with TestClient(
        app, base_url="http://localhost:3000", headers={"origin": settings.public_origin}
    ) as connection:
        connection.get("/api/health")
        yield connection


def csrf(client):
    return {"x-csrf-token": client.cookies.get("hirerin_csrf")}


def login(client):
    response = client.post("/api/auth/development", headers=csrf(client))
    assert response.status_code == 200, response.text


def published(client):
    login(client)
    plan = client.get("/api/seed").json()
    response = client.post("/api/interviews", json=plan, headers=csrf(client))
    assert response.status_code == 200, response.text
    interview = response.json()
    response = client.post(f"/api/interviews/{interview['id']}/publish", json={}, headers=csrf(client))
    assert response.status_code == 200, response.text
    return interview, response.json()["share_token"]


def consent(client, share):
    response = client.post(
        f"/api/candidate/{share}/consent",
        json={"accepted": True, "disclosure_version": "2026-12-v1"},
        headers=csrf(client),
    )
    assert response.status_code == 200, response.text
    return response.json()


def heard(ws, *, begin=True):
    seen = []
    begun = False
    welcome_gen = None
    while True:
        event = ws.receive_json()
        if event["type"] in {"error", "response_delay"}:
            raise AssertionError(event)
        if welcome_gen is not None and event.get("generation") == welcome_gen:
            continue
        seen.append(event)
        if event["type"] == "phrase_end":
            ws.send_json(
                {"type": "played", "generation": event["generation"], "phrase_id": event["phrase_id"]}
            )
        if event["type"] == "response_end":
            ws.send_json(
                {"type": "delivered", "generation": event["generation"], "turn_id": event["turn_id"]}
            )
            if (
                begin
                and not begun
                and any(e.get("type") == "phrase" and e.get("phase") == "welcome" for e in seen)
            ):
                ws.send_json({"type": "begin"})
                begun = True
                welcome_gen = event["generation"]
                seen = [e for e in seen if e["type"] in {"ready", "clock"}]
                continue
            return seen


def answer(ws, text, request_id):
    ws.send_bytes(json.dumps({"text": text, "request_id": request_id}).encode())


def query(client, sql, parameters=()):
    with psycopg.connect(TEST_DATABASE, autocommit=True, row_factory=psycopg.rows.dict_row) as conn:
        return conn.execute(sql, parameters).fetchall()
