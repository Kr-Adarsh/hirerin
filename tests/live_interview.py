"""Bounded real-provider interview through browser audio using synthetic speech.

This does not substitute for a human microphone, headphone and interruption check.
"""

import asyncio
import atexit
import base64
import json
import os
from pathlib import Path

from playwright.sync_api import sync_playwright

from backend.config import Settings
from backend.voice import SpeechOutput


async def fixture_audio():
    cache = Path("tests/artifacts/synthetic-voice-fixtures.json")
    if cache.exists():
        return json.loads(cache.read_text())
    speech = SpeechOutput(Settings())
    speech.sample_rate = 16000  # Synthetic microphone fixtures use the STT input rate.

    async def metric(name, value):
        pass

    phrases = [
        "I would check whether the order exists before charging the customer.",
        "Wait, I want to correct that. A check before writing is not enough. I would enforce a unique order key in the database.",
    ]
    results = []
    for phrase in phrases:
        pcm = bytearray()
        async for chunk in speech.stream(phrase, metric):
            pcm.extend(chunk)
        results.append(base64.b64encode(pcm).decode())
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(results))
    return results


MICROPHONE = """(() => {
  window.__micRequests = 0;
  let context, destination;
  navigator.mediaDevices.getUserMedia = async () => {
    window.__micRequests++;
    context = new AudioContext(); await context.resume();
    destination = context.createMediaStreamDestination();
    return destination.stream;
  };
  window.__speakFixture = async encoded => {
    await context.resume();
    const bytes = atob(encoded), view = new DataView(new ArrayBuffer(bytes.length));
    for(let i=0;i<bytes.length;i++)view.setUint8(i,bytes.charCodeAt(i));
    const audio=context.createBuffer(1,bytes.length/2,16000);
    const samples=audio.getChannelData(0);
    for(let i=0;i<samples.length;i++)samples[i]=view.getInt16(i*2,true)/32768;
    const source=context.createBufferSource();source.buffer=audio;source.connect(destination);
    source.start();return audio.duration;
  };
})()"""


def main():
    if os.getenv("HIRERIN_LIVE") != "1":
        raise SystemExit("Set HIRERIN_LIVE=1 for this bounded real-provider synthetic interview.")
    fixtures = asyncio.run(fixture_audio())
    output = Path("tests/artifacts/live-interview")
    output.mkdir(parents=True, exist_ok=True)
    results = {
        "type": "real-providers-synthetic-browser-audio",
        "human_microphone": False,
        "events": [],
        "errors": [],
    }
    atexit.register(lambda: (output / "results.json").write_text(json.dumps(results, indent=2)))
    with sync_playwright() as p:
        browser = p.chromium.launch(
            executable_path="/usr/bin/google-chrome",
            headless=True,
            args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required"],
        )
        recruiter = browser.new_context(viewport={"width": 1440, "height": 1000})
        page = recruiter.new_page()
        page.goto("http://localhost:3000/signin")
        page.get_by_role("button", name="Local development sign-in").click()
        page.wait_for_url("**/dashboard")
        page.get_by_role("button", name="Create interview", exact=False).first.click()
        page.wait_for_url("**/interviews/*")
        page.get_by_role("button", name="Publish version").click()
        link = page.get_by_role("link", name="Try interview").get_attribute("href")
        candidate = browser.new_context(viewport={"width": 1280, "height": 900})
        candidate.add_init_script(MICROPHONE)
        call = candidate.new_page()
        call.on("pageerror", lambda error: results["errors"].append(str(error)))

        def observe(ws):
            def event(raw):
                try:
                    value = json.loads(raw)
                    if value.get("type") != "audio":
                        results["events"].append(value)
                except (TypeError, ValueError):
                    pass

            ws.on("framereceived", event)

        call.on("websocket", observe)
        call.goto("http://localhost:3000" + link)
        assert call.evaluate("window.__micRequests") == 0
        call.get_by_label("Your name", exact=True).fill("Synthetic correction candidate")
        call.get_by_role("checkbox").check()
        call.get_by_role("button", name="Continue to equipment check").click()
        call.get_by_role("button", name="Check microphone", exact=True).click()
        call.get_by_role("button", name="Play test sound").click()
        call.get_by_label("I heard the test sound").check()
        call.get_by_role("button", name="Start interview", exact=False).click()
        call.get_by_text("Hirerin is speaking", exact=True).wait_for(timeout=20000)
        call.get_by_text("Listening to you", exact=True).wait_for(timeout=20000)
        call.evaluate("audio => window.__speakFixture(audio)", fixtures[0])
        opening = call.locator(".question h2").inner_text()
        call.wait_for_function(
            "initial => document.querySelector('.question h2')?.textContent !== initial || document.querySelector('.error')",
            arg=opening,
            timeout=25000,
        )
        # Interrupt the follow-up with a correction through the actual AudioWorklet path.
        if not call.locator(".error").count():
            call.get_by_text("Hirerin is speaking", exact=True).wait_for(timeout=15000)
            call.wait_for_timeout(350)
            call.evaluate("audio => window.__speakFixture(audio)", fixtures[1])
            call.wait_for_timeout(18000)
        call.screenshot(path=str(output / "candidate.png"), full_page=True)
        call.get_by_role("button", name="End interview", exact=True).click()
        call.get_by_role("button", name="Finish & save").click()
        call.get_by_role("heading", name="Thank you for the conversation.").wait_for(timeout=12000)
        page.reload()
        page.get_by_role("link", name="Attempt 1", exact=False).click()
        page.wait_for_url("**/attempts/*")
        page.wait_for_function(
            "() => document.querySelector('.summary-panel') || document.body.innerText.includes('needs another try')",
            timeout=160000,
        )
        page.screenshot(path=str(output / "report.png"), full_page=True)
        attempt_id = page.url.rsplit("/", 1)[-1]
        response = recruiter.request.get(f"http://localhost:3000/api/attempts/{attempt_id}")
        report = response.json()
        results["status"] = report["status"]
        results["transcript"] = [
            {
                "speaker": t["speaker"],
                "text": t["text"],
                "heard_text": t["heard_text"],
                "delivery": t["delivery"],
            }
            for t in report["turns"]
        ]
        results["report"] = report["report"]
        results["diagnostics"] = report["diagnostics"]
        results["candidate_turns"] = len([t for t in report["turns"] if t["speaker"] == "candidate"])
        browser.close()
    (output / "results.json").write_text(json.dumps(results, indent=2))
    print(
        json.dumps(
            {
                "status": results.get("status"),
                "candidate_turns": results.get("candidate_turns"),
                "errors": results["errors"],
                "result_path": str(output / "results.json"),
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
