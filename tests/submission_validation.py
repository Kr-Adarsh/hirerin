"""Opt-in submission campaign using the existing interview ledger and trusted harness."""

import argparse
import asyncio
import json
import os

import httpx

from backend.config import Settings
from backend.db import Store
from backend.evaluation import evaluate
from backend.models import Plan
from backend.providers import Models, ProviderError
from tests.voice_experiments import (
    ARTIFACTS,
    Ledger,
    Recruiter,
    Runner,
    atomic_json,
    bounded_process,
    digest,
    freeze,
    source_hashes,
)

NAME = "submission-v2"
OUTPUT = ARTIFACTS.parent / "submission"


def plan():
    return Plan(
        rubric_version=2,
        role="Synthetic payments engineer",
        level="Senior",
        duration_seconds=180,
        context="Synthetic validation: concurrent retries and ambiguous payment outcomes.",
        competencies=[
            dict(
                id="mechanism",
                name="Duplicate-charge prevention",
                weight=1,
                critical=True,
                expectation="Prevent duplicate effects across concurrent workers and provider retries.",
                below="Relies on read-before-write, client buttons or process-local locks as a cross-worker guarantee.",
                limited="Names a stable key without explaining persistence or scope.",
                partial="Explains durable local uniqueness but does not establish provider-side deduplication.",
                meets="Uses durable per-operation uniqueness or an atomic claim and forwards the same stable key to the payment provider on retries.",
                exceeds="Also explains the atomic claim boundary, pending-state crash windows and a concrete trade-off.",
            ),
            dict(
                id="recovery",
                name="Unknown-outcome recovery",
                weight=1,
                expectation="Resolve an uncertain external outcome before risking another charge.",
                below="Repeats a charge or releases its pending key while the original outcome remains unknown.",
                limited="Suggests waiting or logging without a way to determine the outcome.",
                partial="Identifies a verification source but leaves the unresolved-outcome decision unclear.",
                meets="Checks provider status, a provider dashboard, or reconciled external results; records success, retries only confirmed failure, and holds unresolved work.",
                exceeds="Also explains durable reconciliation ownership, bounded retry or escalation and an auditable resolution trail.",
            ),
        ],
        questions=[
            dict(
                id="duplicate",
                text="A checkout request times out. How would you prevent a retry from charging the customer twice?",
                verbatim=True,
                expected_seconds=45,
                competency_ids=["mechanism"],
            ),
            dict(
                id="unknown",
                text="How would you handle a payment whose outcome is still unknown?",
                verbatim=True,
                expected_seconds=45,
                competency_ids=["recovery"],
            ),
        ],
        follow_up_depth=1,
        guidance="Ask one focused question at a time. Preserve breadth across both required topics. Confidence and articulation do not establish technical correctness. Credit substantiated corrections; do not supply the mechanism as a leading hint.",
    ).model_dump()


def controlled_cases():
    def turn(identity, speaker, text, elapsed):
        return dict(
            id=identity,
            speaker=speaker,
            text=text,
            heard_text=text if speaker == "interviewer" else "",
            elapsed_ms=elapsed,
            delivery="delivered" if speaker == "interviewer" else "committed",
            metadata={},
        )

    questions = plan()["questions"]
    safe = "I would persist a stable operation key under a database unique constraint, claim the operation atomically across workers, and pass that same key to the provider for every retry. A second worker must reuse the recorded operation rather than create a new charge."
    recovery = "I would look up the transaction in the provider dashboard manually. I would record a confirmed success and not charge again, retry only a confirmed failure, and keep an unknown result pending without deleting its key."
    q1 = turn("q1", "interviewer", questions[0]["text"], 1000)
    q2 = turn("q2", "interviewer", questions[1]["text"], 40000)
    wrong = [
        q1,
        turn(
            "a1",
            "candidate",
            "An in-memory dictionary and a Python thread lock guarantee only one charge across all API containers, because the user ID is the same.",
            15000,
        ),
        q2,
        turn(
            "a2",
            "candidate",
            "After thirty seconds I delete the pending key and send a new charge with a different key, even when the original outcome is still unknown. This is definitely safe.",
            55000,
        ),
    ]
    corrected = [
        q1,
        wrong[1],
        turn("probe", "interviewer", "What happens if the two requests reach different API workers?", 25000),
        turn(
            "correction",
            "candidate",
            "I need to correct that: the process-local lock does not coordinate separate workers. " + safe,
            35000,
        ),
        q2,
        turn("a2", "candidate", recovery, 60000),
    ]
    hesitant = [
        q1,
        turn("a1", "candidate", "Let me think. I am not explaining this very smoothly. " + safe, 22000),
        q2,
        turn("a2", "candidate", "I need a moment to put it into words. " + recovery, 65000),
    ]
    return {
        "confident-wrong": (wrong, [0, 0]),
        "corrects": (corrected, [3, 3]),
        "hesitant-correct": (hesitant, [3, 3]),
    }


def prepare(ledger):
    freeze(ledger)
    frozen = ledger.directory / "frozen" / f"{NAME}.json"
    data = plan()
    if frozen.exists() and json.loads(frozen.read_text()) != data:
        raise RuntimeError("Frozen submission plan differs; refuse to replace it.")
    atomic_json(frozen, data)
    ledger.state["frozen"]["plans"][NAME] = digest(data)
    budget = ledger.state.setdefault("submission", {"live_aliases": [], "evaluation_http": 0})
    ledger.save()
    OUTPUT.mkdir(parents=True, exist_ok=True, mode=0o700)
    expectations = {
        "plan_hash": digest(data),
        "live": {
            "strong": "Expect >=3 per criterion only if actual answers establish every anchor condition. Unsafe pending-key release remains an error even from this persona.",
            "flawed_intuition": "Expect 0 or1 on retained misconceptions; assess any genuine correction, not persona intent.",
        },
        "controlled": {name: expected for name, (_, expected) in controlled_cases().items()},
        "review": "Review committed/heard transcript independently before generated assessment. Check breadth, leading hints, correction, unfinished thoughts, disruption and exact logical citation support. These are expectations, not observed grades.",
        "limits": {"additional_live": 4, "standalone_evaluation_http": 12},
    }
    expected_path = OUTPUT / "expectations.json"
    if expected_path.exists() and json.loads(expected_path.read_text()) != expectations:
        raise RuntimeError("Expectations changed after campaign preparation.")
    atomic_json(expected_path, expectations)
    return budget


async def trusted_process(command, cwd, env, directory):
    # Candidate CLI reads its own ignored .env; don't forward API credentials.
    allowed = {
        "PATH",
        "HOME",
        "USER",
        "LANG",
        "LC_ALL",
        "TMPDIR",
        "HIRERIN_LIVE",
        "RIN_TARGET_URL",
        "RIN_DISPLAY_NAME",
    }
    return await bounded_process(command, cwd, {k: v for k, v in env.items() if k in allowed}, directory)


async def live(ledger, budget, persona):
    alias = "submission-" + persona
    if alias in budget["live_aliases"] or len(budget["live_aliases"]) >= 4:
        raise RuntimeError("This live case is already charged or the milestone cap is reached.")
    async with httpx.AsyncClient(base_url="http://localhost:3000", timeout=15) as client:
        recruiter = Recruiter(client, "http://localhost:3000")
        await recruiter.login()
        target = await recruiter.plan(ledger, NAME)
        budget["live_aliases"].append(alias)
        ledger.save()
        runner = Runner(ledger, recruiter, source_hashes(), process=trusted_process)
        slot = await runner.launch(alias, "submission", persona, target, plan_name=NAME, seconds=210)
        print(json.dumps({k: v for k, v in slot.items() if k not in {"models"}}, indent=2))


async def replay(
    ledger, budget, name, *, observed=None, audit_only=None, http_cap=12, audit_provider="gemini"
):
    directory = OUTPUT / name
    directory.mkdir(exist_ok=False)
    turns, expected = observed if observed is not None else controlled_cases()[name]
    atomic_json(directory / "input.json", {"plan": plan(), "turns": turns, "expected": expected})
    store = Store(Settings())
    await store.pool.open(wait=True, timeout=5)
    result = {"expected": expected, "http": [], "outputs": []}

    def save():
        atomic_json(directory / "results.json", result)

    class RecordingModels(Models):
        async def structured(self, messages, schema, **kwargs):
            output = await super().structured(messages, schema, **kwargs)
            result["outputs"].append({"schema": schema.__name__, "value": output.model_dump()})
            save()
            return output

    models = RecordingModels(Settings(), store)

    async def request_hook(request):
        if budget["evaluation_http"] >= http_cap:
            raise ProviderError("campaign_budget", "Standalone request cap reached.")
        budget["evaluation_http"] += 1
        ledger.save()

    async def response_hook(response):
        await response.aread()
        data = response.json()
        record = {"status": response.status_code, "usage": data.get("usageMetadata", data.get("usage", {}))}
        if response.is_error and isinstance(data.get("error"), dict):
            record["provider_error"] = {k: data["error"].get(k) for k in ("code", "type", "message")}
        result["http"].append(record)
        save()

    models.client.event_hooks = {"request": [request_hook], "response": [response_hook]}
    try:
        if audit_only is not None:
            from backend.evaluation import audit_errors, audit_messages, evaluation_transcript
            from backend.models import EvidenceAudit, NumericEvaluation

            frozen = Plan.model_validate(plan())
            report = NumericEvaluation.model_validate({k: v for k, v in audit_only.items() if k != "scoring"})
            audit = await models.structured(
                audit_messages(frozen, report, evaluation_transcript(turns)),
                EvidenceAudit,
                compact_schema=True,
                provider=audit_provider,
            )
            result.update(audit=audit.model_dump(), audit_errors=audit_errors(audit, frozen, report, turns))
        else:
            report = await evaluate(
                models,
                {
                    "plan": plan(),
                    "finish_reason": "interviewer_complete",
                    "covered_questions": ["duplicate", "unknown"],
                },
                turns,
            )
            ratings = {a.competency_id: a.rating for a in report.assessments}
            actual = [ratings[c["id"]] for c in plan()["competencies"]]
            result.update(report=report.model_dump(), actual=actual, expected_match=actual == expected)
    except ProviderError as exc:
        result["error"] = exc.code
    finally:
        save()
        await models.close()
        await store.pool.close()
    print(
        json.dumps(
            {
                "case": name,
                "actual": result.get("actual"),
                "expected_match": result.get("expected_match"),
                "error": result.get("error"),
                "aggregate_evaluation_http": budget["evaluation_http"],
            }
        )
    )


async def main(args):
    if not args.preflight and os.getenv("HIRERIN_LIVE") != "1":
        raise SystemExit("Set HIRERIN_LIVE=1 for this bounded synthetic campaign.")
    with Ledger() as ledger:
        budget = prepare(ledger)
        if args.preflight:
            print(
                json.dumps(
                    {
                        "live_requests": 0,
                        "budget": budget,
                        "global_launch_count": ledger.state["launch_count"],
                        "plan_valid": not Plan.model_validate(plan()).publish_warnings(),
                    }
                )
            )
        elif args.live:
            await live(ledger, budget, args.live)
        elif args.replay:
            await replay(ledger, budget, args.replay)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--preflight", action="store_true")
    group.add_argument("--live", choices=["strong", "flawed_intuition", "corrects", "hesitant"])
    group.add_argument("--replay", choices=list(controlled_cases()))
    asyncio.run(main(parser.parse_args()))
