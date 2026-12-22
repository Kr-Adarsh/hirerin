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
    mic_events = []
    connections = 0
    sockets = []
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
            sockets.append(ws)
            nonlocal connections
            connections += 1
            connection = connections
            generation = 1
            mute_count = 0

            def question(pcm_bytes=4800, post_state=None, stale_state=None):
                nonlocal generation
                generation += 1
                events = [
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
                        "pcm": base64.b64encode(bytes(pcm_bytes)).decode(),
                    },
                    {"type": "phrase_end", "generation": generation, "phrase_id": "fixture"},
                    {
                        "type": "response_end",
                        "generation": generation,
                        "turn_id": "synthetic-turn",
                        "finish": False,
                    },
                ]
                if post_state is not None:
                    events.append({"type": "state", "state": post_state, "generation": generation})
                if stale_state is not None:
                    events.append({"type": "state", "state": stale_state, "generation": generation - 1})
                    events.append(
                        {
                            "type": "phrase",
                            "generation": generation - 1,
                            "phase": "welcome",
                            "question": "STALE_WELCOME_MUST_NOT_APPEAR",
                            "text": "Old welcome",
                        }
                    )
                for event in events:
                    ws.send(json.dumps(event))

            def received(raw):
                nonlocal mute_count, generation
                if not isinstance(raw, str):
                    return
                event = json.loads(raw)
                commands.append(event["type"])
                if event["type"] == "microphone":
                    mic_events.append(bool(event["muted"]))
                    if event["muted"]:
                        mute_count += 1
                        if connection == 1 and mute_count == 1:
                            ws.send(
                                json.dumps(
                                    {
                                        "type": "state",
                                        "state": "collecting",
                                        "generation": generation,
                                    }
                                )
                            )
                        elif connection == 1 and mute_count == 2:
                            ws.send(
                                json.dumps(
                                    {
                                        "type": "state",
                                        "state": "listening",
                                        "generation": generation,
                                    }
                                )
                            )
                            ws.send(
                                json.dumps(
                                    {
                                        "type": "state",
                                        "state": "waiting",
                                        "generation": generation - 1,
                                    }
                                )
                            )
                        elif connection == 2 and mute_count == 1:
                            ws.send(
                                json.dumps(
                                    {
                                        "type": "state",
                                        "state": "waiting",
                                        "generation": generation,
                                    }
                                )
                            )
                            generation += 1
                            ws.send(json.dumps({"type": "clear", "generation": generation}))
                if event["type"] == "repeat":
                    if connection == 1:
                        question(
                            pcm_bytes=48000,
                            post_state="waiting",
                            stale_state="listening",
                        )
                    else:
                        question()
                if event["type"] == "end":
                    ws.send(json.dumps({"type": "completed"}))

            ws.on_message(received)
            ready = {
                "type": "ready",
                "generation": 1,
                "deadline": deadline,
                "server_time": datetime.now(UTC).isoformat(),
                "sample_rate": 16000,
            }
            if connection == 2:
                ready["state"] = "waiting"
            ws.send(json.dumps(ready))
            if connection == 1:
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
        status = page.get_by_role("status")
        expect(status).to_have_text("Listening to you")
        page.get_by_role("button", name="Mute", exact=True).click()
        expect(page.get_by_role("button", name="Unmute", exact=True)).to_have_attribute(
            "aria-pressed", "true"
        )
        expect(status).to_have_text("Microphone muted")
        page.get_by_role("button", name="Unmute", exact=True).click()
        expect(status).to_have_text("Take your time…")
        page.get_by_role("button", name="Mute", exact=True).click()
        expect(status).to_have_text("Microphone muted")
        page.get_by_role("button", name="Unmute", exact=True).click()
        expect(status).to_have_text("Listening to you")
        page.get_by_role("button", name="Repeat question").click()
        expect(status).to_have_text("Hirerin is speaking")
        expect(status).to_have_text("Take your time…")
        assert "repeat" in commands
        expect(page.get_by_role("button", name="Begin questions", exact=True)).to_have_count(0)
        expect(page.get_by_text("STALE_WELCOME_MUST_NOT_APPEAR", exact=True)).to_have_count(0)
        page.screenshot(path=str(output / "room-desktop.png"), full_page=True)
        page.set_viewport_size({"width": 390, "height": 844})
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        page.screenshot(path=str(output / "room-mobile.png"), full_page=True)
        page.reload()
        expect(page.get_by_label("Your name", exact=True)).to_have_count(0)
        expect(page.get_by_role("button", name="Check microphone")).to_have_count(0)
        expect(status).to_have_text("Take your time…")
        page.get_by_role("button", name="Repeat question").click()
        expect(
            page.get_by_role("heading", name="How would you test two simultaneous requests?")
        ).to_be_visible()
        expect(status).to_have_text("Listening to you")
        page.get_by_role("button", name="Mute", exact=True).click()
        expect(status).to_have_text("Microphone muted")
        page.get_by_role("button", name="Unmute", exact=True).click()
        expect(status).to_have_text("Listening to you")
        warnings = [
            {"type": "speech_notice", "message": "Synthetic transient speech notice."},
            {
                "type": "error",
                "code": "synthetic_retry",
                "message": "Synthetic transient service warning.",
                "retryable": True,
            },
            {
                "type": "response_delay",
                "message": "Synthetic answer saved; response delayed.",
                "retryable": True,
            },
        ]
        for warning in warnings:
            sockets[-1].send(json.dumps(warning))
            expect(page.get_by_text(warning["message"], exact=False)).to_be_visible()
        page.wait_for_timeout(5250)
        for warning in warnings:
            expect(page.get_by_text(warning["message"], exact=False)).to_have_count(0)
        expect(page.get_by_role("button", name="Retry Rin’s response")).to_be_visible()
        page.get_by_role("button", name="Retry Rin’s response").click()
        expect(page.get_by_text("Synthetic transient service warning.", exact=False)).to_have_count(0)
        page.get_by_role("button", name="End interview", exact=True).click()
        page.get_by_role("button", name="Finish & save").click()
        expect(page.get_by_role("heading", name="Your interview has been saved.")).to_be_visible()
        assert "end" in commands
        assert mic_events == [False, True, False, True, False, False, True, False], mic_events
        page.screenshot(path=str(output / "receipt-mobile.png"), full_page=True)
        assert not errors, errors
        browser.close()
    print(
        "Candidate browser flow passed: consent, mic/speaker, start, 24kHz playback, mute/repeat, refresh/resume and receipt."
    )


if __name__ == "__main__":
    main()
