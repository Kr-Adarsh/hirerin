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

    async def close(self):
        if not self.result.done() or self.result.cancelled():
            self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)
        if self.result.done() and not self.result.cancelled():
            self.result.exception()


class SpeechInput:
    def __init__(self, settings, on_speech, on_result, on_error, metric, vad=None, stt_slots=None):
        self.settings = settings
        self.on_speech, self.on_result, self.on_error, self.metric = on_speech, on_result, on_error, metric
        self.vad = vad or VAD()
        self.stt_slots = stt_slots
        self.pending = bytearray()
        self.preroll = deque(maxlen=6)
        self.capture = None
        self.voiced = self.silence = self.duration = 0
        self.finalizers = set()
        self.closed = False
        self.result_lock = asyncio.Lock()
        self.segments = []
        self.pending_id = None
        self.starting = False

    @property
    def busy(self):
        current = asyncio.current_task()
        return (
            self.starting
            or self.capture is not None
            or any(task is not current and not task.done() for task in self.finalizers)
        )

    async def feed(self, pcm):
        if not pcm or len(pcm) % 2 or len(pcm) > 6400:
            raise ProviderError("invalid_audio_frame")
        self.pending.extend(pcm)
        while len(self.pending) >= 1024:
            frame = bytes(self.pending[:1024])
            del self.pending[:1024]
            speech = await asyncio.to_thread(self.vad.probability, frame)
            self.voiced = self.voiced + 0.032 if speech >= 0.7 else 0
            if self.capture is None:
                self.preroll.append(frame)
                if self.voiced >= 0.128:
                    if len(self.finalizers) >= 2:
                        raise ProviderError("too_many_pending_captures")
                    self.starting = True
                    try:
                        await self.on_speech()
                        self.capture = Capture(self.settings.gnani_key, self.metric, self.stt_slots)
                        for old in self.preroll:
                            self.capture.feed(old)
                        self.preroll.clear()
                        self.silence, self.duration = 0, 0.128
                    finally:
                        self.starting = False
            else:
                self.capture.feed(frame)
                self.duration += 0.032
                self.silence = self.silence + 0.032 if speech < 0.7 else 0
                if self.silence >= 1.1 or self.duration >= 90:
                    await self.metric("turn_detection_ms", self.silence * 1000)
                    capture, self.capture = self.capture, None
                    self.voiced = 0
                    task = asyncio.create_task(self._finish(capture))
                    self.finalizers.add(task)
                    task.add_done_callback(self.finalizers.discard)

    async def _finish(self, capture):
        # Arrival ordering is not conversation ordering: finalizers commit serially.
        async with self.result_lock:
            try:
                text, metadata = await capture.finish()
                if not self.closed:
                    if (
                        sum(len(part) + 1 for part, _ in self.segments) + len(text)
                        > self.settings.max_answer_chars
                    ):
                        raise ProviderError("answer_too_long", "Please split this answer into shorter parts.")
                    if not self.segments:
                        self.pending_id = identifier()
                    self.segments.append((text, metadata))
                    # A previous endpoint can finish after speech has resumed.
                    # Wait for that continuation instead of answering the stale prefix.
                    if not self.busy:
                        await self._result()
            except ProviderError as exc:
                if not self.closed:
                    if self.segments:
                        await self._result(incomplete=True)
                    await self.on_error(exc)
            finally:
                await capture.close()

    async def _result(self, incomplete=False):
        segments = self.segments
        metadata = dict(segments[0][1])
        metadata["input_request_id"] = self.pending_id
        metadata["uncertain"] = any(part.get("uncertain", False) for _, part in segments)
        if len(segments) > 1:
            metadata["boundary"] = "continued_capture"
        if incomplete:
            metadata["continuation_incomplete"] = True
            metadata["uncertain"] = True
        try:
            await self.on_result(" ".join(text for text, _ in segments), metadata)
        except ProviderError as exc:
            self.segments, self.pending_id = [], None
            if not self.closed:
                await self.on_error(exc)
        else:
            self.segments, self.pending_id = [], None

    async def close(self):
        self.closed = True
        if self.capture:
            await self.capture.close()
        for task in self.finalizers:
            task.cancel()
        await asyncio.gather(*self.finalizers, return_exceptions=True)
        async with self.result_lock:
            if self.segments:
                await self._result(incomplete=True)
        self.capture = None

    async def finish_pending(self):
        if self.capture:
            if self.pending:
                self.capture.feed(bytes(self.pending).ljust(1024, b"\0"))
                self.pending.clear()
            capture, self.capture = self.capture, None
            task = asyncio.create_task(self._finish(capture))
            self.finalizers.add(task)
            task.add_done_callback(self.finalizers.discard)
        await asyncio.gather(*list(self.finalizers))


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
