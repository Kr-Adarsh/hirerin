"""Run against the local preview; only synthetic recruiter plans are created."""

import json
from pathlib import Path

from playwright.sync_api import sync_playwright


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
        # Hold a synthetic suggestion while the recruiter keeps editing.
        plan = page.request.get("http://localhost:3000/api/seed").json()
        proposal = {k: v for k, v in plan.items() if k not in ("questions", "qualifications", "language")}
        proposal.update(role="Suggested role", duration_seconds=900, assumptions=["Review the time cap."])
        pending = []
        page.route("**/api/setup/suggest", lambda route: pending.append(route))
        page.get_by_text("Auto Configure", exact=False).first.click()
        page.get_by_label("What should this interview establish?").fill("Evaluate backend reliability.")
        page.get_by_role("button", name="Suggest a plan", exact=True).click()
        page.wait_for_timeout(200)
        page.get_by_label("Role", exact=True).fill("Manual edit during generation")
        assert pending
        pending[0].fulfill(json=proposal)
        scene = page.get_by_label("Role, level and context", exact=False)
        scene.wait_for()
        assert scene.is_disabled()
        page.get_by_label("Time cap", exact=True).check()
        page.get_by_role("button", name="Apply selected to draft").click()
        assert page.get_by_label("Role", exact=True).input_value() == "Manual edit during generation"
        assert page.get_by_label("Time cap (minutes, up to 30)").input_value() == "15"
        page.unroute("**/api/setup/suggest")
        page.get_by_label("Role", exact=True).fill("Browser smoke · Backend Engineer")
        competency = page.locator(".competency-editor").first
        expectation = competency.get_by_label("What should a good answer demonstrate?")
        original = expectation.input_value()
        expectation.fill("")
        competency.locator("summary").click()
        page.get_by_role("button", name="Save draft", exact=True).click()
        assert competency.evaluate("element => element.open")
        assert expectation.evaluate("element => element === document.activeElement")
        expectation.fill(original)
        page.get_by_role("button", name="Add competency", exact=False).click()
        added = page.locator(".competency-editor").last
        assert added.evaluate("element => element.open")
        added.get_by_role("button", name="Remove competency").click()
        assert page.get_by_role("button", name="Save draft before publishing").is_disabled()
        page.get_by_role("button", name="Save draft", exact=True).click()
        page.get_by_role("status").filter(has_text="Draft saved").wait_for()
        page.get_by_role("button", name="Publish version").click()
        page.get_by_role("button", name="Copy link").wait_for()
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
