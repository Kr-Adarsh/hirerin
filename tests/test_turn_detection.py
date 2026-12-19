import asyncio
import threading
from dataclasses import replace

import numpy as np
import pytest

from backend.config import Settings
from backend.turn_detection import SmartTurn, completion_probability, load_model


def test_preprocessing_preserves_pcm_and_left_pads_only_the_last_eight_seconds(monkeypatch):
    inputs = []

    def features(samples):
        inputs.append(samples.copy())
        return np.zeros((80, 800), dtype=np.float32)

    class Model:
        def run(self, _, values):
            assert values["input_features"].shape == (1, 80, 800)
            return [np.array([[0.8]])]

    monkeypatch.setattr("backend.turn_detection.load_model", lambda path: Model())
    monkeypatch.setattr("backend.turn_detection.compute_whisper_log_mel_features", features)
    for length in (16000, 160000):
        pcm = np.full(length, 1000, dtype="<i2").tobytes()
        original = pcm
        assert completion_probability(pcm, "unused") == pytest.approx(0.8)
        assert pcm == original and len(inputs[-1]) == 128000
    assert np.all(inputs[0][:112000] == 0) and np.all(inputs[0][112000:] > 0)
    assert np.all(inputs[1] > 0)


@pytest.mark.parametrize("probability,action", [(0.1, "WAIT"), (0.9, "COMPLETE")])
async def test_probability_selects_wait_or_complete(monkeypatch, probability, action):
    monkeypatch.setattr("backend.turn_detection.completion_probability", lambda *args: probability)
    decision = await SmartTurn(Settings()).assess(bytes(32000))
    assert decision.action == action and decision.probability == probability


async def test_disabled_missing_and_broken_inference_fall_back_without_hiding_cancellation(
    monkeypatch, tmp_path
):
    settings = Settings()
    for config in (
        replace(settings, smart_turn_enabled=False),
        replace(settings, smart_turn_model_path=tmp_path / "missing"),
    ):
        result = await SmartTurn(config).assess(bytes(32000))
        assert result.action == "FALLBACK" and result.reason == "unavailable"

    def broken(*args):
        raise ValueError("invalid model output")

    monkeypatch.setattr("backend.turn_detection.completion_probability", broken)
    assert (await SmartTurn(settings).assess(bytes(32000))).action == "FALLBACK"

    def cancelled(*args):
        raise asyncio.CancelledError

    monkeypatch.setattr("backend.turn_detection.completion_probability", cancelled)
    with pytest.raises(asyncio.CancelledError):
        await SmartTurn(settings).assess(bytes(32000))


async def test_timeout_keeps_real_thread_bounded_until_it_returns(monkeypatch):
    entered, release = threading.Event(), threading.Event()

    class Model:
        def run(self, *args):
            entered.set()
            assert release.wait(2)
            return [np.array([[0.8]])]

    monkeypatch.setattr("backend.turn_detection.load_model", lambda path: Model())
    monkeypatch.setattr(
        "backend.turn_detection.compute_whisper_log_mel_features", lambda audio: np.zeros((80, 800))
    )
    endpoint = SmartTurn(replace(Settings(), smart_turn_timeout=0.02))
    try:
        task = asyncio.create_task(endpoint.assess(bytes(32000)))
        assert await asyncio.to_thread(entered.wait, 1)
        result = await task
        assert result.action == "FALLBACK" and result.reason == "TimeoutError"
        # A second timed-out inference occupies the other actual worker slot.
        assert (await endpoint.assess(bytes(32000))).action == "FALLBACK"
        busy = await endpoint.assess(bytes(32000))
        assert busy.reason == "RuntimeError"
    finally:
        release.set()
        # Let both physical workers leave before a following test uses the slots.
        for _ in range(100):
            from backend.turn_detection import _slots

            if _slots._value == 2:
                break
            await asyncio.sleep(0.005)
        assert _slots._value == 2


async def test_first_concurrent_use_loads_one_shared_model(monkeypatch):
    created = []

    class Model:
        def __init__(self, *args, **kwargs):
            import time

            time.sleep(0.02)
            created.append(self)

        def run(self, *args):
            return [np.array([[0.7]])]

    load_model.cache_clear()
    monkeypatch.setattr("backend.turn_detection.ort.InferenceSession", Model)
    monkeypatch.setattr(
        "backend.turn_detection.compute_whisper_log_mel_features", lambda audio: np.zeros((80, 800))
    )
    try:
        results = await asyncio.gather(*(SmartTurn(Settings()).assess(bytes(32000)) for _ in range(2)))
        assert all(r.action == "COMPLETE" for r in results) and len(created) == 1
    finally:
        load_model.cache_clear()
