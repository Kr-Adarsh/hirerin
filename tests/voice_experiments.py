"""Private, resumable voice experiment ledger. Dry preflight unless HIRERIN_LIVE=1.

Run from the repository: .venv/bin/python -m tests.voice_experiments --phase smoke
Every process start is charged, including browser checks and failed starts. Never
remove the ledger to retry: --rerun ALIAS creates a separately charged attempt.
"""

import argparse
import asyncio
import contextlib
import fcntl
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
ARTIFACTS = ROOT / "tests/artifacts/voice-experiments"
INTERVIEWEE = ROOT.parent / "interviewee"
CORE = ("strong", "corrects", "hesitant", "flawed_intuition", "no_concurrency", "gradual_partial")
HELDOUT = "queue_worker_recovery"
PHASES = (
    "smoke",
    "isolation",
    "baseline",
    "target-baseline",
    "candidate",
    "target-candidate",
    "heldout-baseline",
    "heldout-candidate",
    "browser",
)
PERSISTENT_FAILURE = re.compile(
    r"invalid.?api.?key|api.?key.{0,30}(missing|invalid|not configured|required)|unauthori[sz]ed|"
    r"authentication.{0,20}(fail|error)|resource.exhausted|quota|insufficient.credit|"
    r"(?:status|http|error)[\s_:=]*(?:401|403|429)|RIN_TARGET_URL.{0,30}(missing|required)|"
    r"not configured|ModuleNotFoundError|ImportError|FileNotFoundError",
    re.I,
)


def digest(value):
    if not isinstance(value, bytes):
        value = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(value).hexdigest()


def atomic_json(path, value):
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w") as stream:
        os.chmod(temporary, 0o600)
        json.dump(value, stream, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)
    descriptor = os.open(path.parent, os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


class Ledger:
    def __init__(self, directory=ARTIFACTS):
        self.directory = Path(directory)
        self.path = self.directory / "manifest.json"
        self.state = None

    def __enter__(self):
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.directory, 0o700)
        self.lock = (self.directory / ".runner.lock").open("a")
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self.lock.close()
            raise RuntimeError("Another experiment runner holds the lock.") from None
        if self.path.exists():
            self.state = json.loads(self.path.read_text())
            if (
                self.state["launch_count"] != len(self.state["slots"])
                or self.state["cap"] not in (24, 30)
                or self.state["launch_count"] > self.state["cap"]
            ):
                self.lock.close()
                raise RuntimeError("Launch ledger is inconsistent; refusing to launch.")
        else:
            self.state = {"schema": 1, "launch_count": 0, "cap": 24, "slots": [], "plans": {}}
        # A crashed process is charged and never silently replayed on resume.
        for slot in self.state["slots"]:
            if slot["status"] == "running":
                slot["status"] = "interrupted"
                self.state["stop_reason"] = (
                    "Prior runner interrupted; inspect active processes before resuming."
                )
        self.save()
        return self

    def __exit__(self, *args):
        fcntl.flock(self.lock, fcntl.LOCK_UN)
        self.lock.close()

    def save(self):
        atomic_json(self.path, self.state)

    def extend(self, evidence):
        if not evidence or not evidence.is_file():
            raise RuntimeError("Extension requires evidence of root-approved repeatable results.")
        self.state.update(
            cap=30, extension={"confirmed_at": time.time(), "evidence_hash": digest(evidence.read_bytes())}
        )
        self.save()

    def reserve(self, alias, phase, persona, metadata):
        if self.state.get("stop_reason"):
            raise RuntimeError("Launches stopped; inspect private logs and use --resume-after-fix REASON.")
        if any(slot["alias"] == alias for slot in self.state["slots"]):
            raise RuntimeError("Alias already charged; use --rerun ALIAS explicitly.")
        if self.state["launch_count"] >= self.state["cap"]:
            raise RuntimeError("Persistent launch cap reached.")
        slot = {
            "alias": alias,
            "phase": phase,
            "persona": persona,
            "status": "running",
            "started_at": time.time(),
            **metadata,
        }
        self.state["slots"].append(slot)
        self.state["launch_count"] += 1
        self.save()  # Durable before starting anything that can incur provider usage.
        return slot


def frozen_plan(heldout=False):
    mechanism = (
        "Recover a queue worker that crashes after applying a job but before acknowledging it."
        if heldout
        else "Design checkout processing that prevents duplicate charges during retries and timeouts."
    )
    anchors = (
        (
            "mechanism",
            "Correctness under concurrency",
            "Explain a durable correctness mechanism.",
            "Relies on a read check or in-memory flag.",
            "Uses a durable unique operation key or transactional deduplication with concurrent workers.",
            "Explains atomicity boundaries and failure windows precisely.",
        ),
        (
            "recovery",
            "Partial failure recovery",
            "Recover an ambiguous external operation safely.",
            "Blindly repeats external effects or drops ambiguous work.",
            "Reconciles durable operation state with external results before retrying.",
            "Explains crash recovery, bounded retries and operational diagnosis.",
        ),
    )
    return {
        "role": "Synthetic queue reliability engineer" if heldout else "Synthetic payments engineer",
        "level": "Senior",
        "duration_seconds": 180,
        "language": "en",
        "context": "Synthetic validation only. " + mechanism,
        "competencies": [
            dict(zip(("id", "name", "expectation", "below", "meets", "exceeds"), row), weight=1)
            for row in anchors
        ],
        "questions": [{"id": "design", "text": mechanism, "verbatim": False, "expected_seconds": 120}],
        "qualifications": [],
        "difficulty": "Match the stated level",
        "tone": "Calm, direct and attentive",
        "follow_up_depth": 3,
        "guidance": "Judge demonstrated reasoning. Let corrections develop. Probe missing mechanisms without "
        "supplying them. Do not assume proficiency from confidence or speaking style.",
    }


def freeze(ledger, interviewee=INTERVIEWEE):
    destination = ledger.directory / "frozen"
    destination.mkdir(exist_ok=True, mode=0o700)
    current = ledger.state.get("frozen")
    if current:
        for name, expected in current["personas"].items():
            if digest((destination / f"{name}.md").read_bytes()) != expected:
                raise RuntimeError("Frozen persona changed; refusing comparison.")
        for name, expected in current["plans"].items():
            if digest(json.loads((destination / f"{name}.json").read_text())) != expected:
                raise RuntimeError("Frozen plan changed; refusing comparison.")
        if (
            current.get("catalog_hash")
            and digest((destination / "catalog.json").read_bytes()) != current["catalog_hash"]
        ):
            raise RuntimeError("Frozen catalog changed; refusing comparison.")
        return current
    sources = {name: interviewee / "personas" / f"{name}.md" for name in (*CORE, HELDOUT)}
    missing = [name for name, path in sources.items() if not path.is_file()]
    if missing:
        raise RuntimeError("Missing persona files: " + ", ".join(missing))
    personas = {}
    for name, source in sources.items():
        content = source.read_bytes()
        target = destination / f"{name}.md"
        target.write_bytes(content)
        os.chmod(target, 0o600)
        personas[name] = digest(content)
    catalog = interviewee / "personas/catalog.json"
    if catalog.exists():
        atomic_json(destination / "catalog.json", json.loads(catalog.read_text()))
    plans = {name: frozen_plan(name == "heldout") for name in ("main", "heldout")}
    for name, plan in plans.items():
        atomic_json(destination / f"{name}.json", plan)
    value = {"personas": personas, "plans": {name: digest(plan) for name, plan in plans.items()}}
    if catalog.exists():
        value["catalog_hash"] = digest((destination / "catalog.json").read_bytes())
    ledger.state["frozen"] = value
    ledger.save()
    return value


def source_hashes(root=ROOT, interviewee=INTERVIEWEE):
    paths = sorted((root / "backend").glob("*.py"))
    external = sorted((interviewee / "interviewee").rglob("*.py"))

    def tree_hash(files, base):
        return digest({str(path.relative_to(base)): digest(path.read_bytes()) for path in files})

    revision = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True)
    # Only model names are selected; keys and cookies never enter the manifest.
    from dotenv import dotenv_values

    names = {
        "GROQ_MODEL": "openai/gpt-oss-120b",
        "GEMINI_MODEL": "gemini-3.5-flash-lite",
        "GEMINI_LIVE_MODEL": "gemini-4-live",
        "GNANI_VOICE": "Shivani",
    }
    configs = {**dotenv_values(root / ".env"), **dotenv_values(interviewee / ".env"), **os.environ}
    return {
        "git_revision": revision.stdout.strip(),
        "policy_hash": tree_hash(paths, root),
        "interviewee_code_hash": tree_hash(external, interviewee),
        "runner_hash": digest(Path(__file__).read_bytes()),
        "models": {key: configs.get(key) or default for key, default in names.items()},
    }


class Recruiter:
    def __init__(self, client, origin):
        self.client, self.origin = client, origin

    async def request(self, method, path, **kwargs):
        headers = {"Origin": self.origin}
        token = self.client.cookies.get("hirerin_csrf")
        if token:
            headers["x-csrf-token"] = token
        response = await self.client.request(method, path, headers=headers, **kwargs)
        response.raise_for_status()
        return response.json()

    async def login(self):
        health = await self.request("GET", "/api/health")
        if not health.get("voice_configured") or not health.get("local_development_login"):
            raise RuntimeError("Voice providers or local development login are not configured.")
        await self.request("POST", "/api/auth/development")

    async def plan(self, ledger, name):
        record = ledger.state["plans"].get(name)
        if record and record.get("url"):
            info = await self.request("GET", f"/api/interviews/{record['id']}")
            versions = info.get("versions", [])
            if (
                not info.get("is_open")
                or info.get("draft") != record["plan"]
                or not versions
                or versions[0]["id"] != record["version_id"]
            ):
                raise RuntimeError("Owned synthetic plan changed or closed; refusing comparison.")
            return record["url"]
        plan = json.loads((ledger.directory / "frozen" / f"{name}.json").read_text())
        if not record:
            created = await self.request("POST", "/api/interviews", json=plan)
            record = {"id": created["id"], "plan": plan}
            ledger.state["plans"][name] = record
            ledger.save()
        published = await self.request("POST", f"/api/interviews/{record['id']}/publish", json={})
        record.update({"url": published["url"], "version_id": published["version_id"]})
        ledger.save()
        return record["url"]

    async def assessment(self, attempt_id, path, timeout=120):
        deadline, delay = asyncio.get_running_loop().time() + timeout, 1
        while True:
            value = await self.request("GET", f"/api/attempts/{attempt_id}")
            atomic_json(path, value)
            if value.get("report") or value.get("status") in ("report_failed", "completed", "deleting"):
                return value
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                return value
            await asyncio.sleep(min(delay, remaining))
            delay = min(delay * 2, 15)


def parse_events(directory):
    events = []
    for path in directory.rglob("events.jsonl"):
        for line in path.read_text().splitlines():
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                continue  # A terminated writer can leave a partial final line.
    connected = [event for event in events if event.get("event") == "rin_connected"]
    started = [event for event in events if event.get("event") == "run_started"]
    return (
        connected[-1].get("attempt_id") if connected else None,
        started[-1].get("model") if started else None,
    )


async def bounded_process(command, cwd, env, directory, timeout=240, grace=5):
    # Files avoid unbounded in-memory pipes and stay private under the run directory.
    with (directory / "stdout.log").open("wb") as stdout, (directory / "stderr.log").open("wb") as stderr:
        process = await asyncio.create_subprocess_exec(
            *command,
            cwd=cwd,
            env=env,
            stdout=stdout,
            stderr=stderr,
            start_new_session=True,
        )
        timed_out = False
        try:
            await asyncio.wait_for(process.wait(), timeout)
        except (TimeoutError, asyncio.CancelledError) as exc:
            timed_out = True
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGTERM)
            try:
                await asyncio.wait_for(process.wait(), grace)
            except TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                await asyncio.wait_for(process.wait(), grace)
            if isinstance(exc, asyncio.CancelledError):
                raise
    return process.returncode, timed_out


class Runner:
    def __init__(self, ledger, recruiter, metadata, interviewee=INTERVIEWEE, process=bounded_process):
        self.ledger, self.recruiter, self.metadata = ledger, recruiter, metadata
        self.interviewee, self.process = interviewee, process

    async def launch(self, alias, phase, persona, target, *, plan_name=None, seconds=240):
        slot = self.ledger.reserve(alias, phase, persona, self.metadata)
        directory = self.ledger.directory / alias
        directory.mkdir(mode=0o700)
        frozen = self.ledger.state["frozen"]
        plan_name = plan_name or ("heldout" if persona == HELDOUT else "main")
        slot.update(
            {
                "persona_hash": frozen["personas"].get(persona),
                "candidate_prompt_hash": digest(
                    (self.ledger.directory / "frozen" / f"{persona}.md").read_text().strip().encode()
                ),
                "catalog_hash": frozen.get("catalog_hash"),
                "plan_hash": frozen["plans"][plan_name],
            }
        )
        self.ledger.save()
        env = {
            **os.environ,
            "HIRERIN_LIVE": "1",
            "RIN_TARGET_URL": target,
            "RIN_DISPLAY_NAME": "Synthetic " + alias,
        }
        if phase == "browser":
            command, cwd = [sys.executable, "-m", "tests.live_interview"], ROOT
            slot["comparison"] = "browser parity only; script owns a separate synthetic plan"
        else:
            command = [
                str(self.interviewee / ".venv/bin/python"),
                "-m",
                "interviewee",
                "run",
                "--live",
                "--persona",
                str(self.ledger.directory / "frozen" / f"{persona}.md"),
                "--seconds",
                str(seconds),
                "--max-turns",
                "0",
                "--save-audio",
                "--out-dir",
                str(directory),
                "--attempt",
                alias,
            ]
            cwd = self.interviewee
        try:
            code, timed_out = await self.process(command, cwd, env, directory)
            slot.update(exit_code=code, timed_out=timed_out, status="timeout" if timed_out else "finished")
            logs = "\n".join(path.read_text(errors="replace") for path in directory.glob("*.log"))
            for path in directory.rglob("events.jsonl"):
                for line in path.read_text(errors="replace").splitlines():
                    try:
                        event = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if event.get("event") in ("failure", "error", "unavailable") or (
                        event.get("event") == "rin_event"
                        and event.get("event_type") in ("error", "unavailable")
                    ):
                        logs += "\n" + line
            if PERSISTENT_FAILURE.search(logs):
                self.ledger.state["stop_reason"] = (
                    "Persistent auth/config/quota failure; inspect private logs."
                )
            attempt_id, model = parse_events(directory)
            slot.update(attempt_id=attempt_id, interviewee_model=model)
            summary_path = directory / "summary.json"
            quality_ok = False
            if summary_path.exists():
                harness = json.loads(summary_path.read_text())
                counts = harness.get("counts", {})
                audio = harness.get("audio_ms", {})
                slot["harness_counts"] = counts
                slot["exercised"] = harness.get("exercised", {})
                slot["audio_ms"] = audio
                quality_ok = (
                    not harness.get("failures")
                    and not any(counts.get("dropped_frames", {}).values())
                    and not counts.get("malformed_inputs", 0)
                    and audio.get("candidate_sent", 0) > 0
                    and audio.get("rin_played", 0) > 0
                )
            if phase == "browser":
                # Existing browser script uses a fixed private output folder. Copy its results per slot.
                source = ROOT / "tests/artifacts/live-interview/results.json"
                if source.exists() and source.stat().st_mtime >= slot["started_at"]:
                    atomic_json(directory / "browser-results.json", json.loads(source.read_text()))
                slot["valid"] = code == 0 and not timed_out
            elif attempt_id:
                report = await self.recruiter.assessment(attempt_id, directory / "assessment.json")
                slot["assessment_status"] = report.get("status")
                slot["valid"] = code == 0 and not timed_out and bool(report.get("report")) and quality_ok
                slot["candidate_turns"] = sum(
                    t.get("speaker") == "candidate" for t in report.get("turns", [])
                )
                slot["valid"] = slot["valid"] and slot["candidate_turns"] > 0
            else:
                slot["valid"] = False
        except Exception as exc:
            slot.update(status="failed", error_type=type(exc).__name__, valid=False)
            if isinstance(exc, (httpx.HTTPStatusError, FileNotFoundError)):
                self.ledger.state["stop_reason"] = "HTTP/auth/config failure; inspect private run artifacts."
            # Exception details may contain URLs or credentials; keep only type in public summaries.
            (directory / "runner-error.log").write_text(type(exc).__name__)
        finally:
            if not slot.get("valid"):
                self.ledger.state.setdefault(
                    "stop_reason",
                    "Invalid run or missing candidate evidence; inspect artifacts before continuing.",
                )
            slot["ended_at"] = time.time()
            self.ledger.save()
        return slot

    async def phase(self, phase, personas, targets, rerun=None, concurrency=1):
        if concurrency not in (1, 2):
            raise RuntimeError("Concurrency must be one or two.")
        existing = {slot["alias"]: slot for slot in self.ledger.state["slots"]}
        if rerun:
            original = existing.get(rerun)
            if not original or original["phase"] != phase:
                raise RuntimeError("--rerun must name an existing alias from this phase.")
            persona = original["persona"]
            number = 1
            while f"{rerun}-rerun-{number}" in existing:
                number += 1
            pending = [(f"{rerun}-rerun-{number}", persona)]
        else:
            pending = [
                (f"{phase}-{persona}", persona)
                for persona in personas
                if f"{phase}-{persona}" not in existing
            ]
        running, results = set(), []
        while pending or running:
            while pending and len(running) < concurrency and not self.ledger.state.get("stop_reason"):
                if self.ledger.state["launch_count"] + len(running) >= self.ledger.state["cap"]:
                    # launch() reserves before its first await; pending tasks may not have started yet.
                    break
                alias, persona = pending.pop(0)
                task = asyncio.create_task(
                    self.launch(alias, phase, persona, targets["heldout" if persona == HELDOUT else "main"])
                )
                running.add(task)
                await asyncio.sleep(0)
            if not running:
                break
            done, running = await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
            results.extend(task.result() for task in done)
        return {
            "phase": phase,
            "launched": len(results),
            "valid": sum(bool(s.get("valid")) for s in results),
            "remaining": len(pending),
            "total_launches": self.ledger.state["launch_count"],
            "cap": self.ledger.state["cap"],
            "stopped": bool(self.ledger.state.get("stop_reason")),
        }


def personas_for(phase, selected):
    if phase in ("target-baseline", "target-candidate"):
        if selected not in CORE:
            raise RuntimeError("Target phases require --persona from the frozen core six.")
        return [selected]
    if phase.startswith("heldout"):
        return [HELDOUT]
    if phase in ("baseline", "candidate"):
        return list(CORE)
    return ["strong", "corrects"] if phase == "isolation" else ["strong"]


async def main_async(args):
    personas = personas_for(args.phase, args.persona)
    with Ledger() as ledger:
        freeze(ledger)
        if os.getenv("HIRERIN_LIVE") != "1":
            print(
                json.dumps(
                    {
                        "dry_preflight": True,
                        "phase": args.phase,
                        "personas": personas,
                        "total_launches": ledger.state["launch_count"],
                        "cap": ledger.state["cap"],
                        "frozen": True,
                        "live_requires": "HIRERIN_LIVE=1",
                    }
                )
            )
            return
        if args.confirm_extension:
            ledger.extend(args.improvement_evidence)
        if args.resume_after_fix:
            ledger.state.setdefault("stop_resolutions", []).append(
                {
                    "at": time.time(),
                    "reason": args.resume_after_fix,
                    "prior": ledger.state.pop("stop_reason", None),
                }
            )
            ledger.save()
        if ledger.state.get("stop_reason"):
            raise RuntimeError("Launches stopped; inspect private logs before --resume-after-fix REASON.")
        origin = args.origin.rstrip("/")
        if origin not in ("http://localhost:3000", "http://127.0.0.1:3000"):
            raise RuntimeError("Runner is restricted to the authorized local development origin.")
        async with httpx.AsyncClient(base_url=origin, timeout=15) as client:
            recruiter = Recruiter(client, origin)
            await recruiter.login()
            targets = {name: await recruiter.plan(ledger, name) for name in ("main", "heldout")}
            runner = Runner(ledger, recruiter, source_hashes())
            concurrency = args.concurrency or (2 if args.phase == "isolation" else 1)
            summary = await runner.phase(args.phase, personas, targets, args.rerun, concurrency)
            print(json.dumps(summary))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--phase", choices=PHASES, default="smoke")
    parser.add_argument("--persona", choices=CORE)
    parser.add_argument("--rerun", metavar="ALIAS")
    parser.add_argument(
        "--concurrency", type=int, choices=(1, 2), help="Default one; isolation defaults two."
    )
    parser.add_argument("--origin", default="http://localhost:3000")
    parser.add_argument("--confirm-extension", action="store_true")
    parser.add_argument("--improvement-evidence", type=Path)
    parser.add_argument("--resume-after-fix", metavar="REASON")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        asyncio.run(main_async(args))
    except (RuntimeError, httpx.HTTPError) as exc:
        explanation = (
            str(exc) if isinstance(exc, RuntimeError) else "Inspect private manifest and configuration."
        )
        print(
            f"Runner stopped: {explanation}",
            file=sys.stderr,
        )
        raise SystemExit(2) from None


if __name__ == "__main__":
    main()
