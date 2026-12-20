"""One real-model counterexample using the same semantic audit as production."""

import asyncio
import json
import os
from pathlib import Path

from backend.config import Settings
from backend.db import Store
from backend.evaluation import AUDIT_POLICY
from backend.models import EvidenceAudit
from backend.providers import Models
from backend.seed import example_plan


async def main():
    if os.getenv("HIRERIN_LIVE") != "1":
        raise SystemExit("Set HIRERIN_LIVE=1 for this single synthetic semantic audit.")
    result = json.loads(Path("tests/artifacts/live-interview/results.json").read_text())
    transcript = [
        {"id": str(i), "speaker": t["speaker"], "text": t["text"]} for i, t in enumerate(result["transcript"])
    ]
    report = result["report"]
    # Keep the flawed real report intact; remap its two synthetic quote sources.
    for assessment in report["assessments"]:
        for e in assessment["evidence"]:
            e["turn_id"] = next(
                t["id"] for t in transcript if t["speaker"] == "candidate" and e["quote"] in t["text"]
            )
    store = Store(Settings())
    await store.open()
    models = Models(Settings(), store)
    try:
        audit = await models.structured(
            [
                {"role": "system", "content": AUDIT_POLICY},
                {
                    "role": "user",
                    "content": json.dumps(
                        {"plan": example_plan().model_dump(), "transcript": transcript, "assessment": report}
                    ),
                },
            ],
            EvidenceAudit,
        )
        passed = bool(audit.unsupported)
        Path("tests/artifacts/live-evidence-audit.json").write_text(
            json.dumps({"unsupported": audit.unsupported, "rejected_overrating": passed}, indent=2)
        )
        print(json.dumps({"rejected_overrating": passed, "findings": audit.unsupported}, indent=2))
    finally:
        await models.close()
        await store.pool.close()


if __name__ == "__main__":
    asyncio.run(main())
