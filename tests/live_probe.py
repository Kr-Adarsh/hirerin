"""Opt-in synthetic provider probe. Never captures a microphone or prints credentials."""

import asyncio
import json
import os
import time
from pathlib import Path

from backend.config import Settings
from backend.db import Store
from backend.models import EvidenceAudit
from backend.providers import Models, ProviderError
from backend.voice import Capture, SpeechOutput


async def main():
    if os.getenv("HIRERIN_LIVE") != "1":
        raise SystemExit("Set HIRERIN_LIVE=1 to run this bounded synthetic provider probe.")
    settings = Settings()
    settings.validate()
    store = Store(settings)
    await store.open()
    models, speech = Models(settings, store), SpeechOutput(settings)
    speech.sample_rate = 16000  # This probe feeds synthesis directly into STT.
    results = {"type": "live-provider-synthetic-audio", "microphone": False, "checks": [], "metrics": []}

    async def metric(name, value):
        results["metrics"].append({"name": name, "value": round(value, 2)})

    async def check(name, operation):
        started = time.monotonic()
        try:
            value = await asyncio.wait_for(operation(), 35)
            results["checks"].append(
                {
                    "name": name,
                    "passed": True,
                    "elapsed_ms": round((time.monotonic() - started) * 1000, 2),
                    "result": value,
                }
            )
        except ProviderError as exc:
            results["checks"].append({"name": name, "passed": False, "code": exc.code})
        except Exception as exc:
            results["checks"].append({"name": name, "passed": False, "code": type(exc).__name__})

    async def groq():
        chunks = []
        async for chunk in models.stream(
            [
                {
                    "role": "system",
                    "content": "Ask one concise technical interview question about retry safety. No analysis or markdown.",
                },
                {"role": "user", "content": "Backend engineer, mid-level. Ask one question."},
            ]
        ):
            chunks.append(chunk)
        text = "".join(chunks)
        if not text.strip():
            raise ProviderError("empty_groq")
        return {"text": text}

    async def gemini():
        result = await models.structured(
            [
                {
                    "role": "system",
                    "content": "Return unsupported claims. The statement 'a database unique key guarantees the external provider cannot charge twice' is unsupported.",
                },
                {"role": "user", "content": "Audit that statement."},
            ],
            EvidenceAudit,
        )
        if not result.unsupported:
            raise ProviderError("semantic_counterexample_failed")
        return {"unsupported_claims": len(result.unsupported)}

    async def voice():
        phrase = "I would use a unique order key in the database, and an idempotency key with the payment provider."
        capture = Capture(settings.gnani_key, metric)
        tail = bytearray()
        audio_bytes = 0
        try:
            async for pcm in speech.stream(phrase, metric):
                tail.extend(pcm)
                audio_bytes += len(pcm)
                while len(tail) >= 1024:
                    capture.feed(bytes(tail[:1024]))
                    del tail[:1024]
                    await asyncio.sleep(0.032)
            if tail:
                capture.feed(bytes(tail).ljust(1024, b"\0"))
            for _ in range(35):
                capture.feed(bytes(1024))
                await asyncio.sleep(0.032)
            transcript, metadata = await capture.finish()
            return {
                "synthetic_phrase": phrase,
                "transcript": transcript,
                "metadata": metadata,
                "audio_seconds": round(audio_bytes / 32000, 2),
            }
        finally:
            await capture.close()

    try:
        selected = os.getenv("PROBE_CHECKS", "groq,gemini,voice").split(",")
        if "groq" in selected:
            await check("groq_stream", groq)
        if "gemini" in selected:
            await check("gemini_structured_semantic_audit", gemini)
        if "voice" in selected:
            await check("gnani_tts_to_streaming_stt", voice)
    finally:
        await models.close()
        await store.pool.close()
    destination = Path("tests/artifacts/live-provider-probe.json")
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(results, indent=2))
    print(
        json.dumps(
            {
                "type": results["type"],
                "checks": results["checks"],
                "metrics_summary": {
                    name: {
                        "samples": len([m for m in results["metrics"] if m["name"] == name]),
                        "max_ms": max(m["value"] for m in results["metrics"] if m["name"] == name),
                    }
                    for name in {m["name"] for m in results["metrics"]}
                },
                "path": str(destination),
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    asyncio.run(main())
