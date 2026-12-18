"""Five isolated browser audio clients with live providers and synthetic speech.

Explicitly opt-in. This is not five human interviews or a load-capacity claim.
"""

import asyncio
import atexit
import base64
import json
import os
import re
import time
from pathlib import Path

from playwright.async_api import async_playwright

from backend.config import Settings
from backend.voice import SpeechOutput
from tests.live_interview import MICROPHONE

MARKERS = ["apple", "banana", "mango", "lemon", "peach"]
ORIGIN = "http://localhost:3000"


async def audio_fixtures():
    path = Path("tests/artifacts/concurrency-synthetic-audio.json")
    if path.exists():
        return json.loads(path.read_text())
    speech = SpeechOutput(Settings())
    speech.sample_rate = 16000  # Synthetic microphone fixtures use the STT input rate.

    async def metric(name, value):
        pass

    audio = []
    for marker in MARKERS:
        pcm = bytearray()
        async for chunk in speech.stream(
            f"My marker is {marker}. I would enforce a unique order key in the database.", metric
        ):
            pcm.extend(chunk)
        audio.append(base64.b64encode(pcm).decode())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(audio))
    return audio


async def main():
    if os.getenv("HIRERIN_LIVE") != "1":
        raise SystemExit("Set HIRERIN_LIVE=1 for five synthetic live-provider browser calls.")
    count = int(os.getenv("CONCURRENCY_CLIENTS", "5"))
    if count not in (1, 5):
        raise SystemExit("CONCURRENCY_CLIENTS must be 1 or 5.")
    markers = MARKERS[:count]
    fixtures = await audio_fixtures()
    results = {
        "type": f"{count}-real-provider-synthetic-browser-clients",
        "human_microphones": False,
        "clients": [],
        "failures": [],
    }
    output = Path("tests/artifacts/live-concurrency" + ("-one" if count == 1 else ""))
    output.mkdir(parents=True, exist_ok=True)
    atexit.register(lambda: (output / "results.json").write_text(json.dumps(results, indent=2)))
    async with async_playwright() as p:
        browser = await p.chromium.launch(
            executable_path="/usr/bin/google-chrome",
            headless=True,
            args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required"],
        )
        recruiter = await browser.new_context()
        await recruiter.request.get(ORIGIN + "/api/health")

        async def post(path, body=None):
            csrf = next(c["value"] for c in await recruiter.cookies() if c["name"] == "hirerin_csrf")
            response = await recruiter.request.post(
                ORIGIN + "/api" + path, data=body, headers={"origin": ORIGIN, "x-csrf-token": csrf}
            )
            if not response.ok:
                raise RuntimeError(f"Fixture setup failed: {response.status}")
            return await response.json()

        await post("/auth/development")
        plan = await (await recruiter.request.get(ORIGIN + "/api/seed")).json()
        interview = await post("/interviews", plan)
        share = (await post(f"/interviews/{interview['id']}/publish", {}))["share_token"]
        clients = []

        async def equipment(page, resume=False):
            await page.get_by_role("button", name="Check microphone", exact=True).click()
            await page.get_by_role("button", name="Play test sound").click()
            await page.get_by_label("I heard the test sound").check()
            await page.get_by_role(
                "button", name="Resume interview" if resume else "Start interview", exact=False
            ).click()

        for marker in markers:
            context = await browser.new_context(viewport={"width": 1024, "height": 800})
            await context.add_init_script(MICROPHONE)
            page = await context.new_page()
            events = []

            def observe(ws, events=events):
                def received(raw):
                    try:
                        event = json.loads(raw)
                        if event.get("type") != "audio":
                            events.append(event)
                    except (TypeError, ValueError):
                        pass

                ws.on("framereceived", received)

            page.on("websocket", observe)
            await page.goto(ORIGIN + "/i/" + share)
            await page.get_by_label("Your name", exact=True).fill(f"Synthetic {marker}")
            await page.get_by_role("checkbox").check()
            await page.get_by_role("button", name="Continue to equipment check").click()
            clients.append({"page": page, "context": context, "marker": marker, "events": events})
        api_pid = os.getenv("BENCHMARK_API_PID", "")
        samples = []

        async def sample_process():
            if not api_pid.isdigit():
                return
            path = Path("/proc") / api_pid
            while True:
                stat = (path / "stat").read_text().rsplit(")", 1)[1].split()
                rss = next(
                    line for line in (path / "status").read_text().splitlines() if line.startswith("VmRSS:")
                )
                samples.append(
                    {
                        "at": time.monotonic(),
                        "cpu": (int(stat[11]) + int(stat[12])) / os.sysconf("SC_CLK_TCK"),
                        "rss_kib": int(rss.split()[1]),
                    }
                )
                await asyncio.sleep(0.25)

        sampler = asyncio.create_task(sample_process())
        started = time.monotonic()
        await asyncio.gather(*(equipment(c["page"]) for c in clients))

        async def run_client(index, client):
            page = client["page"]
            result = {"marker": client["marker"], "reconnected": False}
            try:
                await page.get_by_text("Hirerin is speaking", exact=True).wait_for(timeout=30000)
                if index != 0:
                    await page.get_by_text("Listening to you", exact=True).wait_for(timeout=20000)
                else:
                    await page.wait_for_timeout(500)
                await page.evaluate("audio=>window.__speakFixture(audio)", fixtures[index])
                until = time.monotonic() + 30
                while time.monotonic() < until:
                    if any(e["type"] == "answer_saved" for e in client["events"]):
                        break
                    if any(e["type"] == "error" for e in client["events"]):
                        raise RuntimeError("service_error")
                    await page.wait_for_timeout(100)
                if not any(e["type"] == "answer_saved" for e in client["events"]):
                    raise RuntimeError("answer_not_committed")
                result["answer_turn_id"] = next(
                    e["turn_id"] for e in client["events"] if e["type"] == "answer_saved"
                )
                if index == 1:
                    await page.reload()
                    await equipment(page, resume=True)
                    result["reconnected"] = True
                await page.wait_for_timeout(9000)
                result["service_errors"] = [
                    {"code": e.get("code"), "message": e.get("message")}
                    for e in client["events"]
                    if e["type"] == "error"
                ]
                await page.get_by_role("button", name="End interview", exact=True).click()
                await page.get_by_role("button", name="Finish & save").click()
                await page.get_by_role("heading", name="Thank you for the conversation.").wait_for(
                    timeout=15000
                )
                result["completed"] = True
                await page.screenshot(path=str(output / f"{index}-candidate.png"), full_page=True)
            except Exception as exc:
                result.update(completed=False, failure=type(exc).__name__)
                results["failures"].append({"marker": client["marker"], "type": type(exc).__name__})
            return result

        results["clients"] = await asyncio.gather(*(run_client(i, c) for i, c in enumerate(clients)))
        results["call_elapsed_seconds"] = round(time.monotonic() - started, 2)
        sampler.cancel()
        await asyncio.gather(sampler, return_exceptions=True)
        if len(samples) >= 2:
            results["api_process"] = {
                "samples": len(samples),
                "cpu_seconds": round(samples[-1]["cpu"] - samples[0]["cpu"], 3),
                "mean_cpu_percent_one_core": round(
                    100 * (samples[-1]["cpu"] - samples[0]["cpu"]) / (samples[-1]["at"] - samples[0]["at"]), 2
                ),
                "initial_rss_kib": samples[0]["rss_kib"],
                "peak_sampled_rss_kib": max(s["rss_kib"] for s in samples),
                "scope": "API process during browser call window; excludes report wait",
            }
        detail = await (await recruiter.request.get(ORIGIN + f"/api/interviews/{interview['id']}")).json()
        for _ in range(90):
            reports = [
                await (await recruiter.request.get(ORIGIN + f"/api/attempts/{a['id']}")).json()
                for a in detail["attempts"]
            ]
            if all(a.get("report") or a["status"] == "report_failed" for a in reports):
                break
            await asyncio.sleep(2)
        results["reports"] = []
        for report in reports:
            candidate_turns = [t for t in report["turns"] if t["speaker"] == "candidate"]
            candidates = " ".join(t["text"] for t in candidate_turns)
            owners = [
                c["marker"]
                for c in results["clients"]
                if any(t["id"] == c.get("answer_turn_id") for t in candidate_turns)
            ]
            present = [m for m in markers if re.search(r"\b" + m + r"\b", candidates, re.I)]
            result = {
                "status": report["status"],
                "committed_by": owners,
                "marker_matches": present,
                "candidate_turns": len(candidate_turns),
                "client_metrics": [d for d in report["diagnostics"] if d["kind"] == "client"],
                "server_metrics": [
                    d
                    for d in report["diagnostics"]
                    if d["name"] in ("event_loop_lag_ms", "audio_queue_age_ms", "provider_error")
                ],
                "report_ready": bool(report.get("report")),
            }
            results["reports"].append(result)
        results["exact_marker_gate"] = (
            len(reports) == count
            and all(len(r["marker_matches"]) == 1 for r in results["reports"])
            and len({r["marker_matches"][0] for r in results["reports"] if r["marker_matches"]}) == count
        )
        results["attributed_histories_gate"] = (
            len(reports) == count
            and all(len(r["committed_by"]) == 1 for r in results["reports"])
            and {r["committed_by"][0] for r in results["reports"]} == set(markers)
            and all(set(r["marker_matches"]).issubset(r["committed_by"]) for r in results["reports"])
        )
        results["speech_service_gate"] = all(
            c.get("completed") and not c.get("service_errors") for c in results["clients"]
        )
        for c in clients:
            await c["context"].close()
        await browser.close()
    (output / "results.json").write_text(json.dumps(results, indent=2))
    print(
        json.dumps(
            {
                "type": results["type"],
                "completed_clients": sum(c.get("completed", False) for c in results["clients"]),
                "exact_marker_gate": results["exact_marker_gate"],
                "attributed_histories_gate": results["attributed_histories_gate"],
                "speech_service_gate": results["speech_service_gate"],
                "ready_reports": sum(r["report_ready"] for r in results["reports"]),
                "failures": results["failures"],
                "artifact": str(output / "results.json"),
            },
            indent=2,
        )
    )
    if (
        not results["exact_marker_gate"]
        or not results["attributed_histories_gate"]
        or not results["speech_service_gate"]
        or results["failures"]
        or not all(r["report_ready"] for r in results["reports"])
    ):
        raise SystemExit("The exact marker/complete-report gate failed; inspect the recorded evidence.")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as exc:
        # Playwright request errors can include cookies; keep raw exceptions private.
        raise SystemExit(
            f"Synthetic concurrency run failed: {type(exc).__name__}. Inspect its artifact."
        ) from None
