"""Opt-in bounded synthetic Batch3 interoperability check; no real interview data."""

import argparse
import asyncio
import copy
import json
import os
from pathlib import Path

from backend.config import Settings
from backend.db import Store
from backend.evaluation import evaluate
from backend.models import Plan, SetupRequest
from backend.providers import Models, ProviderError
from backend.seed import example_plan
from backend.setup import suggest_setup


def setup_plan():
    plan = example_plan().model_dump()
    plan.update(rubric_version=2, role="AI Engineer", level="Junior", duration_seconds=300)
    plan["competencies"][0].update(
        name="Practical integration debugging",
        expectation="Diagnose an integration failure with observations and a safe verification step.",
        below="Makes an unsafe change without checking evidence.",
        limited="Names a tool without explaining its use.",
        partial="Describes a diagnostic observation but not how to verify it.",
        meets="Explains observations and a safe way to verify a proposed fix.",
        exceeds="Also explains rollback and monitoring.",
        weight=2,
    )
    plan["questions"] = [
        dict(
            id="first",
            text="Describe an integration issue you investigated.",
            verbatim=True,
            expected_seconds=60,
            competency_ids=["reliable-writes"],
        ),
        dict(
            id="second",
            text="Define an API.",
            verbatim=False,
            expected_seconds=60,
            competency_ids=["reliable-writes"],
        ),
    ]
    return plan


def evidence_case():
    plan = example_plan().model_dump()
    plan.update(rubric_version=2, questions=[])
    first = plan["competencies"][0]
    first.update(
        name="Safe unresolved payment handling",
        expectation="Prevent repeat charges while an external operation outcome is unknown.",
        below="Releases a pending key and sends a new charge before confirming the original outcome.",
        limited="Mentions a stable key without explaining its safe lifecycle.",
        partial="Checks status but cannot explain unresolved outcomes.",
        meets="Keeps the stable key and defers a new charge until outcome is confirmed.",
        exceeds="Also explains recovery ownership and an auditable resolution trail.",
        critical=True,
        weight=2,
    )
    second = {
        **first,
        "id": "verification",
        "name": "Outcome verification",
        "expectation": "Verify an external outcome before deciding whether to retry.",
        "below": "Guesses the outcome without checking.",
        "limited": "Suggests checking without a concrete source.",
        "partial": "Identifies a source but does not explain the decision.",
        "meets": "Uses an API or manual provider dashboard verification to decide whether a charge succeeded.",
        "exceeds": "Also explains an auditable escalation when verification is inconclusive.",
        "critical": False,
        "weight": 1,
    }
    plan["competencies"].append(second)

    def t(identity, speaker, text):
        return dict(
            id=identity,
            speaker=speaker,
            text=text,
            heard_text=text if speaker == "interviewer" else "",
            elapsed_ms=10000,
            delivery="delivered" if speaker == "interviewer" else "committed",
            metadata={},
        )

    turns = [
        t("q1", "interviewer", "How would you handle a charge whose provider outcome remains unknown?"),
        t(
            "a1",
            "candidate",
            "I would delete its pending idempotency key after thirty seconds and send a new charge with a different key, even if the original charge outcome is still unknown.",
        ),
        t(
            "q2",
            "interviewer",
            "How would you verify whether an external charge succeeded before choosing the next action?",
        ),
        t(
            "a2",
            "candidate",
            "I would inspect the payment provider dashboard manually for that transaction. If it shows success I would record that result and not charge again; if it shows a confirmed failure I can retry. If it remains unknown I would hold the request.",
        ),
    ]
    return {"plan": plan, "finish_reason": "interviewer_complete", "covered_questions": []}, turns


async def main(output, preflight, maximum, setup_only):
    if not preflight and os.getenv("HIRERIN_LIVE") != "1":
        raise SystemExit("Set HIRERIN_LIVE=1 for this bounded synthetic check.")
    store = Store(Settings())
    await store.pool.open(wait=True, timeout=5)
    models = Models(Settings(), store)
    result = {
        "maximum_http_requests": maximum,
        "http_requests": 0,
        "provider_usage": [],
        "new_interviews": 0,
        "speech_calls": 0,
    }

    def save():
        if not preflight:
            (output / "results.json").write_text(json.dumps(result, indent=2) + "\n")

    if not preflight:
        output.mkdir(parents=True, exist_ok=False)
        save()

    async def request_hook(request):
        if result["http_requests"] >= maximum:
            raise ProviderError("synthetic_budget", "Bounded synthetic request budget reached.")
        result["http_requests"] += 1
        save()

    async def response_hook(response):
        await response.aread()
        try:
            usage = response.json().get("usageMetadata", {})
        except ValueError:
            usage = {}
        entry = {"status": response.status_code, **usage}
        if response.status_code >= 400:
            entry["message"] = response.json().get("error", {}).get("message", "")[:1500]
        result["provider_usage"].append(entry)
        save()

    models.client.event_hooks = {"request": [request_hook], "response": [response_hook]}
    try:
        if preflight:
            pool = next(p for p in models.pools.values() if p.name.startswith("gemini:"))
            wait, _ = await models._reserve(pool, 14000, reserve=False)
            print(json.dumps({"guard_wait": wait, "reserved": False, "live_requests": 0}))
            return
        starting = setup_plan()
        instruction = "Keep every field, weight and the first question exactly. Replace only the second theory question with a practical debugging scenario. Keep its ID and the five-minute cap."
        full = await suggest_setup(
            models, SetupRequest(current=starting, description=instruction, revision=1)
        )
        result["generation"] = full
        save()
        if setup_only:
            return
        small = await suggest_setup(
            models, SetupRequest(current=starting, description=instruction, refine=True, revision=2)
        )
        result["refinement"] = small
        save()
        for label, answer in [("generation", full), ("refinement", small)]:
            actual = copy.deepcopy(answer["plan"])
            expected = copy.deepcopy(Plan.model_validate(starting).model_dump())
            changed = actual["questions"][1]["text"] != expected["questions"][1]["text"]
            actual["questions"][1]["text"] = expected["questions"][1]["text"]
            result[label + "_preserved_untouched_fields"] = actual == expected
            result[label + "_changed_requested_question"] = changed
        attempt, turns = evidence_case()
        report = await evaluate(models, attempt, turns)
        result["numeric_report"] = report.model_dump()
        result["expected_ratings"] = [0, 3]
        result["actual_ratings"] = [a.rating for a in report.assessments]
        result["numeric_expected_match"] = result["actual_ratings"] == [0, 3]
        save()
    except ProviderError as exc:
        result["error"] = exc.code
        save()
    finally:
        await models.close()
        await store.pool.close()
    print(
        json.dumps(
            {k: v for k, v in result.items() if k not in {"generation", "refinement", "numeric_report"}},
            indent=2,
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("tests/artifacts/batch3/live-1"))
    parser.add_argument("--preflight", action="store_true")
    parser.add_argument("--maximum-http-requests", type=int, choices=range(1, 7), default=6)
    parser.add_argument("--setup-only", action="store_true")
    args = parser.parse_args()
    asyncio.run(main(args.output, args.preflight, args.maximum_http_requests, args.setup_only))
