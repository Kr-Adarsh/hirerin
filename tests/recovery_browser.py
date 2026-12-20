"""Mocked-transport Playwright recovery suite for active refresh, WS retry, and gesture fallback.

Uses route/WebSocket fixtures (not a live backend restart) against WORKSPACE_ORIGIN (default 3001).
"""

import base64
import json
import os
from datetime import UTC, datetime, timedelta

from playwright.sync_api import expect, sync_playwright

ORIGIN = os.getenv("WORKSPACE_ORIGIN", "http://localhost:3001")

SYNTHETIC_MIC_SCRIPT = """
(() => {
  window.__micRequests = 0;
  window.__stoppedTracks = 0;
  window.__gestureOccurred = false;
  window.addEventListener("pointerdown", () => { window.__gestureOccurred = true; }, true);
  window.addEventListener("click", () => { window.__gestureOccurred = true; }, true);

  if (!navigator.mediaDevices) {
    Object.defineProperty(navigator, "mediaDevices", { value: {}, configurable: true });
  }
  navigator.mediaDevices.getUserMedia = async () => {
    window.__micRequests += 1;
    if (window.__requireGestureForMic && !window.__gestureOccurred) {
      throw new DOMException("Microphone requires user gesture", "NotAllowedError");
    }
    const track = {
      kind: "audio",
      readyState: "live",
      stop() {
        if (this.readyState !== "ended") {
          this.readyState = "ended";
          window.__stoppedTracks += 1;
        }
      },
    };
    return {
      getTracks: () => [track],
      getAudioTracks: () => [track],
    };
  };

  if (navigator.permissions && navigator.permissions.query) {
    const origQuery = navigator.permissions.query.bind(navigator.permissions);
    navigator.permissions.query = async (desc) => {
      if (desc && desc.name === "microphone") {
        return { state: window.__requireGestureForMic && !window.__gestureOccurred ? "prompt" : "granted" };
      }
      return origQuery(desc);
    };
  }

  const NativeAudioContext = window.AudioContext || window.webkitAudioContext;
  window.AudioContext = class SyntheticAudioContext {
    constructor() {
      this._state = window.__simulateSuspendedUntilGesture && !window.__gestureOccurred
        ? "suspended"
        : "running";
      this._start = performance.now();
      this.baseLatency = 0.01;
      this.outputLatency = 0.01;
      this.destination = {};
      this.audioWorklet = {
        addModule: async () => {},
      };
    }
    get state() {
      return this._state;
    }
    get currentTime() {
      return (performance.now() - this._start) / 1000;
    }
    async resume() {
      if (window.__simulateSuspendedUntilGesture && !window.__gestureOccurred) {
        return new Promise(() => {});
      }
      this._state = "running";
    }
    async close() {
      this._state = "closed";
    }
    createMediaStreamSource() {
      return { connect: (node) => node, disconnect: () => {} };
    }
    createGain() {
      return {
        gain: { value: 0, setValueAtTime: () => {}, exponentialRampToValueAtTime: () => {} },
        connect: (node) => node,
        disconnect: () => {},
      };
    }
    createOscillator() {
      return {
        frequency: { value: 520 },
        connect: (node) => node,
        start: () => {},
        stop: () => {},
      };
    }
    createBuffer(channels, length, sampleRate) {
      const data = new Float32Array(length);
      return {
        duration: length / sampleRate,
        getChannelData: () => data,
      };
    }
    createBufferSource() {
      return {
        buffer: null,
        onended: null,
        connect: () => {},
        disconnect: () => {},
        start: () => {},
        stop: () => {},
      };
    }
  };
  window.AudioWorkletNode = class SyntheticAudioWorkletNode {
    constructor() {
      this.port = { onmessage: null };
    }
    connect(node) {
      return node;
    }
    disconnect() {}
  };
  void NativeAudioContext;
})();
"""


def run_active_refresh_and_ws_retry(browser):
    consented = False
    consent_posts = 0
    connections = 0
    deadline = (datetime.now(UTC) + timedelta(minutes=5)).isoformat()

    context = browser.new_context(viewport={"width": 1366, "height": 768})
    context.add_init_script(SYNTHETIC_MIC_SCRIPT)
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))

    def api(route):
        nonlocal consented, consent_posts
        if route.request.method == "POST":
            consent_posts += 1
            consented = True
            return route.fulfill(
                json={
                    "id": "synthetic-recovery-id",
                    "status": "ready",
                    "deadline": None,
                    "expires_at": deadline,
                }
            )
        return route.fulfill(
            json={
                "role": "Systems Recovery",
                "level": "Senior",
                "duration_seconds": 300,
                "is_open": True,
                "recruiter_name": "Example team",
                "consent_version": "2026-12-v2",
                "resume": {
                    "id": "synthetic-recovery-id",
                    "status": "active",
                    "deadline": deadline,
                    "expires_at": deadline,
                    "server_time": datetime.now(UTC).isoformat(),
                }
                if consented
                else None,
            }
        )

    def socket(ws):
        nonlocal connections
        connections += 1
        conn = connections

        def on_message(raw):
            if not isinstance(raw, str):
                return
            msg = json.loads(raw)
            if msg.get("type") == "end":
                ws.send(json.dumps({"type": "completed"}))

        ws.on_message(on_message)

        if conn == 1:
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
            ws.send(json.dumps({"type": "response", "generation": 2}))
            ws.send(
                json.dumps(
                    {
                        "type": "phrase",
                        "generation": 2,
                        "phrase_id": "p1",
                        "question": "Explain how you recover an active interview.",
                        "text": "Explain how you recover an active interview.",
                    }
                )
            )
            ws.send(
                json.dumps(
                    {
                        "type": "audio",
                        "generation": 2,
                        "phrase_id": "p1",
                        "sample_rate": 24000,
                        "pcm": base64.b64encode(bytes(48000)).decode(),
                    }
                )
            )
        elif conn == 2:
            ws.send(
                json.dumps(
                    {
                        "type": "ready",
                        "generation": 3,
                        "deadline": deadline,
                        "server_time": datetime.now(UTC).isoformat(),
                        "sample_rate": 16000,
                        "state": "listening",
                        "current_question": "Explain how you recover an active interview.",
                    }
                )
            )
            ws.send(
                json.dumps(
                    {
                        "type": "error",
                        "code": "connection_conflict",
                        "message": "This interview is already open in another tab.",
                        "retryable": True,
                    }
                )
            )
            ws.close(code=1008)
        elif conn == 3:
            ws.send(
                json.dumps(
                    {
                        "type": "ready",
                        "generation": 4,
                        "deadline": deadline,
                        "server_time": datetime.now(UTC).isoformat(),
                        "sample_rate": 16000,
                        "state": "collecting",
                        "current_question": "Explain how you recover an active interview.",
                    }
                )
            )
        elif conn == 4:
            ws.send(
                json.dumps(
                    {
                        "type": "ready",
                        "generation": 5,
                        "deadline": deadline,
                        "server_time": datetime.now(UTC).isoformat(),
                        "sample_rate": 16000,
                        "state": "listening",
                        "current_question": "Explain how you recover an active interview.",
                    }
                )
            )

    page.route("**/api/candidate/**", api)
    page.route_web_socket("**/voice", socket)

    page.goto(ORIGIN + "/i/synthetic-recovery")
    page.get_by_label("Your name", exact=True).fill("Taylor Example")
    page.get_by_role("checkbox").check()
    page.get_by_role("button", name="Continue to equipment check").click()
    assert consent_posts == 1

    page.get_by_role("button", name="Check microphone", exact=True).click()
    page.get_by_role("button", name="Play test sound").click()
    page.get_by_label("I heard the test sound").check()
    page.get_by_role("button", name="Start interview", exact=True).click()

    status = page.get_by_role("status")
    expect(status).to_have_text("Hirerin is speaking")

    # Refresh during interviewer speech
    page.reload()
    expect(page.get_by_label("Your name", exact=True)).to_have_count(0)
    expect(page.get_by_role("heading", name="Check your microphone and speakers")).to_have_count(0)
    expect(page.get_by_role("timer", name="Time remaining")).to_be_visible()

    # Conn 2 hits retryable connection_conflict -> retrying message -> Conn 3 recovers
    expect(page.get_by_text("Another connection may still be closing; retrying...")).to_be_visible()
    expect(status).to_have_text("Take your time…", timeout=8000)
    expect(page.get_by_role("heading", name="Explain how you recover an active interview.")).to_be_visible()

    # Refresh during candidate speech / collecting state
    page.reload()
    expect(page.get_by_label("Your name", exact=True)).to_have_count(0)
    expect(status).to_have_text("Listening to you", timeout=8000)
    expect(page.get_by_role("heading", name="Explain how you recover an active interview.")).to_be_visible()
    assert consent_posts == 1

    # No transcript/audio persisted in browser storage
    assert page.evaluate("localStorage.length === 0 && sessionStorage.length === 0")

    page.get_by_role("button", name="End interview", exact=True).click()
    page.get_by_role("button", name="Finish & save").click()
    expect(page.get_by_role("heading", name="Your interview has been saved.")).to_be_visible()
    expect(page.get_by_text("synthetic-re")).to_be_visible()
    assert not errors, errors
    context.close()


def run_ready_resume_no_autostart(browser):
    deadline = (datetime.now(UTC) + timedelta(minutes=5)).isoformat()
    connections = 0
    consent_posts = 0

    context = browser.new_context(viewport={"width": 1366, "height": 768})
    context.add_init_script(SYNTHETIC_MIC_SCRIPT)
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))

    def api(route):
        nonlocal consent_posts
        if route.request.method == "POST":
            consent_posts += 1
        return route.fulfill(
            json={
                "role": "Ready Resume Role",
                "level": "Mid-level",
                "duration_seconds": 300,
                "is_open": True,
                "recruiter_name": "Example team",
                "consent_version": "2026-12-v2",
                "resume": {
                    "id": "ready-attempt-1",
                    "status": "ready",
                    "deadline": None,
                    "expires_at": deadline,
                },
            }
        )

    def socket(ws):
        nonlocal connections
        connections += 1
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

    page.route("**/api/candidate/**", api)
    page.route_web_socket("**/voice", socket)

    page.goto(ORIGIN + "/i/synthetic-ready")
    expect(page.get_by_role("heading", name="Ready to start your interview?")).to_be_visible()
    assert connections == 0
    assert consent_posts == 0
    assert page.evaluate("window.__micRequests") == 0

    page.get_by_role("button", name="Start interview", exact=True).click()
    expect(page.get_by_role("status")).to_have_text("Listening to you", timeout=5000)
    assert connections == 1
    assert not errors, errors
    context.close()


def run_gesture_fallback_single_resume(browser):
    deadline = (datetime.now(UTC) + timedelta(minutes=5)).isoformat()
    connections = 0

    context = browser.new_context(viewport={"width": 1366, "height": 768})
    context.add_init_script("window.__simulateSuspendedUntilGesture = true;")
    context.add_init_script(SYNTHETIC_MIC_SCRIPT)
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))

    def api(route):
        return route.fulfill(
            json={
                "role": "Gesture Fallback Role",
                "level": "Senior",
                "duration_seconds": 300,
                "is_open": True,
                "recruiter_name": "Example team",
                "consent_version": "2026-12-v2",
                "resume": {
                    "id": "gesture-attempt-1",
                    "status": "active",
                    "deadline": deadline,
                    "expires_at": deadline,
                    "server_time": datetime.now(UTC).isoformat(),
                },
            }
        )

    def socket(ws):
        nonlocal connections
        connections += 1
        ws.send(
            json.dumps(
                {
                    "type": "ready",
                    "generation": 1,
                    "deadline": deadline,
                    "server_time": datetime.now(UTC).isoformat(),
                    "sample_rate": 16000,
                    "current_question": "Recovered after user gesture.",
                }
            )
        )

    page.route("**/api/candidate/**", api)
    page.route_web_socket("**/voice", socket)

    page.goto(ORIGIN + "/i/synthetic-gesture")
    resume_btn = page.get_by_role("button", name="Resume interview", exact=True)
    expect(resume_btn).to_be_visible(timeout=5000)
    expect(resume_btn).to_have_count(1)
    expect(page.get_by_label("Your name", exact=True)).to_have_count(0)
    assert connections == 0

    resume_btn.click()
    expect(page.get_by_role("status")).to_have_text("Listening to you", timeout=5000)
    expect(page.get_by_role("heading", name="Recovered after user gesture.")).to_be_visible()
    assert connections == 1
    assert not errors, errors
    context.close()


def run_policy_1008_no_autoloop(browser):
    deadline = (datetime.now(UTC) + timedelta(minutes=5)).isoformat()
    connections = 0

    context = browser.new_context(viewport={"width": 1366, "height": 768})
    context.add_init_script(SYNTHETIC_MIC_SCRIPT)
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))

    def api(route):
        return route.fulfill(
            json={
                "role": "Policy Close Role",
                "level": "Senior",
                "duration_seconds": 300,
                "is_open": True,
                "recruiter_name": "Example team",
                "consent_version": "2026-12-v2",
                "resume": {
                    "id": "policy-attempt-1",
                    "status": "active",
                    "deadline": deadline,
                    "expires_at": deadline,
                    "server_time": datetime.now(UTC).isoformat(),
                },
            }
        )

    def socket(ws):
        nonlocal connections
        connections += 1
        ws.close(code=1008)

    page.route("**/api/candidate/**", api)
    page.route_web_socket("**/voice", socket)

    page.goto(ORIGIN + "/i/synthetic-policy")
    expect(page.get_by_role("button", name="Resume interview", exact=True)).to_be_visible(timeout=5000)
    page.wait_for_timeout(1200)
    assert connections == 1
    assert not errors, errors
    context.close()


def run_permission_fallback_single_resume(browser):
    deadline = (datetime.now(UTC) + timedelta(minutes=5)).isoformat()
    connections = 0

    context = browser.new_context(viewport={"width": 1366, "height": 768})
    context.add_init_script("window.__requireGestureForMic = true;")
    context.add_init_script(SYNTHETIC_MIC_SCRIPT)
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))

    def api(route):
        return route.fulfill(
            json={
                "role": "Permission Fallback Role",
                "level": "Senior",
                "duration_seconds": 300,
                "is_open": True,
                "recruiter_name": "Example team",
                "consent_version": "2026-12-v2",
                "resume": {
                    "id": "permission-attempt-1",
                    "status": "active",
                    "deadline": deadline,
                    "expires_at": deadline,
                    "server_time": datetime.now(UTC).isoformat(),
                },
            }
        )

    def socket(ws):
        nonlocal connections
        connections += 1
        ws.send(
            json.dumps(
                {
                    "type": "ready",
                    "generation": 1,
                    "deadline": deadline,
                    "server_time": datetime.now(UTC).isoformat(),
                    "sample_rate": 16000,
                    "current_question": "Recovered after microphone permission.",
                }
            )
        )

    page.route("**/api/candidate/**", api)
    page.route_web_socket("**/voice", socket)

    page.goto(ORIGIN + "/i/synthetic-permission")
    resume_btn = page.get_by_role("button", name="Resume interview", exact=True)
    expect(resume_btn).to_be_visible(timeout=5000)
    expect(resume_btn).to_have_count(1)
    expect(page.get_by_text("Microphone permission was denied")).to_be_visible()
    expect(page.get_by_label("Your name", exact=True)).to_have_count(0)
    assert connections == 0

    resume_btn.click()
    expect(page.get_by_role("status")).to_have_text("Listening to you", timeout=5000)
    expect(page.get_by_role("heading", name="Recovered after microphone permission.")).to_be_visible()
    assert connections == 1
    assert not errors, errors
    context.close()


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch(
            executable_path="/usr/bin/google-chrome",
            headless=True,
            args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required"],
        )
        run_active_refresh_and_ws_retry(browser)
        run_ready_resume_no_autostart(browser)
        run_gesture_fallback_single_resume(browser)
        run_permission_fallback_single_resume(browser)
        run_policy_1008_no_autoloop(browser)
        browser.close()
    print("Mocked-transport recovery browser suite passed.")


if __name__ == "__main__":
    main()
