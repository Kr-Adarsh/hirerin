"""Synthetic Batch 3 editor, publication and numeric-report browser checks."""

import copy
import os
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import expect, sync_playwright

from backend.models import NumericEvaluation, Plan
from backend.scoring import summarize


def main():
    origin = os.getenv("WORKSPACE_ORIGIN", "http://localhost:3001")
    criteria = [
        dict(
            id=f"c{i}",
            name=f"Criterion {i}",
            expectation="Explain a concrete mechanism.",
            below="Proposes an unsafe mechanism.",
            limited="Names an approach without explaining it.",
            partial="Explains part of the mechanism.",
            meets="Explains safe normal handling.",
            exceeds="Also explains recovery and trade-offs.",
            weight=w,
            critical=i == 3,
        )
        for i, w in enumerate([2, 2, 1], 1)
    ]
    plan = Plan(
        rubric_version=2,
        role="Original role",
        level="Junior",
        duration_seconds=300,
        competencies=criteria,
        questions=[
            dict(
                id="q1",
                text="Explain a concrete technical decision.",
                verbatim=True,
                expected_seconds=60,
                competency_ids=["c1"],
            )
        ],
    ).model_dump()
    row = dict(
        id="editor",
        draft=copy.deepcopy(plan),
        draft_revision=0,
        share_token=None,
        is_open=False,
        published_version=None,
        attempts=[],
        versions=[],
    )
    rows = {"editor": row}
    publication = []
    report = NumericEvaluation(
        summary="Demonstrated two areas; the critical recovery area remains untested.",
        assessments=[
            dict(
                competency_id=f"c{i}",
                status="assessed" if i < 3 else "insufficient_evidence",
                rating=r,
                summary="Synthetic evidence finding.",
                next_question="Explain recovery after an interrupted operation.",
                evidence=[
                    dict(
                        turn_id="answer",
                        quote="A durable unique key",
                        supports="Explains a durable local constraint.",
                    )
                ],
            )
            for i, r in enumerate([4, 3, None], 1)
        ],
    ).model_dump()
    report["scoring"] = summarize(
        Plan.model_validate(plan), NumericEvaluation.model_validate(report)
    ).model_dump()
    attempt = dict(
        id="report",
        status="completed",
        plan=plan,
        plan_number=1,
        plan_version_id="frozen",
        created_at="2026-12-19T12:00:00Z",
        expires_at="2027-01-19T12:00:00Z",
        finish_reason="interviewer_complete",
        diagnostics=[],
        reviewer_decision=None,
        candidate_name="Synthetic review",
        report=report,
        turns=[
            dict(
                id="answer",
                speaker="candidate",
                text="A durable unique key prevents concurrent duplicate records.",
                heard_text="",
                elapsed_ms=12000,
                delivery="committed",
                metadata={},
            )
        ],
    )
    errors = []

    def route(request):
        path = urlparse(request.request.url).path
        method = request.request.method
        if path == "/api/auth/me":
            return request.fulfill(json={"name": "Synthetic recruiter", "email": "synthetic@example.test"})
        if path == "/api/health":
            return request.fulfill(json={"local_development_login": True, "google_configured": True})
        if path == "/api/attempts/report":
            return request.fulfill(json=attempt)
        if path.startswith("/api/interviews/"):
            identity = path.split("/")[3]
            current = rows[identity]
            if path.endswith("/duplicate"):
                rows["copy"] = {
                    **copy.deepcopy(current),
                    "id": "copy",
                    "draft": copy.deepcopy(current["published_plan"]),
                    "draft_revision": 0,
                    "share_token": None,
                    "published_version": None,
                    "versions": [],
                    "attempts": [],
                }
                rows["copy"].pop("published_plan", None)
                return request.fulfill(json=rows["copy"])
            if method == "PUT":
                if int(request.request.headers.get("if-match", "-1")) != current["draft_revision"]:
                    return request.fulfill(status=409, json={"detail": "This draft changed in another tab."})
                current["draft"] = request.request.post_data_json
                current["draft_revision"] += 1
            if path.endswith("/publish"):
                if request.request.post_data_json["revision"] != current["draft_revision"]:
                    return request.fulfill(
                        status=409,
                        json={
                            "detail": "The reviewed draft changed. Reload and review it before publishing."
                        },
                    )
                current.update(
                    published_plan=copy.deepcopy(current["draft"]),
                    share_token="synthetic-share",
                    published_version=1,
                    versions=[{"id": "frozen", "number": 1}],
                )
                publication.append(copy.deepcopy(current["published_plan"]))
                return request.fulfill(json={"url": origin + "/i/synthetic-share", "version": 1})
            return request.fulfill(json=current)
        return request.fulfill(status=404, json={"detail": "Synthetic route"})

    output = Path("tests/artifacts/batch3")
    output.mkdir(exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(
            executable_path="/usr/bin/google-chrome", headless=True, args=["--no-sandbox"]
        )
        context = browser.new_context(viewport={"width": 1366, "height": 900})
        context.route("**/api/**", route)
        page = context.new_page()
        page.on("pageerror", lambda e: errors.append(str(e)))
        stale = context.new_page()
        stale.goto(origin + "/interviews/editor")
        expect(stale.get_by_role("heading", name="Original role", exact=True)).to_be_visible()
        page.goto(origin + "/interviews/editor")
        page.get_by_label("Role", exact=True).fill("AI Engineer")
        expect(page.get_by_role("heading", name="AI Engineer", exact=True)).to_be_visible()
        page.get_by_label("Time cap", exact=False).fill("")
        expect(page.get_by_text("Up to — minutes overall.")).to_be_visible()
        assert "NaN" not in page.locator("body").inner_text()
        page.get_by_label("Time cap", exact=False).fill("5")
        page.get_by_label("Weight", exact=False).first.fill("5")
        expect(page.get_by_text("Weight 5 (62.5%)", exact=False)).to_be_visible()
        page.get_by_role("button", name="Reset to saved").click()
        expect(page.get_by_role("heading", name="Original role", exact=True)).to_be_visible()
        page.get_by_label("Role", exact=True).fill("AI Engineer")
        page.get_by_label("Weight", exact=False).first.fill("5")
        page.locator("details.panel.advanced").filter(has_text="Advanced settings").locator(
            "summary"
        ).first.click()
        page.screenshot(path=str(output / "editor-desktop.png"), full_page=True)
        page.get_by_label("Question or topic").fill("Describe a practical debugging decision.")
        page.get_by_role("button", name="Save draft", exact=True).click()
        expect(page.get_by_role("status")).to_contain_text("Draft saved")
        stale.get_by_role("button", name="Publish version").click()
        expect(stale.locator("p.error[role='alert']")).to_contain_text("reviewed draft changed")
        page.reload()
        expect(page.get_by_role("heading", name="AI Engineer", exact=True)).to_be_visible()
        expect(page.get_by_label("Weight", exact=False).first).to_have_value("5")
        page.get_by_role("button", name="Publish version").click()
        expect(page.get_by_role("heading", name="Frozen rubric")).to_be_visible()
        expect(page.get_by_label("Role", exact=True)).to_have_count(0)
        frozen = copy.deepcopy(publication[0])
        for width, label in [(1366, "desktop"), (390, "mobile")]:
            page.set_viewport_size({"width": width, "height": 900})
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            page.screenshot(path=str(output / f"published-{label}.png"), full_page=True)
        page.get_by_role("button", name="Duplicate", exact=True).click()
        page.wait_for_url("**/interviews/copy")
        page.get_by_label("Role", exact=True).fill("Changed duplicate")
        assert publication[0] == frozen and rows["editor"]["published_plan"] == frozen
        page.goto(origin + "/attempts/report")
        expect(page.get_by_role("heading", name="Assessment incomplete", exact=True)).to_be_visible()
        expect(page.get_by_text("Coverage 80% · 70 points out of 80 assessed")).to_be_visible()
        page.get_by_text("Score details", exact=True).click()
        expect(page.get_by_text("Possible interval 70–90 / 100.", exact=False)).to_be_visible()
        page.screenshot(path=str(output / "numeric-report-mobile.png"), full_page=True)
        page.get_by_role("button", name="Supporting evidence", exact=False).first.click()
        expect(page.locator("mark")).to_have_text("A durable unique key")
        assert not errors, errors
        browser.close()
    print(
        "Batch3 browser passed: current form, empty numeric fields, percentages, reset/save/reload, stale tab, frozen publish/duplicate, incomplete score and quote jump."
    )


if __name__ == "__main__":
    main()
