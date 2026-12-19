"""Public reviewer journey; works against a frontend with no reachable API."""

import os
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
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("request", lambda r: requests.append(r.url) if "/api/" in r.url else None)
        page.goto(origin + "/sample")
        expect(page.get_by_role("heading", name="Assessment incomplete", exact=True)).to_be_visible()
        score = page.get_by_role("region", name="Weighted assessment")
        expect(score).to_contain_text("Coverage 50%")
        expect(score).to_contain_text("37.5 points out of 50 assessed")
        expect(score).to_contain_text("External payment recovery")
        score.get_by_text("Score details", exact=True).click()
        expect(score).to_contain_text("37.5–87.5 / 100")
        page.screenshot(path=str(output / "sample-desktop.png"))
        if os.getenv("UPDATE_README_IMAGE") == "1":
            image = Path("docs/images/report-review.png")
            image.parent.mkdir(parents=True, exist_ok=True)
            score.evaluate("el => el.scrollIntoView({block: 'start'})")
            page.screenshot(path=str(image))
        page.get_by_role("button", name="Supporting evidence", exact=False).click()
        expect(page.locator("mark")).to_contain_text("unique order key")
        assert "tab=transcript" in page.url
        for width in [1366, 768, 390]:
            page.set_viewport_size({"width": width, "height": 900})
            for route in ["/", "/sample", "/architecture"]:
                page.goto(origin + route)
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (route, width)
                if route == "/architecture":
                    expect(page.get_by_text("A listen action stays silent", exact=False)).to_be_visible()
                    assert page.locator("figure svg").count() == 2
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
