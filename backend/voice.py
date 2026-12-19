import asyncio
import base64
import json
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
        self.result = asyncio.get_running_loop().create_future()
        self.result_at = None
        self.task = asyncio.create_task(self.run())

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
            if not self.result.done():
                self.result.set_exception(exc)
            raise
        finally:
            if acquired:
                self.slots.release()
            if self.result_at is not None:
                await self.metric("stt_cleanup_ms", (time.monotonic() - self.result_at) * 1000)

    async def _run(self):
        headers = {
            "x-api-key-id": self.key,
            "lang_code": "indic-auto",
            "x-model": "prisma-v3.0",
            "x-language-candidates": "en-IN",
            "x-format": "codemix",
            "x-sample-rate": "16000",
            "x-vad-threshold": "0.7",
            "x-min-speech-ms": "160",
            "x-min-silence-ms": "900",
            "x-max-speech-s": "90",
        }
        started = time.monotonic()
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
                await self.metric("stt_connect_ms", (time.monotonic() - started) * 1000)

                async def receive():
                    async for message in ws:
                        event = json.loads(message)
                        if event.get("type") == "error":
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
                            self.finalized[index] = row
                            self.activity.set()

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
                    receiver.cancel()
                    await asyncio.gather(receiver, return_exceptions=True)
        except (WebSocketException, OSError, TimeoutError, ValueError):
            raise ProviderError(
                "stt_failed", "Speech recognition was interrupted. Please repeat the unfinished answer."
            ) from None

    async def finish(self):
        self.feed(None)
        return await self.result

    def partial(self):
        text = " ".join(row[1] for _, row in sorted(self.finalized.items()) if row[1])
        return text, {"source": "gnani", "boundary": "isolated_capture", "uncertain": True}

    async def close(self):
        if not self.result.done() or self.result.cancelled():
            self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)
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

    @property
    def busy(self):
        current = asyncio.current_task()
        return (
            self.starting
            or self.holding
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
        task = asyncio.create_task(self._finish(capture, reason))
        self.finalizers.add(task)
        self.finishing[task] = [capture, False]
        task.add_done_callback(self.finalizers.discard)
        task.add_done_callback(lambda done: self.finishing.pop(done, None))

    async def decide(self, capture, version, pcm):
        result = await self.endpoint.assess(pcm)
        if self.closed or self.capture is not capture or version != self.version:
            return
        await self.metric("smart_turn_ms", result.elapsed_ms)
        if result.probability is not None:
            await self.metric("smart_turn_probability", result.probability)
        if self.closed or self.capture is not capture or version != self.version:
            return
        if result.action == "WAIT":
            self.holding = self.waiting = True
            self.waiting_reason = "acoustic"
            await self.metric("smart_turn_wait", 1)
            await self.state("collecting")
        elif result.action == "COMPLETE":
            self.holding = self.waiting = False
            await self.metric("turn_detection_ms", self.silence * 1000)
            self.waiting_reason = None
            self.end_capture("complete")
            await self.state("thinking")
        else:
            self.endpoint_failed = True
            await self.metric("smart_turn_fallback", 1)

    async def publish_held(self):
        async with self.result_lock:
            if self.segments and not self.busy and not self.closed:
                await self._result()

    async def release_acoustic_wait(self):
        self.holding = self.waiting = False
        self.waiting_reason = None
        await self.metric("acoustic_wait_release_ms", self.silence * 1000)
        if self.capture:
            self.end_capture("wait")
        else:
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
                if self.voiced >= 0.128:
                    if len(self.finalizers) >= 2:
                        raise ProviderError("too_many_pending_captures")
                    self.starting = True
                    try:
                        await self.on_speech()
                        if self.closed:
                            return
                        self.holding = self.waiting = False
                        self.waiting_reason = None
                        self.in_speech = True
                        self.version += 1
                        self.endpoint_failed = False
                        self.capture = Capture(self.settings.gnani_key, self.metric, self.stt_slots)
                        for old in self.preroll:
                            self.capture.feed(old)
                        self.preroll.clear()
                        self.silence, self.duration = 0, 0.128
                        await self.state("listening")
                    finally:
                        self.starting = False
            else:
                self.capture.feed(frame)
                self.duration += 0.032
                if speech >= 0.7 and self.voiced >= 0.128 and not self.in_speech:
                    self.in_speech = True
                    self.holding = self.waiting = False
                    self.waiting_reason = None
                    await self.on_speech()
                    if self.closed:
                        return
                    await self.state("listening")
                smart = self.endpoint and self.endpoint.available and not self.endpoint_failed
                threshold = (
                    self.settings.turn_silence_seconds
                    if smart
                    else getattr(self.settings, "vad_silence_seconds", 1.1)
                )
                if self.duration >= 90:
                    self.holding = self.waiting = bool(smart)
                    self.waiting_reason = "acoustic" if smart else None
                    self.end_capture("segment")
                    await self.state("collecting" if self.holding else "thinking")
                elif self.silence >= threshold and smart:
                    self.in_speech = False
                    if self.assessed_version != self.version and (not self.decision or self.decision.done()):
                        self.assessed_version = self.version
                        self.decision = asyncio.create_task(
                            self.decide(self.capture, self.version, b"".join(self.history))
                        )
                elif self.silence >= threshold:
                    await self.metric("turn_detection_ms", self.silence * 1000)
                    self.holding = self.waiting = False
                    self.waiting_reason = None
                    self.end_capture("vad")
                    await self.state("thinking")

    async def _finish(self, capture, reason=None):
        # Arrival ordering is not conversation ordering: finalizers commit serially.
        async with self.result_lock:
            try:
                text, metadata = await capture.finish()
                if reason:
                    metadata = {**metadata, "acoustic_endpoint": reason}
                if not self.closed:
                    if (
                        sum(len(part) + 1 for part, _ in self.segments) + len(text)
                        > self.settings.max_answer_chars
                    ):
                        raise ProviderError("answer_too_long", "Please split this answer into shorter parts.")
                    if not self.segments:
                        self.pending_id = identifier()
                    self.segments.append((text, metadata))
                    if record := self.finishing.get(asyncio.current_task()):
                        record[1] = True
                    # A previous endpoint can finish after speech has resumed.
                    # Wait for that continuation instead of answering the stale prefix.
                    if not self.busy:
                        await self._result()
            except ProviderError as exc:
                if not self.closed:
                    if hasattr(capture, "partial"):
                        text, metadata = capture.partial()
                        if text:
                            if (
                                sum(len(t) + 1 for t, _ in self.segments) + len(text)
                                <= self.settings.max_answer_chars
                            ):
                                if not self.segments:
                                    self.pending_id = identifier()
                                self.segments.append((text, metadata))
                                if record := self.finishing.get(asyncio.current_task()):
                                    record[1] = True
                            else:
                                await self.metric("partial_answer_overflow", 1)
                    if self.segments:
                        await self._result(incomplete=True)
                    await self.on_error(exc)
            finally:
                await capture.close()

    async def _result(self, incomplete=False, unfinished=False):
        segments = self.segments
        metadata = dict(segments[0][1])
        metadata["input_request_id"] = self.pending_id
        if endpoint := segments[-1][1].get("acoustic_endpoint"):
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
                self.segments, self.pending_id = [], None
                if not self.capture:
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
            await capture.close()
        records = list(self.finishing.values())
        for task in self.finalizers:
            task.cancel()
        await asyncio.gather(*self.finalizers, return_exceptions=True)
        async with self.result_lock:
            pending = [c for c, appended in records if not appended]
            if capture:
                pending.append(capture)
            for pending_capture in pending:
                if not hasattr(pending_capture, "partial"):
                    continue
                text, metadata = pending_capture.partial()
                if text:
                    if not self.segments:
                        self.pending_id = identifier()
                    if (
                        sum(len(t) + 1 for t, _ in self.segments) + len(text)
                        <= self.settings.max_answer_chars
                    ):
                        self.segments.append((text, metadata))
                    else:
                        await self.metric("partial_answer_overflow", 1)
            if self.segments:
                await self._result(incomplete=True)

    async def finish_pending(self):
        unfinished = self.waiting
        self.holding = True
        if self.decision:
            self.decision.cancel()
            await asyncio.gather(self.decision, return_exceptions=True)
        if self.capture:
            if self.pending:
                self.capture.feed(bytes(self.pending).ljust(1024, b"\0"))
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
