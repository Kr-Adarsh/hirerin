import asyncio
import json
import logging
import os
import random
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

import httpx
from pydantic import ValidationError

from backend.models import identifier

log = logging.getLogger(__name__)

# Confirmed pre-transmission failures: httpx raised before sending HTTP request bytes.
PRE_SEND_ERRORS = (
    httpx.ConnectError,
    httpx.ConnectTimeout,
    httpx.PoolTimeout,
    httpx.UnsupportedProtocol,
)
OVERLOAD_STATUS_CODES = {500, 502, 503, 504, 529}
AUTH_STATUS_CODES = {401, 403}


class ProviderError(Exception):
    def __init__(
        self,
        code,
        message="A speech or model service is temporarily unavailable. Please retry.",
        *,
        category=None,
        retryable=False,
        retry_after=None,
        pre_send=False,
    ):
        super().__init__(message)
        self.code = code
        self.category = category or _classify_code(code)
        self.retryable = retryable
        self.retry_after = retry_after
        self.pre_send = pre_send


def _classify_code(code):
    if code in {"provider_quota", "minute_quota"}:
        return "rate_limit"
    if code == "daily_quota":
        return "daily_quota"
    if code == "context_budget":
        return "context_budget"
    if code == "not_configured":
        return "not_configured"
    if code == "model_busy":
        return "busy"
    if code in {"provider_http_401", "provider_http_403", "auth_isolated"}:
        return "auth"
    if code in {f"provider_http_{s}" for s in OVERLOAD_STATUS_CODES}:
        return "overload"
    if code in {"live_first_phrase_timeout", "response_delayed", "timeout"}:
        return "timeout"
    if code in {
        "invalid_model_output",
        "incomplete_generation",
        "invalid_action_header",
        "missing_action_header",
        "empty_spoken_response",
        "forbidden_model_action",
        "unknown_question",
        "required_items_unaddressed",
        "nothing_to_repeat",
    }:
        return "invalid_output"
    if code.startswith("provider_http_4"):
        return "non_retryable"
    if code in {"model_stream_failed", "model_request_failed"}:
        return "transport"
    return "unknown"


def parse_retry_after(value, default=60.0):
    """Parse RFC 9110 Retry-After (delta-seconds or HTTP-date), clamped to [1, 3600]."""
    if value is None:
        return float(default)
    raw = str(value).strip()
    if not raw:
        return float(default)
    try:
        delay = float(raw)
    except ValueError:
        try:
            target = parsedate_to_datetime(raw)
            if target.tzinfo is None:
                target = target.replace(tzinfo=UTC)
            delay = (target - datetime.now(UTC)).total_seconds()
        except (TypeError, ValueError, OverflowError):
            return float(default)
    return min(3600.0, max(1.0, delay))


@dataclass
class RetryBudget:
    max_attempts: int
    deadline_mono: float
    base_delay: float
    max_delay: float
    attempts_used: int = 0

    def remaining(self):
        return max(0.0, self.deadline_mono - time.monotonic())

    def next_delay(self, attempt_index, *, retry_after=None, rng=random.uniform):
        """Return bounded backoff delay with jitter, never shorter than Retry-After.

        Returns None when the required wait cannot fit inside the remaining budget.
        """
        left = self.remaining()
        margin = 0.05
        if retry_after is not None:
            wait = max(0.0, float(retry_after))
            if wait > left - margin:
                return None
            return wait
        capped = min(self.max_delay, self.base_delay * (2**attempt_index))
        delay = capped * rng(0.5, 1.0)
        if delay > left - margin:
            return None
        return max(0.0, delay)


def parse_json(value):
    def unique(pairs):
        result = {}
        for key, item in pairs:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = item
        return result

    return json.loads(value, object_pairs_hook=unique)


_GEMINI_DROPPED_SCHEMA_KEYS = {
    "title",
    "default",
    "minimum",
    "maximum",
    "exclusiveMinimum",
    "exclusiveMaximum",
    "minLength",
    "maxLength",
    "minItems",
    "maxItems",
}


def compact_json_schema(value):
    """Strip bounds that can trip Gemini decoding-state limits; Pydantic enforces them locally."""
    if isinstance(value, list):
        return [compact_json_schema(item) for item in value]
    if isinstance(value, dict):
        return {
            k: compact_json_schema(v)
            for k, v in value.items()
            if k not in _GEMINI_DROPPED_SCHEMA_KEYS
        }
    return value


def strict_json_schema(value):
    """Ensure every object node sets required=all properties and additionalProperties=False for Groq strict mode."""
    if isinstance(value, list):
        return [strict_json_schema(item) for item in value]
    if not isinstance(value, dict):
        return value
    result = {k: strict_json_schema(v) for k, v in value.items()}
    if result.get("type") == "object" and "properties" in result:
        result["required"] = list(result["properties"])
        result["additionalProperties"] = False
    return result


@dataclass
class Pool:
    name: str
    keys: list[str] = field(repr=False)
    rpm: int
    tpm: int
    rpd: int
    tpd: int
    semaphore: asyncio.Semaphore = field(repr=False)
    foreground_waiters: int = 0
    inflight: int = 0
    key_index: int = 0
    key_cooldowns: dict[int, float] = field(default_factory=dict, repr=False)

    def _prune_cooldowns(self, now_mono):
        expired = [idx for idx, until in self.key_cooldowns.items() if until <= now_mono]
        for idx in expired:
            self.key_cooldowns.pop(idx, None)

    def available_key_wait(self):
        """Return 0 when at least one key is usable, else seconds until earliest key recovers."""
        if not self.keys:
            return 300.0
        now_mono = time.monotonic()
        self._prune_cooldowns(now_mono)
        if len(self.key_cooldowns) < len(self.keys):
            return 0.0
        return max(0.05, min(self.key_cooldowns.values()) - now_mono)

    def next_key(self):
        """Pick next non-isolated (index, key) round-robin, or None if every key is isolated."""
        if not self.keys:
            return None
        now_mono = time.monotonic()
        self._prune_cooldowns(now_mono)
        total = len(self.keys)
        for offset in range(total):
            idx = (self.key_index + offset) % total
            if idx not in self.key_cooldowns:
                self.key_index = idx + 1
                return idx, self.keys[idx]
        return None

    def isolate_key(self, index, seconds):
        if 0 <= index < len(self.keys):
            self.key_cooldowns[index] = max(
                self.key_cooldowns.get(index, 0.0), time.monotonic() + max(1.0, float(seconds))
            )


class Models:
    def __init__(self, settings, store, transport=None):
        self.settings, self.store = settings, store
        self.client = httpx.AsyncClient(
            timeout=httpx.Timeout(settings.model_timeout, connect=5), transport=transport
        )
        self.pools = {}
        for provider, key in (("groq", settings.groq_key), ("gemini", settings.gemini_key)):
            configured = json.loads(os.getenv(provider.upper() + "_CREDENTIALS", "[]"))
            if not configured and key:
                configured = [{"key": key, "pool": "shared"}]
            for entry in configured:
                name = f"{provider}:{entry.get('pool', 'shared')}"
                if name in self.pools:
                    self.pools[name].keys.append(entry["key"])
                    continue
                defaults = (25, 7000, 850, 170000) if provider == "groq" else (12, 200000, 480, 0)
                limits = [
                    int(os.getenv(provider.upper() + "_" + n, str(d)))
                    for n, d in zip(("RPM", "TPM", "RPD", "TPD"), defaults)
                ]
                if min(limits[:3]) < 1 or limits[3] < 0:
                    raise RuntimeError("Provider limits must be positive; optional TPD may be zero.")
                self.pools[name] = Pool(
                    name, [entry["key"]], *limits, asyncio.Semaphore(settings.provider_inflight)
                )

    @property
    def ready(self):
        return bool(self.settings.gnani_key and any(p.startswith("gemini:") for p in self.pools))

    async def close(self):
        await self.client.aclose()

    @staticmethod
    def _estimate_input_tokens(messages, response_schema=None):
        # Measured ~4.2-4.6 chars/token across live JSON+schema turns; //4 stays conservatively above actuals.
        chars = sum(len(str(m.get("content", ""))) + 24 for m in messages)
        if response_schema:
            chars += len(json.dumps(response_schema, separators=(",", ":")))
        return max(1, (chars + 3) // 4)

    def _groq_output_limit(self):
        return getattr(self.settings, "groq_live_output_tokens", 1024)

    def live_request_tokens(self, messages, provider, response_schema=None):
        output_limit = (
            self._groq_output_limit() if provider == "groq" and "gpt-oss" in self.settings.groq_model else 384
        )
        return self._estimate_input_tokens(messages, response_schema=response_schema) + output_limit

    def live_context_fits(self, provider, messages, response_schema=None):
        budgets = [
            p.tpm
            for name, p in self.pools.items()
            if name.startswith(provider + ":") and hasattr(p, "tpm")
        ]
        return not budgets or (
            self.live_request_tokens(messages, provider, response_schema=response_schema) <= max(budgets)
        )

    async def _check_pool(self, pool, tokens, reserve=True):
        """Atomically inspect (and optionally reserve) capacity for one pool.

        Returns (wait_seconds, reservation_id, reason, remaining_tpm_ratio).
        """
        if tokens > pool.tpm:
            return 0.0, None, "context_budget", 0.0
        key_wait = pool.available_key_wait() if hasattr(pool, "available_key_wait") else 0.0
        if key_wait > 0:
            return key_wait, None, "auth_isolated", 0.0
        async with self.store.pool.connection() as conn, conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (pool.name,))
            cooldown = await (
                await conn.execute(
                    "SELECT EXTRACT(epoch FROM (until_at-now())) AS wait FROM quota_cooldowns WHERE pool=%s AND until_at>now()",
                    (pool.name,),
                )
            ).fetchone()
            if cooldown:
                return max(0.05, float(cooldown["wait"])), None, "cooldown", 0.0
            usage = await (
                await conn.execute(
                    """SELECT count(*) FILTER(WHERE created_at>now()-interval '60 seconds') AS rpm,
                COALESCE(sum(tokens) FILTER(WHERE created_at>now()-interval '60 seconds'),0) AS tpm,
                count(*) AS rpd,COALESCE(sum(tokens),0) AS tpd,
                EXTRACT(epoch FROM (min(created_at) FILTER(WHERE created_at>now()-interval '60 seconds')+interval '60 seconds'-now())) AS wait
                FROM quota_reservations WHERE pool=%s AND created_at>now()-interval '24 hours'""",
                    (pool.name,),
                )
            ).fetchone()
            if usage["rpd"] >= pool.rpd:
                return 0.0, None, "daily_rpd", 0.0
            if pool.tpd and usage["tpd"] + tokens > pool.tpd:
                return 0.0, None, "daily_tpd", 0.0
            if usage["rpm"] >= pool.rpm:
                return max(0.05, float(usage["wait"] or 1)), None, "minute_rpm", 0.0
            if usage["tpm"] + tokens > pool.tpm:
                return max(0.05, float(usage["wait"] or 1)), None, "minute_tpm", 0.0
            remaining_ratio = max(0.0, (pool.tpm - int(usage["tpm"])) / pool.tpm)
            if not reserve:
                return 0.0, None, None, remaining_ratio
            reservation = identifier()
            await conn.execute(
                "INSERT INTO quota_reservations(id,pool,tokens) VALUES(%s,%s,%s)",
                (reservation, pool.name, tokens),
            )
            return 0.0, reservation, None, remaining_ratio

    async def _reserve(self, pool, tokens, reserve=True):
        wait, reservation, reason, _ = await self._check_pool(pool, tokens, reserve=reserve)
        if reason == "context_budget":
            raise ProviderError(
                "context_budget",
                "This turn exceeds the configured model budget. Please shorten the answer or retry later.",
                category="context_budget",
            )
        if reason in {"daily_rpd", "daily_tpd"}:
            raise ProviderError(
                "daily_quota",
                "The model's daily allowance is exhausted. Please try again after it resets.",
                category="daily_quota",
            )
        if reason == "auth_isolated":
            raise ProviderError(
                "auth_isolated",
                "Model credentials are temporarily unavailable.",
                category="auth",
            )
        return wait, reservation

    async def _release_reservation(self, reservation):
        """Delete a reservation ONLY for confirmed pre-transmission failures."""
        if reservation:
            await self.store.execute("DELETE FROM quota_reservations WHERE id=%s", (reservation,))

    async def admit(self):
        if not self.ready:
            raise ProviderError(
                "not_configured", "Voice and evaluation services must be configured before starting."
            )
        available = False
        for pool in self.pools.values():
            if not isinstance(pool, Pool):
                available = True
                break
            try:
                wait, _ = await self._reserve(pool, min(pool.tpm, 1024), reserve=False)
                if not wait:
                    available = True
                    break
            except ProviderError:
                continue
        if not available:
            raise ProviderError(
                "capacity_full",
                "Model capacity is currently full. Retry shortly; your clock has not started.",
            )

    async def has_live_capacity(self, provider, messages, response_schema=None):
        """Return False only when every configured pool for provider lacks rolling capacity right now."""
        pools = [p for name, p in self.pools.items() if name.startswith(provider + ":")]
        if not pools:
            return False
        tokens = self.live_request_tokens(messages, provider, response_schema=response_schema)
        for pool in pools:
            if not isinstance(pool, Pool):
                return True
            wait, _, reason, _ = await self._check_pool(pool, tokens, reserve=False)
            if not reason and wait == 0:
                return True
        return False

    async def pick_live_providers(
        self, messages, preferred=None, max_attempts=3, metric=None, response_schema=None
    ):
        """Select eligible live providers using current rolling-window capacity without reserving."""
        if preferred is None:
            primary = getattr(self.settings, "live_interview", "groq")
            secondary = "gemini" if primary == "groq" else "groq"
            preferred = (primary, secondary)
        eligible = []
        for provider in preferred:
            pools = [p for name, p in self.pools.items() if name.startswith(provider + ":")]
            if not pools:
                continue
            tokens = self.live_request_tokens(messages, provider, response_schema=response_schema)
            best_reason = None
            has_usable = False
            for pool in pools:
                if not isinstance(pool, Pool):
                    # Preserve compatibility with test stubs that place placeholder objects in pools.
                    has_usable = True
                    break
                wait, _, reason, _ = await self._check_pool(pool, tokens, reserve=False)
                if not reason and wait == 0:
                    has_usable = True
                    break
                best_reason = best_reason or reason
            if has_usable:
                eligible.append(provider)
            elif best_reason and metric:
                await metric(f"quota_rejected:{provider}:{best_reason}", 1)
                if provider == "groq" and best_reason == "context_budget":
                    await metric("live_context_routed_to_gemini", 1)
        if not eligible:
            return []
        if len(eligible) >= 2:
            # Fast primary first, immediate fallback to healthy secondary, plus one bounded secondary retry.
            return [eligible[0], eligible[1], eligible[1]][:max_attempts]
        return [eligible[0]] * min(2, max_attempts)

    @asynccontextmanager
    async def _slot_with_key(self, provider, tokens, background=False, metric=None):
        pools = [p for name, p in self.pools.items() if name.startswith(provider + ":")]
        if not pools:
            raise ProviderError("not_configured", f"The {provider} model is not configured.")
        # Check pools in order of lowest contention first; only fall back to error if none can fit.
        ordered = sorted(pools, key=lambda p: p.inflight + p.foreground_waiters)
        last_reason, last_wait = None, 0.0
        for pool in ordered:
            if not background:
                pool.foreground_waiters += 1
            acquired = False
            try:
                async with asyncio.timeout(6 if not background else 30):
                    while background and (
                        pool.foreground_waiters or pool.inflight >= max(1, self.settings.provider_inflight - 1)
                    ):
                        await asyncio.sleep(0.05)
                    await pool.semaphore.acquire()
                    acquired = True
                    pool.inflight += 1
                wait, reservation, reason, _ = await self._check_pool(pool, tokens, reserve=True)
                if reason:
                    last_reason, last_wait = reason, wait
                    if metric:
                        await metric(f"quota_rejected:{provider}:{reason}", 1)
                    continue
                picked = pool.next_key()
                if picked is None:
                    await self._release_reservation(reservation)
                    last_reason, last_wait = "auth_isolated", pool.available_key_wait()
                    if metric:
                        await metric(f"quota_rejected:{provider}:auth_isolated", 1)
                    continue
                key_index, key = picked
                yield pool, key_index, key, reservation
                return
            except TimeoutError:
                last_reason = "model_busy"
                if metric:
                    await metric(f"quota_rejected:{provider}:busy", 1)
            finally:
                if not background:
                    pool.foreground_waiters -= 1
                if acquired:
                    pool.inflight -= 1
                    pool.semaphore.release()
        if last_reason == "context_budget":
            raise ProviderError(
                "context_budget",
                "This turn exceeds the configured model budget. Please shorten the answer or retry later.",
                category="context_budget",
            )
        if last_reason in {"daily_rpd", "daily_tpd"}:
            raise ProviderError(
                "daily_quota",
                "The model's daily allowance is exhausted. Please try again after it resets.",
                category="daily_quota",
            )
        if last_reason == "auth_isolated":
            raise ProviderError(
                "auth_isolated",
                "Model credentials are temporarily unavailable.",
                category="auth",
                retry_after=last_wait or None,
            )
        if last_reason == "model_busy":
            raise ProviderError(
                "model_busy",
                "The model is busy. Please retry shortly.",
                category="busy",
                retryable=True,
            )
        raise ProviderError(
            "minute_quota",
            "The model is at its current capacity. Please retry shortly; your saved answer is safe.",
            category="rate_limit",
            retryable=True,
            retry_after=last_wait if last_reason == "cooldown" else None,
        )

    @asynccontextmanager
    async def slot(self, provider, tokens, background=False):
        async with self._slot_with_key(provider, tokens, background=background) as (pool, _, key, reservation):
            yield pool, key, reservation

    async def _check(self, response, pool, key_index=None):
        status = response.status_code
        if status == 429:
            delay = parse_retry_after(response.headers.get("retry-after"), default=60.0)
            await self.store.execute(
                """INSERT INTO quota_cooldowns(pool,until_at) VALUES(%s,now()+make_interval(secs=>%s))
                ON CONFLICT(pool) DO UPDATE SET until_at=GREATEST(quota_cooldowns.until_at,excluded.until_at)""",
                (pool.name, delay),
            )
            raise ProviderError(
                "provider_quota",
                "The model provider is at capacity. Please retry shortly.",
                category="rate_limit",
                retryable=True,
                retry_after=delay,
            )
        if status in AUTH_STATUS_CODES:
            # Isolate only the failing credential so healthy sibling keys in the pool keep serving.
            if key_index is not None:
                pool.isolate_key(key_index, getattr(self.settings, "auth_cooldown_seconds", 300.0))
            raise ProviderError(
                f"provider_http_{status}",
                category="auth",
                retryable=False,
            )
        if status in OVERLOAD_STATUS_CODES:
            ra_header = response.headers.get("retry-after")
            retry_after = parse_retry_after(ra_header) if ra_header else None
            raise ProviderError(
                f"provider_http_{status}",
                category="overload",
                retryable=True,
                retry_after=retry_after,
            )
        if status >= 400:
            raise ProviderError(
                f"provider_http_{status}",
                category="non_retryable",
                retryable=False,
            )

    @staticmethod
    def _usage_breakdown(usage):
        total = usage.get("total_tokens", usage.get("totalTokenCount"))
        if type(total) is not int or total < 0:
            return None
        prompt = usage.get("prompt_tokens", usage.get("promptTokenCount"))
        prompt = prompt if type(prompt) is int and 0 <= prompt <= total else None
        completion = usage.get("completion_tokens", usage.get("candidatesTokenCount"))
        completion = completion if type(completion) is int and 0 <= completion <= total else None
        thoughts = usage.get("thoughtsTokenCount")
        thoughts = thoughts if type(thoughts) is int and 0 <= thoughts <= total else None
        return {
            "total": total,
            "prompt": prompt,
            "completion": completion,
            "thoughts": thoughts,
        }

    async def _settle(self, reservation, usage, minimum=0):
        breakdown = self._usage_breakdown(usage)
        if breakdown is not None:
            # Interim totals must not release capacity another interview could use.
            assignment = "GREATEST(tokens,%s)" if minimum else "%s"
            await self.store.execute(
                f"UPDATE quota_reservations SET tokens={assignment} WHERE id=%s",
                (max(minimum, breakdown["total"]), reservation),
            )
            return breakdown
        return None

    @staticmethod
    def _log_attempt(
        provider,
        pool_name,
        key_index,
        *,
        mode,
        estimated,
        actual,
        category,
        status,
        latency_ms,
        retry_delay_ms=0.0,
        usage=None,
        input_estimated=None,
        output_reserve=None,
    ):
        payload = {
            "provider": provider,
            "pool": pool_name,
            "key_index": key_index,
            "mode": mode,
            "estimated_tokens": estimated,
            "actual_tokens": actual,
            "usage_known": actual is not None,
            "category": category,
            "status": status,
            "latency_ms": round(latency_ms, 1),
            "retry_delay_ms": round(retry_delay_ms, 1),
        }
        if input_estimated is not None:
            payload["input_estimated_tokens"] = input_estimated
        if output_reserve is not None:
            payload["output_reserve_tokens"] = output_reserve
        if usage:
            payload["prompt_tokens"] = usage["prompt"]
            payload["completion_tokens"] = usage["completion"]
            if input_estimated is not None and usage["prompt"] is not None:
                payload["input_delta_tokens"] = usage["prompt"] - input_estimated
            if usage["thoughts"] is not None:
                payload["thoughts_tokens"] = usage["thoughts"]
        log.info("model_attempt %s", json.dumps(payload))

    async def stream(self, messages, provider="groq", metric=None, stream_info=None, response_schema=None):
        # GPT-OSS's completion limit includes reasoning. A speech-sized limit can
        # exhaust its budget before it produces even the action header.
        output_limit = (
            self._groq_output_limit() if provider == "groq" and "gpt-oss" in self.settings.groq_model else 384
        )
        input_estimated = self._estimate_input_tokens(messages, response_schema=response_schema)
        estimated = input_estimated + output_limit
        slot_started = time.perf_counter()
        info = stream_info if isinstance(stream_info, dict) else {}
        info.update(
            provider=provider,
            input_estimated_tokens=input_estimated,
            output_reserve_tokens=output_limit,
            estimated_tokens=estimated,
            actual_tokens=None,
            usage_known=False,
            finish_reason=None,
            response_chars=0,
        )
        if metric:
            await metric(f"provider_selected:{provider}", 1)
            await metric(f"{provider}_context_estimated_tokens", estimated)
            await metric(f"{provider}_input_estimated_tokens", input_estimated)
            await metric(f"{provider}_output_reserve_tokens", output_limit)
        async with self._slot_with_key(provider, estimated, metric=metric) as (pool, key_index, key, reservation):
            if metric:
                await metric(f"{provider}_slot_wait_ms", (time.perf_counter() - slot_started) * 1000)
            if provider == "groq":
                url = "https://api.groq.com/openai/v1/chat/completions"
                headers = {"Authorization": "Bearer " + key}
                body = {
                    "model": self.settings.groq_model,
                    "messages": messages,
                    "stream": True,
                    "stream_options": {"include_usage": True},
                    "max_completion_tokens": output_limit,
                    "temperature": 0.4,
                }
                if response_schema:
                    body["response_format"] = {
                        "type": "json_schema",
                        "json_schema": {
                            "name": "LiveTurn",
                            "strict": True,
                            "schema": strict_json_schema(response_schema),
                        },
                    }
                if "gpt-oss" in self.settings.groq_model:
                    body["reasoning_effort"] = "low"
                    body["include_reasoning"] = False
            else:
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.settings.gemini_model}:streamGenerateContent?alt=sse"
                headers = {"x-goog-api-key": key}
                body = self._gemini_body(messages, 384)
                if response_schema:
                    body["generationConfig"].update(
                        responseMimeType="application/json",
                        responseJsonSchema=compact_json_schema(response_schema),
                    )
            http_started = time.perf_counter()
            request_sent = False
            actual_tokens = None
            usage_breakdown = None
            status_code = None
            category = "ok"
            lines = None
            try:
                first_content = False
                request_sent = True
                async with self.client.stream("POST", url, json=body, headers=headers) as response:
                    status_code = response.status_code
                    if metric:
                        await metric(
                            f"{provider}_http_headers_ms", (time.perf_counter() - http_started) * 1000
                        )
                    await self._check(response, pool, key_index)
                    lines = response.aiter_lines()
                    async for line in lines:
                        if not line.startswith("data:"):
                            continue
                        data = line[5:].strip()
                        if data == "[DONE]":
                            break
                        event = parse_json(data)
                        if provider == "groq":
                            choices = event.get("choices", [])
                            if event.get("usage"):
                                final = not choices or all(c.get("finish_reason") == "stop" for c in choices)
                                settled = await self._settle(
                                    reservation, event["usage"], minimum=0 if final else estimated
                                )
                                if final and settled is not None:
                                    usage_breakdown = settled
                                    actual_tokens = settled["total"]
                                    info["actual_tokens"] = settled["total"]
                                    info["prompt_tokens"] = settled["prompt"]
                                    info["completion_tokens"] = settled["completion"]
                                    info["usage_known"] = True
                            if choices:
                                if choices[0].get("finish_reason") is not None:
                                    info["finish_reason"] = choices[0]["finish_reason"]
                                delta = choices[0].get("delta", {}).get("content")
                                if delta:
                                    info["response_chars"] += len(delta)
                                    if metric and not first_content:
                                        first_content = True
                                        await metric(
                                            f"{provider}_first_content_ms",
                                            (time.perf_counter() - http_started) * 1000,
                                        )
                                    yield delta
                                if choices[0].get("finish_reason") in ("length", "content_filter"):
                                    raise ProviderError(
                                        "incomplete_generation", category="invalid_output", retryable=True
                                    )
                        else:
                            if event.get("usageMetadata"):
                                candidates = event.get("candidates", [])
                                final = bool(candidates) and all(
                                    c.get("finishReason") == "STOP" for c in candidates
                                )
                                settled = await self._settle(
                                    reservation, event["usageMetadata"], minimum=0 if final else estimated
                                )
                                if final and settled is not None:
                                    usage_breakdown = settled
                                    actual_tokens = settled["total"]
                                    info["actual_tokens"] = settled["total"]
                                    info["prompt_tokens"] = settled["prompt"]
                                    info["completion_tokens"] = settled["completion"]
                                    info["usage_known"] = True
                            for candidate in event.get("candidates", []):
                                if candidate.get("finishReason") is not None:
                                    info["finish_reason"] = candidate["finishReason"]
                                for part in candidate.get("content", {}).get("parts", []):
                                    if part.get("text") and not part.get("thought"):
                                        info["response_chars"] += len(part["text"])
                                        if metric and not first_content:
                                            first_content = True
                                            await metric(
                                                f"{provider}_first_content_ms",
                                                (time.perf_counter() - http_started) * 1000,
                                            )
                                        yield part["text"]
                                if candidate.get("finishReason") not in (None, "STOP"):
                                    raise ProviderError(
                                        "incomplete_generation", category="invalid_output", retryable=True
                                    )
            except GeneratorExit:
                # Caller aborted early (e.g. header/progression rejection). Only drain briefly
                # when explicitly requested so cancellation/timeouts never stall or mask errors.
                if info.get("drain_usage") and lines is not None and actual_tokens is None and status_code == 200:
                    try:
                        async with asyncio.timeout(0.25):
                            seen_lines = 0
                            async for line in lines:
                                seen_lines += 1
                                if seen_lines > 40:
                                    break
                                if not line.startswith("data:"):
                                    continue
                                data = line[5:].strip()
                                if data == "[DONE]":
                                    break
                                event = parse_json(data)
                                if provider == "groq":
                                    choices = event.get("choices", [])
                                    if choices and choices[0].get("finish_reason") is not None:
                                        info["finish_reason"] = choices[0]["finish_reason"]
                                    if event.get("usage"):
                                        final = not choices or all(
                                            c.get("finish_reason") == "stop" for c in choices
                                        )
                                        settled = await self._settle(
                                            reservation, event["usage"], minimum=0 if final else estimated
                                        )
                                        if final and settled is not None:
                                            usage_breakdown = settled
                                            actual_tokens = settled["total"]
                                            info["actual_tokens"] = settled["total"]
                                            info["prompt_tokens"] = settled["prompt"]
                                            info["completion_tokens"] = settled["completion"]
                                            info["usage_known"] = True
                                            break
                                else:
                                    candidates = event.get("candidates", [])
                                    for c in candidates:
                                        if c.get("finishReason") is not None:
                                            info["finish_reason"] = c["finishReason"]
                                    if event.get("usageMetadata"):
                                        final = bool(candidates) and all(
                                            c.get("finishReason") == "STOP" for c in candidates
                                        )
                                        settled = await self._settle(
                                            reservation,
                                            event["usageMetadata"],
                                            minimum=0 if final else estimated,
                                        )
                                        if final and settled is not None:
                                            usage_breakdown = settled
                                            actual_tokens = settled["total"]
                                            info["actual_tokens"] = settled["total"]
                                            info["prompt_tokens"] = settled["prompt"]
                                            info["completion_tokens"] = settled["completion"]
                                            info["usage_known"] = True
                                            break
                    except (TimeoutError, httpx.HTTPError, httpx.StreamConsumed, ValueError):
                        pass  # Keep conservative reservation when usage remains unknown.
                raise
            except asyncio.CancelledError:
                category = "cancelled"
                if not request_sent:
                    await self._release_reservation(reservation)
                raise
            except PRE_SEND_ERRORS:
                category = "transport"
                # Guaranteed no request bytes transmitted: release unbilled reservation.
                await self._release_reservation(reservation)
                raise ProviderError(
                    "model_stream_failed", category="transport", retryable=True, pre_send=True
                ) from None
            except httpx.TimeoutException:
                category = "timeout"
                raise ProviderError(
                    "live_first_phrase_timeout", category="timeout", retryable=True
                ) from None
            except httpx.HTTPError:
                category = "transport"
                raise ProviderError(
                    "model_stream_failed", category="transport", retryable=True
                ) from None
            except ValueError:
                category = "invalid_output"
                raise ProviderError(
                    "invalid_model_output", category="invalid_output", retryable=True
                ) from None
            except ProviderError as exc:
                category = exc.category
                raise
            finally:
                if metric:
                    if actual_tokens is not None:
                        await metric(f"{provider}_actual_tokens", actual_tokens)
                        await metric(f"{provider}_usage_delta_tokens", actual_tokens - estimated)
                        if usage_breakdown:
                            if usage_breakdown["prompt"] is not None:
                                await metric(f"{provider}_prompt_tokens", usage_breakdown["prompt"])
                                await metric(
                                    f"{provider}_input_delta_tokens",
                                    usage_breakdown["prompt"] - input_estimated,
                                )
                            if usage_breakdown["completion"] is not None:
                                await metric(f"{provider}_completion_tokens", usage_breakdown["completion"])
                    elif category == "ok":
                        await metric(f"{provider}_usage_unknown", 1)
                self._log_attempt(
                    provider,
                    pool.name,
                    key_index,
                    mode="live",
                    estimated=estimated,
                    actual=actual_tokens,
                    category=category,
                    status=status_code,
                    latency_ms=(time.perf_counter() - http_started) * 1000,
                    usage=usage_breakdown,
                    input_estimated=input_estimated,
                    output_reserve=output_limit,
                )

    @staticmethod
    def _gemini_body(messages, limit):
        return {
            "systemInstruction": {
                "parts": [{"text": "\n".join(m["content"] for m in messages if m["role"] == "system")}]
            },
            "contents": [
                {"role": "model" if m["role"] == "assistant" else "user", "parts": [{"text": m["content"]}]}
                for m in messages
                if m["role"] != "system"
            ],
            "generationConfig": {"maxOutputTokens": limit, "temperature": 0.2},
        }

    async def structured(
        self,
        messages,
        schema,
        *,
        background=True,
        provider="gemini",
        compact_schema=False,
        budget=None,
        metric=None,
    ):
        working = list(messages)
        if provider == "groq":
            working.insert(
                0,
                {
                    "role": "system",
                    "content": "Return one JSON object matching the response schema. The root must be an object, never an array. Do not use markdown.",
                },
            )
        per_request_timeout = (
            getattr(self.settings, "background_model_timeout", 30.0)
            if background
            else self.settings.model_timeout
        )
        if budget is None:
            budget = RetryBudget(
                max_attempts=2,
                deadline_mono=time.monotonic() + (2 * per_request_timeout + 8 if background else getattr(self.settings, "live_recovery_timeout_seconds", 9.0)),
                base_delay=getattr(self.settings, "background_retry_base_seconds", 0.75)
                if background
                else getattr(self.settings, "live_retry_base_seconds", 0.25),
                max_delay=getattr(self.settings, "background_retry_max_seconds", 6.0)
                if background
                else getattr(self.settings, "live_retry_max_seconds", 1.5),
            )
        for attempt in range(budget.max_attempts):
            if budget.remaining() <= 0:
                raise ProviderError("response_delayed", category="timeout", retryable=True)
            estimate = self._estimate_input_tokens(working) + 3000
            if metric:
                await metric(f"provider_selected:{provider}", 1)
                await metric(f"{provider}_estimated_tokens", estimate)
            async with self._slot_with_key(provider, estimate, background=background, metric=metric) as (
                pool,
                key_index,
                key,
                reservation,
            ):
                if provider == "gemini":
                    body = self._gemini_body(working, 3000)
                    response_schema = schema.model_json_schema()
                    if compact_schema:
                        response_schema = compact_json_schema(response_schema)
                    body["generationConfig"].update(
                        responseMimeType="application/json", responseJsonSchema=response_schema
                    )
                    url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.settings.gemini_model}:generateContent"
                    headers = {"x-goog-api-key": key}
                else:
                    body = {
                        "model": self.settings.groq_model,
                        "messages": working,
                        "max_completion_tokens": 3000,
                        "response_format": {
                            "type": "json_schema",
                            "json_schema": {
                                "name": schema.__name__,
                                "strict": True,
                                "schema": strict_json_schema(schema.model_json_schema()),
                            },
                        },
                    }
                    url, headers = (
                        "https://api.groq.com/openai/v1/chat/completions",
                        {"Authorization": "Bearer " + key},
                    )
                req_timeout = httpx.Timeout(min(per_request_timeout, max(0.5, budget.remaining())), connect=5)
                http_started = time.perf_counter()
                request_sent = False
                actual_tokens = None
                usage_breakdown = None
                status_code = None
                category = "ok"
                retry_error = None
                try:
                    request_sent = True
                    response = await self.client.post(url, headers=headers, json=body, timeout=req_timeout)
                    status_code = response.status_code
                    await self._check(response, pool, key_index)
                    data = response.json()
                    settled = await self._settle(
                        reservation, data.get("usageMetadata", data.get("usage", {}))
                    )
                    if settled is not None:
                        usage_breakdown = settled
                        actual_tokens = settled["total"]
                    if provider == "gemini":
                        text = "".join(
                            p.get("text", "")
                            for p in data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
                            if not p.get("thought")
                        )
                    else:
                        text = data["choices"][0]["message"]["content"]
                    return schema.model_validate(parse_json(text))
                except asyncio.CancelledError:
                    category = "cancelled"
                    if not request_sent:
                        await self._release_reservation(reservation)
                    raise
                except (ValidationError, ValueError, KeyError, IndexError):
                    category = "invalid_output"
                    if attempt >= budget.max_attempts - 1:
                        raise ProviderError(
                            "invalid_model_output", category="invalid_output", retryable=False
                        ) from None
                    working.append(
                        {
                            "role": "user",
                            "content": "The previous response did not match the requested schema. Return valid JSON matching it exactly.",
                        }
                    )
                except PRE_SEND_ERRORS:
                    category = "transport"
                    await self._release_reservation(reservation)
                    retry_error = ProviderError(
                        "model_request_failed", category="transport", retryable=True, pre_send=True
                    )
                except httpx.TimeoutException:
                    category = "timeout"
                    retry_error = ProviderError("response_delayed", category="timeout", retryable=True)
                except httpx.HTTPError:
                    category = "transport"
                    retry_error = ProviderError("model_request_failed", category="transport", retryable=True)
                except ProviderError as exc:
                    category = exc.category
                    if exc.category == "auth" and pool.available_key_wait() == 0 and attempt < budget.max_attempts - 1:
                        # Retry immediately using a healthy sibling credential in the same pool.
                        retry_error = exc
                    elif not exc.retryable or exc.category == "rate_limit" or attempt >= budget.max_attempts - 1:
                        raise
                    else:
                        retry_error = exc
                finally:
                    if metric:
                        if actual_tokens is not None:
                            await metric(f"{provider}_actual_tokens", actual_tokens)
                            await metric(f"{provider}_usage_delta_tokens", actual_tokens - estimate)
                            if usage_breakdown:
                                if usage_breakdown["prompt"] is not None:
                                    await metric(f"{provider}_prompt_tokens", usage_breakdown["prompt"])
                                if usage_breakdown["completion"] is not None:
                                    await metric(
                                        f"{provider}_completion_tokens", usage_breakdown["completion"]
                                    )
                        if category != "ok":
                            await metric(f"provider_failure_category:{category}", 1)
                    self._log_attempt(
                        provider,
                        pool.name,
                        key_index,
                        mode="background" if background else "live",
                        estimated=estimate,
                        actual=actual_tokens,
                        category=category,
                        status=status_code,
                        latency_ms=(time.perf_counter() - http_started) * 1000,
                        usage=usage_breakdown,
                    )
            if retry_error is not None:
                if attempt >= budget.max_attempts - 1:
                    raise retry_error
                if retry_error.category == "auth":
                    continue
                delay = budget.next_delay(attempt, retry_after=retry_error.retry_after)
                if delay is None:
                    raise retry_error
                if metric:
                    await metric(f"provider_retry_delay_ms:{provider}", delay * 1000)
                log.info(
                    "provider_retry %s",
                    json.dumps(
                        {
                            "provider": provider,
                            "category": retry_error.category,
                            "attempt": attempt + 1,
                            "delay_ms": round(delay * 1000, 1),
                        }
                    ),
                )
                await asyncio.sleep(delay)
