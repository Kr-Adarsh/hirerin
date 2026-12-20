import asyncio
import base64
import json
import logging
import time
from collections import deque
from contextlib import aclosing, asynccontextmanager
from functools import lru_cache
from pathlib import Path

import numpy as np
import onnxruntime as ort
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from backend.models import identifier
from backend.providers import ProviderError
from backend.turn_detection import SmartTurn

log = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def vad_model():
    options = ort.SessionOptions()
    options.inter_op_num_threads = options.intra_op_num_threads = 1
    return ort.InferenceSession(
        str(Path(__file__).parent / "assets/silero_vad.onnx"),
        sess_options=options,
        providers=["CPUExecutionProvider"],
    )


class VAD:
    # Adapted from Gyaanu's StreamingVAD: only the model is shared across calls.
    def __init__(self):
        self.state = np.zeros((2, 1, 128), dtype=np.float32)
        self.context = np.zeros((1, 64), dtype=np.float32)

    def probability(self, pcm):
        samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32)[None, :] / 32768
        if samples.shape[1] != 512:
            raise ValueError("VAD requires 512 mono PCM16 samples at 16 kHz.")
        probability, self.state = vad_model().run(
            None,
            {
                "input": np.concatenate((self.context, samples), axis=1),
                "state": self.state,
                "sr": np.array(16000, dtype=np.int64),
            },
        )
        self.context = samples[:, -64:]
        return float(probability.item())


class Capture:
    def __init__(self, key, metric, slots=None):
        self.key, self.metric = key, metric
        self.slots = slots if slots is not None else asyncio.Semaphore(1)
        self.frames = asyncio.Queue(maxsize=64)
        self.activity = asyncio.Event()
        self.finalized = {}
        self.starts = set()
        self.uncertain = False
        self.conflicting_final_seen = False
        self.result = asyncio.get_running_loop().create_future()
        self.result_at = None
        self.end_requested = False
        self.buffer = deque(maxlen=1875)
        self.accepted_frames = 0
        self.voiced_frames = 0
        self.capture_id = identifier()
        self.on_update = None
        self.context = {}
        self.segment_seconds = 20
        self.events = deque(maxlen=12)
        self.task = asyncio.create_task(self.run())

    def configure(self, settings, on_update, context):
        self.buffer = deque(maxlen=int(getattr(settings, "stt_buffer_seconds", 60) / 0.032))
        self.segment_seconds = getattr(settings, "stt_segment_seconds", 20)
        self.on_update, self.context = on_update, context

    def event(self, name, **details):
        row = {"event": name, "capture_id": self.capture_id, **details}
        self.events.append(row)
        log.info("voice_stt %s", json.dumps({**self.context, **row}, ensure_ascii=True))
        if self.on_update:
            self.on_update(self)

    def snapshot(self):
        return {
            "capture_id": self.capture_id,
            "text": " ".join(row[1] for _, row in sorted(self.finalized.items()) if row[1]),
            "uncertain": self.uncertain,
            "conflicting_final_seen": self.conflicting_final_seen,
            "provider_segments": [
                {"index": index, "utterance_id": row[0], "text": row[1]}
                for index, row in sorted(self.finalized.items())
            ],
            "events": list(self.events),
            "frames": self.accepted_frames,
            "voiced_frames": self.voiced_frames,
            "speech_starts": len(self.starts),
        }

    def recovery_pcm(self):
        if self.accepted_frames != len(self.buffer):
            raise ProviderError("stt_recovery_buffer_exhausted")
        return b"".join(self.buffer)

    def feed(self, frame):
        if self.task.done():
            self.task.result()
            raise ProviderError("stt_capture_closed")
        try:
            self.frames.put_nowait((frame, time.monotonic()))
        except asyncio.QueueFull:
            raise ProviderError(
                "stt_backlog",
                "The audio connection fell behind. Please reconnect and repeat the unfinished answer.",
            ) from None
        if frame is not None:
            self.buffer.append(frame)
            self.accepted_frames += 1

    async def run(self):
        started = time.monotonic()
        acquired = False
        try:
            try:
                async with asyncio.timeout(1.5):
                    await self.slots.acquire()
            except TimeoutError:
                raise ProviderError(
                    "stt_busy", "Speech recognition is busy. Please repeat the unfinished answer."
                ) from None
            acquired = True
            await self.metric("stt_slot_wait_ms", (time.monotonic() - started) * 1000)
            value = await self._run()
            if not self.result.done():
                self.result.set_result(value)
            return value
        except asyncio.CancelledError:
            self.result.cancel()
            raise
        except Exception as exc:
            error = exc if isinstance(exc, ProviderError) else ProviderError("stt_failed")
            self.event("failed", code=error.code)
            if not self.result.done():
                self.result.set_exception(error)
            raise error from None
        finally:
            if acquired:
                self.slots.release()
            if self.result_at is not None:
                await self.metric("stt_cleanup_ms", (time.monotonic() - self.result_at) * 1000)

    async def _run(self):
        headers = {
            "x-api-key-id": self.key,
            "language_code": "en-IN",
            "model": "prisma-v3.0",
            "x-sample-rate": "16000",
            "x-vad-threshold": "0.7",
            "x-min-speech-ms": "160",
            "x-min-silence-ms": "900",
            "x-max-speech-s": str(self.segment_seconds),
            "x-idle-timeout-sec": "300",
        }
        started = time.monotonic()
        self.event(
            "connect_start",
            segment_seconds=self.segment_seconds,
            sample_rate=16000,
            model="prisma-v3.0",
            language="en-IN",
            idle_timeout_seconds=300,
            vad_threshold=0.7,
            min_speech_ms=160,
            min_silence_ms=900,
        )
        try:
            async with connect(
                "wss://api.vachana.ai/stt/v3/stream",
                additional_headers=headers,
                open_timeout=5,
                close_timeout=1,
                max_size=256 * 1024,
            ) as ws:
                hello = json.loads(await asyncio.wait_for(ws.recv(), 5))
                fmt = hello.get("config", {})
                if (
                    hello.get("type") != "connected"
                    or fmt.get("sample_rate") != 16000
                    or fmt.get("chunk_size") != 512
                ):
                    raise ProviderError("stt_configuration")
                self.event(
                    "connected",
                    request_id=str(hello.get("request_id", ""))[:80],
                    sample_rate=fmt.get("sample_rate"),
                    chunk_size=fmt.get("chunk_size"),
                    language=str(fmt.get("language_code", ""))[:32],
                )
                await self.metric("stt_connect_ms", (time.monotonic() - started) * 1000)

                async def receive():
                    async for message in ws:
                        event = json.loads(message)
                        if event.get("type") == "error":
                            self.event("provider_error", code=str(event.get("code", "unspecified"))[:64])
                            raise ProviderError("stt_provider_error")
                        if event.get("type") == "speech_start":
                            self.starts.add(event.get("utterance_id"))
                        if event.get("type") == "transcript" and event.get("is_final") is not False:
                            index = event.get("segment_index")
                            text = event.get("text")
                            if not isinstance(text, str) or len(text) > 16000:
                                raise ProviderError("stt_invalid_transcript")
                            if type(index) is not int:
                                self.uncertain = True
                                index = len(self.finalized) + 1
                            row = (event.get("utterance_id"), text.strip())
                            if index in self.finalized and self.finalized[index] != row:
                                self.uncertain = True
                            if index in self.finalized:
                                # Exact duplicates are idempotent; conflicting late finals must not rewrite a checkpoint.
                                if self.finalized[index] != row:
                                    self.conflicting_final_seen = True
                                    self.event("conflicting_final", index=index)
                                continue
                            self.finalized[index] = row
                            self.activity.set()
                            self.event("segment_final", index=index, chars=len(row[1]))

                receiver = asyncio.create_task(receive())
                try:
                    next_send = time.monotonic()
                    while True:
                        frame, queued = await asyncio.wait_for(self.frames.get(), 5)
                        if frame is None:
                            await self.metric("stt_queue_drain_ms", (time.monotonic() - queued) * 1000)
                            break
                        if receiver.done():
                            receiver.result()
                            raise ProviderError("stt_closed_early")
                        age = time.monotonic() - queued
                        if age > 2:
                            raise ProviderError("stt_backlog")
                        await self.metric("audio_queue_age_ms", age * 1000)
                        await asyncio.sleep(max(0, next_send - time.monotonic()))
                        send_started = time.monotonic()
                        await asyncio.wait_for(ws.send(frame), 3)
                        next_send = max(next_send + 0.032, send_started + 0.028)
                    await ws.send(json.dumps({"type": "commit"}))
                    commit_at = time.monotonic()
                    async with asyncio.timeout(8):
                        while True:
                            if receiver.done():
                                receiver.result()
                                raise ProviderError("stt_closed_before_final")
                            finals = {row[0] for row in self.finalized.values()}
                            if self.finalized and self.starts.issubset(finals):
                                self.activity.clear()
                                try:
                                    await asyncio.wait_for(self.activity.wait(), 0.35)
                                except TimeoutError:
                                    break
                            else:
                                self.activity.clear()
                                await asyncio.wait_for(self.activity.wait(), 3)
                    text = " ".join(row[1] for _, row in sorted(self.finalized.items())).strip()
                    if not text:
                        raise ProviderError(
                            "empty_transcript", "I couldn't transcribe that answer. Please repeat it."
                        )
                    await self.metric("stt_finalization_ms", (time.monotonic() - commit_at) * 1000)
                    result = (
                        text,
                        {
                            "uncertain": self.uncertain,
                            "source": "gnani",
                            "boundary": "isolated_capture",
                        },
                    )
                    # Closing this isolated socket can take its full timeout.
                    # Validated text is ready now; cleanup still owns the permit.
                    self.result_at = time.monotonic()
                    if not self.result.done():
                        self.result.set_result(result)
                    return result
                finally:
                    self.event(
                        "disconnected",
                        code=getattr(ws, "close_code", None),
                        reason=str(getattr(ws, "close_reason", "") or "").replace(self.key, "[redacted]")[
                            :120
                        ],
                        age_ms=round((time.monotonic() - started) * 1000),
                    )
                    receiver.cancel()
                    await asyncio.gather(receiver, return_exceptions=True)
        except (WebSocketException, OSError, TimeoutError, ValueError):
            raise ProviderError(
                "stt_failed", "Speech recognition was interrupted. Please repeat the unfinished answer."
            ) from None

    def end(self):
        if not self.end_requested:
            self.feed(None)
            self.end_requested = True

    async def finish(self):
        if self.result.done() and not self.result.cancelled():
            return self.result.result()
        self.end()
        return await self.result

    def partial(self):
        text = " ".join(row[1] for _, row in sorted(self.finalized.items()) if row[1])
        return text, {"source": "gnani", "boundary": "isolated_capture", "uncertain": True}

    async def close(self):
        if not self.result.done() or self.result.cancelled():
            self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)
        while not self.frames.empty():
            self.frames.get_nowait()
        if self.result.done() and not self.result.cancelled():
            self.result.exception()


class SpeechInput:
    def __init__(
        self,
        settings,
        on_speech,
        on_result,
        on_error,
        metric,
        vad=None,
        stt_slots=None,
        *,
        endpoint=None,
        on_state=None,
        on_checkpoint=None,
        on_notice=None,
        recovery=None,
        context=None,
    ):
        self.settings = settings
        self.on_speech, self.on_result, self.on_error, self.metric = on_speech, on_result, on_error, metric
        self.vad = vad or VAD()
        self.stt_slots = stt_slots
        self.pending = bytearray()
        self.preroll = deque(maxlen=6)
        self.capture = None
        self.voiced = self.silence = self.duration = 0
        self.finalizers = set()
        self.finishing = {}
        self.closed = False
        self.result_lock = asyncio.Lock()
        self.segments = []
        self.pending_id = None
        self.starting = False
        self.endpoint = endpoint or (
            SmartTurn(settings) if getattr(settings, "smart_turn_enabled", False) else None
        )
        self.on_state = on_state
        self.input_state = "listening"
        self.history = deque(maxlen=250)
        self.decision = None
        self.version = 0
        self.assessed_version = -1
        self.endpoint_failed = False
        self.holding = False
        self.waiting = False
        self.waiting_reason = None
        self.in_speech = False
        self.on_checkpoint, self.on_notice = on_checkpoint, on_notice
        self.recovery, self.context = recovery, context or {}
        self.recognitions = []
        self.total_samples = 0
        self.progress_revision = 0
        self.checkpoint_task = None
        self.checkpoint_dirty = False
        self.recovery_count = 0
        self.transport_pending = False
        self.retry_after = 0
        self.failure_run = 0
        self.gap_notice = False
        self.recovery_prompted = False
        self.capture_voiced_frames = 0

    def record_capture(self, capture, preroll_frames=0):
        if not self.pending_id:
            self.pending_id = identifier()
        record = {
            "capture_id": getattr(capture, "capture_id", identifier()),
            "start_sample": max(0, self.total_samples - preroll_frames * 512),
            "end_sample": self.total_samples,
            "state": "streaming",
            "text": "",
            "uncertain": False,
        }
        capture.voice_record = record
        self.recognitions.append(record)
        if hasattr(capture, "configure"):
            capture.configure(
                self.settings, self.capture_update, {**self.context, "answer_id": self.pending_id}
            )
        self.queue_checkpoint()

    def capture_update(self, capture):
        record = getattr(capture, "voice_record", None)
        if not record or record["state"] not in {"streaming", "finalizing"}:
            return  # retired receiver/late final cannot change an assembled answer
        snapshot = capture.snapshot()
        record.update(snapshot)
        record["end_sample"] = record["start_sample"] + snapshot["frames"] * 512
        self.queue_checkpoint()

    def progress_metadata(self):
        return {
            "voice_answer_id": self.pending_id,
            "voice_revision": self.progress_revision,
            "recognition_segments": json.loads(json.dumps(self.recognitions)),
            "source": "gnani",
            "boundary": "logical_answer",
            "uncertain": any(r.get("uncertain") or r["state"] == "gap" for r in self.recognitions),
        }

    def queue_checkpoint(self):
        if not self.on_checkpoint or not self.pending_id:
            return
        self.checkpoint_dirty = True
        if not self.checkpoint_task or self.checkpoint_task.done():
            self.checkpoint_task = asyncio.create_task(self.checkpoint())

    async def checkpoint(self):
        while self.checkpoint_dirty and self.pending_id:
            self.checkpoint_dirty = False
            self.progress_revision += 1
            metadata = self.progress_metadata()
            text = " ".join(r["text"] for r in self.recognitions if r["text"]).strip()
            try:
                async with asyncio.timeout(3):
                    await self.on_checkpoint(text, metadata)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # Never kill microphone ingestion on a checkpoint fault. End-of-answer commit still retries.
                log.warning("voice_checkpoint_failed type=%s", type(exc).__name__)
                await self.metric("voice_checkpoint_failed", 1)

    async def notice(self, code):
        await self.metric(code, 1)
        if self.on_notice and not self.gap_notice:
            self.gap_notice = True
            await self.on_notice(code)

    async def notify_unrecovered_empty(self):
        """Signal a genuine unrecovered gap with zero recognized text without saving a phantom turn."""
        if not self.on_notice or self.recovery_prompted:
            return
        self.recovery_prompted = True
        self.gap_notice = True
        await self.metric("speech_unavailable", 1)
        await self.on_notice("speech_unavailable")

    def restore(self, turn):
        metadata = turn["metadata"]
        self.pending_id = metadata["voice_answer_id"]
        self.progress_revision = metadata.get("voice_revision", 0)
        self.recognitions = json.loads(json.dumps(metadata.get("recognition_segments", [])))
        for record in self.recognitions:
            if record["state"] in {"streaming", "finalizing", "recovering"}:
                record.update(
                    state="gap",
                    uncertain=True,
                    failure="connection_lost",
                    unavailable_range=[record["start_sample"], record["end_sample"]],
                    unavailable_tail_after=record["end_sample"],
                )
        self.total_samples = max((r["end_sample"] for r in self.recognitions), default=0)
        self.holding = self.waiting = True
        self.waiting_reason = "semantic"
        self.queue_checkpoint()

    async def begin_restatement(self):
        if self.checkpoint_task:
            await asyncio.shield(self.checkpoint_task)
        self.recognitions, self.segments, self.pending_id = [], [], None
        self.holding = self.waiting = True
        self.waiting_reason = "semantic"
        self.recovery_prompted = False

    @property
    def busy(self):
        current = asyncio.current_task()
        return (
            self.starting
            or self.holding
            or self.transport_pending
            or self.capture is not None
            or any(task is not current and not task.done() for task in self.finalizers)
        )

    async def state(self, state):
        if self.input_state != state:
            self.input_state = state
            if self.on_state:
                await self.on_state(state)

    def end_capture(self, reason=None):
        capture, self.capture = self.capture, None
        self.voiced = 0
        if not hasattr(capture, "voice_record"):
            self.record_capture(capture)
        capture.voice_record["state"] = "finalizing"
        capture.voice_record.setdefault("voiced_frames", self.capture_voiced_frames)
        self.capture_voiced_frames = 0
        if hasattr(capture, "end"):
            try:
                capture.end()  # Commit now; an older recovery must not delay this provider's finalization.
            except ProviderError:
                pass  # _finish consumes the failed result and owns recovery.
        if reason == "segment":
            # Transport rotation is independent of conversational/acoustic endpoint state.
            self.transport_pending = True
        elif self.decision and self.decision is not asyncio.current_task() and not self.decision.done():
            self.decision.cancel()
        task = asyncio.create_task(self._finish(capture, reason))
        self.finalizers.add(task)
        self.finishing[task] = [capture, False]
        task.add_done_callback(self.finalizers.discard)
        task.add_done_callback(lambda done: self.finishing.pop(done, None))

    async def decide(self, version, pcm):
        result = await self.endpoint.assess(pcm)
        if self.closed or version != self.version:
            return
        await self.metric("smart_turn_ms", result.elapsed_ms)
        if result.probability is not None:
            await self.metric("smart_turn_probability", result.probability)
        if self.closed or version != self.version:
            return
        if result.action == "WAIT":
            self.holding = self.waiting = True
            self.waiting_reason = "acoustic"
            await self.metric("smart_turn_wait", 1)
            await self.state("collecting")
        elif result.action == "COMPLETE":
            self.holding = self.waiting = False
            self.waiting_reason = None
            await self.metric("turn_detection_ms", self.silence * 1000)
            if self.capture:
                self.end_capture("complete")
            else:
                self.transport_pending = False
                task = asyncio.create_task(self.publish_held())
                self.finalizers.add(task)
                task.add_done_callback(self.finalizers.discard)
            await self.state("thinking")
        else:
            self.endpoint_failed = True
            await self.metric("smart_turn_fallback", 1)

    async def publish_held(self):
        async with self.result_lock:
            if (self.segments or any(r["text"] for r in self.recognitions)) and not self.busy and not self.closed:
                await self._result()

    async def release_acoustic_wait(self):
        self.holding = self.waiting = False
        self.waiting_reason = None
        await self.metric("acoustic_wait_release_ms", self.silence * 1000)
        if self.capture:
            self.end_capture("wait")
        else:
            if not self.starting:
                self.transport_pending = False
            task = asyncio.create_task(self.publish_held())
            self.finalizers.add(task)
            task.add_done_callback(self.finalizers.discard)
        await self.state("thinking")

    async def hold(self):
        self.holding = self.waiting = True
        if self.decision and not self.decision.done():
            self.decision.cancel()
            await asyncio.gather(self.decision, return_exceptions=True)
        if self.capture:
            self.end_capture()

    async def flush_waiting(self):
        await self.hold()
        await asyncio.shield(asyncio.gather(*list(self.finalizers)))
        async with self.result_lock:
            if self.segments:
                await self._result(unfinished=True)
        self.holding = self.waiting = False

    async def feed(self, pcm):
        if not pcm or len(pcm) % 2 or len(pcm) > 6400:
            raise ProviderError("invalid_audio_frame")
        self.pending.extend(pcm)
        while len(self.pending) >= 1024:
            frame = bytes(self.pending[:1024])
            del self.pending[:1024]
            speech = await asyncio.to_thread(self.vad.probability, frame)
            if self.closed:
                return
            self.history.append(frame)
            self.total_samples += 512
            if speech >= 0.7 and self.silence:
                self.version += 1
                self.endpoint_failed = False
                if self.decision and not self.decision.done():
                    self.decision.cancel()
            self.voiced = self.voiced + 0.032 if speech >= 0.7 else 0
            self.silence = self.silence + 0.032 if speech < 0.7 else 0
            if self.waiting_reason == "acoustic" and self.silence >= getattr(
                self.settings, "continuation_silence_seconds", 1.8
            ):
                await self.release_acoustic_wait()
            if self.capture is None:
                self.preroll.append(frame)
                if self.transport_pending and self.voiced < 0.128 and not self.waiting_reason:
                    smart = self.endpoint and self.endpoint.available and not self.endpoint_failed
                    threshold = (
                        self.settings.turn_silence_seconds
                        if smart
                        else getattr(self.settings, "vad_silence_seconds", 1.1)
                    )
                    if self.silence >= threshold:
                        if smart:
                            self.in_speech = False
                            if self.assessed_version != self.version and (
                                not self.decision or self.decision.done()
                            ):
                                self.assessed_version = self.version
                                self.decision = asyncio.create_task(
                                    self.decide(self.version, b"".join(self.history))
                                )
                        else:
                            self.in_speech = False
                            self.transport_pending = False
                            self.holding = self.waiting = False
                            self.waiting_reason = None
                            await self.metric("turn_detection_ms", self.silence * 1000)
                            await self.state("thinking")
                            if not self.busy:
                                await self.publish_held()
                if self.voiced >= 0.128:
                    if len(self.finalizers) >= 2 or time.monotonic() < self.retry_after:
                        # Bounded overload/backoff: explicitly record speech we could not accept.
                        if not self.pending_id:
                            self.pending_id = identifier()
                        if (
                            not self.recognitions
                            or self.recognitions[-1].get("failure") != "recognition_busy"
                        ):
                            self.recognitions.append(
                                {
                                    "capture_id": identifier(),
                                    "state": "gap",
                                    "text": "",
                                    "uncertain": True,
                                    "failure": "recognition_busy",
                                    "start_sample": self.total_samples - len(self.preroll) * 512,
                                    "end_sample": self.total_samples,
                                }
                            )
                            self.queue_checkpoint()
                            await self.notice("speech_unavailable")
                        else:
                            self.recognitions[-1]["end_sample"] = self.total_samples
                        self.transport_pending = True
                        continue
                    self.starting = True
                    try:
                        if not self.transport_pending:
                            await self.on_speech()
                        if self.closed:
                            return
                        if not self.transport_pending:
                            self.holding = self.waiting = False
                            self.waiting_reason = None
                            self.recovery_prompted = False
                        self.in_speech = True
                        self.version += 1
                        self.endpoint_failed = False
                        self.capture = Capture(self.settings.gnani_key, self.metric, self.stt_slots)
                        self.capture_voiced_frames = len(self.preroll)
                        self.record_capture(self.capture, len(self.preroll))
                        self.transport_pending = False
                        for old in self.preroll:
                            self.capture.feed(old)
                        self.preroll.clear()
                        self.silence, self.duration = 0, 0.128
                        await self.state("listening")
                    finally:
                        self.starting = False
            else:
                smart = self.endpoint and self.endpoint.available and not self.endpoint_failed
                try:
                    self.capture.feed(frame)
                except ProviderError:
                    self.preroll.append(frame)  # Capture.feed accepts/buffers a frame atomically or raises.
                    self.end_capture("segment")
                    await self.state("listening")
                    continue
                self.duration += 0.032
                if speech >= 0.7:
                    self.capture_voiced_frames += 1
                    if hasattr(self.capture, "voiced_frames"):
                        self.capture.voiced_frames += 1
                if speech >= 0.7 and self.voiced >= 0.128 and not self.in_speech:
                    self.in_speech = True
                    self.holding = self.waiting = False
                    self.waiting_reason = None
                    self.recovery_prompted = False
                    await self.on_speech()
                    if self.closed:
                        return
                    await self.state("listening")
                threshold = (
                    self.settings.turn_silence_seconds
                    if smart
                    else getattr(self.settings, "vad_silence_seconds", 1.1)
                )
                rotation = getattr(self.settings, "stt_rotation_seconds", 50)
                if self.silence >= threshold and smart:
                    self.in_speech = False
                    if self.assessed_version != self.version and (not self.decision or self.decision.done()):
                        self.assessed_version = self.version
                        self.decision = asyncio.create_task(self.decide(self.version, b"".join(self.history)))
                elif self.silence >= threshold:
                    await self.metric("turn_detection_ms", self.silence * 1000)
                    self.holding = self.waiting = False
                    self.waiting_reason = None
                    self.end_capture("vad")
                    await self.state("thinking")
                elif rotation and self.duration >= rotation:
                    self.end_capture("segment")
                    await self.state("listening")

    async def recover_capture(self, capture, exc):
        record = capture.voice_record
        record.update(state="recovering", failure=exc.code)
        self.queue_checkpoint()
        await self.metric("stt_recovery_start", 1)
        await self.metric("provider_error", 1)
        log.info(
            "voice_recovery %s",
            json.dumps(
                {
                    **self.context,
                    "answer_id": self.pending_id,
                    "capture_id": record["capture_id"],
                    "outcome": "started",
                    "code": exc.code,
                }
            ),
        )
        pcm = b""
        try:
            if not self.recovery or self.recovery_count >= getattr(self.settings, "stt_recovery_attempts", 4):
                raise ProviderError("stt_recovery_unavailable")
            self.recovery_count += 1
            pcm = capture.recovery_pcm()
            if not pcm:
                raise ProviderError("stt_recovery_empty")
            parts = []
            unavailable = []
            chunk_error = None
            async with asyncio.timeout(15):
                for offset in range(0, len(pcm), 20 * 32000):
                    audio = pcm[offset : offset + 20 * 32000]
                    start_sample = record["start_sample"] + offset // 2
                    end_sample = start_sample + len(audio) // 2
                    try:
                        text = await self.recovery.transcribe(audio)
                        parts.append(
                            {"start_sample": start_sample, "end_sample": end_sample, "text": text}
                        )
                        record["recovery_parts"] = list(parts)
                        self.queue_checkpoint()
                    except ProviderError as part_err:
                        if part_err.code == "stt_recovery_empty" and len(pcm) <= 20 * 32000:
                            raise
                        chunk_error = part_err.code
                        unavailable.append([start_sample, end_sample])
            if not parts and chunk_error:
                raise ProviderError(chunk_error)
            # Atomic replacement, never append the old prefix or guess away intentional repetitions.
            record["prior_finalized"] = record.get("provider_segments", [])
            if unavailable:
                # Partial recovery succeeded: preserve verified chunks while marking only unavailable ranges.
                record.update(
                    text=" ".join(p["text"] for p in parts),
                    state="gap",
                    uncertain=True,
                    recovery_parts=parts,
                    recovery_failure=chunk_error,
                    unavailable_ranges=unavailable,
                    unavailable_range=unavailable[0],
                    boundary_ambiguous=len(parts) > 1,
                )
                await self.metric("stt_recovery_partial", 1)
                await self.notice("speech_unavailable")
                return record["text"], {"source": "gnani_rest", "uncertain": True}
            record.update(
                text=" ".join(p["text"] for p in parts),
                state="recovered",
                uncertain=False,
                recovery_parts=parts,
                boundary_ambiguous=len(parts) > 1,
            )
            self.failure_run = 0
            await self.metric("stt_recovery_success", 1)
            log.info(
                "voice_recovery %s",
                json.dumps(
                    {
                        **self.context,
                        "answer_id": self.pending_id,
                        "capture_id": record["capture_id"],
                        "outcome": "recovered",
                        "parts": len(parts),
                    }
                ),
            )
            return record["text"], {"source": "gnani_rest", "uncertain": False}
        except (ProviderError, TimeoutError) as failure:
            code = failure.code if isinstance(failure, ProviderError) else "stt_recovery_timeout"
            provider_segments = record.get("provider_segments", [])
            has_provider_speech = bool(
                provider_segments
                or record.get("speech_starts")
                or getattr(capture, "starts", None)
                or any(e.get("event") in {"provider_error", "conflicting_final"} for e in record.get("events", []))
            )
            is_empty_no_speech = (
                exc.code == "empty_transcript"
                and code in {"stt_recovery_empty", "stt_recovery_unavailable"}
                and not record.get("text", "").strip()
                and not has_provider_speech
            )
            if is_empty_no_speech:
                record.update(
                    state="empty",
                    uncertain=False,
                    recovery_failure=code,
                )
                await self.metric("stt_empty_capture", 1)
                log.info(
                    "voice_recovery %s",
                    json.dumps(
                        {
                            **self.context,
                            "answer_id": self.pending_id,
                            "capture_id": record["capture_id"],
                            "outcome": "empty",
                            "code": code,
                        }
                    ),
                )
                return "", {"source": "gnani", "uncertain": False, "empty": True}
            record.update(
                state="gap",
                uncertain=True,
                recovery_failure=code,
                unavailable_range=[record["start_sample"], record["end_sample"]],
            )
            await self.metric("stt_recovery_exhausted", 1)
            log.info(
                "voice_recovery %s",
                json.dumps(
                    {
                        **self.context,
                        "answer_id": self.pending_id,
                        "capture_id": record["capture_id"],
                        "outcome": "unavailable",
                        "code": code,
                    }
                ),
            )
            if (
                (exc.code != "empty_transcript" or has_provider_speech or code != "stt_recovery_empty")
                and (self.segments or any(r["text"].strip() for r in self.recognitions))
            ):
                await self.notice("speech_unavailable")
            return record.get("text", ""), {"source": "gnani", "uncertain": True}
        finally:
            pcm = b""
            self.queue_checkpoint()

    async def _finish(self, capture, reason=None):
        # Finalizers serialize assembly; live microphone feed and checkpoints stay independent.
        if not hasattr(capture, "voice_record"):
            self.record_capture(capture)
        async with self.result_lock:
            try:
                try:
                    text, metadata = await capture.finish()
                    self.failure_run = 0
                except ProviderError as exc:
                    self.capture_update(capture) if hasattr(capture, "snapshot") else None
                    if hasattr(capture, "partial") and not capture.voice_record.get("text"):
                        capture.voice_record["text"] = capture.partial()[0]
                    await capture.close()  # Free the STT permit before HTTP recovery.
                    self.failure_run += 1
                    if hasattr(capture, "recovery_pcm"):
                        text, metadata = await self.recover_capture(capture, exc)
                    else:
                        # Older fixture/adapter: no PCM recovery contract.
                        text = capture.voice_record.get("text", "")
                        metadata = {"uncertain": True, "continuation_incomplete": True}
                        capture.voice_record.update(state="gap", uncertain=True, failure=exc.code)
                        await self.on_error(exc)
                    if metadata.get("uncertain") and (
                        self.failure_run >= 2
                        or exc.code
                        in {
                            "stt_busy",
                            "stt_backlog",
                            "stt_configuration",
                            "stt_provider_error",
                        }
                    ):
                        self.retry_after = time.monotonic() + min(8, 2 ** min(self.failure_run, 3))
                if reason:
                    metadata = {**metadata, "acoustic_endpoint": reason}
                record = capture.voice_record
                if record["state"] not in {"gap", "recovered", "empty"}:
                    record.update(text=text, uncertain=metadata.get("uncertain", False), state="final")
                self.queue_checkpoint()
                if not self.closed:
                    if text:
                        self.segments.append((text, metadata))
                    if item := self.finishing.get(asyncio.current_task()):
                        item[1] = True
                    if not self.busy:
                        if self.segments or any(r["text"].strip() for r in self.recognitions):
                            await self._result(incomplete=any(r["state"] == "gap" for r in self.recognitions))
                        elif self.recognitions:
                            had_gap = any(r["state"] == "gap" for r in self.recognitions)
                            # Reconcile empty/no-speech captures cleanly instead of publishing phantom turns.
                            self.recognitions, self.segments, self.pending_id = [], [], None
                            self.transport_pending = False
                            self.recovery_count = 0
                            self.history.clear()
                            if had_gap:
                                await self.notify_unrecovered_empty()
            finally:
                await capture.close()
                if hasattr(capture, "buffer"):
                    capture.buffer.clear()

    async def _result(self, incomplete=False, unfinished=False):
        if self.checkpoint_task and self.checkpoint_task is not asyncio.current_task():
            await asyncio.shield(self.checkpoint_task)
        published_records = list(self.recognitions)
        incomplete = incomplete or any(r["state"] == "gap" for r in published_records)
        segments = self.segments
        if self.recognitions:
            segments = [
                (r["text"], {"uncertain": r.get("uncertain", False)})
                for r in self.recognitions
                if r["text"].strip()
            ]
        if not segments:
            return
        metadata = dict(self.segments[-1][1] if self.segments else segments[0][1])
        if self.on_checkpoint and self.recognitions:
            self.progress_revision += 1
            metadata.update(self.progress_metadata())
        metadata["input_request_id"] = self.pending_id
        if self.segments and (endpoint := self.segments[-1][1].get("acoustic_endpoint")):
            metadata["acoustic_endpoint"] = endpoint
        metadata["uncertain"] = any(part.get("uncertain", False) for _, part in segments)
        if len(segments) > 1:
            metadata["boundary"] = "continued_capture"
        if incomplete:
            metadata["continuation_incomplete"] = True
            metadata["uncertain"] = True
        if unfinished:
            metadata["unfinished"] = True

        async def publish():
            try:
                await self.on_result(" ".join(text for text, _ in segments), metadata)
            except ProviderError as exc:
                self.segments, self.pending_id = [], None
                if not self.closed:
                    await self.on_error(exc)
            else:
                # Speech can resume while the DB commit yields. Keep that continuation's answer identity.
                if not self.on_checkpoint and self.capture:
                    self.recognitions = [r for r in self.recognitions if r not in published_records]
                    self.segments = []
                    self.pending_id = identifier()
                elif not self.capture and self.recognitions == published_records:
                    self.segments, self.pending_id = [], None
                    self.recognitions = []
                    self.transport_pending = False
                    self.recovery_count = 0
                    if not incomplete:
                        self.gap_notice = False
                        self.recovery_prompted = False
                    self.history.clear()

        # A commit may succeed just before a barge-in cancels the silence task.
        # Finish reconciling its stable ID before another capture can publish.
        if not unfinished:
            await publish()
            return
        task = asyncio.create_task(publish())
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            try:
                await asyncio.wait_for(task, 1)
            except TimeoutError:
                pass
            raise

    async def close(self):
        if self.closed:
            return
        self.closed = True
        if self.decision:
            self.decision.cancel()
            await asyncio.gather(self.decision, return_exceptions=True)
        capture, self.capture = self.capture, None
        if capture:
            if not hasattr(capture, "voice_record"):
                self.record_capture(capture)
            self.capture_update(capture) if hasattr(capture, "snapshot") else None
            capture.voice_record.update(state="gap", uncertain=True, failure="connection_lost")
            await capture.close()
            if hasattr(capture, "buffer"):
                capture.buffer.clear()
        records = list(self.finishing.values())
        for task in self.finalizers:
            task.cancel()
        await asyncio.gather(*self.finalizers, return_exceptions=True)
        async with self.result_lock:
            pending = [c for c, appended in records if not appended]
            if capture:
                pending.append(capture)
            # A finalizer cancelled while waiting for result_lock never entered its own cleanup.
            await asyncio.gather(*(c.close() for c in pending), return_exceptions=True)
            for c in pending:
                if hasattr(c, "buffer"):
                    c.buffer.clear()
            for pending_capture in pending:
                if not hasattr(pending_capture, "partial"):
                    continue
                text, metadata = pending_capture.partial()
                if text:
                    if record := getattr(pending_capture, "voice_record", None):
                        record.update(text=text, uncertain=True, state="gap", failure="connection_lost")
                    if not self.pending_id:
                        self.pending_id = identifier()
                    if (
                        sum(len(t) + 1 for t, _ in self.segments) + len(text)
                        <= self.settings.max_answer_chars
                    ):
                        self.segments.append((text, metadata))
                    else:
                        await self.metric("partial_answer_overflow", 1)
            for record in self.recognitions:
                if record["state"] in {"streaming", "finalizing", "recovering"}:
                    record.update(state="gap", uncertain=True, failure="connection_lost")
            if self.on_checkpoint and self.recognitions:
                self.queue_checkpoint()
                if self.checkpoint_task:
                    await asyncio.shield(self.checkpoint_task)
            if self.segments:
                await self._result(incomplete=True)
        self.pending.clear()
        self.preroll.clear()
        self.history.clear()

    async def finish_pending(self):
        unfinished = self.waiting
        self.holding = True
        if self.decision:
            self.decision.cancel()
            await asyncio.gather(self.decision, return_exceptions=True)
        if self.capture:
            if self.pending:
                try:
                    self.capture.feed(bytes(self.pending).ljust(1024, b"\0"))
                except ProviderError:
                    self.capture.voice_record.update(
                        state="gap", uncertain=True, failure="final_frame_unavailable"
                    )
                self.pending.clear()
            self.end_capture()
        await asyncio.shield(asyncio.gather(*list(self.finalizers), return_exceptions=True))
        if self.closed:
            return
        async with self.result_lock:
            if self.segments:
                await self._result(unfinished=unfinished)
        self.holding = self.waiting = False


class SpeechOutput:
    sample_rate = 24000

    def __init__(self, settings):
        self.settings = settings
        self.slots = asyncio.Semaphore(settings.tts_streams)

    @asynccontextmanager
    async def connection(self, metric):
        started = time.monotonic()
        try:
            async with asyncio.timeout(5):
                await self.slots.acquire()
        except TimeoutError:
            raise ProviderError("tts_busy") from None
        channel = SpeechConnection(self)
        try:
            await metric("tts_slot_wait_ms", (time.monotonic() - started) * 1000)
            yield channel
        finally:
            try:
                await channel.close()
            finally:
                self.slots.release()

    async def _synthesize(self, ws, text, metric, started, *, reusable=False):
        requested = time.monotonic()
        await ws.send(
            json.dumps(
                {
                    "text": text,
                    "voice": self.settings.gnani_voice,
                    "model": "timbre-v3.0",
                    "language": "en",
                    "speed": 1.0,
                    "audio_config": {
                        "sample_rate": self.sample_rate,
                        "num_channels": 1,
                        "sample_width": 2,
                        "encoding": "linear_pcm",
                        "container": "raw",
                    },
                }
            )
        )
        first, active = True, False
        while True:
            event = json.loads(await asyncio.wait_for(ws.recv(), 12))
            if event.get("type") == "error":
                raise ProviderError("tts_provider_error")
            if event.get("type") == "start":
                active = True
            data = event.get("data", {})
            pcm = base64.b64decode(data.get("audio", ""), validate=True)
            if len(pcm) % 2:
                raise ProviderError("tts_invalid_audio")
            if pcm:
                active = True
                if first:
                    first = False
                    await metric("tts_first_audio_ms", (time.monotonic() - started) * 1000)
                    await metric("tts_request_first_audio_ms", (time.monotonic() - requested) * 1000)
                frame_bytes = self.sample_rate // 10 * 2
                for offset in range(0, len(pcm), frame_bytes):
                    yield pcm[offset : offset + frame_bytes]
            # The live service also emits an empty control-complete after the
            # audio completion. It cannot terminate a subsequent request.
            complete = event.get("type") == "complete" and (active or data.get("is_final") is True)
            if complete or (not reusable and data.get("is_final") is True):
                if first:
                    raise ProviderError("tts_empty_audio")
                return

    async def stream(self, text, metric):
        # A provider can finish without audio. Retry only before yielding anything,
        # so a retry can never repeat speech the candidate may have heard.
        for attempt in range(2):
            sent = False
            try:
                async with aclosing(self._stream(text, metric)) as source:
                    async for pcm in source:
                        sent = True
                        yield pcm
                return
            except ProviderError as exc:
                if sent or attempt or exc.code != "tts_empty_audio":
                    raise
                await metric("tts_empty_retry", 1)
                await asyncio.sleep(0.2)

    async def _stream(self, text, metric):
        started = time.monotonic()
        try:
            async with asyncio.timeout(5):
                await self.slots.acquire()
        except TimeoutError:
            raise ProviderError("tts_busy") from None
        try:
            await metric("tts_slot_wait_ms", (time.monotonic() - started) * 1000)
            connected = time.monotonic()
            async with connect(
                "wss://api.vachana.ai/api/v1/tts",
                additional_headers={"X-API-Key-ID": self.settings.gnani_key},
                open_timeout=5,
                close_timeout=1,
                max_size=4 * 1024 * 1024,
            ) as ws:
                await metric("tts_connect_ms", (time.monotonic() - connected) * 1000)
                async for pcm in self._synthesize(ws, text, metric, started):
                    yield pcm
        except (WebSocketException, OSError, ValueError, TimeoutError):
            raise ProviderError("tts_failed") from None
        finally:
            self.slots.release()


class SpeechConnection(SpeechOutput):
    def __init__(self, output):
        self.settings, self.sample_rate = output.settings, output.sample_rate
        self.ws = None

    async def close(self):
        ws, self.ws = self.ws, None
        if ws:
            await ws.close()

    async def _stream(self, text, metric):
        started = time.monotonic()
        complete = False
        try:
            await metric("tts_reused_connection", int(self.ws is not None))
            if self.ws is None:
                self.ws = await connect(
                    "wss://api.vachana.ai/api/v1/tts",
                    additional_headers={"X-API-Key-ID": self.settings.gnani_key},
                    open_timeout=5,
                    close_timeout=1,
                    max_size=4 * 1024 * 1024,
                )
                await metric("tts_connect_ms", (time.monotonic() - started) * 1000)
            async for pcm in self._synthesize(self.ws, text, metric, started, reusable=True):
                yield pcm
            complete = True
        except (WebSocketException, OSError, ValueError, TimeoutError):
            raise ProviderError("tts_failed") from None
        finally:
            if not complete:
                await self.close()
