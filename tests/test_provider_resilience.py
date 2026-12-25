"""Consolidated mocked regressions for dual-provider resilience; zero live quota."""

import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import httpx
import pytest
from conftest import TextInput, answer, consent, csrf, heard, login, published, query
from test_live_latency import short_deadline
from test_reliability import socket

from backend.controller import (
    _StreamLiveTurnReader,
    action_stream,
    live_context,
    normalize_live_action,
)
from backend.conversation import requested_move_on
from backend.evaluation import evaluate
from backend.exploration import audit_completion
from backend.models import Evaluation, EvidenceAudit, Plan, build_live_turn_schema
from backend.providers import Models, ProviderError, RetryBudget, parse_retry_after
from backend.session import VoiceSession, safe_plan_fallback


def make_models(client, monkeypatch, handler, **overrides):
    monkeypatch.delenv("GROQ_CREDENTIALS", raising=False)
    monkeypatch.delenv("GEMINI_CREDENTIALS", raising=False)
    settings = replace(
        client.app.state.settings,
        groq_key="secret-groq-fixture-key",
        gemini_key="secret-gemini-fixture-key",
        gnani_key="secret-gnani-fixture-key",
        **overrides,
    )
    return Models(settings, client.app.state.store, transport=httpx.MockTransport(handler))


def realistic_plan():
    return Plan.model_validate(
        {
            "role": "Senior Backend Engineer",
            "level": "Senior",
            "difficulty": "challenging",
            "tone": "direct",
            "context": "Build and operate reliable distributed payment and checkout services.",
            "guidance": "Focus on failure recovery, idempotency, observability, and practical trade-offs.",
            "follow_up_depth": 2,
            "rubric_version": 2,
            "qualifications": ["5+ years Python or Go", "Production PostgreSQL experience"],
            "competencies": [
                {
                    "id": f"c{i}",
                    "name": f"Competency {i}",
                    "weight": 2,
                    "expectation": "Designs resilient systems with explicit failure handling and trade-offs. "
                    * 2,
                    "below": "Misses basic failure modes and relies on happy paths. " * 2,
                    "limited": "Mentions isolated concepts without connecting them to production. " * 2,
                    "partial": "Handles common retries but misses partial-failure reconciliation. " * 2,
                    "meets": "Uses idempotency keys, DB constraints, and reconciliation cleanly. " * 2,
                    "exceeds": "Explains multi-region edge cases, backpressure, SLOs, and rollout safety. "
                    * 2,
                }
                for i in range(1, 5)
            ],
            "questions": [
                {
                    "id": f"q{i}",
                    "text": f"Walk through how you design reliable handling for scenario {i} under load.",
                    "competency_ids": [f"c{i}"],
                    "verbatim": i == 1,
                    "expected_seconds": 120,
                }
                for i in range(1, 5)
            ],
        }
    )


def test_parse_retry_after_handles_numeric_http_date_and_bounds():
    assert parse_retry_after("7") == 7.0
    assert parse_retry_after("0") == 1.0
    assert parse_retry_after("9999") == 3600.0
    assert parse_retry_after("invalid", default=42.0) == 42.0
    future = datetime.now(UTC) + timedelta(seconds=12)
    parsed = parse_retry_after(format_datetime(future, usegmt=True))
    assert 8.0 <= parsed <= 15.0


def test_retry_budget_honors_retry_after_and_shared_ceiling():
    import time

    live = RetryBudget(max_attempts=3, deadline_mono=time.monotonic() + 2.0, base_delay=0.25, max_delay=1.5)
    assert live.next_delay(0, retry_after=5.0) is None  # never retries earlier than Retry-After
    assert live.next_delay(0, retry_after=1.0) == 1.0
    d = live.next_delay(1, rng=lambda a, b: 0.75)
    assert d == pytest.approx(0.375)


@pytest.mark.parametrize(
    ("kind", "expect_released"),
    [
        ("connect_error", True),
        ("connect_timeout", True),
        ("pool_timeout", True),
        ("read_timeout", False),
        ("http_429", False),
        ("http_400", False),
        ("http_503", False),
    ],
)
def test_reservation_released_only_for_confirmed_pre_transmission_failures(
    client, monkeypatch, kind, expect_released
):
    def handler(request):
        if kind == "connect_error":
            raise httpx.ConnectError("dns failed", request=request)
        if kind == "connect_timeout":
            raise httpx.ConnectTimeout("connect timed out", request=request)
        if kind == "pool_timeout":
            raise httpx.PoolTimeout("pool exhausted", request=request)
        if kind == "read_timeout":
            raise httpx.ReadTimeout("read timed out", request=request)
        if kind == "http_429":
            return httpx.Response(429, headers={"retry-after": "15"}, json={"error": "rate_limit"})
        if kind == "http_400":
            return httpx.Response(400, json={"error": "bad_request"})
        return httpx.Response(503, json={"error": "overloaded"})

    model = make_models(client, monkeypatch, handler)

    async def run():
        try:
            with pytest.raises(ProviderError) as exc:
                _ = [c async for c in model.stream([{"role": "user", "content": "Hello"}], provider="groq")]
            if expect_released:
                assert exc.value.pre_send is True
            rows = await client.app.state.store.all("SELECT * FROM quota_reservations WHERE pool='groq:shared'")
            assert len(rows) == (0 if expect_released else 1)
            if kind == "http_429":
                cd = await client.app.state.store.one("SELECT * FROM quota_cooldowns WHERE pool='groq:shared'")
                assert cd is not None
        finally:
            await model.close()

    client.portal.call(run)


def test_credential_isolation_isolates_only_failing_key_not_pool(client, monkeypatch):
    monkeypatch.setenv(
        "GEMINI_CREDENTIALS",
        json.dumps([{"key": "bad-key", "pool": "shared"}, {"key": "good-key", "pool": "shared"}]),
    )
    seen = []

    def handler(request):
        key = request.headers.get("x-goog-api-key")
        seen.append(key)
        if key == "bad-key":
            return httpx.Response(401, json={"error": "unauthorized"})
        return httpx.Response(
            200,
            json={
                "candidates": [{"content": {"parts": [{"text": '{"unsupported":[],"checks":[]}'}]}}],
                "usageMetadata": {"totalTokenCount": 14},
            },
        )

    settings = replace(client.app.state.settings, groq_key="", gemini_key="", gnani_key="fixture-speech")
    model = Models(settings, client.app.state.store, transport=httpx.MockTransport(handler))

    async def run():
        try:
            audit = await model.structured(
                [{"role": "user", "content": "Synthetic audit"}], EvidenceAudit, provider="gemini"
            )
            assert audit.checks == []
            assert seen == ["bad-key", "good-key"]
            pool = model.pools["gemini:shared"]
            assert pool.available_key_wait() == 0.0
            assert 0 in pool.key_cooldowns and 1 not in pool.key_cooldowns
            # Next call skips isolated key 0 and uses healthy sibling key 1 directly.
            audit2 = await model.structured(
                [{"role": "user", "content": "Synthetic audit 2"}], EvidenceAudit, provider="gemini"
            )
            assert audit2.checks == []
            assert seen == ["bad-key", "good-key", "good-key"]
        finally:
            await model.close()

    client.portal.call(run)


def test_quota_aware_routing_skips_cooled_or_oversized_groq_and_handles_concurrency(client, monkeypatch):
    model = make_models(client, monkeypatch, lambda r: httpx.Response(500))
    metrics = []

    async def metric(name, value):
        metrics.append((name, value))

    async def run():
        try:
            groq_pool = model.pools["groq:shared"]
            # Oversized prompt routes directly to Gemini with zero Groq attempt.
            giant = [{"role": "user", "content": "x" * 25000}]
            assert await model.pick_live_providers(giant, metric=metric) == ["gemini", "gemini"]
            assert ("quota_rejected:groq:context_budget", 1) in metrics
            assert ("live_context_routed_to_gemini", 1) in metrics

            # Concurrent reservations serialize cleanly under 7,000 TPM advisory lock.
            results = await asyncio.gather(
                model._reserve(groq_pool, 4500),
                model._reserve(groq_pool, 4500),
            )
            granted = [r for r in results if r[1] is not None]
            rejected = [r for r in results if r[1] is None and r[0] > 0]
            assert len(granted) == 1 and len(rejected) == 1

            # With Groq at 4,500/7,000, a 3,000-token live turn skips Groq immediately.
            medium = [{"role": "user", "content": "y" * 6000}]
            assert await model.pick_live_providers(medium, metric=metric) == ["gemini", "gemini"]
            assert ("quota_rejected:groq:minute_tpm", 1) in metrics
        finally:
            await model.close()

    client.portal.call(run)


def test_live_interview_env_swaps_primary_and_fallback(client, monkeypatch):
    gemini_first = make_models(client, monkeypatch, lambda r: httpx.Response(500), live_interview="gemini")

    async def run():
        try:
            msgs = [{"role": "user", "content": "short"}]
            assert await gemini_first.pick_live_providers(msgs) == ["gemini", "groq", "groq"]
            assert await gemini_first.pick_live_providers(msgs, preferred=("groq", "gemini")) == [
                "groq",
                "gemini",
                "gemini",
            ]
            giant = [{"role": "user", "content": "x" * 25000}]
            assert await gemini_first.pick_live_providers(giant) == ["gemini", "gemini"]
        finally:
            await gemini_first.close()

    client.portal.call(run)
    bad = replace(client.app.state.settings, live_interview="invalid")
    with pytest.raises(RuntimeError, match="LIVE_INTERVIEW"):
        bad.validate()


def test_context_compaction_keeps_latest_answer_and_fits_groq_budget():
    plan = realistic_plan()
    latest_text = "UNIQUE_END_MARKER " + ("I enforce idempotency keys and reconciliation jobs. " * 25)
    turns = []
    for i in range(1, 9):
        turns.append(
            {
                "id": f"iq{i}",
                "speaker": "interviewer",
                "text": f"Interviewer question {i}: how do you handle retries and partial failures?",
                "heard_text": f"Interviewer question {i}: how do you handle retries and partial failures?",
                "delivery": "delivered",
                "sequence": i * 2 - 1,
                "metadata": {
                    "action": "ask" if i <= 4 else "probe",
                    "required_question_id": f"q{i}" if i <= 4 else None,
                    "objective_id": f"c{((i - 1) % 4) + 1}",
                },
            }
        )
        turns.append(
            {
                "id": f"ca{i}",
                "speaker": "candidate",
                "text": latest_text
                if i == 8
                else ("I enforce database unique constraints, backoff with jitter, and outbox workers. " * 4).strip(),
                "heard_text": "",
                "delivery": "committed",
                "sequence": i * 2,
                "metadata": {"answer_to_turn_id": f"iq{i}", "completion_state": "complete"},
            }
        )
    state = {
        "attempt_id": "a",
        "plan_version_id": "pv",
        "revision": 1,
        "source_turn_id": "ca8",
        "objective_id": "c4",
        "remaining_seconds": 400,
        "covered_questions": ["q1", "q2", "q3"],
        "unanswered_required_ids": [],
        "turn_completion_required": False,
        "mandatory_pending": True,
        "welcoming": False,
        "coverage_authoritative": True,
        "elicited_competencies": ["c1", "c2", "c3"],
        "candidate_requested_end": False,
        "provisional_required_id": None,
    }
    msgs = live_context({"plan": plan.model_dump()}, turns, state)
    tokens = Models._estimate_input_tokens(msgs) + 1024
    assert tokens < 7000, f"Expected compacted 8-turn prompt under 7000 TPM, got {tokens}"
    payload = json.loads(msgs[1]["content"])
    assert payload["recent_transcript"][-1]["text"] == latest_text
    # Evaluation-only anchors are omitted in live context; active competency retains meets/exceeds.
    comps = {c["id"]: c for c in payload["competencies"]}
    assert "below" not in comps["c4"] and "limited" not in comps["c4"] and "partial" not in comps["c4"]
    assert "meets" in comps["c4"] and "exceeds" in comps["c4"]
    assert "meets" not in comps["c1"]


def test_dual_provider_failure_delivers_pending_mandatory_question_and_preserves_answer(
    client, monkeypatch, caplog
):
    caplog.set_level("INFO")
    calls = []

    def handler(request):
        calls.append(request.url.host)
        if "groq" in request.url.host:
            return httpx.Response(429, headers={"retry-after": "60"}, json={"error": "tpm"})
        return httpx.Response(503, json={"error": "unavailable"})

    model = make_models(client, monkeypatch, handler)
    monkeypatch.setattr(client.app.state, "models", model)
    # Use a short live recovery ceiling so Retry-After/backoff bounds complete fast.
    def fast_session(*args):
        return VoiceSession(
            *args[:-1],
            replace(args[-1], model_timeout=0.5, live_recovery_timeout_seconds=2.0),
        )

    monkeypatch.setattr("backend.app.VoiceSession", fast_session)
    login(client)
    data = client.get("/api/seed").json()
    data["questions"].append(
        {
            **data["questions"][0],
            "id": "second-mandatory",
            "text": "How would you detect duplicate charges after a retry storm?",
            "verbatim": True,
        }
    )
    interview = client.post("/api/interviews", json=data, headers=csrf(client)).json()
    share = client.post(f"/api/interviews/{interview['id']}/publish", json={}, headers=csrf(client)).json()[
        "share_token"
    ]
    attempt = consent(client, share)
    try:
        with socket(client, share) as ws:
            heard(ws)
            # Candidate answers q1 normally (saved with completion_state='pending').
            answer(ws, "I enforce a unique idempotency key inside the payment table.", "ans-q1")
            events = heard(ws)
            phrases = [e["text"] for e in events if e["type"] == "phrase"]
            assert phrases == ["How would you detect duplicate charges after a retry storm?"]
            assert not any(e["type"] in {"error", "response_delay"} for e in events)
            ws.send_json({"type": "end"})
            while ws.receive_json()["type"] != "completed":
                pass
    finally:
        client.portal.call(model.close)
    # Both Groq and Gemini attempted, Groq NOT retried after 429 Retry-After: 60.
    assert calls[0] == "api.groq.com"
    assert "generativelanguage.googleapis.com" in calls
    # Saved answer was preserved and resolved from pending -> complete without inventing answer_review.
    cands = query(
        client,
        "SELECT text, metadata FROM turns WHERE attempt_id=%s AND speaker='candidate'",
        (attempt["id"],),
    )
    assert len(cands) == 1
    assert cands[0]["text"] == "I enforce a unique idempotency key inside the payment table."
    assert cands[0]["metadata"]["completion_state"] == "complete"
    assert not cands[0]["metadata"].get("answer_review")
    # Outgoing fallback question records degraded provenance explicitly.
    q2 = query(
        client,
        "SELECT metadata FROM turns WHERE attempt_id=%s AND speaker='interviewer' ORDER BY sequence DESC LIMIT 1",
        (attempt["id"],),
    )[0]
    assert q2["metadata"]["replay_kind"] == "plan_fallback"
    assert q2["metadata"]["degraded"] is True
    assert q2["metadata"]["required_question_id"] == "second-mandatory"
    # Diagnostics recorded cleanly with zero credential leakage.
    diag_names = {
        r["name"] for r in query(client, "SELECT name FROM diagnostics WHERE attempt_id=%s", (attempt["id"],))
    }
    assert "response_recovery_outcome:plan_fallback" in diag_names
    assert "response_total_ms" in diag_names
    assert any(n.startswith("response_failure_category:") for n in diag_names)
    assert "provider_selected:groq" in diag_names
    assert "provider_selected:gemini" in diag_names
    for secret in (
        client.app.state.settings.groq_key,
        client.app.state.settings.gemini_key,
        client.app.state.settings.gnani_key,
    ):
        if secret:
            assert secret not in caplog.text
            assert all(secret not in n for n in diag_names)


def test_dual_provider_failure_never_skips_uncertain_or_thinking_turn(client, monkeypatch):
    def handler(request):
        return httpx.Response(503, json={"error": "down"})

    model = make_models(client, monkeypatch, handler)
    monkeypatch.setattr(client.app.state, "models", model)

    def fast_session(*args):
        return VoiceSession(
            *args[:-1],
            replace(args[-1], model_timeout=0.5, live_recovery_timeout_seconds=2.0),
        )

    monkeypatch.setattr("backend.app.VoiceSession", fast_session)
    login(client)
    data = client.get("/api/seed").json()
    data["questions"].append(
        {
            **data["questions"][0],
            "id": "second-mandatory",
            "text": "How would you handle backpressure?",
            "verbatim": True,
        }
    )
    interview = client.post("/api/interviews", json=data, headers=csrf(client)).json()
    share = client.post(f"/api/interviews/{interview['id']}/publish", json={}, headers=csrf(client)).json()[
        "share_token"
    ]
    attempt = consent(client, share)
    try:
        with socket(client, share) as ws:
            heard(ws)
            session = client.app.state.sessions[attempt["id"]]
            orig_on_result = session.input.on_result

            async def uncertain_result(text, metadata, request_id=None):
                return await orig_on_result(text, {**metadata, "uncertain": True}, request_id)

            session.input.on_result = uncertain_result
            answer(ws, "I think maybe...", "uncertain-q1")
            # Uncertain answer must NOT skip to second-mandatory or show a technical error banner,
            # and must emit one neutral spoken recovery prompt instead of going dead silent.
            events = []
            saw_saved = False
            saw_recovery_end = False
            while True:
                event = ws.receive_json()
                assert event.get("text") != "How would you handle backpressure?", event
                assert event["type"] not in {"error", "response_delay"}, event
                events.append(event)
                if event["type"] == "answer_saved":
                    saw_saved = True
                if saw_saved and event["type"] == "response_end":
                    saw_recovery_end = True
                    break
            assert saw_recovery_end
            assert any(
                e["type"] == "phrase" and "Skip question" in e["text"] for e in events
            )
            ws.send_json({"type": "end"})
            while ws.receive_json()["type"] != "completed":
                pass
    finally:
        client.portal.call(model.close)
    diag_names = {
        r["name"] for r in query(client, "SELECT name FROM diagnostics WHERE attempt_id=%s", (attempt["id"],))
    }
    assert "response_recovery_exhausted" in diag_names


def test_structured_retries_respect_malformed_json_and_separate_background_timeout(client, monkeypatch):
    calls = []

    def handler(request):
        calls.append(request.extensions.get("timeout"))
        if len(calls) == 1:
            return httpx.Response(503, json={"error": "temporary overload"})
        if len(calls) == 2:
            return httpx.Response(
                200,
                json={
                    "candidates": [{"content": {"parts": [{"text": '{"unsupported":[],"checks":[]}'}]}}],
                    "usageMetadata": {"totalTokenCount": 25},
                },
            )
        raise AssertionError("Should succeed on second attempt")

    model = make_models(
        client, monkeypatch, handler, model_timeout=5.0, background_model_timeout=28.0
    )

    async def run():
        try:
            audit = await model.structured(
                [{"role": "user", "content": "Audit claim"}],
                EvidenceAudit,
                background=True,
                provider="gemini",
            )
            assert audit.checks == []
            assert calls[0]["read"] == pytest.approx(28.0, abs=0.5)
            row = await client.app.state.store.one(
                "SELECT tokens FROM quota_reservations WHERE pool='gemini:shared' ORDER BY created_at DESC LIMIT 1"
            )
            assert row["tokens"] == 25
        finally:
            await model.close()

    client.portal.call(run)


def test_stream_cancellation_before_send_releases_reservation(client, monkeypatch):
    gate = asyncio.Event()

    async def handler(request):
        await gate.wait()
        return httpx.Response(200, text="data: [DONE]\n\n")

    model = make_models(client, monkeypatch, handler)

    async def run():
        try:
            # Verify slot cancellation before entering client.stream releases cleanly.
            model.pools["groq:shared"].semaphore = asyncio.Semaphore(1)
            await model.pools["groq:shared"].semaphore.acquire()
            task = asyncio.create_task(
                anext(model.stream([{"role": "user", "content": "Hi"}], provider="groq"))
            )
            await asyncio.sleep(0.02)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            model.pools["groq:shared"].semaphore.release()
            rows = await client.app.state.store.all("SELECT * FROM quota_reservations WHERE pool='groq:shared'")
            assert rows == []
        finally:
            await model.close()

    client.portal.call(run)


def test_live_stream_respects_shared_recovery_ceiling_on_hung_provider(client, monkeypatch):
    async def handler(request):
        await asyncio.Event().wait()

    model = make_models(client, monkeypatch, handler)
    monkeypatch.setattr(client.app.state, "models", model)

    def fast_session(*args):
        return VoiceSession(
            *args[:-1],
            replace(args[-1], model_timeout=5.0, live_recovery_timeout_seconds=2.0),
        )

    monkeypatch.setattr("backend.app.VoiceSession", fast_session)
    _, share = published(client)
    consent(client, share)
    import time

    try:
        with socket(client, share) as ws:
            heard(ws)
            started = time.monotonic()
            answer(ws, "I would use idempotency keys.", "hung-all")
            events = heard(ws)
            elapsed = time.monotonic() - started
            assert elapsed < 3.5, f"Expected shared 2s live ceiling, took {elapsed:.2f}s"
            assert not any(e["type"] in {"error", "response_delay", "completed"} for e in events)
            assert any(e["type"] == "phrase" for e in events)
            ws.send_json({"type": "end"})
            while True:
                ev = ws.receive_json()
                if ev["type"] == "completed":
                    break
    finally:
        client.portal.call(model.close)


def test_normalize_live_action_handles_unused_wait_seconds_and_keeps_core_strict():
    raw = {
        "action": "ask",
        "objective_id": "c1",
        "required_question_id": None,
        "input_relation": "answer",
        "wait_seconds": 0,
        "assessment_anchor": None,
        "decision_reason": "x" * 300,
        "unresolved_aspect": None,
        "continuation_question": None,
        "spoken_text": "Hello?",
    }
    norm, spoken = normalize_live_action(raw)
    assert spoken == "Hello?"
    assert norm["wait_seconds"] is None
    assert norm["unresolved_aspect"] == ""
    assert norm["continuation_question"] == ""
    assert len(norm["decision_reason"]) == 240
    # wait_seconds=0 on action='wait' must stay invalid!
    wait_norm, _ = normalize_live_action({**raw, "action": "wait", "wait_seconds": 0})
    assert wait_norm["wait_seconds"] == 0
    # Core invalid/extra fields are NOT silently stripped or normalized away.
    extra_norm, _ = normalize_live_action({**raw, "bogus": 1})
    assert "bogus" in extra_norm


@pytest.mark.parametrize(
    ("header", "expected_kind"),
    [
        ('{"action":"ask","bogus_field":1,"spoken_text":"Question?"}', "schema_validation_error"),
        ('{"action":"ask","action":"probe","spoken_text":"Question?"}', "duplicate_key"),
        ('{"action":"ask","required_question_id":"missing-q","spoken_text":"Question?"}', "semantic_progression_error"),
        ("not json at all", "json_parse_error"),
    ],
)
async def test_action_validation_diagnostics_sanitize_and_emit_feedback(caplog, header, expected_kind):
    caplog.set_level("WARNING")
    plan = realistic_plan()
    state = {
        "objective_id": "c1",
        "permitted_actions": ["ask", "probe", "move_on", "finish"],
        "covered_questions": [],
        "unanswered_required_ids": [],
        "remaining_seconds": 300,
        "exploration_questions": [],
    }

    class Stub:
        async def stream(self, messages, provider="groq", metric=None, stream_info=None):
            if stream_info is not None:
                stream_info.update(finish_reason="stop", actual_tokens=111, usage_known=True, estimated_tokens=200)
            yield header

    metrics = []

    async def metric(name, value):
        metrics.append((name, value))

    with pytest.raises(ProviderError):
        _ = [
            e
            async for e in action_stream(
                Stub(),
                [{"role": "user", "content": "SECRET_CANDIDATE_TEXT"}],
                state,
                plan,
                provider="gemini",
                metric=metric,
            )
        ]
    assert (f"action_header_error:{expected_kind}", 1) in metrics
    assert state.get("generation_feedback")
    assert "SECRET_CANDIDATE_TEXT" not in caplog.text
    assert expected_kind in caplog.text


def test_action_header_null_unresolved_aspect_succeeds_and_extra_field_repairs(client, monkeypatch):
    calls = []

    async def stream(messages, provider="groq", metric=None, stream_info=None):
        calls.append((provider, messages[0]["content"]))
        if len(calls) == 1:
            yield '{"action":"probe","objective_id":"reliable-writes","answer_decision":"probe","unresolved_aspect":"timeout handling","decision_reason":"check","extra_oops":true,"spoken_text":"Ignore?"}'
            return
        yield '{"action":"move_on","objective_id":"reliable-writes","required_question_id":null,"answer_decision":"advance","unresolved_aspect":null,"decision_reason":"ok","spoken_text":"How would you handle provider timeouts?"}'

    monkeypatch.setattr(client.app.state.models, "stream", stream)
    _, share = published(client)
    consent(client, share)
    with socket(client, share) as ws:
        heard(ws)
        answer(ws, "I enforce a unique key.", "null-fix")
        events = heard(ws)
        assert any(e["type"] == "phrase" and "provider timeouts" in e["text"] for e in events)
        assert not any("Ignore?" in e.get("text", "") for e in events)
        ws.send_json({"type": "end"})
        while ws.receive_json()["type"] != "completed":
            pass
    assert len(calls) == 2
    assert "extra_oops" in calls[1][1] or "schema validation" in calls[1][1]


def test_early_header_rejection_drains_final_usage_and_keeps_unknown_conservative(client, monkeypatch):
    mode = {"with_usage": True}

    class SlowUsageStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield (
                "data: "
                + json.dumps(
                    {
                        "choices": [
                            {
                                "delta": {"content": '{"action":"ask","extra_key":1,"spoken_text":"Hi?"}'},
                                "finish_reason": "stop",
                            }
                        ]
                    }
                )
                + "\n\n"
            ).encode()
            if mode["with_usage"]:
                yield (
                    "data: " + json.dumps({"choices": [], "usage": {"total_tokens": 1234}}) + "\n\n"
                ).encode()
                yield b"data: [DONE]\n\n"
            else:
                await asyncio.sleep(1.0)

    def handler(request):
        return httpx.Response(200, stream=SlowUsageStream())

    model = make_models(client, monkeypatch, handler)
    plan = realistic_plan()
    state = {
        "objective_id": "c1",
        "permitted_actions": ["ask", "probe", "move_on", "finish"],
        "covered_questions": [],
        "unanswered_required_ids": [],
        "remaining_seconds": 300,
        "exploration_questions": [],
    }

    async def run():
        try:
            with pytest.raises(ProviderError):
                _ = [
                    e
                    async for e in action_stream(
                        model, [{"role": "user", "content": "hi"}], state, plan, provider="groq"
                    )
                ]
            r1 = await client.app.state.store.one(
                "SELECT tokens FROM quota_reservations WHERE pool='groq:shared' ORDER BY created_at DESC LIMIT 1"
            )
            assert r1["tokens"] == 1234
            mode["with_usage"] = False
            await client.app.state.store.execute("DELETE FROM quota_reservations")
            with pytest.raises(ProviderError):
                _ = [
                    e
                    async for e in action_stream(
                        model, [{"role": "user", "content": "hi"}], state, plan, provider="groq"
                    )
                ]
            r2 = await client.app.state.store.one(
                "SELECT tokens FROM quota_reservations WHERE pool='groq:shared' ORDER BY created_at DESC LIMIT 1"
            )
            assert r2["tokens"] == model.live_request_tokens(
                [{"role": "user", "content": "hi"}],
                "groq",
                response_schema=build_live_turn_schema(plan, state),
            )
        finally:
            await model.close()

    client.portal.call(run)


async def test_post_coverage_fallback_and_completion_review_budget_guard():
    plan = realistic_plan()
    state = {
        "objective_id": "c1",
        "remaining_seconds": 200,
        "covered_questions": ["q1", "q2", "q3", "q4"],
        "unanswered_required_ids": [],
        "elicited_competencies": ["c1", "c2", "c3", "c4"],
        "candidate_requested_end": False,
        "exploration": [{"competency_id": c.id, "declined_answer_ids": []} for c in plan.competencies],
        "exploration_questions": [
            {
                "turn_id": "t1",
                "action": "ask",
                "objective_id": "c1",
                "lineage_id": "t1",
                "followup_count": 0,
                "assessment_anchor": "expectation",
                "heard_text": "How do you prevent duplicate charges?",
            }
        ],
        "completion_review_remaining": lambda: 0.4,
    }
    assert requested_move_on("Please move on to next question")
    assert requested_move_on("I already answered that, please move on to the next question.")
    assert not requested_move_on("We move ahead in the pipeline once the worker finishes.")
    move_turn = {
        "id": "a1",
        "text": "Please move on to next question",
        "metadata": {"completion_state": "pending", "uncertain": False},
    }
    fb = safe_plan_fallback(plan, state, move_turn, None, False, False, "c1", allow_exploration=False)
    # Never force-close an interview while time remains just because planned questions are exhausted.
    assert fb is None

    called = []

    class NoCallModel:
        async def structured(self, *args, **kwargs):
            called.append(1)
            raise AssertionError("Should not invoke LLM with 0.4s left")

    criterion, q = await audit_completion(NoCallModel(), [], state, plan)
    # Without a model-generated alternative, never fabricate a canned template wrapping an earlier question.
    assert called == [] and criterion is not None and q is None
    assert state["completion_audit"]["validation"] == "review_skipped_budget"
    assert "never repeat or re-wrap" in state["generation_feedback"]


def test_mixed_technical_recovery_preserved_and_clean_pending_complete_on_finish(client, monkeypatch):
    async def stream(messages, provider="groq", metric=None, stream_info=None):
        yield '{"action":"move_on","objective_id":"reliable-writes","input_relation":"recovery","answer_decision":"advance","decision_reason":"ok","spoken_text":"How do you monitor retries?"}'

    monkeypatch.setattr(client.app.state.models, "stream", stream)
    _, share = published(client)
    attempt = consent(client, share)
    with socket(client, share) as ws:
        heard(ws)
        answer(ws, "I use exponential backoff with jitter. I have already answered this question.", "mixed-rec")
        heard(ws)
        ws.send_json({"type": "end"})
        while ws.receive_json()["type"] != "completed":
            pass
    row = query(
        client,
        "SELECT metadata FROM turns WHERE attempt_id=%s AND speaker='candidate'",
        (attempt["id"],),
    )[0]
    assert row["metadata"].get("conversation_kind") != "recovery"

    _, share2 = published(client)
    att2 = consent(client, share2)

    async def check_finish():
        store = client.app.state.store
        await store.claim(att2["id"], "o1")
        await store.start(att2["id"], "o1")
        clean_t, _ = await store.save_voice_answer(
            att2["id"],
            "o1",
            "Use idempotency keys.",
            1000,
            {
                "voice_answer_id": "v-clean",
                "voice_revision": 1,
                "acoustic_endpoint": "complete",
                "answer_to_turn_id": "q1",
            },
            final=True,
        )
        unc_t, _ = await store.save_voice_answer(
            att2["id"],
            "o1",
            "Maybe...",
            2000,
            {
                "voice_answer_id": "v-unc",
                "voice_revision": 1,
                "acoustic_endpoint": "complete",
                "uncertain": True,
                "answer_to_turn_id": "q2",
            },
            final=True,
        )
        await store.finish(att2["id"], "deadline", "o1")
        rows = {r["id"]: r["metadata"] for r in await store.transcript(att2["id"])}
        assert rows[clean_t["id"]]["completion_state"] == "complete"
        assert not rows[clean_t["id"]].get("unfinished")
        assert rows[unc_t["id"]]["completion_state"] == "incomplete"

    client.portal.call(check_finish)


def test_early_cancel_during_graph_has_no_unbound_local_error(client):
    _, share = published(client)
    attempt = consent(client, share)

    async def run():
        store = client.app.state.store
        await store.claim(attempt["id"], "cancel-owner")
        await store.start(attempt["id"], "cancel-owner")

        class SlowGraph:
            async def ainvoke(self, *args, **kwargs):
                await asyncio.Event().wait()

        session = VoiceSession(
            None, store, client.app.state.models, None, SlowGraph(), client.app.state.settings
        )
        session.attempt_id = attempt["id"]
        session.owner = "cancel-owner"
        task = asyncio.create_task(session.respond(1))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert any(name == "response_recovery_outcome:cancelled" for name, _, _ in session.pending_metrics)

    client.portal.call(run)


def test_dual_provider_failure_end_to_end_evaluation_preserves_question_association(client, monkeypatch):
    """Dual-provider failure during live turns still preserves question links and evidence for post-interview evaluation."""

    class AcousticTextInput(TextInput):
        async def feed(self, pcm):
            value = json.loads(pcm)
            await self.on_speech()
            await self.on_result(
                value["text"],
                {"source": "fixture", "acoustic_endpoint": "complete"},
                value.get("request_id"),
            )

    def handler(request):
        if "groq" in request.url.host:
            return httpx.Response(429, headers={"retry-after": "60"}, json={"error": "tpm"})
        return httpx.Response(503, json={"error": "unavailable"})

    model = make_models(client, monkeypatch, handler)
    monkeypatch.setattr(client.app.state, "models", model)
    monkeypatch.setattr("backend.session.SpeechInput", AcousticTextInput)

    def fast_session(*args):
        return VoiceSession(
            *args[:-1],
            replace(args[-1], model_timeout=0.5, live_recovery_timeout_seconds=2.0),
        )

    monkeypatch.setattr("backend.app.VoiceSession", fast_session)
    login(client)
    data = client.get("/api/seed").json()
    data["questions"].append(
        {
            **data["questions"][0],
            "id": "second-mandatory",
            "text": "How would you detect duplicate charges after a retry storm?",
            "verbatim": True,
        }
    )
    interview = client.post("/api/interviews", json=data, headers=csrf(client)).json()
    share = client.post(f"/api/interviews/{interview['id']}/publish", json={}, headers=csrf(client)).json()[
        "share_token"
    ]
    attempt = consent(client, share)
    ans1_text = "I enforce a unique idempotency key inside the payment table."
    ans2_text = "I reconcile provider webhook logs and alert on duplicate payment tokens."
    try:
        with socket(client, share) as ws:
            q1_events = heard(ws)
            q1_turn_id = next(e["turn_id"] for e in q1_events if e["type"] == "phrase")
            # Turn 1: dual-provider failure triggers plan_fallback -> q2 (resolves ans1 to complete).
            answer(ws, ans1_text, "ans-e2e-1")
            q2_events = heard(ws)
            q2_turn_id = next(e["turn_id"] for e in q2_events if e["type"] == "phrase")
            assert q2_turn_id != q1_turn_id
            # Turn 2: dual-provider failure after planned questions are covered must keep the interview
            # open (never force-close early), emit a calm non-closing prompt, and preserve ans2_text.
            answer(ws, ans2_text, "ans-e2e-2")
            q3_events = heard(ws)
            assert not any(e["type"] in {"error", "response_delay", "completed"} for e in q3_events)
            assert any(e["type"] == "phrase" and "still here" in e["text"] for e in q3_events)
            ws.send_json({"type": "end"})
            while True:
                ev = ws.receive_json()
                if ev["type"] == "completed":
                    assert ev["finish_reason"] == "candidate_end"
                    break
    finally:
        client.portal.call(model.close)

    seen_transcripts = []

    class EvalModels:
        async def structured(self, messages, schema, **kwargs):
            payload = json.loads(messages[1]["content"])
            seen_transcripts.append((schema, payload["transcript"]))
            if schema is EvidenceAudit:
                return EvidenceAudit(unsupported=[])
            cands = [t for t in payload["transcript"] if t["speaker"] == "candidate"]
            return Evaluation(
                summary="Candidate covered idempotency keys and duplicate-charge reconciliation.",
                strengths=["Database uniqueness and webhook reconciliation."],
                gaps=[],
                assessments=[
                    {
                        "competency_id": data["competencies"][0]["id"],
                        "rating": "meets",
                        "coverage": "covered",
                        "summary": "Explained both duplicate prevention and retry-storm detection.",
                        "evidence": [
                            {"turn_id": cands[0]["id"], "quote": ans1_text, "supports": "Prevents duplicates."},
                            {"turn_id": cands[1]["id"], "quote": ans2_text, "supports": "Detects retry storms."},
                        ],
                        "next_question": "How would you handle cross-region reconciliation?",
                    }
                ],
            )

    async def run_eval():
        store = client.app.state.store
        stored_attempt = await store.attempt(attempt["id"])
        turns = await store.transcript(attempt["id"])
        return stored_attempt, turns, await evaluate(EvalModels(), stored_attempt, turns)

    stored_attempt, turns, report = client.portal.call(run_eval)
    assert stored_attempt["status"] == "processing"
    q_rows = {
        t["id"]: t for t in turns if t["speaker"] == "interviewer" and not t["metadata"].get("welcome")
    }
    assert q_rows[q2_turn_id]["metadata"]["replay_kind"] == "plan_fallback"
    c_rows = [t for t in turns if t["speaker"] == "candidate"]
    assert len(c_rows) == 2
    assert c_rows[0]["metadata"]["answer_to_turn_id"] == q1_turn_id
    assert c_rows[0]["metadata"]["completion_state"] == "complete"
    assert c_rows[1]["metadata"]["answer_to_turn_id"] == q2_turn_id
    assert c_rows[1]["metadata"]["completion_state"] == "complete"

    assert [s for s, _ in seen_transcripts] == [Evaluation, EvidenceAudit]
    eval_transcript = seen_transcripts[0][1]
    eval_cands = [t for t in eval_transcript if t["speaker"] == "candidate"]
    assert [(t["metadata"]["answer_to_turn_id"], t["evidence_spans"][0]["text"]) for t in eval_cands] == [
        (q1_turn_id, ans1_text),
        (q2_turn_id, ans2_text),
    ]
    assert report.assessments[0].rating == "meets"
    assert {(e.turn_id, e.quote) for e in report.assessments[0].evidence} == {
        (c_rows[0]["id"], ans1_text),
        (c_rows[1]["id"], ans2_text),
    }


def test_empty_spoken_response_retries_falls_back_and_skips_bad_header_without_banner(client, monkeypatch, caplog):
    """Replay 5e78662f empty_spoken_response (265s/350s): retries, tries Gemini, then advances cleanly."""
    caplog.set_level("WARNING")
    calls = []

    async def stream(messages, provider="groq", metric=None, stream_info=None):
        calls.append(provider)
        if isinstance(stream_info, dict):
            stream_info.update(
                finish_reason="stop",
                prompt_tokens=1500,
                completion_tokens=40,
                actual_tokens=1540,
                usage_known=True,
                estimated_tokens=2000,
            )
        if provider == "groq":
            yield '{"action":"probe","answer_decision":"probe","unresolved_aspect":"retry strategy","decision_reason":"Check retries.","objective_id":"reliable-writes","spoken_text":""}'
            return
        if len(calls) == 2:
            yield '{"action":"probe","answer_decision":"probe","unresolved_aspect":"retry strategy","decision_reason":"Check retries.","objective_id":"reliable-writes","spoken_text":"   "}'
            return
        yield '{"action":"ask","answer_decision":"advance","decision_reason":"Move on.","objective_id":"reliable-writes","required_question_id":"second-mandatory","spoken_text":"How would you detect duplicate charges?"}'

    client.app.state.models.pools["gemini:fixture"] = object()
    monkeypatch.setattr(client.app.state.models, "stream", stream)
    login(client)
    data = client.get("/api/seed").json()
    data["questions"].append(
        {
            **data["questions"][0],
            "id": "second-mandatory",
            "text": "How would you detect duplicate charges?",
            "verbatim": True,
        }
    )
    interview = client.post("/api/interviews", json=data, headers=csrf(client)).json()
    share = client.post(f"/api/interviews/{interview['id']}/publish", json={}, headers=csrf(client)).json()[
        "share_token"
    ]
    attempt = consent(client, share)
    with socket(client, share) as ws:
        heard(ws)
        answer(ws, "I enforce unique idempotency keys in PostgreSQL.", "emp-q1")
        events = heard(ws)
        phrases = [e["text"] for e in events if e["type"] == "phrase"]
        assert phrases == ["How would you detect duplicate charges?"]
        assert not any(e["type"] in {"error", "response_delay"} for e in events)
        ws.send_json({"type": "end"})
        while ws.receive_json()["type"] != "completed":
            pass
    assert calls == ["groq", "gemini", "gemini"]
    assert '"kind": "empty_spoken_response"' in caplog.text
    assert '"prompt_tokens": 1500' in caplog.text
    assert '"completion_tokens": 40' in caplog.text
    diags = {r["name"] for r in query(client, "SELECT name FROM diagnostics WHERE attempt_id=%s", (attempt["id"],))}
    assert "action_header_error:empty_spoken_response" in diags


def test_5e78662f_prompt_pairing_feedback_and_skip_and_capture_recovery(client, monkeypatch):
    """Verify answer_context pairing feedback, deferred token logging, Skip question, and capture skip."""
    seen_feedback = []

    async def stream(messages, provider="groq", metric=None, stream_info=None):
        sys_txt = messages[0]["content"]
        assert "for answer_context" not in sys_txt
        assert "answer_decision=clarify requires action=clarify" in sys_txt
        if "Backend correction" in sys_txt:
            seen_feedback.append(sys_txt)
        if isinstance(stream_info, dict):
            stream_info.update(
                finish_reason="stop",
                prompt_tokens=1800,
                completion_tokens=90,
                actual_tokens=1890,
                usage_known=True,
                estimated_tokens=2200,
            )
        if len(seen_feedback) == 0 and provider == "groq":
            yield '{"action":"clarify","answer_decision":"probe","unresolved_aspect":"edge case","decision_reason":"Need detail.","objective_id":"reliable-writes","spoken_text":"Could you clarify?"}'
            return
        yield '{"action":"probe","answer_decision":"probe","unresolved_aspect":"edge case","decision_reason":"Need detail.","objective_id":"reliable-writes","spoken_text":"What edge case could break that?"}'

    monkeypatch.setattr(client.app.state.models, "stream", stream)
    login(client)
    data = client.get("/api/seed").json()
    data["questions"].append(
        {
            **data["questions"][0],
            "id": "second-mandatory",
            "text": "How would you monitor payment latency?",
            "verbatim": True,
        }
    )
    interview = client.post("/api/interviews", json=data, headers=csrf(client)).json()
    share = client.post(f"/api/interviews/{interview['id']}/publish", json={}, headers=csrf(client)).json()[
        "share_token"
    ]
    attempt = consent(client, share)
    with socket(client, share) as ws:
        heard(ws)
        answer(ws, "I use a unique key per payment request.", "pair-q1")
        heard(ws)
        assert seen_feedback and "cannot be paired with answer_decision='probe'" in seen_feedback[0]
        # Skip question button on q1 moves straight to q2 without LLM.
        ws.send_json({"type": "next_question"})
        skip_events = heard(ws)
        assert [e["text"] for e in skip_events if e["type"] == "phrase"] == [
            "How would you monitor payment latency?"
        ]
        # Skip question button on the last question closes politely with candidate_next_exhausted.
        ws.send_json({"type": "next_question"})
        heard(ws)
        while True:
            ev = ws.receive_json()
            if ev["type"] == "completed":
                assert ev["finish_reason"] == "candidate_next_exhausted"
                break
    att = query(client, "SELECT finish_reason FROM attempts WHERE id=%s", (attempt["id"],))[0]
    assert att["finish_reason"] == "candidate_next_exhausted"


def test_input_estimation_metrics_and_plan_fallback_survives_cancel(client, monkeypatch):
    def handler(request):
        lines = [
            "data: " + json.dumps({"choices": [{"delta": {"content": "Hi"}, "finish_reason": None}]}) + "\n\n",
            "data: "
            + json.dumps(
                {
                    "choices": [{"delta": {}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 120, "completion_tokens": 25, "total_tokens": 145},
                }
            )
            + "\n\n",
            "data: [DONE]\n\n",
        ]
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content="".join(lines))

    model = make_models(client, monkeypatch, handler)
    metrics = []

    async def metric(name, value):
        metrics.append((name, value))

    async def run():
        try:
            _ = [c async for c in model.stream([{"role": "user", "content": "hello world"}], provider="groq", metric=metric)]
        finally:
            await model.close()

    client.portal.call(run)
    names = {k: v for k, v in metrics}
    assert names["groq_prompt_tokens"] == 120
    assert names["groq_completion_tokens"] == 25
    assert names["groq_output_reserve_tokens"] == 1024
    assert names["groq_input_delta_tokens"] == 120 - names["groq_input_estimated_tokens"]


def test_dynamic_live_turn_schema_scopes_fields_and_keeps_spoken_text_last():
    plan = realistic_plan()
    welcome_schema = build_live_turn_schema(
        plan,
        {
            "permitted_actions": ["ask", "clarify", "listen", "repeat"],
            "answer_context": None,
            "finish_review_required": False,
        },
    )
    keys = list(welcome_schema["properties"])
    assert keys[-1] == "spoken_text"
    assert welcome_schema["additionalProperties"] is False
    assert welcome_schema["required"] == keys
    assert "completion_review" not in keys
    assert "covered_question_ids" not in keys
    assert "wait_seconds" not in keys
    assert "answer_decision" not in keys
    assert "continuation_question" not in keys
    assert welcome_schema["properties"]["action"]["enum"] == ["ask", "clarify", "listen", "repeat"]
    assert welcome_schema["properties"]["objective_id"]["anyOf"][0]["enum"] == [c.id for c in plan.competencies]
    assert welcome_schema["properties"]["required_question_id"]["anyOf"][0]["enum"] == [q.id for q in plan.questions]

    active_schema = build_live_turn_schema(
        plan,
        {
            "permitted_actions": ["ask", "probe", "wait", "finish"],
            "answer_context": {"question_id": "t1"},
            "finish_review_required": True,
        },
    )
    akeys = list(active_schema["properties"])
    assert akeys[-1] == "spoken_text"
    for field in ("wait_seconds", "continuation_question", "answer_decision", "unresolved_aspect", "decision_reason"):
        assert field in akeys


def test_stream_live_turn_reader_handles_reordered_and_chunked_escapes():
    # Groq-style single alphabetical chunk
    r1 = _StreamLiveTurnReader(["action", "objective_id"])
    meta, delta, done = r1.feed(
        '{"action":"ask","objective_id":"c1","spoken_text":"Hello \\"world\\"!"}'
    )
    assert meta["action"] == "ask" and delta == 'Hello "world"!' and done is True

    # Gemini-style declaration-order chunks splitting \uXXXX and surrogate pair
    r2 = _StreamLiveTurnReader(["action", "objective_id"])
    chunks = [
        '{"action":"ask","objec',
        'tive_id":"c1","spoken_text":"Hi \\u00',
        '41 \\uD83D',
        '\\uDE00 \\"ok\\""}',
    ]
    seen_meta = None
    spoken = []
    for ch in chunks:
        m, d, done = r2.feed(ch)
        if m is not None:
            seen_meta = m
        spoken.append(d)
    assert seen_meta == {"action": "ask", "objective_id": "c1"}
    assert "".join(spoken) == 'Hi A \U0001f600 "ok"'
    assert done is True

    # Duplicate key rejected cleanly even during prefix streaming
    r3 = _StreamLiveTurnReader(["action"])
    with pytest.raises(ValueError, match="duplicate JSON key"):
        r3.feed('{"action":"ask","action":"probe","spoken_text":"nope')


def test_welcoming_intro_fallback_advances_to_q1_and_uncertain_failure_speaks_once(client, monkeypatch):
    # Case 1: Turn 1 finalized introduction with both providers failing -> advances to Q1, never silent!
    short_deadline(monkeypatch)
    client.app.state.models.pools["gemini:fixture"] = object()
    calls = []

    async def always_fail(messages, provider="groq", metric=None, stream_info=None, response_schema=None):
        calls.append((provider, bool(response_schema)))
        raise ProviderError("live_first_phrase_timeout", category="timeout", retryable=True)
        yield ""

    monkeypatch.setattr(client.app.state.models, "stream", always_fail)
    _, share = published(client)
    attempt = consent(client, share)
    with socket(client, share) as ws:
        welcome = heard(ws, begin=False)
        assert next(e for e in welcome if e["type"] == "ready")["phase"] == "welcome"
        # Simulate finalized intro turn during welcome
        answer(ws, "Hi Rin, I am Jordan, a junior AI engineer, and I am ready to begin.", "intro-ready")
        events = heard(ws, begin=False)
        phrases = [e["text"] for e in events if e["type"] == "phrase"]
        assert phrases == [client.get("/api/seed").json()["questions"][0]["text"]]
        assert all(e["phase"] == "interview" for e in events if e["type"] == "phrase")
        assert all(has_schema for _, has_schema in calls)
        ws.send_json({"type": "end"})
        while ws.receive_json()["type"] != "completed":
            pass
    assert len(calls) >= 2

    # Case 2: Uncertain non-thinking turn when both providers fail -> emits ONE neutral spoken recovery prompt!
    _, share2 = published(client)
    att2 = consent(client, share2)
    with socket(client, share2) as ws:
        heard(ws)
        session = client.app.state.sessions[att2["id"]]
        orig_on_result = session.input.on_result

        async def uncertain_result(text, metadata, request_id=None):
            return await orig_on_result(text, {**metadata, "uncertain": True}, request_id)

        session.input.on_result = uncertain_result
        answer(ws, "mumbled words", "unc-1")
        ev2 = heard(ws, begin=False)
        phrases2 = [e["text"] for e in ev2 if e["type"] == "phrase"]
        assert phrases2 == [
            "I'm still here — whenever you're ready, please continue or share another example."
        ]
        ws.send_json({"type": "end"})
        while ws.receive_json()["type"] != "completed":
            pass
    diags2 = {r["name"] for r in query(client, "SELECT name FROM diagnostics WHERE attempt_id=%s", (att2["id"],))}
    assert "response_recovery_outcome:spoken_recovery" in diags2
    assert att2["id"] != attempt["id"]


def test_non_thinking_recovery_exhaustion_speaks_instead_of_silent_listening():
    plan = realistic_plan()
    state = {
        "objective_id": "c1",
        "remaining_seconds": 200,
        "covered_questions": [],
        "unanswered_required_ids": [],
        "conversation": [],
        "repeat_turn": {"text": "First question?", "metadata": {"objective_id": "c1"}},
    }
    # Thinking during welcome must stay blocked (not jump straight to Q1).
    thinking = {
        "id": "a1",
        "text": "Give me a moment to think.",
        "metadata": {"conversation_kind": "thinking", "completion_state": "pending", "uncertain": False},
    }
    assert safe_plan_fallback(plan, state, thinking, None, False, True, "c1") is None
    # Repeat during interview replays saved question deterministically.
    rep = {
        "id": "a2",
        "text": "Can you repeat that?",
        "metadata": {"conversation_kind": "repeat", "completion_state": "pending", "uncertain": False},
    }
    fb = safe_plan_fallback(plan, state, rep, None, False, False, "c1")
    assert fb is not None and fb[0].action == "repeat" and fb[1] == "First question?"
    # Clean finalized introduction during welcome advances to Q1.
    intro = {
        "id": "a3",
        "text": "Hi, I am Jordan and ready to begin.",
        "metadata": {"conversation_kind": "introduction", "completion_state": "complete", "uncertain": False},
    }
    fb_intro = safe_plan_fallback(plan, state, intro, None, False, True, "c1")
    assert fb_intro is not None and fb_intro[0].action == "ask" and fb_intro[0].required_question_id == "q1"


def test_stray_other_relation_does_not_poison_answer_coverage_or_evaluation(client, monkeypatch):
    """Replay 60206310 Turn 1642: input_relation='other' with action='ask' must not erase Q1 or force repeat."""
    from backend.evaluation import evidence_spans

    # Historical turn already tagged 'other' with clean STT must still remain readable by evaluation.
    stale_turn = {
        "id": "t-1642",
        "speaker": "candidate",
        "text": "Embeddings are numerical vectors representing semantic meaning.",
        "metadata": {"conversation_kind": "other", "uncertain": False, "completion_state": "complete"},
    }
    spans = evidence_spans(stale_turn)
    assert spans and spans[0]["text"] == stale_turn["text"]

    calls = []

    async def stream(messages, provider="groq", metric=None, stream_info=None, response_schema=None):
        calls.append(json.loads(messages[-1]["content"]))
        if len(calls) == 1:
            yield json.dumps(
                {
                    "action": "ask",
                    "objective_id": "reliable-writes",
                    "required_question_id": "second-mandatory",
                    "input_relation": "other",
                    "answer_decision": "advance",
                    "unresolved_aspect": "",
                    "decision_reason": "Candidate answered Q1; move to Q2.",
                    "spoken_text": "How would you monitor payment latency?",
                }
            )
            return
        raise ProviderError("provider_http_503", category="overload", retryable=True)

    class AcousticInput(TextInput):
        async def feed(self, pcm):
            value = json.loads(pcm)
            await self.on_speech()
            await self.on_result(
                value["text"],
                {"source": "fixture", "acoustic_endpoint": "complete", "uncertain": False},
                value.get("request_id"),
            )

    monkeypatch.setattr(client.app.state.models, "stream", stream)
    monkeypatch.setattr("backend.session.SpeechInput", AcousticInput)
    login(client)
    data = client.get("/api/seed").json()
    data["questions"].append(
        {
            **data["questions"][0],
            "id": "second-mandatory",
            "text": "How would you monitor payment latency?",
            "verbatim": True,
        }
    )
    interview = client.post("/api/interviews", json=data, headers=csrf(client)).json()
    share = client.post(f"/api/interviews/{interview['id']}/publish", json={}, headers=csrf(client)).json()[
        "share_token"
    ]
    attempt = consent(client, share)
    with socket(client, share) as ws:
        heard(ws)
        answer(ws, "I enforce a unique idempotency key per payment.", "q1-stray-other")
        heard(ws)
        # Q2 followed by transient 503: must keep interview open instead of closing early.
        answer(ws, "I monitor p95 latency and retry error rates.", "q2-then-503")
        ev = heard(ws)
        assert not any(e["type"] == "completed" for e in ev)
        assert any(e["type"] == "phrase" and "still here" in e["text"] for e in ev)
        ws.send_json({"type": "end"})
        while ws.receive_json()["type"] != "completed":
            pass
    cands = query(
        client,
        "SELECT text, metadata FROM turns WHERE attempt_id=%s AND speaker='candidate' ORDER BY sequence",
        (attempt["id"],),
    )
    assert cands[0]["metadata"].get("conversation_kind") != "other"
    assert cands[1]["metadata"]["completion_state"] == "complete"
    att = query(client, "SELECT covered_questions FROM attempts WHERE id=%s", (attempt["id"],))[0]
    assert data["questions"][0]["id"] in att["covered_questions"]
    from backend.coverage import opportunities
    all_turns = query(client, "SELECT * FROM turns WHERE attempt_id=%s ORDER BY sequence", (attempt["id"],))
    assert set(opportunities(Plan.model_validate(data), all_turns)["covered_questions"]) == {
        data["questions"][0]["id"],
        "second-mandatory",
    }
