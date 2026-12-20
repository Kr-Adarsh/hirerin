import asyncio
import threading
import time
from dataclasses import dataclass
from functools import lru_cache

import numpy as np
import onnxruntime as ort

from backend.whisper_features import compute_whisper_log_mel_features

# Timed-out inference keeps its slot until the actual thread returns.
_slots = threading.BoundedSemaphore(2)
_load_lock = threading.Lock()


@lru_cache(maxsize=1)
def load_model(path):
    options = ort.SessionOptions()
    options.inter_op_num_threads = options.intra_op_num_threads = 1
    return ort.InferenceSession(str(path), sess_options=options, providers=["CPUExecutionProvider"])


def completion_probability(pcm, path):
    if not pcm or len(pcm) % 2:
        raise ValueError("Expected mono 16 kHz PCM16")
    if not _slots.acquire(blocking=False):
        raise RuntimeError("Smart Turn inference busy")
    try:
        with _load_lock:
            model = load_model(path)
        samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
        samples = samples[-128000:]
        samples = np.pad(samples, (128000 - len(samples), 0))
        features = compute_whisper_log_mel_features(samples)[None, :]
        probability = float(model.run(None, {"input_features": features})[0].flat[0])
        if not np.isfinite(probability) or not 0 <= probability <= 1:
            raise ValueError("Invalid Smart Turn probability")
        return probability
    finally:
        _slots.release()


@dataclass(frozen=True)
class Endpoint:
    action: str
    elapsed_ms: float
    probability: float | None = None
    reason: str | None = None


class SmartTurn:
    def __init__(self, settings):
        self.settings = settings
        self.available = settings.smart_turn_enabled and settings.smart_turn_model_path.is_file()

    async def assess(self, pcm):
        started = time.monotonic()
        if not self.available:
            return Endpoint("FALLBACK", 0, reason="unavailable")
        try:
            async with asyncio.timeout(self.settings.smart_turn_timeout):
                probability = await asyncio.to_thread(
                    completion_probability, pcm, self.settings.smart_turn_model_path
                )
            return Endpoint(
                "COMPLETE" if probability > self.settings.smart_turn_threshold else "WAIT",
                (time.monotonic() - started) * 1000,
                probability,
            )
        except Exception as exc:
            return Endpoint("FALLBACK", (time.monotonic() - started) * 1000, reason=type(exc).__name__)
