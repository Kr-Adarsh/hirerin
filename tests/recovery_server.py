"""Local real-transport recovery fixture; no speech/model services or real candidate data."""

import asyncio
import json
import os

import backend.session
from backend.app import create_app
from backend.config import Settings
from tests.conftest import FakeModels, SilentVAD


class BrowserInput:
    def __init__(self, settings, on_speech, on_result, on_error, metric, **kwargs):
        self.on_speech, self.on_result = on_speech, on_result
        self.vad = SilentVAD()

    async def feed(self, pcm):
        # Normal browser PCM stays untranscribed. The journey injects a synthetic
        # recognition result over the real socket to exercise durable commitment.
        if pcm.startswith(b'{"text":'):
            value = json.loads(pcm)
            await self.on_speech()
            if not value.get("pending"):
                await self.on_result(value["text"], {"source": "synthetic-browser"}, value["request_id"])

    async def close(self):
        pass

    async def finish_pending(self):
        pass


class BrowserSpeech:
    sample_rate = 24000

    def __init__(self, settings):
        pass

    async def stream(self, text, metric):
        await metric("tts_first_audio_ms", 10)
        for _ in range(20):
            await asyncio.sleep(0.01)
            yield bytes(4800 * 2)

    async def close(self):
        pass


database = os.environ["HIRERIN_RECOVERY_DATABASE_URL"]
if not database.rsplit("/", 1)[-1].startswith("hirerin_test_recovery_"):
    raise RuntimeError("Use a dedicated synthetic recovery database.")
backend.session.SpeechInput = BrowserInput
app = create_app(
    Settings(
        database_url=database,
        public_origin="http://localhost:3001",
        jwt_secret="synthetic-recovery-only-secret-with-at-least-32-characters",
        cookie_secure=False,
        local_login=False,
        google_client_id="",
        google_client_secret="",
        analyst_enabled=False,
        thinking_seconds=60,
        silence_grace_seconds=30,
        audio_stale_seconds=5,
        gnani_key="",
        groq_key="",
        gemini_key="",
    ),
    FakeModels,
    BrowserSpeech,
    run_workers=False,
)
