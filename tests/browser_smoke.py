"""Run against the local preview; only synthetic recruiter plans are created."""

import json
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


def main():
    output = Path("tests/artifacts/browser")
    output.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(
            executable_path="/usr/bin/google-chrome",
            headless=True,
            args=["--no-sandbox", "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"],
        )
        context = browser.new_context(viewport={"width": 1440, "height": 1000})
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto("http://localhost:3000/")
        page.get_by_role("heading", name="A first-round interview that actually listens.").wait_for()
        page.screenshot(path=str(output / "landing-desktop.png"), full_page=True)
        page.goto("http://localhost:3000/sample")
        page.get_by_role("button", name="Supporting evidence").click()
        page.locator("mark").wait_for()
        assert "unique order key" in page.locator("mark").inner_text()
        page.screenshot(path=str(output / "sample-desktop.png"), full_page=True)
        page.goto("http://localhost:3000/architecture")
        assert page.locator("figure").count() >= 2
        page.goto("http://localhost:3000/signin")
        page.get_by_role("button", name="Local development sign-in").click()
        page.wait_for_url("**/dashboard")
        page.get_by_role("button", name="Create interview", exact=False).first.click()
        page.wait_for_url("**/interviews/*")
        expect(page.get_by_role("heading", name="Untitled interview", exact=True)).to_be_visible()
        assert page.locator(".competency-editor").count() == 0
        # Hold a synthetic suggestion while the recruiter keeps editing.
        plan = page.request.get("http://localhost:3000/api/seed?version=2").json()
        plan.update(role="Browser smoke · AI Engineer", level="Junior", duration_seconds=300)
        pending = []
        page.route("**/api/setup/suggest", lambda route: pending.append(route))
        auto = page.locator("details.panel.advanced").filter(
            has_text="Review a proposal before changing your draft"
        )
        auto.locator("summary").first.click()
        page.get_by_label("Recruiter instructions").fill("Propose a five-minute junior AI engineer screen.")
        page.get_by_role("button", name="Suggest a plan", exact=True).click()
        page.get_by_label("Role", exact=True).fill("Manual edit during generation")
        assert pending
        first = pending.pop()
        first.fulfill(
            json={
                "plan": plan,
                "revision": first.request.post_data_json["revision"],
                "assumptions": [],
                "changes": ["role"],
            }
        )
        expect(auto.locator("p.error")).to_contain_text("changed during generation")
        assert page.get_by_label("Role", exact=True).input_value() == "Manual edit during generation"
        page.get_by_role("button", name="Suggest a plan", exact=True).click()
        expect(page.get_by_role("button", name="Preparing suggestion…")).to_be_visible()
        second = pending.pop()
        second.fulfill(
            json={
                "plan": plan,
                "revision": second.request.post_data_json["revision"],
                "assumptions": [],
                "changes": ["role", "competencies", "questions"],
            }
        )
        preview = page.get_by_role("region", name="Plan preview")
        for label in [
            "Role, level and context",
            "Criteria and rating descriptions",
            "Required questions and mappings",
            "Time cap",
        ]:
            preview.get_by_label(label, exact=True).check()
        page.get_by_role("button", name="Apply selected changes").click()
        expect(page.get_by_role("heading", name=plan["role"], exact=True)).to_be_visible()
        expect(page.get_by_label("Time cap (minutes, up to 30)")).to_have_value("5")
        page.unroute("**/api/setup/suggest")
        stale = context.new_page()
        stale.goto(page.url)
        expect(stale.get_by_role("heading", name="Untitled interview", exact=True)).to_be_visible()
        competency = page.locator(".competency-editor").first
        expectation = competency.get_by_label("What should a good answer demonstrate?")
        original = expectation.input_value()
        expectation.fill("")
        competency.locator("summary").click()
        expect(page.get_by_role("button", name="Save draft", exact=True)).to_be_disabled()
        competency.locator("summary").click()
        expectation.fill(original)
        page.get_by_role("button", name="Add competency", exact=False).click()
        added = page.locator("details.competency-editor").last
        assert added.evaluate("element => element.open")
        added.get_by_role("button", name="Remove competency").click()
        assert page.get_by_role("button", name="Save draft before publishing").is_disabled()
        page.get_by_role("button", name="Save draft", exact=True).click()
        page.get_by_role("status").filter(has_text="Draft saved").wait_for()
        accepted = page.request.get(page.url.replace("/interviews/", "/api/interviews/")).json()["draft"]
        stale.get_by_role("button", name="Publish version").click()
        expect(stale.locator("p.error[role='alert']")).to_contain_text("changed")
        page.reload()
        expect(page.get_by_role("heading", name=plan["role"], exact=True)).to_be_visible()
        page.get_by_role("button", name="Publish version").click()
        page.get_by_role("button", name="Copy link").wait_for()
        expect(page.get_by_text("Published version 1", exact=True)).to_be_visible()
        expect(page.get_by_text("Unpublished draft", exact=True)).to_have_count(0)
        frozen = page.request.get(page.url.replace("/interviews/", "/api/interviews/")).json()
        assert frozen["published_plan"] == accepted and len(frozen["versions"]) == 1
        assert not page.get_by_label("Attach JD").count()
        link = page.get_by_role("link", name="Try interview").get_attribute("href")
        page.screenshot(path=str(output / "recruiter-desktop.png"), full_page=True)
        # The candidate context has no recruiter cookies and has not consented.
        candidate = browser.new_context(viewport={"width": 390, "height": 844}, permissions=["microphone"])
        phone = candidate.new_page()
        phone.goto("http://localhost:3000" + link)
        phone.get_by_role("heading", name="Before we begin").wait_for()
        assert phone.get_by_role("button", name="Continue to equipment check").is_disabled()
        assert phone.evaluate("() => document.documentElement.scrollWidth <= innerWidth")
        phone.screenshot(path=str(output / "candidate-mobile.png"), full_page=True)
        phone.get_by_role("button", name="Decline", exact=True).click()
        phone.get_by_role("heading", name="No interview started.").wait_for()
        for route in ["/", "/sample", "/architecture"]:
            phone.goto("http://localhost:3000" + route)
            assert phone.evaluate("() => document.documentElement.scrollWidth <= innerWidth"), route
        assert not errors, errors
        (output / "results.json").write_text(
            json.dumps(
                {
                    "desktop": "1440x1000",
                    "mobile": "390x844",
                    "page_errors": errors,
                    "checks": [
                        "landing",
                        "sample evidence jump",
                        "architecture diagrams",
                        "local recruiter sign-in",
                        "draft edit",
                        "suggestion review preserves concurrent manual edits",
                        "real merged-plan validation",
                        "stale tab publication blocked",
                        "reload retains accepted fields",
                        "published snapshot equals reviewed saved draft",
                        "publish",
                        "candidate isolated context",
                        "consent gate",
                        "decline",
                        "mobile overflow",
                    ],
                },
                indent=2,
            )
        )
        print(
            "Browser smoke passed: desktop, mobile, evidence jump, recruiter setup, publish and consent gate."
        )
        browser.close()


if __name__ == "__main__":
    main()
