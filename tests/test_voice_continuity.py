"""Logical-answer acceptance tests; all providers are deterministic unless explicitly marked live."""

import asyncio
import json
import math
from dataclasses import replace

import httpx
import pytest

from backend.config import Settings
from backend.providers import ProviderError
from backend.recognition import SpeechRecovery
from backend.turn_detection import Endpoint
from backend.voice import Capture, SpeechInput


async def noop(*args, **kwargs):
    pass


class VAD:
    def probability(self, frame):
        return 0.9 if frame[:2] != b"\0\0" else 0


class Detector:
    available = True

    async def assess(self, pcm):
        return Endpoint("COMPLETE", 0, 0.99)


def make_input(
    monkeypatch, *, failures=(), smart=True, recovery_error=False, rotation=50, per_answer_failure=False
):
    captures, answers, checkpoints, notices, errors = [], [], [], [], []
    frame_ids = []
    failures = set(failures)
    failed_answers = set()

    def words(frames):
        # Consecutive unique words make omissions, duplicates and ordering errors observable.
        return " ".join(f"w{int.from_bytes(f[:2], 'little')}" for f in frames if f[:2] != b"\0\0")

    class FakeCapture:
        def __init__(self, *args):
            self.capture_id = f"capture-{len(captures)}"
            self.frames = []
            self.finalized = {}
            self.events = []
            self.on_update = None
            self.buffer = []
            self.closed = False
            self.failed = False
            self.final_count = 0
            captures.append(self)

        def configure(self, settings, on_update, context):
            self.on_update = on_update
            self.answer_id = context["answer_id"]

        def feed(self, frame):
            count = sum(len(c.frames) for c in captures)
            if count in failures or (
                per_answer_failure and len(self.frames) == 312 and self.answer_id not in failed_answers
            ):
                failures.discard(count)
                failed_answers.add(self.answer_id)
                self.failed = True
                raise ProviderError("stt_closed_early")
            self.frames.append(frame)
            self.buffer.append(frame)
            if len(self.frames) % 625 == 0:
                self.final_count = len(self.frames)
                self.on_update(self)  # provider checkpoint ~20s, not a turn boundary

        def snapshot(self):
            return {
                "text": words(self.frames[: self.final_count]),
                "frames": len(self.frames),
                "uncertain": False,
                "provider_segments": [],
                "events": [],
            }

        def recovery_pcm(self):
            return b"".join(self.frames)

        async def finish(self):
            if self.failed:
                raise ProviderError("stt_closed_early")
            return words(self.frames), {"source": "fixture", "uncertain": False}

        def partial(self):
            return words(self.frames[: self.final_count]), {"uncertain": True}

        async def close(self):
            self.closed = True

    class Recovery:
        async def transcribe(self, pcm):
            if recovery_error:
                raise ProviderError("stt_recovery_http_503")
            await asyncio.sleep(0)
            return words([pcm[i : i + 1024] for i in range(0, len(pcm), 1024)])

    async def result(text, metadata):
        answers.append((text, metadata))

    async def checkpoint(text, metadata):
        checkpoints.append((text, metadata))

    async def notice(code):
        notices.append(code)

    async def error(exc):
        errors.append(exc.code)

    monkeypatch.setattr("backend.voice.Capture", FakeCapture)
    detector = Detector()
    detector.available = smart is True
    if smart == "failed":

        async def failed(pcm):
            return Endpoint("FALLBACK", 0)

        detector.assess = failed
    s = SpeechInput(
        replace(Settings(), smart_turn_enabled=False, stt_rotation_seconds=rotation),
        noop,
        result,
        error,
        noop,
        vad=VAD(),
        endpoint=detector,
        on_checkpoint=checkpoint,
        on_notice=notice,
        recovery=Recovery(),
    )
    return s, captures, answers, checkpoints, notices, errors, frame_ids


async def speak(s, count, start=1):
    for i in range(start, start + count):
        await s.feed(i.to_bytes(2, "little") * 512)


async def stop(s):
    for _ in range(65):
        await s.feed(bytes(1024))
        await asyncio.sleep(0)
    if s.decision:
        await s.decision
    await asyncio.gather(*list(s.finalizers))
    if s.checkpoint_task:
        await s.checkpoint_task


@pytest.mark.parametrize(
    "seconds,smart,failures",
    [
        (180, True, ()),
        (300, False, ()),
        (180, "failed", ()),
        (180, True, (312,)),
        (300, False, (1530,)),
        (300, True, (1875, 3750)),
    ],
)
async def test_long_answer_has_every_word_once_in_order(monkeypatch, seconds, smart, failures):
    s, captures, answers, checkpoints, notices, errors, _ = make_input(
        monkeypatch,
        failures=failures,
        smart=smart,
    )
    count = math.ceil(seconds / 0.032)
    try:
        await speak(s, count)
        assert answers == [], "Transport lifecycle released the conversational floor"
        assert checkpoints and len(checkpoints[-1][0].split()) > 500
        await stop(s)
        assert len(answers) == 1
        assert answers[0][0].split() == [f"w{i}" for i in range(1, count + 1)]
        assert not answers[0][1]["uncertain"] and not notices and not errors
        assert len({r["capture_id"] for r in answers[0][1]["recognition_segments"]}) == len(captures)
    finally:
        await s.close()
    assert all(c.closed and not c.buffer for c in captures)


async def test_exhaustion_preserves_progress_and_identifies_the_missing_window(monkeypatch):
    s, captures, answers, checkpoints, notices, errors, _ = make_input(
        monkeypatch,
        failures=(1400,),
        recovery_error=True,
    )
    try:
        await speak(s, 3000)
        assert not answers and notices == ["speech_unavailable"] and not errors
        await stop(s)
        assert len(answers) == 1
        assert answers[0][0].split() == [f"w{i}" for i in list(range(1, 1251)) + list(range(1401, 3001))]
        assert not any(f"w{i}" in answers[0][0].split() for i in range(1251, 1401))
        records = answers[0][1]["recognition_segments"]
        failed = next(r for r in records if r["state"] == "gap")
        assert failed["unavailable_range"][0] < failed["unavailable_range"][1]
        assert failed["recovery_failure"] == "stt_recovery_http_503"
        assert answers[0][1]["continuation_incomplete"] and answers[0][1]["uncertain"]
        assert any(r["state"] == "final" and not r["uncertain"] for r in records)
        assert checkpoints
    finally:
        await s.close()


async def test_buffer_is_separate_bounded_and_overflow_is_explicit():
    c = Capture("fixture", noop)
    try:
        c.configure(replace(Settings(), stt_buffer_seconds=20), None, {})
        # No network: suppress its newly scheduled worker before it starts.
        c.task.cancel()
        await asyncio.gather(c.task, return_exceptions=True)
        c.buffer.extend([bytes(1024)] * 1000)
        c.accepted_frames = 1000
        assert len(c.buffer) == 625 and c.frames.maxsize == 64
        with pytest.raises(ProviderError) as e:
            c.recovery_pcm()
        assert e.value.code == "stt_recovery_buffer_exhausted"
    finally:
        await c.close()


@pytest.mark.parametrize(
    "status,truncated,success,text,valid",
    [
        (200, False, True, "recognized", True),
        (200, True, True, "cut", False),
        (200, False, False, "failed", False),
        (200, False, True, "", False),
        (401, False, False, "", False),
    ],
)
async def test_rest_contract_and_resource_cleanup(status, truncated, success, text, valid):
    calls = []

    def handler(request):
        calls.append(request)
        assert request.url.path == "/stt/v3"
        assert request.headers["x-api-key-id"] == "fixture"
        assert b'name="audio_file"' in request.content and b"RIFF" in request.content
        assert b'name="language_code"\r\n\r\nen-IN' in request.content
        return httpx.Response(status, json={"success": success, "transcript": text, "truncated": truncated})

    r = SpeechRecovery(replace(Settings(), gnani_key="fixture"), transport=httpx.MockTransport(handler))
    try:
        if valid:
            assert await r.transcribe(bytes(32000)) == text
        else:
            with pytest.raises(ProviderError):
                await r.transcribe(bytes(32000))
        assert r.slots._value == 1 and len(calls) == 1
    finally:
        await r.close()


async def test_five_simultaneous_recoveries_are_bounded_and_cancellable():
    active = peak = 0
    entered, release = asyncio.Event(), asyncio.Event()

    async def handler(request):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        entered.set()
        try:
            await release.wait()
            return httpx.Response(200, json={"success": True, "transcript": "saved"})
        finally:
            active -= 1

    r = SpeechRecovery(Settings(), transport=httpx.MockTransport(handler))
    jobs = [asyncio.create_task(r.transcribe(bytes(32000))) for _ in range(5)]
    try:
        await entered.wait()
        jobs[1].cancel()
        release.set()
        results = await asyncio.gather(*jobs, return_exceptions=True)
        assert sum(value == "saved" for value in results) == 4
        assert isinstance(results[1], asyncio.CancelledError)
        assert peak == 1 and active == 0 and r.slots._value == 1
    finally:
        await r.close()


async def test_ordered_duplicate_and_conflicting_finals_checkpoint_once(monkeypatch):
    committed = asyncio.Event()
    updates = []

    class Socket:
        close_code, close_reason = 1000, "normal"

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def recv(self):
            return json.dumps({"type": "connected", "config": {"sample_rate": 16000, "chunk_size": 512}})

        async def send(self, value):
            if isinstance(value, str):
                committed.set()

        async def __aiter__(self):
            await committed.wait()
            for index, text in [(2, "second"), (1, "first"), (2, "second"), (1, "altered")]:
                yield json.dumps(
                    {"type": "transcript", "segment_index": index, "text": text, "is_final": True}
                )
            await asyncio.Event().wait()

    monkeypatch.setattr("backend.voice.connect", lambda *a, **k: Socket())
    c = Capture("fixture", noop)
    c.configure(Settings(), lambda capture: updates.append(capture.snapshot()), {})
    try:
        text, meta = await c.finish()
        assert text == "first second" and meta["uncertain"]
        assert sum(e["event"] == "segment_final" for e in c.events) == 2
        assert any(e["event"] == "conflicting_final" for e in c.events)
    finally:
        await c.close()


def test_checkpoint_revisions_owner_fence_continuation_and_finish(client):
    from conftest import consent, published, query

    from backend.db import Conflict

    _, share = published(client)
    attempt = consent(client, share)
    store = client.app.state.store

    async def run():
        await store.claim(attempt["id"], "owner")
        await store.start(attempt["id"], "owner")
        base = {
            "voice_answer_id": "a" * 32,
            "voice_revision": 1,
            "recognition_segments": [
                {
                    "capture_id": "c",
                    "state": "streaming",
                    "text": "prefix",
                    "start_sample": 0,
                    "end_sample": 320000,
                }
            ],
            "uncertain": False,
        }
        row, changed = await store.save_voice_answer(attempt["id"], "owner", "prefix", 1000, base)
        assert changed and row["metadata"]["completion_state"] == "recognizing"
        final = {**base, "voice_revision": 3}
        row, _ = await store.save_voice_answer(
            attempt["id"], "owner", "prefix complete", 2000, final, final=True
        )
        stale, changed = await store.save_voice_answer(attempt["id"], "owner", "prefix", 1000, base)
        assert not changed and stale["text"] == "prefix complete"
        _, changed = await store.save_voice_answer(
            attempt["id"], "owner", "prefix complete", 2000, final, final=True
        )
        assert not changed
        with pytest.raises(Conflict):
            await store.save_voice_answer(
                attempt["id"], "other-owner", "overwrite", 3000, {**final, "voice_revision": 99}
            )
        # A genuine continuation, before an intervening heard question, retains the existing turn ID.
        continuation = {**base, "voice_answer_id": "b" * 32, "voice_revision": 1}
        continued, _ = await store.save_voice_answer(
            attempt["id"], "owner", "and continuation", 3000, continuation
        )
        assert continued["id"] == row["id"] and continued["text"] == "prefix complete and continuation"
        late, changed = await store.save_voice_answer(
            attempt["id"], "owner", "late old result", 4000, {**final, "voice_revision": 100}
        )
        assert not changed and late["text"] == continued["text"]
        await store.finish(attempt["id"], "candidate_end", "owner")
        with pytest.raises(Conflict):
            await store.save_voice_answer(
                attempt["id"], "owner", "late", 5000, {**continuation, "voice_revision": 2}
            )

    client.portal.call(run)
    rows = query(client, "SELECT text,metadata FROM turns WHERE attempt_id=%s", (attempt["id"],))
    assert len(rows) == 1 and rows[0]["text"] == "prefix complete and continuation"
    assert rows[0]["metadata"]["completion_state"] == "incomplete"


def test_reconnect_to_checkpoint_listens_without_replaying_question(client, monkeypatch):
    from conftest import TextInput, consent, published, query
    from test_reliability import socket

    restored = []

    class Input(TextInput):
        def restore(self, turn):
            restored.append(turn)
            self.holding = self.waiting = True

    monkeypatch.setattr("backend.session.SpeechInput", Input)
    _, share = published(client)
    attempt = consent(client, share)
    store = client.app.state.store

    async def crash_state():
        await store.claim(attempt["id"], "old-owner")
        await store.start(attempt["id"], "old-owner")
        question = await store.save_question(
            attempt["id"],
            "old-owner",
            "question",
            "The original question?",
            1,
            {"action": "ask", "objective_id": "reliable-writes"},
        )
        await store.execute(
            "UPDATE turns SET heard_text=text,delivery='delivered' WHERE id=%s", (question["id"],)
        )
        await store.save_voice_answer(
            attempt["id"],
            "old-owner",
            "recognized before crash",
            2000,
            {
                "voice_answer_id": "c" * 32,
                "voice_revision": 1,
                "recognition_segments": [],
                "uncertain": False,
            },
        )
        await store.release(attempt["id"], "old-owner")

    client.portal.call(crash_state)
    with socket(client, share) as ws:
        events = []
        while True:
            event = ws.receive_json()
            events.append(event)
            if event["type"] == "ready":
                break
        assert events[-1]["speech_gap"] and events[-1]["state"] == "collecting"
        assert restored[0]["text"] == "recognized before crash"
        assert not any(e["type"] in {"response", "phrase", "audio"} for e in events)
        assert client.app.state.models.calls == []
        ws.send_json({"type": "end"})
        while ws.receive_json()["type"] != "completed":
            pass
    rows = query(
        client, "SELECT text FROM turns WHERE attempt_id=%s AND speaker='interviewer'", (attempt["id"],)
    )
    assert [r["text"] for r in rows] == ["The original question?"]


async def test_five_answers_remain_isolated_through_simultaneous_rollover_and_recovery(monkeypatch):
    first, captures, first_answers, _, notices, errors, _ = make_input(
        monkeypatch,
        per_answer_failure=True,
        smart=False,
    )
    inputs, outputs = [first], [first_answers]
    for _ in range(4):
        output = []
        outputs.append(output)

        async def result(text, metadata, output=output):
            output.append((text, metadata))

        async def checkpoint(*args):
            pass

        detector = Detector()
        detector.available = False
        inputs.append(
            SpeechInput(
                first.settings,
                noop,
                result,
                noop,
                noop,
                vad=VAD(),
                endpoint=detector,
                on_checkpoint=checkpoint,
                recovery=first.recovery,
            )
        )
    try:
        for frame in range(1, 1601):
            for session, s in enumerate(inputs):
                await s.feed((frame + session * 10000).to_bytes(2, "little") * 512)
        assert not any(outputs)
        await asyncio.gather(*(stop(s) for s in inputs))
        for session, output in enumerate(outputs):
            assert len(output) == 1
            assert output[0][0].split() == [f"w{i + session * 10000}" for i in range(1, 1601)]
            assert not output[0][1]["uncertain"]
        assert not notices and not errors
        assert len({output[0][1]["voice_answer_id"] for output in outputs}) == 5
    finally:
        await asyncio.gather(*(s.close() for s in inputs))
    assert all(c.closed and not c.buffer for c in captures)


@pytest.mark.live
async def test_live_gnani_answer_continuity(monkeypatch):
    """Opt-in paced synthetic run; prints counts only. Never reads a microphone or writes audio."""
    import os
    import time
    import wave
    from contextlib import asynccontextmanager
    from pathlib import Path

    from backend import voice

    if os.getenv("HIRERIN_LIVE") != "1":
        pytest.skip("Set HIRERIN_LIVE=1 to spend provider quota")
    seconds = int(os.getenv("VOICE_SECONDS", "180"))
    failure_at = float(os.getenv("VOICE_FAIL_AT", "61"))
    assert 30 <= seconds <= 300
    fixture = Path(os.getenv("VOICE_FIXTURE", "tests/artifacts/voice-quality/ws-single-16000.wav"))
    assert fixture.is_file(), "Set VOICE_FIXTURE to an existing synthetic 16 kHz mono PCM16 WAV"
    with wave.open(str(fixture)) as wav:
        assert (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) == (16000, 1, 2)
        pcm = wav.readframes(wav.getnframes())
    assert pcm
    settings = replace(Settings(), stt_rotation_seconds=float(os.getenv("VOICE_ROTATION_SECONDS", "50")))
    recovery = SpeechRecovery(settings)
    original_connect = voice.connect
    sent = 0
    injected = False

    class Socket:
        def __init__(self, ws):
            self.ws = ws

        def __getattr__(self, name):
            return getattr(self.ws, name)

        def __aiter__(self):
            return self.ws.__aiter__()

        async def send(self, value):
            nonlocal sent, injected
            if isinstance(value, bytes):
                if failure_at >= 0 and sent >= failure_at * 32000 and not injected:
                    injected = True
                    raise OSError("synthetic upstream connection failure")
                sent += len(value)
            await self.ws.send(value)

    @asynccontextmanager
    async def connect(*args, **kwargs):
        async with original_connect(*args, **kwargs) as ws:
            yield Socket(ws)

    monkeypatch.setattr(voice, "connect", connect)
    answers, checkpoints, notices = [], [], []

    class HeldVAD:
        speaking = True

        def probability(self, frame):
            return 0.9 if self.speaking else 0

    async def result(text, metadata):
        answers.append((text, metadata))

    async def checkpoint(text, metadata):
        checkpoints.append(bool(text))

    async def notice(code):
        notices.append(code)

    vad = HeldVAD()
    s = SpeechInput(
        settings,
        noop,
        result,
        noop,
        noop,
        vad=vad,
        endpoint=Detector(),
        recovery=recovery,
        on_checkpoint=checkpoint,
        on_notice=notice,
        stt_slots=asyncio.Semaphore(settings.stt_streams),
    )
    audio = (pcm * math.ceil(seconds * 32000 / len(pcm)))[: seconds * 32000]
    started = time.monotonic()
    try:
        for offset in range(0, len(audio), 1024):
            await asyncio.sleep(max(0, started + offset / 32000 - time.monotonic()))
            await s.feed(audio[offset : offset + 1024].ljust(1024, b"\0"))
            assert not answers, "An STT boundary completed the live answer"
        vad.speaking = False
        for _ in range(65):
            await s.feed(bytes(1024))
            await asyncio.sleep(0.032)
        async with asyncio.timeout(25):
            if s.decision:
                await s.decision
            await asyncio.gather(*list(s.finalizers))
        assert len(answers) == 1 and answers[0][0] and not notices
        records = answers[0][1]["recognition_segments"]
        assert all(r["state"] in {"final", "recovered"} for r in records)
        assert all(a["end_sample"] == b["start_sample"] for a, b in zip(records, records[1:]))
        assert records[0]["start_sample"] == 0 and records[-1]["end_sample"] >= seconds * 16000
        assert any(checkpoints)
        assert failure_at < 0 or injected
        print(
            json.dumps(
                {
                    "seconds": seconds,
                    "injected": injected,
                    "captures": len(records),
                    "recovered": sum(r["state"] == "recovered" for r in records),
                    "chars": len(answers[0][0]),
                    "sample_coverage": "contiguous",
                }
            )
        )
    finally:
        await s.close()
        await recovery.close()


async def test_pause_at_rotation_still_allows_the_next_intentional_barge_in(monkeypatch):
    s, _, answers, _, _, _, _ = make_input(monkeypatch, smart=False)
    onsets = []

    async def speech():
        onsets.append(True)

    s.on_speech = speech
    try:
        await speak(s, 1563)  # exactly the first defensive rollover
        assert s.transport_pending
        await stop(s)
        assert len(answers) == 1 and not s.transport_pending
        await speak(s, 4, start=2000)
        assert len(onsets) == 2, "A prior rotation swallowed the next interruption"
    finally:
        await s.close()


@pytest.mark.parametrize("smart", [True, False, "failed"])
async def test_short_quiet_vad_interruption_preserves_onset_and_answer(monkeypatch, smart):
    s, captures, answers, _, _, errors, _ = make_input(monkeypatch, smart=smart)
    onsets = []

    async def confirmed():
        onsets.append(s.total_samples)

    s.on_speech = confirmed
    frames = [i.to_bytes(2, "little") * 512 for i in range(1, 5)]
    try:
        # Two silent frames plus four quiet PCM frames (far below the old
        # browser threshold). The injected VAD controls speech classification.
        await s.feed(bytes(2048))
        for frame in frames[:3]:
            await s.feed(frame)
        assert not onsets and not captures
        await s.feed(frames[3])
        assert onsets == [6 * 512]  # 128 ms of confirmed speech, no extra wait.
        assert captures[0].frames == [bytes(1024), bytes(1024), *frames]
        await stop(s)
        assert [text for text, _ in answers] == ["w1 w2 w3 w4"]
        assert not errors
    finally:
        await s.close()


@pytest.mark.parametrize("kind", ["knocks", "air_noise", "tone"])
async def test_real_silero_non_speech_does_not_trigger_interruption(monkeypatch, kind):
    import numpy as np

    from backend.voice import VAD as SileroVAD

    s, captures, _, _, _, errors, _ = make_input(monkeypatch, smart=False)
    s.vad = SileroVAD()
    onsets = []

    async def confirmed():
        onsets.append(True)

    s.on_speech = confirmed
    rng = np.random.default_rng(42)
    samples = np.zeros(16000 * 2)
    if kind == "knocks":
        for start in (0, 8000, 16000):
            t = np.arange(1600)
            samples[start : start + 1600] = 0.7 * np.exp(-t / 180) * rng.uniform(-1, 1, 1600)
    elif kind == "air_noise":
        samples = 0.12 * rng.uniform(-1, 1, len(samples))
    else:
        samples = 0.2 * np.sin(2 * np.pi * 1000 * np.arange(len(samples)) / 16000)
    pcm = (samples * 32767).astype("<i2").tobytes()
    try:
        for start in range(0, len(pcm), 1024):
            await s.feed(pcm[start : start + 1024])
        assert not onsets and not captures and not errors
    finally:
        await s.close()


async def test_disconnect_preserves_checkpoint_identity_and_known_prefix(monkeypatch):
    s, captures, answers, checkpoints, _, _, _ = make_input(monkeypatch)
    await speak(s, 1000)
    if s.checkpoint_task:
        await s.checkpoint_task
    original_id = checkpoints[-1][1]["voice_answer_id"]
    await s.close()
    assert len(answers) == 1 and answers[0][1]["voice_answer_id"] == original_id
    assert answers[0][0].split() == [f"w{i}" for i in range(1, 626)]
    assert all(meta["voice_answer_id"] == original_id for _, meta in checkpoints)
    assert answers[0][1]["continuation_incomplete"]
    assert all(c.closed and not c.buffer for c in captures)


async def test_close_cancels_finalizers_waiting_for_the_assembly_lock_and_releases_permits(monkeypatch):
    active = 0

    async def run(capture):
        nonlocal active
        active += 1
        try:
            await asyncio.Event().wait()
        finally:
            active -= 1

    monkeypatch.setattr(Capture, "_run", run)
    slots = asyncio.Semaphore(2)
    s = SpeechInput(Settings(), noop, noop, noop, noop, vad=VAD())
    captures = [Capture("fixture", noop, slots) for _ in range(2)]
    for c in captures:
        s.capture = c
        s.end_capture("segment")
    await asyncio.sleep(0.01)
    assert active == 2
    await asyncio.wait_for(s.close(), 1)
    assert active == 0 and slots._value == 2
    assert all(c.task.done() and not c.buffer and c.frames.empty() for c in captures)


@pytest.mark.parametrize("prefix", ["", "recognized prefix"])
def test_unrecoverable_answer_requests_only_missing_speech_then_accepts_continuation(client, prefix):
    from conftest import answer, consent, heard, published, query
    from test_reliability import socket
    from test_silence import listening

    _, share = published(client)
    attempt = consent(client, share)
    with socket(client, share) as ws:
        heard(ws)
        session = listening(client, attempt["id"])
        client.portal.call(
            session.answer,
            prefix,
            {
                "voice_answer_id": "d" * 32,
                "voice_revision": 1,
                "recognition_segments": [
                    {
                        "capture_id": "gap",
                        "state": "gap",
                        "text": prefix,
                        "uncertain": True,
                        "unavailable_range": [0, 320000],
                    }
                ],
                "uncertain": True,
                "continuation_incomplete": True,
            },
        )
        events = heard(ws)
        phrases = [e["text"] for e in events if e["type"] == "phrase"]
        if not prefix:
            # Modified A: never ask to repeat with a capture-error prompt; skip cleanly without LLM.
            assert not any("Some audio" in p for p in phrases)
            assert client.app.state.models.calls == []
            while True:
                ev = ws.receive_json()
                if ev["type"] == "completed":
                    break
        else:
            # When substantive recognized text exists, progress normally without a hardcoded speech_gap loop.
            assert not any("Some audio" in p for p in phrases)
            answer(ws, "I would use a unique database key.", "restated-missing-part")
            heard(ws)
            ws.send_json({"type": "end"})
            while ws.receive_json()["type"] != "completed":
                pass
    rows = query(
        client,
        "SELECT text,metadata FROM turns WHERE attempt_id=%s AND speaker='candidate' ORDER BY sequence",
        (attempt["id"],),
    )
    if not prefix:
        # No phantom empty candidate turn persisted for an empty capture.
        assert rows == []
        att = query(client, "SELECT finish_reason FROM attempts WHERE id=%s", (attempt["id"],))[0]
        assert att["finish_reason"] == "capture_unavailable_exhausted"
    else:
        assert rows[0]["text"] == prefix and rows[0]["metadata"]["continuation_incomplete"]
        assert rows[1]["text"] == "I would use a unique database key." and not rows[1]["metadata"].get(
            "uncertain"
        )


async def test_provider_commit_does_not_wait_behind_an_older_recovery(monkeypatch):
    async def run(capture):
        while True:
            frame, _ = await capture.frames.get()
            if frame is None:
                return "recognized", {"uncertain": False}

    monkeypatch.setattr(Capture, "_run", run)
    slots = asyncio.Semaphore(2)
    s = SpeechInput(Settings(), noop, noop, noop, noop, vad=VAD())
    captures = [Capture("fixture", noop, slots) for _ in range(2)]
    await s.result_lock.acquire()  # an older recovery/commit is still running
    try:
        for c in captures:
            s.capture = c
            s.end_capture("segment")
        await asyncio.sleep(0.01)
        assert all(c.result.done() and c.end_requested for c in captures)
        assert slots._value == 2  # provider resources retired before ordered assembly can run
    finally:
        s.result_lock.release()
        await s.close()
