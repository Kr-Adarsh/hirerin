import asyncio
import json
import subprocess

import numpy as np

from backend.voice import VAD, Capture


def test_browser_resampler_preserves_voice_frequency_and_rejects_aliases():
    results = json.loads(subprocess.check_output(["node", "tests/resampler.mjs"], text=True))
    for result in results[:3]:
        assert abs(result["frequency"] - 600) < 2
        assert 0.32 < result["rms"] < 0.38
        assert 31400 <= result["output_samples"] <= 32100
    assert results[3]["rms"] < 0.02


def test_silero_recurrent_state_is_private_to_each_session():
    first, second = VAD(), VAD()
    assert first.state is not second.state
    assert first.context is not second.context
    silence = bytes(1024)
    first.probability(silence)
    assert np.all(second.state == 0)
    assert np.all(second.context == 0)
    assert 0 <= second.probability(silence) <= 1


async def test_stt_limit_covers_overlapping_finalizers_and_releases_cancelled_waiters(monkeypatch):
    slots = asyncio.Semaphore(2)
    started, active = [], set()
    gates = [asyncio.Event() for _ in range(4)]

    async def run(capture):
        index = int(capture.key)
        started.append(index)
        active.add(index)
        assert len(active) <= 2
        try:
            await gates[index].wait()
            return "saved", {}
        finally:
            active.remove(index)

    async def metric(name, value):
        pass

    monkeypatch.setattr(Capture, "_run", run)
    captures = [Capture(str(i), metric, slots) for i in range(4)]
    try:
        await asyncio.sleep(0.01)
        assert started == [0, 1]
        await captures[2].close()
        gates[0].set()
        assert await captures[0].task == ("saved", {})
        await asyncio.sleep(0.01)
        assert started == [0, 1, 3]
        assert active == {1, 3}
    finally:
        await asyncio.gather(*(c.close() for c in captures))
    assert slots._value == 2 and not active
