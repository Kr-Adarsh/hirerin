"""Bounded production-adapter checks; synthetic text/audio, no interview starts."""

import asyncio
import json
import os
import time
import wave
from contextlib import aclosing
from pathlib import Path

import numpy as np
import soxr

from backend.config import Settings
from backend.controller import action_stream, live_context
from backend.db import Store
from backend.providers import Models, ProviderError
from backend.seed import example_plan
from backend.voice import Capture, SpeechOutput
from tests.voice_transport import QUESTIONS


async def main():
    if os.getenv("HIRERIN_LIVE") != "1":
        raise SystemExit("Set HIRERIN_LIVE=1 for bounded synthetic provider checks.")
    output = Path("tests/artifacts/voice-latency/production")
    output.mkdir(parents=True, exist_ok=False)
    report = {
        "maximum": {"tts": 4, "stt": 2, "model": 2},
        "attempts": {"tts": 0, "stt": 0, "model": 0},
        "checks": [],
    }
    settings = Settings()
    speech = SpeechOutput(settings)
    current = None

    def save():
        (output / "results.json").write_text(json.dumps(report, indent=2))

    def charge(kind):
        if report["attempts"][kind] >= report["maximum"][kind]:
            raise RuntimeError("probe_budget_exhausted")
        report["attempts"][kind] += 1
        save()

    async def metric(name, value):
        if name == "tts_reused_connection":
            charge("tts")
        current["metrics"].append({"name": name, "value": round(value, 2)})

    def check(name):
        row = {"name": name, "metrics": []}
        report["checks"].append(row)
        save()
        return row

    def clip(name, pcm):
        with wave.open(str(output / name), "wb") as audio:
            audio.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
            audio.writeframes(pcm)

    store = None
    models = None
    try:
        current = check("tts-cold")
        async with speech.connection(metric) as channel:
            for index in range(2):
                if index:
                    current = check("tts-reuse")
                pcm = b"".join([p async for p in channel.stream(QUESTIONS[0], metric)])
                current["audio_seconds"] = round(len(pcm) / 48000, 3)
                current["passed"] = bool(pcm)
                clip(f"tts-{index + 1}.wav", pcm)
                if index == 0:
                    microphone = (
                        soxr.resample(np.frombuffer(pcm, dtype="<i2"), 24000, 16000).astype("<i2").tobytes()
                    )
                save()
        current = check("tts-cancellation")
        async with speech.connection(metric) as channel:
            async with aclosing(channel.stream(QUESTIONS[0], metric)) as stream:
                assert await anext(stream)
        current["passed"] = channel.ws is None and speech.slots._value == settings.tts_streams
        current = check("tts-after-cancellation")
        async with speech.connection(metric) as channel:
            pcm = b"".join([p async for p in channel.stream(QUESTIONS[0], metric)])
            current["passed"] = bool(pcm)
            clip("tts-after-cancel.wav", pcm)
        report["tts_permits_released"] = speech.slots._value == settings.tts_streams
        save()

        for index in range(2):
            current = check(f"stt-isolated-{index + 1}")
            charge("stt")
            capture = Capture(settings.gnani_key, metric)
            started = time.monotonic()
            try:
                frames = [
                    microphone[i : i + 1024].ljust(1024, b"\0") for i in range(0, len(microphone), 1024)
                ]
                frames.extend([bytes(1024)] * 35)
                for frame_index, frame in enumerate(frames):
                    # Match the four-frame onset preroll, then normal capture cadence.
                    if frame_index >= 4:
                        await asyncio.sleep(0.032)
                    capture.feed(frame)
                endpoint = time.monotonic()
                text, metadata = await asyncio.wait_for(capture.finish(), 12)
                current.update(
                    {
                        "passed": bool(text) and not metadata.get("uncertain"),
                        "synthetic_transcript": text,
                        "endpoint_to_result_ms": round((time.monotonic() - endpoint) * 1000, 2),
                        "total_ms": round((time.monotonic() - started) * 1000, 2),
                    }
                )
            finally:
                await capture.close()
            save()

        store = Store(settings)
        await store.open()
        models = Models(settings, store)
        await models.admit()
        plan = example_plan()
        state = {
            "objective_id": "reliable-writes",
            "covered_questions": ["checkout-retry"],
            "remaining_seconds": 180,
            "permitted_actions": ["probe", "clarify", "move_on", "wait", "finish"],
        }
        for name, text in (
            (
                "complete",
                "I would use a unique database order key and a stable idempotency key with the provider.",
            ),
            (
                "continued",
                "I would retry only the status lookup, never the charge. I would reconcile the result before changing the order.",
            ),
        ):
            current = check(f"model-{name}")
            charge("model")
            turns = [
                {
                    "id": "question",
                    "speaker": "interviewer",
                    "text": QUESTIONS[1],
                    "heard_text": QUESTIONS[1],
                    "delivery": "delivered",
                    "metadata": {},
                },
                {
                    "id": "answer",
                    "speaker": "candidate",
                    "text": text,
                    "delivery": "committed",
                    "metadata": {},
                },
            ]
            messages = live_context({"plan": plan.model_dump()}, turns, state)
            started = time.monotonic()
            async with asyncio.timeout(15):
                events = [
                    event async for event in action_stream(models, messages, state, plan, metric=metric)
                ]
            current.update(
                {
                    "passed": bool(events),
                    "elapsed_ms": round((time.monotonic() - started) * 1000, 2),
                    "action": events[0][1].model_dump(),
                    "spoken": [v for k, v in events if k == "phrase"],
                }
            )
            save()
    except ProviderError as exc:
        report["error_code"] = exc.code
    except Exception as exc:
        report["error_type"] = type(exc).__name__
    finally:
        if models:
            await models.close()
        if store:
            await store.pool.close()
        # Per-frame STT queue samples are useful as a range, not hundreds of rows.
        for row in report["checks"]:
            ages = [m["value"] for m in row["metrics"] if m["name"] == "audio_queue_age_ms"]
            if ages:
                row["audio_queue_age_ms"] = {"min": min(ages), "max": max(ages), "n": len(ages)}
                row["metrics"] = [m for m in row["metrics"] if m["name"] != "audio_queue_age_ms"]
        save()
    print(json.dumps(report, indent=2))
    if len(report["checks"]) != 8 or not all(row.get("passed") for row in report["checks"]):
        raise SystemExit("At least one bounded provider check was incomplete; no automatic retry.")


if __name__ == "__main__":
    asyncio.run(main())
