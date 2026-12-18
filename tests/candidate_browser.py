"""Candidate UI flow with synthetic browser audio and a controlled voice socket."""

import base64
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from tests.live_interview import MICROPHONE

ORIGIN = os.getenv("WORKSPACE_ORIGIN", "http://localhost:3000")


def main():
    consented = False
    commands = []
    deadline = (datetime.now(UTC) + timedelta(minutes=5)).isoformat()
    output = Path("tests/artifacts/redesign")
    output.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(
            executable_path="/usr/bin/google-chrome",
            headless=True,
            args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required"],
        )
        context = browser.new_context(viewport={"width": 1366, "height": 768})
        context.add_init_script(MICROPHONE)
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))

        def api(route):
            nonlocal consented
            if route.request.method == "POST":
                assert route.request.post_data_json["display_name"] == "Taylor Example"
                consented = True
                return route.fulfill(json={"id": "synthetic-resume", "status": "ready"})
            return route.fulfill(
                json={
                    "role": "Systems Testing",
                    "level": "Mid-level",
                    "duration_seconds": 300,
                    "is_open": True,
                    "recruiter_name": "Example team",
                    "consent_version": "2026-12-v2",
                    "resume": {
                        "id": "synthetic-resume",
                        "status": "active",
                        "deadline": deadline,
                        "expires_at": deadline,
                    }
                    if consented
                    else None,
                }
            )

        def socket(ws):
            generation = 1

            def question():
                nonlocal generation
                generation += 1
                for event in [
                    {"type": "response", "generation": generation},
                    {
                        "type": "phrase",
                        "generation": generation,
                        "phrase_id": "fixture",
                        "question": "How would you test two simultaneous requests?",
                        "text": "How would you test two simultaneous requests?",
                    },
                    {
                        "type": "audio",
                        "generation": generation,
                        "phrase_id": "fixture",
                        "sample_rate": 24000,
                        "pcm": base64.b64encode(bytes(4800)).decode(),
                    },
                    {"type": "phrase_end", "generation": generation, "phrase_id": "fixture"},
                    {
                        "type": "response_end",
                        "generation": generation,
                        "turn_id": "synthetic-turn",
                        "finish": False,
                    },
                ]:
                    ws.send(json.dumps(event))

            def received(raw):
                if not isinstance(raw, str):
                    return
                event = json.loads(raw)
                commands.append(event["type"])
                if event["type"] == "repeat":
                    question()
                if event["type"] == "end":
                    ws.send(json.dumps({"type": "completed"}))

            ws.on_message(received)
            ws.send(
                json.dumps(
                    {
                        "type": "ready",
                        "generation": 1,
                        "deadline": deadline,
                        "server_time": datetime.now(UTC).isoformat(),
                        "sample_rate": 16000,
                    }
                )
            )
            question()

        page.route("**/api/candidate/**", api)
        page.route_web_socket("**/voice", socket)
        page.goto(ORIGIN + "/i/synthetic-ui")
        expect(page.get_by_role("button", name="Continue to equipment check")).to_be_disabled()
        assert page.evaluate("window.__micRequests") == 0
        page.get_by_label("Your name", exact=True).fill("Taylor Example")
        page.get_by_role("checkbox").check()
        page.get_by_role("button", name="Continue to equipment check").click()
        assert page.evaluate("window.__micRequests") == 0

        def equipment():
            page.get_by_role("button", name="Check microphone", exact=True).click()
            page.get_by_role("button", name="Play test sound").click()
            page.get_by_label("I heard the test sound").check()

        equipment()
        page.screenshot(path=str(output / "equipment-desktop.png"), full_page=True)
        page.get_by_role("button", name="Start interview", exact=True).click()
        expect(
            page.get_by_role("heading", name="How would you test two simultaneous requests?")
        ).to_be_visible()
        page.get_by_role("button", name="Mute", exact=True).click()
        expect(page.get_by_role("button", name="Unmute", exact=True)).to_have_attribute(
            "aria-pressed", "true"
        )
        page.get_by_role("button", name="Repeat question").click()
        page.wait_for_timeout(200)
        assert "repeat" in commands
        page.screenshot(path=str(output / "room-desktop.png"), full_page=True)
        page.set_viewport_size({"width": 390, "height": 844})
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        page.screenshot(path=str(output / "room-mobile.png"), full_page=True)
        page.reload()
        expect(page.get_by_role("heading", name="Continue your interview?")).to_be_visible()
        equipment()
        page.get_by_role("button", name="Resume interview", exact=True).click()
        expect(
            page.get_by_role("heading", name="How would you test two simultaneous requests?")
        ).to_be_visible()
        page.get_by_role("button", name="End interview", exact=True).click()
        page.get_by_role("button", name="Finish & save").click()
        expect(page.get_by_role("heading", name="Your interview has been saved.")).to_be_visible()
        assert "end" in commands
        page.screenshot(path=str(output / "receipt-mobile.png"), full_page=True)
        assert not errors, errors
        browser.close()
    print(
        "Candidate browser flow passed: consent, mic/speaker, start, 24kHz playback, mute/repeat, refresh/resume and receipt."
    )


if __name__ == "__main__":
    main()
