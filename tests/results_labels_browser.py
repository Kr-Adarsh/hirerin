"""Rendered Results/report label contract using synthetic intercepted API responses."""

import copy
import os
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import expect, sync_playwright

from backend.models import NumericEvaluation, Plan
from backend.scoring import assessment_label, summarize
from tests.submission_validation import plan as campaign_plan


def main():
    origin = os.getenv("WORKSPACE_ORIGIN", "http://localhost:3001")
    output = Path("tests/artifacts/release-pass/results")
    output.mkdir(parents=True, exist_ok=True)
    frozen = campaign_plan()
    for i, c in enumerate(frozen["competencies"]):
        c["id"] = f"x-internal-criterion-{i}"
    frozen["questions"] = []
    rows, details, requests, errors = [], {}, [], []
    for i, (ratings, critical, label) in enumerate(
        [
            ((3, 3), False, "Prepared"),
            ((4, 2), False, "Mixed evidence"),
            ((4, 2), True, "Needs review"),
            ((4, 3), False, "Strong"),
            ((4, None), True, "Incomplete"),
        ]
    ):
        configured = copy.deepcopy(frozen)
        configured["competencies"][1]["critical"] = critical
        report = NumericEvaluation(
            summary="Synthetic display fixture.",
            assessments=[
                dict(
                    competency_id=c["id"],
                    status="assessed" if rating is not None else "insufficient_evidence",
                    rating=rating,
                    summary="Synthetic anchor rationale.",
                    evidence=[
                        dict(
                            turn_id="a",
                            quote="A confirmed statement.",
                            supports="Synthetic display evidence.",
                        )
                    ]
                    if rating is not None
                    else [],
                    next_question="Verify the unresolved condition.",
                )
                for c, rating in zip(configured["competencies"], ratings)
            ],
        )
        report = {
            **report.model_dump(),
            "scoring": summarize(Plan.model_validate(configured), report).model_dump(),
        }
        report["needs_review"] = (
            ["Critical criteria are below expectations or unassessed: x-internal-criterion-1"]
            if critical
            else []
        )
        assert assessment_label(report, "completed") == label
        row = dict(
            id=f"synthetic-{i}",
            interview_id="labels",
            candidate_name=label + " example",
            role=configured["role"],
            level=configured["level"],
            plan_number=1 if i < 3 else 2,
            created_at="2026-12-20T10:00:00Z",
            started_at="2026-12-20T10:00:00Z",
            ended_at="2026-12-20T10:02:00Z",
            status="ready",
            report_ready=True,
            decision=None,
            assessment_label=label,
            scoring=report["scoring"],
            key_finding="LIST_SUMMARY_MUST_NOT_APPEAR",
        )
        rows.append(row)
        details[row["id"]] = dict(
            id=row["id"],
            status="completed",
            assessment_label=label,
            plan_version_id=f"v{row['plan_number']}",
            plan_number=row["plan_number"],
            plan=configured,
            created_at=row["created_at"],
            expires_at="2027-01-19T10:00:00Z",
            finish_reason="candidate_end",
            reviewer_decision=None,
            diagnostics=[],
            report=report,
            turns=[
                dict(
                    id="a",
                    speaker="candidate",
                    text="A confirmed statement.",
                    heard_text="",
                    elapsed_ms=12000,
                    delivery="committed",
                    metadata={},
                )
            ],
        )
    interview = dict(
        id="labels",
        draft=frozen,
        share_token="synthetic",
        is_open=True,
        published_version=2,
        attempt_count=5,
        completed_count=5,
        created_at=rows[0]["created_at"],
        updated_at=rows[0]["created_at"],
        versions=[dict(id="v1", number=1), dict(id="v2", number=2)],
    )

    def route(r):
        path = urlparse(r.request.url).path
        if path == "/api/auth/me":
            return r.fulfill(json={"name": "Synthetic reviewer", "email": "synthetic@example.test"})
        if path == "/api/interviews":
            return r.fulfill(json=[interview])
        if path == "/api/results":
            query = parse_qs(urlparse(r.request.url).query)
            requests.append(query)
            matched = [
                row
                for row in rows
                if (not query.get("assessment") or row["assessment_label"] == query["assessment"][0])
                and (not query.get("version") or str(row["plan_number"]) == query["version"][0])
            ]
            return r.fulfill(json={"items": matched, "has_more": False})
        if path.startswith("/api/attempts/"):
            return r.fulfill(json=details[path.split("/")[-1]])
        return r.fulfill(status=404, json={"detail": "Synthetic route"})

    with sync_playwright() as p:
        browser = p.chromium.launch(
            executable_path="/usr/bin/google-chrome", headless=True, args=["--no-sandbox"]
        )
        page = browser.new_page(viewport={"width": 1366, "height": 1000})
        page.route("**/api/**", route)
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(origin + "/dashboard?interview=labels")
        for row in rows:
            tr = page.get_by_role("row").filter(has=page.get_by_text(row["candidate_name"], exact=True))
            expect(
                tr.get_by_text(
                    "Assessment ready" if row["assessment_label"] == "Prepared" else row["assessment_label"],
                    exact=True,
                )
            ).to_be_visible()
            expect(tr.get_by_text("Coverage", exact=False)).to_be_visible()
        expect(page.get_by_text("LIST_SUMMARY_MUST_NOT_APPEAR")).to_have_count(0)
        page.get_by_label("Filter by assessment").select_option("Mixed evidence")
        expect(page.get_by_role("link", name="View report for Mixed evidence example")).to_be_visible()
        expect(page.get_by_role("link", name="View report for Prepared example")).to_have_count(0)
        page.get_by_label("Filter by interview version").select_option("1")
        page.wait_for_function("location.search.includes('version=1')")
        expect(page.get_by_role("link", name="View report for Mixed evidence example")).to_be_visible()
        deadline = time.monotonic() + 5
        while not any(
            q.get("assessment") == ["Mixed evidence"] and q.get("version") == ["1"] for q in requests
        ):
            assert time.monotonic() < deadline, requests
            page.wait_for_timeout(100)
        page.get_by_role("button", name="Show all interviews").click()
        assert "version=" not in page.url
        page.get_by_role("button", name="Clear filters").click()
        for width in [1366, 390]:
            page.set_viewport_size({"width": width, "height": 900})
            expect(page.get_by_role("link", name="View report for Prepared example")).to_be_visible()
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            page.screenshot(path=str(output / f"list-{width}.png"), full_page=True)
        for identity, detail in details.items():
            page.goto(origin + f"/attempts/{identity}")
            weighted = page.get_by_role("region", name="Weighted assessment")
            expect(
                weighted.get_by_text(
                    "Assessment ready"
                    if detail["assessment_label"] == "Prepared"
                    else detail["assessment_label"],
                    exact=True,
                )
            ).to_be_visible()
            if detail["report"]["scoring"]["critical_flags"]:
                expect(weighted).to_contain_text("Critical requirements need human review")
            assert "x-internal-criterion-" not in page.locator("body").inner_text()
            page.get_by_role("button", name="Supporting evidence", exact=False).first.click()
            expect(page.locator("mark").first).to_contain_text("A confirmed statement.")
        assert any(q.get("assessment") == ["Mixed evidence"] and q.get("version") == ["1"] for q in requests)
        assert not errors, errors
        browser.close()
    print(
        "Results browser passed: shared labels, critical incomplete flags, label/version filtering, no summaries/IDs, quote jumps, desktop/mobile."
    )


if __name__ == "__main__":
    main()
