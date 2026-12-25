import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace

import httpx
import pytest

from backend.providers import Models, ProviderError


class FakeCursor:
    def __init__(self, row):
        self._row = row

    async def fetchone(self):
        return self._row


class FakeStore:
    def __init__(self, reserve_delay=0.0):
        self.reserve_delay = reserve_delay
        self.reservations = []
        self.settled = []
        self.cooldowns = []
        self.pool = self

    @asynccontextmanager
    async def connection(self):
        yield self

    @asynccontextmanager
    async def transaction(self):
        yield None

    async def execute(self, sql, params=()):
        if "FROM quota_cooldowns" in sql:
            return FakeCursor(None)
        if "FROM quota_reservations" in sql:
            return FakeCursor({"rpm": 0, "tpm": 0, "rpd": 0, "tpd": 0, "wait": None})
        if "INSERT INTO quota_reservations" in sql:
            if self.reserve_delay:
                await asyncio.sleep(self.reserve_delay)
            self.reservations.append(params)
            return FakeCursor(None)
        if "UPDATE quota_reservations" in sql:
            self.settled.append(params)
            return FakeCursor(None)
        if "INSERT INTO quota_cooldowns" in sql:
            self.cooldowns.append(params)
            return FakeCursor(None)
        return FakeCursor(None)


class FakeEventStream(httpx.AsyncByteStream):
    def __init__(self, chunks, *, on_wait=None, block=False):
        self.chunks = chunks
        self.on_wait = on_wait
        self.block = block
        self.closed = False

    async def __aiter__(self):
        for chunk in self.chunks:
            if callable(chunk):
                chunk = await chunk()
            yield chunk
        if self.block:
            if self.on_wait:
                self.on_wait.set()
            await asyncio.Event().wait()

    async def aclose(self):
        self.closed = True


def sse(payload):
    data = payload if isinstance(payload, str) else json.dumps(payload)
    return f"data: {data}\n\n".encode()


def make_model(monkeypatch, handler, *, reserve_delay=0.0):
    monkeypatch.delenv("GROQ_CREDENTIALS", raising=False)
    monkeypatch.delenv("GEMINI_CREDENTIALS", raising=False)
    settings = SimpleNamespace(
        model_timeout=10,
        groq_key="fixture-groq",
        gemini_key="fixture-gemini",
        gnani_key="fixture-gnani",
        provider_inflight=2,
        groq_model="test-groq-model",
        gemini_model="test-gemini-model",
    )
    store = FakeStore(reserve_delay=reserve_delay)
    model = Models(settings, store, transport=httpx.MockTransport(handler))
    return model, store


async def test_stream_omitting_metric_preserves_output_and_compatibility(monkeypatch):
    chunks = [
        sse({"choices": [{"delta": {"role": "assistant", "content": ""}}]}),
        sse({"choices": [{"delta": {"content": "Hello."}}]}),
        sse({"choices": [], "usage": {"total_tokens": 7}}),
        sse("[DONE]"),
    ]

    async def handler(request):
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, stream=FakeEventStream(chunks)
        )

    model, store = make_model(monkeypatch, handler)
    try:
        output = "".join([part async for part in model.stream([{"role": "user", "content": "Hi"}])])
    finally:
        await model.close()

    assert output == "Hello."
    assert store.settled[0][0] == 7
    assert model.pools["groq:shared"].inflight == 0
    assert model.pools["groq:shared"].foreground_waiters == 0


async def test_groq_spans_record_ordered_nonnegative_and_first_content_once(monkeypatch):
    timeline = []
    recorded = []

    async def emit_metadata():
        timeline.append("metadata")
        return sse({"choices": [{"delta": {"role": "assistant", "content": ""}}]})

    async def emit_reasoning():
        timeline.append("reasoning")
        return sse({"choices": [{"delta": {"reasoning": "internal thought", "content": ""}}]})

    async def emit_usage():
        timeline.append("usage")
        return sse({"choices": [], "usage": {"total_tokens": 9}})

    async def emit_first():
        timeline.append("first_content")
        return sse({"choices": [{"delta": {"content": "Hello"}}]})

    async def emit_second():
        timeline.append("second_content")
        return sse({"choices": [{"delta": {"content": " world"}}]})

    async def emit_done():
        timeline.append("done")
        return sse("[DONE]")

    stream = FakeEventStream([emit_metadata, emit_reasoning, emit_usage, emit_first, emit_second, emit_done])

    async def handler(request):
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=stream)

    async def metric(name, ms):
        recorded.append((name, ms))
        timeline.append(f"metric:{name}")

    model, store = make_model(monkeypatch, handler, reserve_delay=0.01)
    try:
        output = "".join(
            [part async for part in model.stream([{"role": "user", "content": "Hi"}], metric=metric)]
        )
    finally:
        await model.close()

    names = [name for name, _ in recorded]
    metrics = dict(recorded)
    spans = {name: ms for name, ms in recorded if name.endswith("_ms")}
    assert output == "Hello world"
    assert names == [
        "provider_selected:groq",
        "groq_context_estimated_tokens",
        "groq_input_estimated_tokens",
        "groq_output_reserve_tokens",
        "groq_slot_wait_ms",
        "groq_http_headers_ms",
        "groq_first_content_ms",
        "groq_actual_tokens",
        "groq_usage_delta_tokens",
    ]
    assert all(isinstance(v, float) and v >= 0 for v in spans.values())
    assert spans["groq_slot_wait_ms"] > 0
    assert spans["groq_http_headers_ms"] <= spans["groq_first_content_ms"]
    assert metrics["groq_actual_tokens"] == 9
    assert timeline.index("metadata") < timeline.index("metric:groq_first_content_ms")
    assert timeline.index("reasoning") < timeline.index("metric:groq_first_content_ms")
    assert timeline.index("usage") < timeline.index("metric:groq_first_content_ms")
    assert timeline.index("first_content") < timeline.index("metric:groq_first_content_ms")
    assert timeline.index("metric:groq_first_content_ms") < timeline.index("second_content")
    assert stream.closed
    assert store.settled[0][0] == 9


async def test_gemini_spans_ignore_thought_and_metadata_and_emit_once(monkeypatch):
    timeline = []
    recorded = []

    async def emit_usage():
        timeline.append("usage")
        return sse({"usageMetadata": {"totalTokenCount": 5}})

    async def emit_thought():
        timeline.append("thought")
        return sse({"candidates": [{"content": {"parts": [{"text": "secret thought", "thought": True}]}}]})

    async def emit_empty():
        timeline.append("empty")
        return sse({"candidates": [{"content": {"parts": [{"text": ""}]}}]})

    async def emit_first():
        timeline.append("first_content")
        return sse({"candidates": [{"content": {"parts": [{"text": "Hi"}]}}]})

    async def emit_second():
        timeline.append("second_content")
        return sse({"candidates": [{"content": {"parts": [{"text": " there"}]}, "finishReason": "STOP"}]})

    stream = FakeEventStream([emit_usage, emit_thought, emit_empty, emit_first, emit_second])

    async def handler(request):
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=stream)

    async def metric(name, ms):
        recorded.append((name, ms))
        timeline.append(f"metric:{name}")

    model, store = make_model(monkeypatch, handler)
    try:
        output = "".join(
            [
                part
                async for part in model.stream(
                    [{"role": "user", "content": "Hi"}], provider="gemini", metric=metric
                )
            ]
        )
    finally:
        await model.close()

    names = [name for name, _ in recorded]
    spans = {name: ms for name, ms in recorded if name.endswith("_ms")}
    assert output == "Hi there"
    assert names == [
        "provider_selected:gemini",
        "gemini_context_estimated_tokens",
        "gemini_input_estimated_tokens",
        "gemini_output_reserve_tokens",
        "gemini_slot_wait_ms",
        "gemini_http_headers_ms",
        "gemini_first_content_ms",
        "gemini_usage_unknown",
    ]
    assert all(isinstance(v, float) and v >= 0 for v in spans.values())
    assert spans["gemini_http_headers_ms"] <= spans["gemini_first_content_ms"]
    assert timeline.index("usage") < timeline.index("metric:gemini_first_content_ms")
    assert timeline.index("thought") < timeline.index("metric:gemini_first_content_ms")
    assert timeline.index("empty") < timeline.index("metric:gemini_first_content_ms")
    assert timeline.index("first_content") < timeline.index("metric:gemini_first_content_ms")
    assert timeline.index("metric:gemini_first_content_ms") < timeline.index("second_content")
    assert stream.closed
    # The early usage event is not a terminal total; it cannot free shared capacity.
    assert len(store.settled) == 1
    assert store.settled[0][0] == store.reservations[0][2]


async def test_http_error_records_slot_and_headers_without_first_content(monkeypatch):
    recorded = []

    async def handler(request):
        return httpx.Response(429, headers={"retry-after": "5"}, json={"error": "rate limited"})

    async def metric(name, ms):
        recorded.append((name, ms))

    model, store = make_model(monkeypatch, handler)
    try:
        with pytest.raises(ProviderError) as error:
            _ = [part async for part in model.stream([{"role": "user", "content": "Hi"}], metric=metric)]
    finally:
        await model.close()

    assert error.value.code == "provider_quota"
    assert [name for name, _ in recorded] == [
        "provider_selected:groq",
        "groq_context_estimated_tokens",
        "groq_input_estimated_tokens",
        "groq_output_reserve_tokens",
        "groq_slot_wait_ms",
        "groq_http_headers_ms",
    ]
    assert all(isinstance(ms, float) and ms >= 0 for name, ms in recorded if name.endswith("_ms"))
    assert store.cooldowns
    assert model.pools["groq:shared"].inflight == 0
    assert model.pools["groq:shared"].foreground_waiters == 0


async def test_cancellation_after_headers_closes_response_and_leaves_slot(monkeypatch):
    recorded = []
    waiting = asyncio.Event()
    stream = FakeEventStream([], on_wait=waiting, block=True)

    async def handler(request):
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=stream)

    async def metric(name, ms):
        recorded.append((name, ms))

    model, _ = make_model(monkeypatch, handler)
    try:

        async def consume():
            return [part async for part in model.stream([{"role": "user", "content": "Hi"}], metric=metric)]

        task = asyncio.create_task(consume())
        await asyncio.wait_for(waiting.wait(), timeout=2)
        assert model.pools["groq:shared"].inflight == 1
        assert [name for name, _ in recorded] == [
            "provider_selected:groq",
            "groq_context_estimated_tokens",
            "groq_input_estimated_tokens",
            "groq_output_reserve_tokens",
            "groq_slot_wait_ms",
            "groq_http_headers_ms",
        ]
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        await model.close()

    assert stream.closed
    assert model.pools["groq:shared"].inflight == 0
    assert model.pools["groq:shared"].foreground_waiters == 0


async def test_cancellation_after_first_content_closes_response_and_leaves_slot(monkeypatch):
    recorded = []
    waiting = asyncio.Event()
    got_first = asyncio.Event()
    stream = FakeEventStream(
        [sse({"candidates": [{"content": {"parts": [{"text": "First"}]}}]})],
        on_wait=waiting,
        block=True,
    )

    async def handler(request):
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=stream)

    async def metric(name, ms):
        recorded.append((name, ms))

    model, _ = make_model(monkeypatch, handler)
    received = []
    try:

        async def consume():
            async for part in model.stream(
                [{"role": "user", "content": "Hi"}], provider="gemini", metric=metric
            ):
                received.append(part)
                got_first.set()

        task = asyncio.create_task(consume())
        await asyncio.wait_for(got_first.wait(), timeout=2)
        await asyncio.wait_for(waiting.wait(), timeout=2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        await model.close()

    assert received == ["First"]
    assert [name for name, _ in recorded] == [
        "provider_selected:gemini",
        "gemini_context_estimated_tokens",
        "gemini_input_estimated_tokens",
        "gemini_output_reserve_tokens",
        "gemini_slot_wait_ms",
        "gemini_http_headers_ms",
        "gemini_first_content_ms",
    ]
    assert all(isinstance(ms, float) and ms >= 0 for name, ms in recorded if name.endswith("_ms"))
    assert stream.closed
    assert model.pools["gemini:shared"].inflight == 0
    assert model.pools["gemini:shared"].foreground_waiters == 0
