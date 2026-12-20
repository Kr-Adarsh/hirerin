"""Bounded synthetic TTS comparison. Saves synthetic audio only when explicitly enabled."""

import asyncio
import base64
import io
import json
import os
import time
import wave
from pathlib import Path

import httpx
import numpy as np
from websockets.asyncio.client import connect

from backend.config import Settings

TEXT = "If the original transaction was committed but its response was lost, how would you use the same request identifier to recover the result?"


def audio_config(rate, container):
    return dict(sample_rate=rate, num_channels=1, sample_width=2, encoding="linear_pcm", container=container)


def save(path, pcm, rate):
    with wave.open(str(path), "wb") as audio:
        audio.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        audio.writeframes(pcm)


def describe(pcm, rate):
    samples = np.frombuffer(pcm, dtype="<i2").astype(float) / 32768
    return {
        "seconds": round(len(samples) / rate, 3),
        "peak": round(float(abs(samples).max()), 3),
        "clipped_fraction": float(np.mean(abs(samples) >= 0.999)),
    }


async def synthesize(settings, text, rate, container="raw"):
    request = dict(
        text=text,
        voice=settings.gnani_voice,
        model="timbre-v3.0",
        language="en",
        speed=1.0,
        audio_config=audio_config(rate, container),
    )
    started, first, chunks = time.monotonic(), None, []
    async with connect(
        "wss://api.vachana.ai/api/v1/tts",
        additional_headers={"X-API-Key-ID": settings.gnani_key},
        open_timeout=5,
        close_timeout=1,
    ) as ws:
        await ws.send(json.dumps(request))
        while True:
            event = json.loads(await asyncio.wait_for(ws.recv(), 15))
            if event.get("type") == "error":
                raise RuntimeError("tts_provider_error")
            data = event.get("data", {})
            pcm = base64.b64decode(data.get("audio", ""), validate=True)
            if pcm:
                first = first or time.monotonic()
                chunks.append(pcm)
            if data.get("is_final"):
                break
    if not chunks:
        raise RuntimeError("empty_audio")
    return b"".join(chunks), round((first - started) * 1000, 1)


async def main():
    if os.getenv("HIRERIN_LIVE") != "1":
        raise SystemExit("Set HIRERIN_LIVE=1 to run bounded synthetic voice checks.")
    settings = Settings()
    output = Path("tests/artifacts/voice-quality")
    output.mkdir(parents=True, exist_ok=True)
    results = {"synthetic_text": TEXT, "cases": {}}
    try:
        async with httpx.AsyncClient(timeout=25) as client:
            response = await client.post(
                "https://api.vachana.ai/api/v1/tts/inference",
                headers={"X-API-Key-ID": settings.gnani_key},
                json=dict(
                    text=TEXT,
                    voice=settings.gnani_voice,
                    model="timbre-v3.0",
                    language="en",
                    speed=1.0,
                    audio_config=audio_config(16000, "wav"),
                ),
            )
            if response.status_code != 200:
                raise RuntimeError(f"tts_rest_http_{response.status_code}")
            with wave.open(io.BytesIO(response.content)) as audio:
                rate = audio.getframerate()
                assert (rate, audio.getnchannels(), audio.getsampwidth()) == (16000, 1, 2)
                pcm = audio.readframes(audio.getnframes())
            save(output / "rest-single-16000.wav", pcm, rate)
            results["cases"]["rest-single-16000"] = describe(pcm, rate)
        for label, rate, phrases in [
            ("ws-fragmented-16000", 16000, [TEXT[:75], TEXT[75:]]),
            ("ws-single-16000", 16000, [TEXT]),
            ("ws-single-24000", 24000, [TEXT]),
        ]:
            blocks, starts = [], []
            for phrase in phrases:
                pcm, onset = await synthesize(settings, phrase, rate)
                blocks.append(pcm)
                starts.append(onset)
            pcm = b"".join(blocks)
            save(output / f"{label}.wav", pcm, rate)
            results["cases"][label] = {
                **describe(pcm, rate),
                "requests": len(phrases),
                "onsets_ms": starts,
                "between_request_wait_ms": sum(starts[1:]),
            }
    except Exception as exc:
        results["error_type"] = type(exc).__name__
        print("Synthetic TTS check failed; inspect safe metadata artifact.")
        raise SystemExit(1) from None
    finally:
        (output / "comparison.json").write_text(json.dumps(results, indent=2))
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
