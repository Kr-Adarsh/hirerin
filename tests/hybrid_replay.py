"""Opt-in bounded replay through the existing interviewer; input/output can remain private."""

import argparse
import asyncio
import json
import os
import time
from contextlib import aclosing
from pathlib import Path

from backend.config import Settings
from backend.controller import action_stream, live_context
from backend.db import Store
from backend.models import Plan
from backend.providers import Models, ProviderError


async def replay(cases_path, output):
    if os.getenv("HIRERIN_LIVE") != "1":
        raise SystemExit("Set HIRERIN_LIVE=1 to authorize this bounded model replay.")
    cases = json.loads(cases_path.read_text())
    if not 1 <= len(cases) <= 3:
        raise SystemExit("Use one to three cases; no automatic retries.")
    output.mkdir(parents=True, exist_ok=False)
    settings = Settings()
    store = Store(settings)
    models = Models(settings, store)
    result = {
        "maximum_provider_attempts": 6,
        "provider_attempts": 0,
        "interview_starts": 0,
        "speech_requests": 0,
        "cases": [],
    }

    def save():
        (output / "results.json").write_text(json.dumps(result, indent=2) + "\n")

    save()
    try:
        await store.pool.open(wait=True, timeout=5)
        for case in cases:
            plan = Plan.model_validate(case["plan"])
            messages = live_context({"plan": case["plan"]}, case["turns"], case["state"])
            row = {
                "name": case["name"],
                "expected": case["expected"],
                "input_chars": len(json.dumps(messages)),
                "attempts": [],
            }
            result["cases"].append(row)
            for provider in ["groq", "gemini"]:
                result["provider_attempts"] += 1
                assert result["provider_attempts"] <= 6
                attempt = {"provider": provider, "metrics": []}
                row["attempts"].append(attempt)
                save()
                start = time.perf_counter()
                events = []

                async def metric(name, value):
                    attempt["metrics"].append({"name": name, "value": round(value, 2)})

                try:
                    async with asyncio.timeout(5):
                        async with aclosing(
                            action_stream(
                                models, messages, case["state"], plan, provider=provider, metric=metric
                            )
                        ) as stream:
                            async for kind, value in stream:
                                events.append((kind, value))
                                if kind == "action":
                                    row["action"] = value.model_dump()
                                    row["decision_ms"] = round((time.perf_counter() - start) * 1000, 2)
                                elif "first_phrase_ms" not in row:
                                    row["first_phrase_ms"] = round((time.perf_counter() - start) * 1000, 2)
                    row["spoken"] = " ".join(v for k, v in events if k == "phrase")
                    row["passed"] = (
                        (row["action"]["action"] == "listen" and not row["spoken"])
                        if case["expected"] == "listen"
                        else row["action"]["action"] not in {"listen", "wait"}
                    )
                    attempt["status"] = "completed"
                    save()
                    break
                except (ProviderError, TimeoutError) as exc:
                    attempt["status"] = exc.code if isinstance(exc, ProviderError) else "first_phrase_timeout"
                    save()
                    if any(k == "phrase" for k, _ in events) or provider == "gemini":
                        raise
    finally:
        await models.close()
        await store.pool.close()
        save()
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    asyncio.run(replay(args.cases, args.output))
