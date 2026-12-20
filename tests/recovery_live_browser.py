"""Real browser/API/WebSocket restart journey with synthetic recognition and speech adapters.

Creates its own test database and API process. Never starts real providers or stops user services.
The QA frontend on port 3001 must be built with BACKEND_URL=http://127.0.0.1:8101.
"""

import asyncio
import json
import os
import signal
import subprocess
import time
import wave
from http.cookies import SimpleCookie
from pathlib import Path
from uuid import uuid4

import httpx
import psycopg
from playwright.sync_api import expect, sync_playwright
from psycopg import sql
from starlette.responses import Response

from backend.config import Settings
from backend.db import Store
from backend.security import sign_in

ORIGIN = "http://localhost:3001"
API = "http://127.0.0.1:8101"
OUTPUT = Path("tests/artifacts/release-pass/recovery-real")
WATCH_SOCKETS = """
window.__voiceSockets = [];
window.__voiceEvents = [];
const NativeSocket = window.WebSocket;
window.WebSocket = class extends NativeSocket {
  constructor(...args) {
    super(...args);
    window.__voiceSockets.push(this);
    this.addEventListener('message', ({data}) => {
      const e = JSON.parse(data);
      if (e.type !== 'audio') window.__voiceEvents.push(e);
    });
  }
};
"""


def main():
    def interrupted(_signum, _frame):
        raise SystemExit("Recovery journey interrupted; cleaning up its API child.")

    signal.signal(signal.SIGTERM, interrupted)
    OUTPUT.mkdir(parents=True, exist_ok=True)
    silence = (OUTPUT / "synthetic-silence.wav").resolve()
    with wave.open(str(silence), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16000)
        wav.writeframes(bytes(32000))
    database = "hirerin_test_recovery_" + uuid4().hex[:10]
    admin = "postgresql://hirerin:local-test-only@127.0.0.1:55432/postgres"
    with psycopg.connect(admin, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database)))
    database_url = admin.rsplit("/", 1)[0] + "/" + database
    environment = {**os.environ, "HIRERIN_RECOVERY_DATABASE_URL": database_url}
    server, handles = None, []

    def start_server(index):
        log = (OUTPUT / f"server-{index}.log").open("w")
        handles.append(log)
        process = subprocess.Popen(
            [".venv/bin/uvicorn", "tests.recovery_server:app", "--host", "127.0.0.1", "--port", "8101"],
            cwd=Path.cwd(),
            env=environment,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        for _ in range(30):
            if process.poll() is not None:
                raise RuntimeError("Synthetic recovery API failed; inspect its private log.")
            try:
                if httpx.get(API + "/api/health", timeout=1).status_code == 200:
                    return process
            except httpx.TransportError:
                pass
            time.sleep(0.5)
        raise RuntimeError("Synthetic recovery API did not become ready.")

    def snapshot(client, identity):
        response = client.get(API + f"/api/attempts/{identity}")
        response.raise_for_status()
        return response.json()

    def await_delivery(page, client, identity):
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            turns = snapshot(client, identity)["turns"]
            if turns and turns[-1]["speaker"] == "interviewer" and turns[-1]["delivery"] == "delivered":
                expect(page.get_by_role("status")).to_have_text("Listening to you")
                return
            page.wait_for_timeout(250)
        raise AssertionError("Latest synthetic question was not acknowledged as delivered.")

    def inject(page, text, request_id, pending=False):
        page.evaluate(
            """value => window.__voiceSockets.at(-1).send(
            new TextEncoder().encode(JSON.stringify(value)))""",
            {"text": text, "request_id": request_id, "pending": pending},
        )

    async def recruiter_cookies():
        settings = Settings(
            database_url=database_url,
            jwt_secret="synthetic-recovery-only-secret-with-at-least-32-characters",
            public_origin=ORIGIN,
            cookie_secure=False,
            local_login=False,
        )
        store = Store(settings)
        await store.pool.open(wait=True)
        try:
            response = Response()
            await sign_in(
                store,
                settings,
                response,
                "synthetic-recovery",
                "synthetic@example.test",
                "Synthetic recovery team",
            )
            cookies = SimpleCookie()
            for header in response.headers.getlist("set-cookie"):
                cookies.load(header)
            return {key: value.value for key, value in cookies.items()}
        finally:
            await store.pool.close()

    try:
        server = start_server(1)
        with httpx.Client(headers={"Origin": ORIGIN}, timeout=10) as recruiter:
            recruiter.get(API + "/api/health").raise_for_status()
            recruiter.cookies.clear()
            recruiter.cookies.update(asyncio.run(recruiter_cookies()))
            recruiter.headers["X-CSRF-Token"] = recruiter.cookies["hirerin_csrf"]
            plan = recruiter.get(API + "/api/seed").json()
            plan["duration_seconds"] = 600
            interview = recruiter.post(API + "/api/interviews", json=plan).json()
            published = recruiter.post(API + f"/api/interviews/{interview['id']}/publish", json={}).json()
            share = published["share_token"]
            with sync_playwright() as p:
                browser = p.chromium.launch(
                    executable_path="/usr/bin/google-chrome",
                    headless=True,
                    args=[
                        "--no-sandbox",
                        "--use-fake-device-for-media-stream",
                        "--use-fake-ui-for-media-stream",
                        f"--use-file-for-fake-audio-capture={silence}",
                        "--autoplay-policy=no-user-gesture-required",
                    ],
                )
                context = browser.new_context(
                    permissions=["microphone"], viewport={"width": 1366, "height": 900}
                )
                context.add_init_script(WATCH_SOCKETS)
                page = context.new_page()
                errors, consent_posts = [], []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.on(
                    "request",
                    lambda r: (
                        consent_posts.append(r.url)
                        if r.method == "POST" and r.url.endswith("/consent")
                        else None
                    ),
                )
                page.goto(ORIGIN + f"/i/{share}")
                page.get_by_label("Your name", exact=True).fill("Synthetic recovery")
                page.get_by_role("checkbox").check()
                page.get_by_role("button", name="Continue to equipment check").click()
                page.get_by_role("button", name="Check microphone", exact=True).click()
                page.get_by_role("button", name="Play test sound", exact=True).click()
                page.get_by_label("I heard the test sound").check()
                page.get_by_role("button", name="Start interview", exact=True).click()
                expect(page.get_by_role("status")).to_have_text("Hirerin is speaking", timeout=15000)
                identity = context.request.get(ORIGIN + f"/api/candidate/{share}").json()["resume"]["id"]
                original = snapshot(recruiter, identity)
                deadline = original["deadline"]

                # A refresh during the unscored welcome resumes its readiness pause silently.
                page.reload()
                expect(page.get_by_role("status")).to_have_text("Ready when you are", timeout=15000)
                expect(page.get_by_label("Your name", exact=True)).to_have_count(0)
                assert not any(e["type"] == "phrase" for e in page.evaluate("window.__voiceEvents"))
                page.screenshot(path=str(OUTPUT / "welcome-desktop.png"), full_page=True)
                page.set_viewport_size({"width": 390, "height": 844})
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                page.screenshot(path=str(OUTPUT / "welcome-mobile.png"), full_page=True)
                page.set_viewport_size({"width": 1366, "height": 900})
                page.get_by_role("button", name="Begin questions", exact=True).click()
                expect(page.get_by_role("status")).to_have_text("Hirerin is speaking", timeout=10000)

                # Refresh while the first question is still playing: no new onboarding or introduction.
                page.reload()
                expect(page.get_by_label("Your name", exact=True)).to_have_count(0)
                expect(page.get_by_role("status")).to_have_text("Listening to you", timeout=20000)
                await_delivery(page, recruiter, identity)
                events = page.evaluate("window.__voiceEvents")
                assert not any("Hi, I'm Rin" in e.get("text", "") for e in events)
                assert snapshot(recruiter, identity)["deadline"] == deadline
                assert len(consent_posts) == 1

                # Unconfirmed speech is deliberately lost on refresh; no fabricated transcript is restored.
                clears = page.evaluate("window.__voiceEvents.filter(e => e.type === 'clear').length")
                inject(page, "UNSAVED_SYNTHETIC_FRAGMENT", "unsaved", pending=True)
                page.wait_for_function(
                    "n => window.__voiceEvents.filter(e => e.type === 'clear').length > n", arg=clears
                )
                page.reload()
                expect(page.get_by_role("status")).to_have_text("Listening to you", timeout=15000)
                expect(page.get_by_role("button", name="Check microphone", exact=True)).to_have_count(0)
                expect(page.get_by_text("If your answer was interrupted", exact=False)).to_be_visible()
                recovered = snapshot(recruiter, identity)
                assert recovered["deadline"] == deadline
                assert all("UNSAVED_SYNTHETIC_FRAGMENT" not in t["text"] for t in recovered["turns"])
                assert not any(e["type"] == "phrase" for e in page.evaluate("window.__voiceEvents"))

                inject(page, "I would enforce a unique database key.", "confirmed-once")
                expect(page.get_by_role("status")).to_have_text("Hirerin is speaking", timeout=10000)
                # A real socket disconnect during speech reconnects and retains the committed answer.
                page.evaluate("window.__voiceSockets.at(-1).close()")
                expect(page.get_by_role("status")).to_have_text("Listening to you", timeout=25000)
                await_delivery(page, recruiter, identity)
                saved = snapshot(recruiter, identity)
                candidates = [t for t in saved["turns"] if t["speaker"] == "candidate"]
                assert (
                    len(candidates) == 1 and candidates[0]["text"] == "I would enforce a unique database key."
                )
                assert saved["deadline"] == deadline

                # Kill only our Popen child: ownership lease survives an unexpected API crash.
                server.kill()
                server.wait(timeout=10)
                print(
                    "Synthetic API killed; testing automatic recovery through persisted owner lease.",
                    flush=True,
                )
                server = start_server(2)
                expect(page.get_by_role("status")).to_have_text("Listening to you", timeout=60000)
                page.wait_for_function(
                    "window.__voiceEvents.filter(e => e.type === 'ready').length >= 3", timeout=60000
                )
                after_restart = snapshot(recruiter, identity)
                assert after_restart["deadline"] == deadline
                assert [t for t in after_restart["turns"] if t["speaker"] == "candidate"] == candidates
                assert len(consent_posts) == 1

                # A second tab must not steal the live attempt even while automatically retrying.
                duplicate = context.new_page()
                duplicate.goto(ORIGIN + f"/i/{share}")
                duplicate.wait_for_function(
                    "window.__voiceEvents.some(e => e.code === 'connection_conflict')", timeout=10000
                )
                expect(page.get_by_role("status")).to_have_text("Listening to you")
                duplicate.close()
                page.screenshot(path=str(OUTPUT / "resumed-desktop.png"), full_page=True)
                page.set_viewport_size({"width": 390, "height": 844})
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                page.screenshot(path=str(OUTPUT / "resumed-mobile.png"), full_page=True)
                page.get_by_role("button", name="End interview", exact=True).click()
                page.get_by_role("button", name="Finish & save", exact=True).click()
                expect(page.get_by_role("heading", name="Your interview has been saved.")).to_be_visible(
                    timeout=15000
                )
                assert not errors, errors
                with psycopg.connect(database_url) as conn:
                    attempts = conn.execute("SELECT count(*) FROM attempts").fetchone()[0]
                    jobs = conn.execute("SELECT count(*) FROM evaluation_jobs").fetchone()[0]
                    assert attempts == jobs == 1
                (OUTPUT / "results.json").write_text(
                    json.dumps(
                        {
                            "database": database,
                            "attempt_id": identity,
                            "deadline": deadline,
                            "consent_posts": len(consent_posts),
                            "candidate_turns": len(candidates),
                            "attempts": attempts,
                            "evaluation_jobs": jobs,
                            "physical_speech": False,
                            "provider_calls": 0,
                            "verified": [
                                "welcome-refresh-readiness-no-intro",
                                "interviewer-refresh-no-intro",
                                "unsaved-speech-refresh",
                                "socket-loss",
                                "hard-api-restart-owner-lease",
                                "duplicate-tab",
                                "same-deadline",
                                "single-evaluation-job",
                            ],
                        },
                        indent=2,
                    )
                    + "\n"
                )
                browser.close()
        print(
            "Real browser/API/WebSocket recovery journey passed with synthetic adapters; no provider calls."
        )
    finally:
        if server and server.poll() is None:
            server.terminate()
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait(timeout=10)
        for handle in handles:
            handle.close()


if __name__ == "__main__":
    main()
