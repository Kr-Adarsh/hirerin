"""Offline CPU/endpoint diagnostic using retained synthetic audio, never held-out cases."""

import asyncio
import json
import time
import wave
from pathlib import Path

import numpy as np

from backend.config import Settings
from backend.turn_detection import SmartTurn, load_model


async def main():
    root = Path("tests/artifacts/voice-experiments/baseline-hesitant")
    events = [json.loads(line) for line in (root / "events.jsonl").read_text().splitlines()]
    lengths = [round(e["sent_ms"] * 16) for e in events if e["event"] == "candidate_turn_sent"]
    with wave.open(str(root / "candidate_sent.wav")) as wav:
        assert wav.getframerate() == 16000 and wav.getsampwidth() == 2 and wav.getnchannels() == 1
        samples = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2")
    clips, offset = [], 0
    for index, length in enumerate(lengths[:3]):
        clip = samples[offset : offset + length]
        offset += length
        # Remove only near-zero framing at the tail, then match endpoint silence.
        voiced = np.flatnonzero(np.abs(clip.astype(np.int32)) > 200)
        clip = clip[: voiced[-1] + 1]
        clips.append((f"answer-{index + 1}-complete", clip))
        clips.append((f"answer-{index + 1}-truncated-mid-answer", clip[: len(clip) // 2]))
    load_model.cache_clear()
    endpoint = SmartTurn(Settings())
    rows = []
    for name, clip in clips:
        pcm = np.concatenate([clip, np.zeros(10240, dtype="<i2")]).astype("<i2").tobytes()
        result = await endpoint.assess(pcm)
        rows.append(
            {
                "case": name,
                "action": result.action,
                "probability": result.probability,
                "inference_ms": round(result.elapsed_ms, 2),
                "reason": result.reason,
                "baseline_endpoint_ms": 1120,
                "smart_endpoint_ms": round(640 + result.elapsed_ms, 2)
                if result.action == "COMPLETE"
                else None,
            }
        )
    # Same audio in two independent callers; observe CPU/event-loop costs rather than claim capacity.
    pcm = np.concatenate([clips[0][1], np.zeros(10240, dtype="<i2")]).astype("<i2").tobytes()
    lags = []

    async def heartbeat():
        for _ in range(25):
            start = time.perf_counter()
            await asyncio.sleep(0.01)
            lags.append(max(0, (time.perf_counter() - start - 0.01) * 1000))

    start = time.perf_counter()
    concurrent = await asyncio.gather(endpoint.assess(pcm), endpoint.assess(pcm), heartbeat())
    output = {
        "cases": rows,
        "concurrent_with_heartbeat_observation_ms": round((time.perf_counter() - start) * 1000, 2),
        "concurrent_inference_ms": [round(r.elapsed_ms, 2) for r in concurrent[:2]],
        "max_event_loop_lag_ms": round(max(lags), 2),
        "note": "Three cached synthetic answers and their midpoint truncations; not human acoustic acceptance. Midpoint truncations are proxies, not semantic ground truth. No provider calls.",
    }
    path = Path("tests/artifacts/smart-turn/benchmark.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(output, indent=2) + "\n")
    print(json.dumps(output, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
