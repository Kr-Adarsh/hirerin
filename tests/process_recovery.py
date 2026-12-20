"""Actual API process kills with simulated speech/models and a real browser/DB.

The evaluation lease is advanced in the fixture after the second restart;
the first connection-owner lease expires in real time.
"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import psycopg
from playwright.sync_api import sync_playwright

DATABASE = "postgresql://hirerin:local-test-only@127.0.0.1:55432/hirerin_test_recovery"
ORIGIN = "http://localhost:3000"
API = "http://127.0.0.1:8111"
ROOT = Path(__file__).resolve().parents[1]


def launch():
    env = {
        **os.environ,
        "DATABASE_URL": DATABASE,
        "PUBLIC_ORIGIN": ORIGIN,
        "JWT_SECRET": "isolated-process-recovery-fixture-secret",
        "LOCAL_DEVELOPMENT_LOGIN": "true",
        "COOKIE_SECURE": "false",
        "GROQ_API_KEY": "fixture",
        "GEMINI_API_KEY": "fixture",
        "GNANI_API_KEY": "fixture",
    }
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "tests.recovery_app:app",
            "--host",
            "127.0.0.1",
            "--port",
            "8111",
            "--log-level",
            "error",
        ],
        cwd=ROOT,
        env=env,
    )
    for _ in range(100):
        if process.poll() is not None:
            raise RuntimeError("Recovery test server exited.")
        try:
            if httpx.get(API + "/api/health", timeout=0.3).status_code == 200:
                return process
        except httpx.HTTPError:
            pass
        time.sleep(0.1)
    process.terminate()
    process.wait(timeout=5)
    raise RuntimeError("Recovery test server did not start.")


def main():
    with psycopg.connect(
        "postgresql://hirerin:local-test-only@127.0.0.1:55432/hirerin_test", autocommit=True
    ) as conn:
        if not conn.execute("SELECT 1 FROM pg_database WHERE datname='hirerin_test_recovery'").fetchone():
            conn.execute("CREATE DATABASE hirerin_test_recovery")
    with psycopg.connect(DATABASE, autocommit=True) as conn:
        conn.execute("DROP SCHEMA public CASCADE")
        conn.execute("CREATE SCHEMA public")
    process = launch()
    result = {"type": "actual-process-kill-simulated-providers", "human_audio": False}
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(
                executable_path="/usr/bin/google-chrome", headless=True, args=["--no-sandbox"]
            )
            context = browser.new_context()
            # localhost cookies must match the browser WebSocket host.
            api = "http://localhost:8111"
            context.request.get(api + "/api/health")

            def write(path, body=None):
                csrf = next(c["value"] for c in context.cookies() if c["name"] == "hirerin_csrf")
                response = context.request.post(
                    api + path, data=body, headers={"origin": ORIGIN, "x-csrf-token": csrf}
                )
                assert response.ok, response.text()
                return response.json()

            write("/api/auth/development")
            plan = context.request.get(api + "/api/seed").json()
            interview = write("/api/interviews", plan)
            share = write(f"/api/interviews/{interview['id']}/publish", {})["share_token"]
            attempt = write(
                f"/api/candidate/{share}/consent", {"accepted": True, "disclosure_version": "2026-12-v1"}
            )
            page = context.new_page()
            page.goto(ORIGIN + "/sample")

            def connect():
                page.evaluate(
                    """share=>{
                  window.events=[];
                  window.call=new WebSocket('ws://localhost:8111/api/candidate/'+share+'/voice');
                  window.call.onmessage=({data})=>{const e=JSON.parse(data);if(e.type!=='audio')window.events.push(e);
                    if(e.type==='phrase_end')window.call.send(JSON.stringify({type:'played',generation:e.generation,phrase_id:e.phrase_id}));
                    if(e.type==='response_end')window.call.send(JSON.stringify({type:'delivered',generation:e.generation,turn_id:e.turn_id}));
                  };
                }""",
                    share,
                )

            connect()
            page.wait_for_function("()=>events.some(e=>e.type==='response_end')")
            deadline = page.evaluate("events.find(e=>e.type==='ready').deadline")
            page.evaluate(
                "call.send(new TextEncoder().encode(JSON.stringify({text:'A unique database key.',request_id:'survives-process-kill'})))"
            )
            page.wait_for_function("()=>events.some(e=>e.type==='answer_saved')")
            process.kill()
            process.wait(timeout=5)
            result["killed_after_answer_commit"] = True
            process = launch()
            # Exercise the real 30-second abandoned-owner lease rather than resetting it.
            until = time.monotonic() + 40
            while time.monotonic() < until:
                with psycopg.connect(DATABASE) as conn:
                    available = conn.execute(
                        "SELECT lease_until<now() FROM attempts WHERE id=%s", (attempt["id"],)
                    ).fetchone()[0]
                if available:
                    break
                page.wait_for_timeout(500)
            connect()
            page.wait_for_function("()=>events.some(e=>e.type==='response_end')", timeout=15000)
            assert page.evaluate("events.find(e=>e.type==='ready').deadline") == deadline
            page.evaluate("call.send(JSON.stringify({type:'end'}))")
            page.wait_for_function("()=>events.some(e=>e.type==='completed')")
            for _ in range(50):
                with psycopg.connect(DATABASE) as conn:
                    status = conn.execute(
                        "SELECT status FROM evaluation_jobs WHERE attempt_id=%s", (attempt["id"],)
                    ).fetchone()[0]
                if status == "running":
                    break
                page.wait_for_timeout(100)
            assert status == "running"
            process.kill()
            process.wait(timeout=5)
            result["killed_during_evaluation"] = True
            with psycopg.connect(DATABASE, autocommit=True) as conn:
                conn.execute(
                    "UPDATE evaluation_jobs SET lease_until=now()-interval '1 second' WHERE attempt_id=%s",
                    (attempt["id"],),
                )
            process = launch()
            for _ in range(100):
                report = context.request.get(api + f"/api/attempts/{attempt['id']}").json()
                if report["report"]:
                    break
                page.wait_for_timeout(200)
            assert report["status"] == "completed"
            assert len([t for t in report["turns"] if t["speaker"] == "candidate"]) == 1
            with psycopg.connect(DATABASE) as conn:
                assert (
                    conn.execute(
                        "SELECT count(*) FROM evaluation_jobs WHERE attempt_id=%s", (attempt["id"],)
                    ).fetchone()[0]
                    == 1
                )
            result.update(
                same_deadline=True, one_candidate_turn=True, one_evaluation_job=True, recovered_report=True
            )
            browser.close()
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=10)
    path = ROOT / "tests/artifacts/process-recovery.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result, indent=2))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
