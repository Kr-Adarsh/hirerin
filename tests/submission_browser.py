"""Public reviewer journey; works against a frontend with no reachable API."""

import os
import re
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


def main():
    origin = os.getenv("WORKSPACE_ORIGIN", "http://localhost:3001")
    output = Path("tests/artifacts/submission/public")
    output.mkdir(parents=True, exist_ok=True)
    errors, requests = [], []
    with sync_playwright() as p:
        browser = p.chromium.launch(
            executable_path="/usr/bin/google-chrome", headless=True, args=["--no-sandbox"]
        )
        page = browser.new_page(viewport={"width": 1366, "height": 1100})
        page.route(
            "**/api/auth/me", lambda route: route.fulfill(status=401, json={"detail": "Not signed in"})
        )
        page.route(
            "**/api/health",
            lambda route: route.fulfill(json={"google_configured": True, "local_development_login": False}),
        )
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on(
            "request",
            lambda r: (
                requests.append(r.url)
                if "/api/" in r.url and not r.url.endswith(("/api/auth/me", "/api/health"))
                else None
            ),
        )
        page.goto(origin + "/")
        conversation = page.get_by_role("heading", name="What was said").locator("..")
        assert conversation.locator("time").all_text_contents() == ["0:01", "0:12", "0:21", "0:35", "0:47"]
        expected_text = [
            conversation.locator(f"#sample-{identity}").locator("p").last.inner_text()
            for identity in ["q1", "a1", "q2", "a2", "q3"]
        ]
        page.get_by_role("button", name="Show candidate correction", exact=True).click()
        expect(page.locator("#sample-a2")).to_have_class(re.compile("turnSelected"))
        expect(page.get_by_role("status")).to_contain_text("candidate’s correction")
        page.get_by_role("button", name="Show candidate answer", exact=True).click()
        expect(page.locator("#sample-a1")).to_have_class(re.compile("turnSelected"))
        expect(page.get_by_text("Interrupted", exact=False)).to_have_count(0)
        page.locator("#sample-conversation").locator("../..").screenshot(
            path=str(output / "home-exchange.png")
        )
        page.goto(origin + "/sample")
        expect(page.get_by_role("heading", name="Assessment incomplete", exact=True)).to_be_visible()
        score = page.get_by_role("region", name="Weighted assessment")
        expect(score).to_contain_text("Coverage 50%")
        expect(score).to_contain_text("37.5 points out of 50 assessed")
        expect(score).to_contain_text("External payment recovery")
        score.get_by_text("Score details", exact=True).click()
        expect(score).to_contain_text("37.5–87.5 / 100")
        page.screenshot(path=str(output / "sample-desktop.png"))
        page.get_by_role("button", name="Supporting evidence", exact=False).click()
        expect(page.locator("mark")).to_contain_text("unique order key")
        assert "tab=transcript" in page.url
        transcript = page.get_by_role("heading", name="Conversation record").locator("..").locator("..")
        assert transcript.locator("time").all_text_contents() == ["0:01", "0:12", "0:21", "0:35", "0:47"]
        for text in expected_text:
            expect(transcript).to_contain_text(text)
        for width in [1366, 768, 390]:
            page.set_viewport_size({"width": width, "height": 900})
            for route in ["/", "/sample", "/architecture", "/privacy", "/signin"]:
                page.goto(origin + route)
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (route, width)
                if route == "/architecture":
                    expect(page.get_by_text("A listen action stays silent", exact=False)).to_be_visible()
                    assert page.locator("figure svg").count() == 2
                    expect(page.get_by_role("cell", name="One link. Separate conversations.")).to_be_visible()
                    expect(
                        page.get_by_text("Verification reviewed 21 December 2026.", exact=False)
                    ).to_be_visible()
                    expect(page.get_by_text("Passed initial gate", exact=False)).to_have_count(0)
                if route == "/privacy":
                    expect(page.get_by_text("Audio is held briefly in memory", exact=False)).to_be_visible()
                if width == 390:
                    page.screenshot(
                        path=str(output / ((route.strip("/") or "home") + "-mobile.png")), full_page=True
                    )
        assert not errors and not requests, (errors, requests)
        browser.close()
    print(
        "Public journey passed without API requests: numeric incomplete report, range/critical gap, exact quote jump, architecture and three responsive widths."
    )


if __name__ == "__main__":
    main()
