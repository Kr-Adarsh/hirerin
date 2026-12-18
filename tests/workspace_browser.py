"""Synthetic, intercepted workspace journeys; never reads candidate records."""

import copy
import json
import os
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import expect, sync_playwright

from backend.seed import example_plan

ORIGIN = os.getenv("WORKSPACE_ORIGIN", "http://localhost:3000")


def fixtures():
    plan = example_plan().model_dump()
    plans = []
    for index in range(13):
        draft = copy.deepcopy(plan)
        draft["role"] = ["Backend Engineer", "Systems Testing", "Data Engineer"][index % 3]
        plans.append(
            {
                "id": f"{index + 1:06x}abcde",
                "draft": draft,
                "share_token": f"synthetic-{index}",
                "is_open": index != 2,
                "attempt_count": 3,
                "completed_count": 2,
                "published_version": 1,
                "created_at": "2026-12-17T12:00:00Z",
                "updated_at": "2026-12-18T15:00:00Z",
                "attempts": [],
                "versions": [{"id": "synthetic-version", "number": 1}],
            }
        )
    rows = []
    names = [
        "Sam Patel",
        "Sam Patel",
        "Alexandria Montgomery-Williams with a deliberately long display name",
        None,
        "Jordan Lee",
        "Casey Taylor",
        "Morgan Chen",
        "Noor Hassan",
        "Avery Davis",
        "Jamie Wilson",
        "Robin Shah",
        "Riley Brooks",
        "Cameron Li",
    ]
    for index, name in enumerate(names):
        state = ["ready", "ready", "in_progress", "processing", "incomplete", "failed", "not_started"][
            index % 7
        ]
        rows.append(
            {
                "id": f"{index + 1:06x}result",
                "candidate_name": name,
                "interview_id": plans[index % len(plans)]["id"],
                "role": plans[index % len(plans)]["draft"]["role"],
                "level": "Mid-level",
                "plan_number": 1,
                "created_at": "2026-12-18T16:26:00Z",
                "started_at": "2026-12-18T16:26:00Z",
                "ended_at": "2026-12-18T16:32:00Z" if state in ("ready", "incomplete", "failed") else None,
                "status": state,
                "report_ready": state in ("ready", "incomplete"),
                "decision": "advance" if index == 0 else None,
            }
        )
    return plans, rows


def assessment(row):
    plan = example_plan().model_dump()
    plan["role"] = row["role"]
    return {
        "id": row["id"],
        "candidate_name": row["candidate_name"],
        "plan": plan,
        "plan_version_id": "synthetic-version",
        "plan_number": 1,
        "created_at": row["created_at"],
        "expires_at": "2027-01-17T16:26:00Z",
        "status": "completed",
        "finish_reason": "candidate_end",
        "reviewer_decision": None,
        "diagnostics": [],
        "turns": [
            {
                "id": "synthetic-turn",
                "speaker": "candidate",
                "text": "I would enforce a unique order key in the database.",
                "heard_text": "",
                "elapsed_ms": 14000,
                "delivery": "committed",
                "metadata": {},
            }
        ],
        "report": {
            "summary": "Described a local database guarantee; provider recovery remains untested.",
            "strengths": [],
            "gaps": [],
            "needs_review": [],
            "qualifications": [],
            "assessments": [
                {
                    "competency_id": "reliable-writes",
                    "rating": "insufficient_evidence",
                    "coverage": "partial",
                    "summary": "The database guarantee does not establish provider behavior.",
                    "next_question": "What would you do if the provider result was unknown?",
                    "evidence": [
                        {
                            "turn_id": "synthetic-turn",
                            "quote": "unique order key",
                            "supports": "A stated local uniqueness mechanism.",
                            "kind": "supporting",
                        }
                    ],
                }
            ],
        },
    }


def main():
    output = Path("tests/artifacts/refinement")
    output.mkdir(parents=True, exist_ok=True)
    plans, rows = fixtures()
    requests, errors, decisions = [], [], {}
    with sync_playwright() as p:
        browser = p.chromium.launch(
            executable_path="/usr/bin/google-chrome", headless=True, args=["--no-sandbox"]
        )
        context = browser.new_context(viewport={"width": 1366, "height": 768})
        context.add_init_script(
            "window.__micRequests=0; navigator.mediaDevices.getUserMedia=async()=>{window.__micRequests++;throw new Error('Synthetic mic disabled')}"
        )
        page = context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))

        def route(request):
            path = urlparse(request.request.url).path
            query = parse_qs(urlparse(request.request.url).query)
            method = request.request.method
            requests.append((method, path))
            if path == "/api/health":
                return request.fulfill(json={"google_configured": True, "local_development_login": True})
            if path == "/api/auth/me":
                return request.fulfill(json={"name": "Alex Morgan", "email": "alex@example.test"})
            if path == "/api/results":
                matches = [
                    r
                    for r in rows
                    if all(
                        (not query.get(key) or r[field] == query[key][0])
                        for key, field in [
                            ("role", "role"),
                            ("status", "status"),
                            ("interview", "interview_id"),
                        ]
                    )
                ]
                search = query.get("q", [""])[0].lower()
                matches = [
                    r
                    for r in matches
                    if search in f"{r['candidate_name'] or ''} {r['role']} {r['id']}".lower()
                ]
                offset = int(query.get("offset", [0])[0])
                return request.fulfill(
                    json={"items": matches[offset : offset + 25], "has_more": len(matches) > offset + 25}
                )
            if path == "/api/seed":
                return request.fulfill(json=example_plan().model_dump())
            if path == "/api/interviews":
                if method == "POST":
                    return request.fulfill(json={**plans[0], "id": "synthetic-created"})
                return request.fulfill(json=plans)
            if path.startswith("/api/interviews/"):
                return request.fulfill(json=plans[0])
            if path.startswith("/api/attempts/"):
                attempt_id = path.split("/")[3]
                if path.endswith("/decision") and method == "PUT":
                    decisions[attempt_id] = request.request.post_data_json
                    return request.fulfill(json={"ok": True})
                row = next(r for r in rows if r["id"] == attempt_id)
                report = assessment(row)
                report["reviewer_decision"] = decisions.get(attempt_id)
                return request.fulfill(json=report)
            if path.startswith("/api/candidate/"):
                if method == "POST":
                    assert request.request.post_data_json["display_name"] == "Jordan Review"
                    return request.fulfill(json={"id": "synthetic-join", "status": "ready"})
                return request.fulfill(
                    json={
                        "role": "Systems Testing",
                        "level": "Mid-level",
                        "duration_seconds": 300,
                        "is_open": True,
                        "recruiter_name": "Example team",
                        "consent_version": "2026-12-v2",
                        "resume": None,
                    }
                )
            return request.fulfill(status=404, json={"detail": "Synthetic route not found"})

        page.route("**/api/**", route)
        page.goto(ORIGIN + "/dashboard")
        expect(page.get_by_role("heading", name="Results", exact=True)).to_be_visible()
        expect(page.get_by_role("link", name="View report for Sam Patel")).to_have_count(2)
        expect(page.get_by_text("Candidate 000004", exact=True)).to_be_visible()
        for width, height, label in [(1366, 768, "desktop"), (1845, 895, "wide"), (390, 844, "mobile")]:
            page.set_viewport_size({"width": width, "height": height})
            expect(page.get_by_role("link", name="View report for Sam Patel").first).to_be_visible()
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth"), label
            page.screenshot(path=str(output / f"workspace-after-{label}.png"), full_page=True)
        page.set_viewport_size({"width": 1366, "height": 768})
        page.get_by_role("searchbox", name="Search results").fill("Sam")
        page.get_by_label("Filter by role").select_option("Backend Engineer")
        page.get_by_label("Filter by status").select_option("ready")
        expect(page.get_by_role("link", name="View report for Sam Patel")).to_have_count(1)
        page.get_by_role("link", name="View report for Sam Patel").click()
        expect(page.get_by_role("heading", name="Sam Patel", exact=True)).to_be_visible()
        page.screenshot(path=str(output / "theme-report-desktop.png"))
        page.get_by_role("button", name="Supporting evidence").click()
        expect(page.locator("mark")).to_have_text("unique order key")
        assert parse_qs(urlparse(page.url).query)["tab"] == ["transcript"]
        page.reload()
        expect(page.get_by_role("button", name="Transcript", exact=True)).to_have_attribute(
            "aria-current", "page"
        )
        expect(page.get_by_text("I would enforce a unique order key in the database.")).to_be_visible()
        page.get_by_role("button", name="Overview", exact=True).click()
        page.get_by_role("combobox", name="Outcome", exact=True).select_option("advance")
        page.get_by_label("Reviewer note").fill("Review the provider recovery gap in the next round.")
        page.get_by_role("button", name="Save decision", exact=True).click()
        expect(page.get_by_role("status")).to_have_text("Decision saved.")
        assert decisions["000001result"]["outcome"] == "advance"
        page.reload()
        expect(page.get_by_role("combobox", name="Outcome", exact=True)).to_have_value("advance")
        expect(page.get_by_label("Reviewer note")).to_have_value(
            "Review the provider recovery gap in the next round."
        )
        page.set_viewport_size({"width": 390, "height": 844})
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth"), "report mobile"
        page.screenshot(path=str(output / "theme-report-mobile.png"), full_page=True)
        page.set_viewport_size({"width": 1366, "height": 768})
        expect(page.get_by_role("heading", name="Sam Patel", exact=True)).to_be_visible()
        page.get_by_role("link", name="Back to results").click()
        expect(page.get_by_role("searchbox", name="Search results")).to_have_value("Sam")
        expect(page.get_by_label("Filter by role")).to_have_value("Backend Engineer")
        expect(page.get_by_label("Filter by status")).to_have_value("ready")
        page.get_by_role("button", name="Clear filters", exact=True).click()
        page.get_by_role("searchbox", name="Search results").fill("No matching synthetic person")
        expect(page.get_by_role("heading", name="No matching results")).to_be_visible()
        page.get_by_role("button", name="Clear filters", exact=True).first.click()
        page.get_by_role("link", name="Interviews", exact=True).click()
        expect(page.get_by_role("heading", name="Interviews", exact=True)).to_be_visible()
        page.screenshot(path=str(output / "interviews-after-desktop.png"), full_page=True)
        first = page.locator("tbody tr").first
        first.get_by_role("link", name="Backend Engineer", exact=False).click()
        expect(page.get_by_text("Results for Backend Engineer")).to_be_visible()
        expect(page.get_by_role("link", name="View report for Sam Patel")).to_have_count(1)
        page.get_by_role("link", name="Interviews", exact=True).click()
        page.get_by_role("link", name="Configure", exact=True).first.click()
        expect(page.get_by_label("Role", exact=True)).to_have_value("Backend Engineer")
        for width, height, label in [(1366, 768, "desktop"), (390, 844, "mobile")]:
            page.set_viewport_size({"width": width, "height": height})
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth"), "setup " + label
            page.screenshot(path=str(output / f"theme-setup-{label}.png"))
        page.set_viewport_size({"width": 1366, "height": 768})
        page.get_by_role("link", name="All interviews", exact=False).click()
        expect(page.get_by_role("heading", name="Interviews", exact=True)).to_be_visible()
        page.get_by_role("button", name="Create interview", exact=True).click()
        page.wait_for_url("**/interviews/synthetic-created")
        page.goto(ORIGIN + "/dashboard")
        page.keyboard.press("Tab")
        expect(page.get_by_role("link", name="Skip to content")).to_be_focused()
        page.get_by_label("Account menu").click()
        expect(page.get_by_role("button", name="Sign out")).to_be_visible()
        page.goto(ORIGIN + "/i/synthetic-link")
        page.screenshot(path=str(output / "theme-candidate-desktop.png"))
        expect(page.get_by_role("button", name="Continue to equipment check")).to_be_disabled()
        page.get_by_role("checkbox").check()
        expect(page.get_by_role("button", name="Continue to equipment check")).to_be_disabled()
        page.get_by_label("Your name", exact=True).fill("Jordan Review")
        page.get_by_role("button", name="Continue to equipment check").click()
        expect(page.get_by_role("button", name="Check microphone", exact=True)).to_be_visible()
        assert page.evaluate("window.__micRequests") == 0
        for route in ["/", "/architecture", "/sample", "/privacy", "/signin"]:
            page.goto(ORIGIN + route)
            for width, height, label in [(1366, 768, "desktop"), (390, 844, "mobile")]:
                page.set_viewport_size({"width": width, "height": height})
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth"), route + label
                name = route.strip("/") or "landing"
                page.screenshot(path=str(output / f"theme-{name}-{label}.png"))
        assert not errors, errors
        browser.close()
    (output / "workspace-checks.json").write_text(
        json.dumps(
            {
                "type": "synthetic-intercepted-browser",
                "page_errors": errors,
                "checks": [
                    "results default",
                    "direct report",
                    "duplicate names",
                    "anonymous fallback",
                    "wide/desktop/mobile",
                    "search and role/status",
                    "filtered back after refresh",
                    "empty results",
                    "plan results/configure",
                    "create",
                    "keyboard/account",
                    "display-name join without microphone",
                    "public/setup/report/candidate theme captures",
                ],
            },
            indent=2,
        )
    )
    print("Workspace checks passed with synthetic data at three viewports.")


if __name__ == "__main__":
    main()
