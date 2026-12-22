import asyncio
import json
import os
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

import httpx
from pydantic import ValidationError

from backend.models import identifier


class ProviderError(Exception):
    def __init__(self, code, message="A speech or model service is temporarily unavailable. Please retry."):
        super().__init__(message)
        self.code = code


def parse_json(value):
    def unique(pairs):
        result = {}
        for key, item in pairs:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = item
        return result

    return json.loads(value, object_pairs_hook=unique)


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

    async def _reserve(self, pool, tokens, reserve=True):
        if tokens > pool.tpm:
            raise ProviderError(
                "context_budget",
                "This turn exceeds the configured model budget. Please shorten the answer or retry later.",
            )
        async with self.store.pool.connection() as conn, conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (pool.name,))
            cooldown = await (
                await conn.execute(
                    "SELECT EXTRACT(epoch FROM (until_at-now())) AS wait FROM quota_cooldowns WHERE pool=%s AND until_at>now()",
                    (pool.name,),
                )
            ).fetchone()
            if cooldown:
                return float(cooldown["wait"]), None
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
            if usage["rpd"] >= pool.rpd or (pool.tpd and usage["tpd"] + tokens > pool.tpd):
                raise ProviderError(
                    "daily_quota",
                    "The model's daily allowance is exhausted. Please try again after it resets.",
                )
            if usage["rpm"] >= pool.rpm or usage["tpm"] + tokens > pool.tpm:
                return max(0.05, float(usage["wait"] or 1)), None
            if not reserve:
                return 0, None
            reservation = identifier()
            await conn.execute(
                "INSERT INTO quota_reservations(id,pool,tokens) VALUES(%s,%s,%s)",
                (reservation, pool.name, tokens),
            )
            return 0, reservation

    async def admit(self):
        if not self.ready:
            raise ProviderError(
                "not_configured", "Voice and evaluation services must be configured before starting."
            )
        available = False
        for pool in self.pools.values():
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

    @asynccontextmanager
    async def slot(self, provider, tokens, background=False):
        pools = [p for p in self.pools.values() if p.name.startswith(provider + ":")]
        if not pools:
            raise ProviderError("not_configured", f"The {provider} model is not configured.")
        pool = min(pools, key=lambda p: p.inflight + p.foreground_waiters)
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
            wait, reservation = await self._reserve(pool, tokens)
            if wait:
                # Long quota waits cannot turn into minutes of unexplained interview silence.
                raise ProviderError(
                    "minute_quota",
                    "The model is at its current capacity. Please retry shortly; your saved answer is safe.",
                )
            key = pool.keys[pool.key_index % len(pool.keys)]
            pool.key_index += 1
            yield pool, key, reservation
        except TimeoutError:
            raise ProviderError("model_busy", "The model is busy. Please retry shortly.") from None
        finally:
            if not background:
                pool.foreground_waiters -= 1
            if acquired:
                pool.inflight -= 1
                pool.semaphore.release()

    async def _check(self, response, pool):
        if response.status_code == 429:
            try:
                delay = min(3600, max(1, float(response.headers.get("retry-after", "60"))))
            except ValueError:
                delay = 60
            await self.store.execute(
                """INSERT INTO quota_cooldowns(pool,until_at) VALUES(%s,now()+make_interval(secs=>%s))
                ON CONFLICT(pool) DO UPDATE SET until_at=GREATEST(quota_cooldowns.until_at,excluded.until_at)""",
                (pool.name, delay),
            )
            raise ProviderError("provider_quota", "The model provider is at capacity. Please retry shortly.")
        if response.status_code >= 400:
            raise ProviderError("provider_http_" + str(response.status_code))

    async def _settle(self, reservation, usage, minimum=0):
        total = usage.get("total_tokens", usage.get("totalTokenCount"))
        if type(total) is int and total >= 0:
            # Interim totals must not release capacity another interview could use.
            assignment = "GREATEST(tokens,%s)" if minimum else "%s"
            await self.store.execute(
                f"UPDATE quota_reservations SET tokens={assignment} WHERE id=%s",
                (max(minimum, total), reservation),
            )

    def live_request_tokens(self, messages, provider):
        output_limit = 1024 if provider == "groq" and "gpt-oss" in self.settings.groq_model else 384
        return max(1, len(json.dumps(messages)) // 3) + output_limit

    def live_context_fits(self, provider, messages):
        budgets = [p.tpm for name, p in self.pools.items() if name.startswith(provider + ":")]
        return not budgets or self.live_request_tokens(messages, provider) <= max(budgets)

    async def stream(self, messages, provider="groq", metric=None):
        # GPT-OSS's completion limit includes reasoning. A speech-sized limit can
        # exhaust its budget before it produces even the action header.
        output_limit = 1024 if provider == "groq" and "gpt-oss" in self.settings.groq_model else 384
        estimated = self.live_request_tokens(messages, provider)
        slot_started = time.perf_counter()
        if metric:
            await metric(f"{provider}_context_estimated_tokens", estimated)
        async with self.slot(provider, estimated) as (pool, key, reservation):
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
                if "gpt-oss" in self.settings.groq_model:
                    body["reasoning_effort"] = "low"
                    body["include_reasoning"] = False
            else:
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.settings.gemini_model}:streamGenerateContent?alt=sse"
                headers = {"x-goog-api-key": key}
                body = self._gemini_body(messages, 384)
            try:
                first_content = False
                http_started = time.perf_counter()
                async with self.client.stream("POST", url, json=body, headers=headers) as response:
                    if metric:
                        await metric(
                            f"{provider}_http_headers_ms", (time.perf_counter() - http_started) * 1000
                        )
                    await self._check(response, pool)
                    async for line in response.aiter_lines():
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
                                await self._settle(
                                    reservation, event["usage"], minimum=0 if final else estimated
                                )
                            if choices:
                                delta = choices[0].get("delta", {}).get("content")
                                if delta:
                                    if metric and not first_content:
                                        first_content = True
                                        await metric(
                                            f"{provider}_first_content_ms",
                                            (time.perf_counter() - http_started) * 1000,
                                        )
                                    yield delta
                                if choices[0].get("finish_reason") in ("length", "content_filter"):
                                    raise ProviderError("incomplete_generation")
                        else:
                            if event.get("usageMetadata"):
                                candidates = event.get("candidates", [])
                                final = bool(candidates) and all(
                                    c.get("finishReason") == "STOP" for c in candidates
                                )
                                await self._settle(
                                    reservation, event["usageMetadata"], minimum=0 if final else estimated
                                )
                            for candidate in event.get("candidates", []):
                                for part in candidate.get("content", {}).get("parts", []):
                                    if part.get("text") and not part.get("thought"):
                                        if metric and not first_content:
                                            first_content = True
                                            await metric(
                                                f"{provider}_first_content_ms",
                                                (time.perf_counter() - http_started) * 1000,
                                            )
                                        yield part["text"]
                                if candidate.get("finishReason") not in (None, "STOP"):
                                    raise ProviderError("incomplete_generation")
            except (httpx.HTTPError, ValueError):
                raise ProviderError("model_stream_failed") from None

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

    async def structured(self, messages, schema, *, background=True, provider="gemini", compact_schema=False):
        working = list(messages)
        if provider == "groq":
            working.insert(
                0,
                {
                    "role": "system",
                    "content": "Return one JSON object matching the response schema. The root must be an object, never an array. Do not use markdown.",
                },
            )
        for attempt in range(2):
            estimate = len(json.dumps(working)) // 3 + 3000
            async with self.slot(provider, estimate, background) as (pool, key, reservation):
                if provider == "gemini":
                    body = self._gemini_body(working, 3000)
                    response_schema = schema.model_json_schema()
                    if compact_schema:
                        # Nested plan bounds can exceed Gemini's decoding-state limit.
                        # Pydantic still enforces every bound after generation.
                        def compact(value):
                            if isinstance(value, list):
                                return [compact(item) for item in value]
                            if isinstance(value, dict):
                                return {
                                    key: compact(item)
                                    for key, item in value.items()
                                    if key
                                    not in {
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
                                }
                            return value

                        response_schema = compact(response_schema)
                    body["generationConfig"].update(
                        responseMimeType="application/json", responseJsonSchema=response_schema
                    )
                    url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.settings.gemini_model}:generateContent"
                    headers = {"x-goog-api-key": key}
                else:

                    def strict_objects(value):
                        if isinstance(value, list):
                            return [strict_objects(item) for item in value]
                        if not isinstance(value, dict):
                            return value
                        result = {key: strict_objects(item) for key, item in value.items()}
                        if result.get("type") == "object" and "properties" in result:
                            result["required"] = list(result["properties"])
                            result["additionalProperties"] = False
                        return result

                    body = {
                        "model": self.settings.groq_model,
                        "messages": working,
                        "max_completion_tokens": 3000,
                        "response_format": {
                            "type": "json_schema",
                            "json_schema": {
                                "name": schema.__name__,
                                "strict": True,
                                "schema": strict_objects(schema.model_json_schema()),
                            },
                        },
                    }
                    url, headers = (
                        "https://api.groq.com/openai/v1/chat/completions",
                        {"Authorization": "Bearer " + key},
                    )
                try:
                    response = await self.client.post(url, headers=headers, json=body)
                    await self._check(response, pool)
                    data = response.json()
                    await self._settle(reservation, data.get("usageMetadata", data.get("usage", {})))
                    if provider == "gemini":
                        text = "".join(
                            p.get("text", "")
                            for p in data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
                            if not p.get("thought")
                        )
                    else:
                        text = data["choices"][0]["message"]["content"]
                    return schema.model_validate(parse_json(text))
                except (ValidationError, ValueError, KeyError, IndexError):
                    if attempt:
                        raise ProviderError("invalid_model_output") from None
                    working.append(
                        {
                            "role": "user",
                            "content": "The previous response did not match the requested schema. Return valid JSON matching it exactly.",
                        }
                    )
                except httpx.HTTPError:
                    if attempt:
                        raise ProviderError("model_request_failed") from None
                except ProviderError as exc:
                    if attempt or exc.code not in {
                        "provider_http_500",
                        "provider_http_502",
                        "provider_http_503",
                        "provider_http_504",
                    }:
                        raise
                    await asyncio.sleep(1)
