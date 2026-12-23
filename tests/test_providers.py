import json
from contextlib import aclosing
from dataclasses import replace

import httpx
import pytest
from conftest import query

from backend.models import EvidenceAudit, PlanProposal
from backend.providers import Models, ProviderError
from backend.seed import example_plan


@pytest.mark.parametrize("cancel", [False, True])
def test_partial_stream_usage_keeps_shared_capacity_reserved_until_completion(client, monkeypatch, cancel):
    class Content(httpx.AsyncByteStream):
        async def __aiter__(self):
            for event in [
                {
                    "candidates": [{"content": {"parts": [{"text": "First"}]}}],
                    "usageMetadata": {"totalTokenCount": 8},
                },
                {"candidates": [{"finishReason": "STOP"}], "usageMetadata": {"totalTokenCount": 12}},
            ]:
                yield ("data: " + json.dumps(event) + "\n\n").encode()

    model = adapter(client, monkeypatch, lambda request: httpx.Response(200, stream=Content()))
    messages = [{"role": "user", "content": "Fixture"}]
    estimate = Models._estimate_input_tokens(messages) + 384

    async def run():
        try:
            async with aclosing(model.stream(messages, provider="gemini")) as stream:
                assert await anext(stream) == "First"
                row = await client.app.state.store.one(
                    "SELECT tokens FROM quota_reservations WHERE pool='gemini:shared'"
                )
                assert row["tokens"] == estimate
                pool = model.pools["gemini:shared"]
                wait, reservation = await model._reserve(pool, pool.tpm - estimate + 1, reserve=False)
                assert wait > 0 and reservation is None
                if not cancel:
                    assert [chunk async for chunk in stream] == []
            row = await client.app.state.store.one(
                "SELECT tokens FROM quota_reservations WHERE pool='gemini:shared'"
            )
            assert row["tokens"] == (estimate if cancel else 12)
            assert model.pools["gemini:shared"].inflight == 0
        finally:
            await model.close()

    client.portal.call(run)


@pytest.mark.parametrize("terminal_usage", [False, True])
def test_only_confirmed_terminal_usage_releases_unused_reservation(client, monkeypatch, terminal_usage):
    events = [
        {
            "candidates": [
                {
                    "content": {"parts": [{"text": "First"}]},
                    **({"finishReason": "STOP"} if terminal_usage else {}),
                }
            ],
            "usageMetadata": {"totalTokenCount": 8},
        },
        {"candidates": [{"finishReason": "STOP"}]},
    ]
    content = "".join("data: " + json.dumps(event) + "\n\n" for event in events)
    model = adapter(client, monkeypatch, lambda request: httpx.Response(200, text=content))
    messages = [{"role": "user", "content": "Fixture"}]
    estimate = Models._estimate_input_tokens(messages) + 384

    async def run():
        try:
            async with aclosing(model.stream(messages, provider="gemini")) as stream:
                assert await anext(stream) == "First"
                if not terminal_usage:
                    assert [chunk async for chunk in stream] == []
            row = await client.app.state.store.one(
                "SELECT tokens FROM quota_reservations WHERE pool='gemini:shared'"
            )
            assert row["tokens"] == (8 if terminal_usage else estimate)
            assert model.pools["gemini:shared"].inflight == 0
        finally:
            await model.close()

    client.portal.call(run)


def adapter(client, monkeypatch, handler):
    monkeypatch.delenv("GROQ_CREDENTIALS", raising=False)
    monkeypatch.delenv("GEMINI_CREDENTIALS", raising=False)
    settings = replace(
        client.app.state.settings,
        groq_key="fixture-groq",
        gemini_key="fixture-gemini",
        gnani_key="fixture-speech",
    )
    return Models(settings, client.app.state.store, transport=httpx.MockTransport(handler))


@pytest.mark.parametrize("provider", ["groq", "gemini"])
def test_live_stream_preserves_provider_specific_output_budget(client, monkeypatch, provider):
    calls = []

    def handler(request):
        calls.append(json.loads(request.content))
        if provider == "groq":
            event = {"choices": [{"delta": {"content": "Question?"}, "finish_reason": "stop"}]}
        else:
            event = {"candidates": [{"content": {"parts": [{"text": "Question?"}]}, "finishReason": "STOP"}]}
        return httpx.Response(200, text="data: " + json.dumps(event) + "\n\n")

    model = adapter(client, monkeypatch, handler)
    messages = [
        {
            "role": "user",
            "content": json.dumps(
                {
                    "competencies": [{}] * 12,
                    "state": {"finish_review_required": True},
                }
            ),
        }
    ]

    async def run():
        try:
            assert [s async for s in model.stream(messages, provider=provider)] == ["Question?"]
        finally:
            await model.close()

    client.portal.call(run)
    assert len(calls) == 1
    assert (
        calls[0]["max_completion_tokens"]
        if provider == "groq"
        else calls[0]["generationConfig"]["maxOutputTokens"]
    ) == (1024 if provider == "groq" else 384)


def test_compact_plan_wire_schema_still_enforces_local_limits_and_original_retry_budget(client, monkeypatch):
    calls = []
    original_schema = PlanProposal.model_json_schema()

    def handler(request):
        body = json.loads(request.content)
        calls.append(body)
        wire = body["generationConfig"]["responseJsonSchema"]
        assert "maxLength" not in json.dumps(wire) and "maxItems" not in json.dumps(wire)
        assert body["generationConfig"]["maxOutputTokens"] == 3000
        plan = example_plan().model_dump()
        if len(calls) == 1:
            plan["competencies"][0]["weight"] = 0
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {"content": {"parts": [{"text": json.dumps({"plan": plan, "assumptions": []})}]}}
                ],
                "usageMetadata": {"totalTokenCount": 20},
            },
        )

    model = adapter(client, monkeypatch, handler)

    async def run():
        try:
            result = await model.structured(
                [{"role": "user", "content": "Synthetic plan"}], PlanProposal, compact_schema=True
            )
            assert result.plan.competencies[0].weight == 1
        finally:
            await model.close()

    client.portal.call(run)
    assert len(calls) == 2
    assert PlanProposal.model_json_schema() == original_schema and "maxLength" in json.dumps(original_schema)


def test_transient_http_retry_and_schema_repair_share_two_request_budget(client, monkeypatch):
    calls = []

    async def handler(request):
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(503, json={"error": "synthetic temporary failure"})
        return httpx.Response(
            200,
            json={
                "candidates": [{"content": {"parts": [{"text": '{"unsupported":[]}'}]}}],
                "usageMetadata": {"totalTokenCount": 12},
            },
        )

    model = adapter(client, monkeypatch, handler)

    async def run():
        try:
            result = await model.structured(
                [{"role": "user", "content": "Audit a synthetic claim."}], EvidenceAudit
            )
            assert result.unsupported == []
        finally:
            await model.close()

    client.portal.call(run)
    assert len(calls) == 2
    assert len(query(client, "SELECT * FROM quota_reservations WHERE pool='gemini:shared'")) == 2


def test_duplicate_json_keys_are_repaired_once_then_rejected(client, monkeypatch):
    count = 0

    async def handler(request):
        nonlocal count
        count += 1
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {"content": {"parts": [{"text": '{"unsupported":[],"unsupported":["forged"]}'}]}}
                ]
            },
        )

    model = adapter(client, monkeypatch, handler)

    async def run():
        try:
            with pytest.raises(ProviderError) as error:
                await model.structured([{"role": "user", "content": "Fixture"}], EvidenceAudit)
            assert error.value.code == "invalid_model_output"
        finally:
            await model.close()

    client.portal.call(run)
    assert count == 2


def test_429_sets_shared_cooldown_and_never_retries_immediately(client, monkeypatch):
    calls = []

    async def handler(request):
        calls.append(request)
        return httpx.Response(429, headers={"retry-after": "2"}, json={"error": "synthetic limit"})

    model = adapter(client, monkeypatch, handler)

    async def run():
        try:
            for _ in range(2):
                with pytest.raises(ProviderError):
                    _ = [chunk async for chunk in model.stream([{"role": "user", "content": "Fixture"}])]
        finally:
            await model.close()

    client.portal.call(run)
    assert len(calls) == 1
    assert query(client, "SELECT * FROM quota_cooldowns WHERE pool='groq:shared'")


def test_two_keys_in_one_project_have_one_budget(client, monkeypatch):
    monkeypatch.setenv(
        "GROQ_CREDENTIALS",
        json.dumps([{"key": "first", "pool": "same-project"}, {"key": "second", "pool": "same-project"}]),
    )
    settings = replace(client.app.state.settings, groq_key="", gemini_key="", gnani_key="fixture-speech")
    model = Models(
        settings, client.app.state.store, transport=httpx.MockTransport(lambda request: httpx.Response(500))
    )

    async def run():
        try:
            assert len(model.pools) == 1
            pool = model.pools["groq:same-project"]
            assert len(pool.keys) == 2
            _, reservation = await model._reserve(pool, pool.tpm)
            assert reservation
            wait, second = await model._reserve(pool, 1)
            assert wait > 0 and second is None
        finally:
            await model.close()

    client.portal.call(run)


def test_reported_usage_settles_reservation_and_foreground_permits_release(client, monkeypatch):
    async def handler(request):
        content = (
            "data: "
            + json.dumps({"choices": [{"delta": {"content": "Hello."}}]})
            + "\n\ndata: "
            + json.dumps({"choices": [], "usage": {"total_tokens": 11}})
            + "\n\ndata: [DONE]\n\n"
        )
        return httpx.Response(200, text=content)

    model = adapter(client, monkeypatch, handler)

    async def run():
        try:
            assert (
                "".join([chunk async for chunk in model.stream([{"role": "user", "content": "Fixture"}])])
                == "Hello."
            )
            assert model.pools["groq:shared"].inflight == 0
            assert model.pools["groq:shared"].foreground_waiters == 0
        finally:
            await model.close()

    client.portal.call(run)
    assert query(client, "SELECT tokens FROM quota_reservations WHERE pool='groq:shared'")[0]["tokens"] == 11


@pytest.mark.parametrize("provider", ["groq", "gemini"])
def test_truncated_generation_is_a_failure_even_without_spoken_content(client, monkeypatch, provider):
    async def handler(request):
        event = (
            {"choices": [{"delta": {}, "finish_reason": "length"}]}
            if provider == "groq"
            else {"candidates": [{"finishReason": "MAX_TOKENS"}]}
        )
        return httpx.Response(200, text="data: " + json.dumps(event) + "\n\n")

    model = adapter(client, monkeypatch, handler)

    async def run():
        try:
            with pytest.raises(ProviderError) as error:
                _ = [
                    chunk
                    async for chunk in model.stream(
                        [{"role": "user", "content": "Fixture"}], provider=provider
                    )
                ]
            assert error.value.code == "incomplete_generation"
            assert all(pool.inflight == 0 for pool in model.pools.values())
        finally:
            await model.close()

    client.portal.call(run)


def test_compact_audit_schema_keeps_enums_and_local_condition_validation(client, monkeypatch):
    original = EvidenceAudit.model_json_schema()
    calls = []

    def handler(request):
        body = json.loads(request.content)
        calls.append(body)
        wire = json.dumps(body["generationConfig"]["responseJsonSchema"])
        assert "minItems" not in wire and "maxItems" not in wire and "maxLength" not in wire
        assert "interviewer_only" in wire and '"equivalent"' in wire
        assert body["generationConfig"]["maxOutputTokens"] == 3000
        value = (
            {"checks": [{"target": "criterion", "identity": "c", "description": "Anchor", "conditions": []}]}
            if len(calls) == 1
            else {"checks": []}
        )
        return httpx.Response(
            200, json={"candidates": [{"content": {"parts": [{"text": json.dumps(value)}]}}]}
        )

    model = adapter(client, monkeypatch, handler)

    async def run():
        try:
            audit = await model.structured(
                [{"role": "user", "content": "Synthetic audit"}], EvidenceAudit, compact_schema=True
            )
            assert audit.checks == []
        finally:
            await model.close()

    client.portal.call(run)
    assert len(calls) == 2 and EvidenceAudit.model_json_schema() == original


def test_groq_strict_schema_requires_defaulted_fields_and_nested_objects(client, monkeypatch):
    seen = []

    def response(request):
        body = json.loads(request.content)
        seen.append(body)
        schema = body["response_format"]["json_schema"]["schema"]

        def check(value):
            if isinstance(value, dict):
                if value.get("type") == "object" and "properties" in value:
                    assert set(value["required"]) == set(value["properties"])
                    assert value["additionalProperties"] is False
                for child in value.values():
                    check(child)
            elif isinstance(value, list):
                for child in value:
                    check(child)

        check(schema)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"message": {"content": '{"unsupported": [], "checks": []}'}, "finish_reason": "stop"}
                ]
            },
        )

    model = adapter(client, monkeypatch, response)

    async def run():
        try:
            return await model.structured(
                [{"role": "user", "content": "Synthetic audit"}], EvidenceAudit, provider="groq"
            )
        finally:
            await model.close()

    report = client.portal.call(run)
    assert report.unsupported == report.checks == [] and len(seen) == 1
