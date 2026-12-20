"""Opt-in six-request comparison of fresh and reused Gnani TTS connections."""

import asyncio
import base64
import json
import os
import time
import wave
from pathlib import Path

from websockets.asyncio.client import connect

from backend.config import Settings

QUESTIONS = (
    "If both requests arrive together, how would you make sure only one charge goes through?",
    "The provider charged the card, but your server crashed before saving the result. What would you do on retry?",
    "If a batch runs at nine p.m. and retries collide, how would you recover the original result?",
)


async def request_audio(ws, request):
    started, first, chunks, size, active = time.monotonic(), None, [], 0, False
    async with asyncio.timeout(30):
        await ws.send(json.dumps(request))
        while True:
            event = json.loads(await asyncio.wait_for(ws.recv(), 12))
            if event.get("type") == "error":
                raise RuntimeError("tts_provider_error")
            data = event.get("data", {})
            if event.get("type") == "start":
                active = True
            pcm = base64.b64decode(data.get("audio", ""), validate=True)
            if len(pcm) % 2:
                raise RuntimeError("tts_invalid_pcm")
            if pcm:
                active = True
                if first is None:
                    first = time.monotonic()
                size += len(pcm)
                if size > 4 * 1024 * 1024:
                    raise RuntimeError("tts_audio_limit")
                chunks.append(pcm)
            if event.get("type") == "complete" and active:
                break
    if first is None:
        raise RuntimeError("tts_empty_audio")
    return b"".join(chunks), {
        "request_to_first_pcm_ms": round((first - started) * 1000, 2),
        "request_to_complete_ms": round((time.monotonic() - started) * 1000, 2),
    }


async def main():
    if os.getenv("HIRERIN_LIVE") != "1":
        raise SystemExit("Set HIRERIN_LIVE=1 for this bounded synthetic transport comparison.")
    output = Path("tests/artifacts/voice-latency/transport")
    output.mkdir(parents=True, exist_ok=False)
    settings = Settings()
    result = {"synthesis_attempts": 0, "maximum": 6, "connections": 0, "cases": []}
    warm = None

    async def open_socket():
        result["connections"] += 1
        return await connect(
            "wss://api.vachana.ai/api/v1/tts",
            additional_headers={"X-API-Key-ID": settings.gnani_key},
            open_timeout=5,
            close_timeout=1,
            max_size=4 * 1024 * 1024,
        )

    try:
        for index, text in enumerate(QUESTIONS):
            for mode in ("fresh", "reuse"):
                started = time.monotonic()
                connected = mode == "fresh" or warm is None
                ws = await open_socket() if connected else warm
                connect_ms = (time.monotonic() - started) * 1000 if connected else 0
                if mode == "reuse":
                    warm = ws
                result["synthesis_attempts"] += 1
                (output / "results.json").write_text(json.dumps(result, indent=2))
                try:
                    pcm, spans = await request_audio(
                        ws,
                        {
                            "text": text,
                            "voice": settings.gnani_voice,
                            "model": "timbre-v3.0",
                            "language": "en",
                            "speed": 1.0,
                            "audio_config": {
                                "sample_rate": 24000,
                                "num_channels": 1,
                                "sample_width": 2,
                                "encoding": "linear_pcm",
                                "container": "raw",
                            },
                        },
                    )
                finally:
                    if mode == "fresh":
                        await ws.close()
                name = f"{index + 1}-{mode}.wav"
                with wave.open(str(output / name), "wb") as audio:
                    audio.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
                    audio.writeframes(pcm)
                result["cases"].append(
                    {
                        "question": index + 1,
                        "mode": mode,
                        "new_connection": connected,
                        "connect_ms": round(connect_ms, 2),
                        **spans,
                        "operation_to_first_pcm_ms": round(connect_ms + spans["request_to_first_pcm_ms"], 2),
                        "audio_seconds": round(len(pcm) / 48000, 3),
                        "clip": name,
                    }
                )
    except Exception as exc:
        result["error_type"] = type(exc).__name__
        if str(exc) in {"tts_provider_error", "tts_invalid_pcm", "tts_audio_limit", "tts_empty_audio"}:
            result["error_code"] = str(exc)
        raise SystemExit("Transport comparison failed; see safe metadata.") from None
    finally:
        if warm:
            await warm.close()
        (output / "results.json").write_text(json.dumps(result, indent=2))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
