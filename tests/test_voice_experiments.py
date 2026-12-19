import asyncio
import json
import os
import sys
import time
from argparse import Namespace

import httpx
import pytest

from tests import voice_experiments
from tests.voice_experiments import (
    CORE,
    HELDOUT,
    Ledger,
    Recruiter,
    Runner,
    bounded_process,
    freeze,
    parse_events,
)


def prepare(tmp_path):
    external = tmp_path / "external"
    (external / "personas").mkdir(parents=True)
    for name in (*CORE, HELDOUT):
        (external / "personas" / f"{name}.md").write_text("Frozen synthetic " + name)
    return external


def test_budget_is_durable_and_failed_slots_are_never_replayed(tmp_path):
    directory = tmp_path / "runs"
    with Ledger(directory) as ledger:
        for number in range(24):
            slot = ledger.reserve(f"run-{number}", "smoke", "strong", {})
            slot["status"] = "failed"
            ledger.save()
        with pytest.raises(RuntimeError, match="cap"):
            ledger.reserve("overflow", "smoke", "strong", {})
    with Ledger(directory) as resumed:
        assert resumed.state["launch_count"] == 24
        assert len(resumed.state["slots"]) == 24
        with pytest.raises(RuntimeError, match="already charged"):
            resumed.reserve("run-0", "smoke", "strong", {})


def test_crash_marks_slot_and_lock_rejects_overlap(tmp_path):
    with Ledger(tmp_path) as ledger:
        ledger.reserve("crash", "smoke", "strong", {})
        with pytest.raises(RuntimeError, match="lock"):
            with Ledger(tmp_path):
                pass
    with Ledger(tmp_path) as resumed:
        assert resumed.state["slots"][0]["status"] == "interrupted"
        assert resumed.state["launch_count"] == 1
        with pytest.raises(RuntimeError, match="stopped"):
            resumed.reserve("new", "smoke", "strong", {})


def test_extension_requires_explicit_evidence_and_persists(tmp_path):
    with Ledger(tmp_path / "runs") as ledger:
        with pytest.raises(RuntimeError, match="evidence"):
            ledger.extend(None)
        assert ledger.state["cap"] == 24
        evidence = tmp_path / "approved-results.json"
        evidence.write_text('{"approved_repeatable_improvement":true}')
        ledger.extend(evidence)
    with Ledger(tmp_path / "runs") as ledger:
        assert ledger.state["cap"] == 30
        assert ledger.state["extension"]["evidence_hash"]


def test_freeze_uses_original_profiles_and_detects_corruption(tmp_path):
    external = prepare(tmp_path)
    with Ledger(tmp_path / "runs") as ledger:
        original = freeze(ledger, external)
        (external / "personas/strong.md").write_text("Changed external profile")
        assert freeze(ledger, external) == original
        (ledger.directory / "frozen/strong.md").write_text("Changed frozen profile")
        with pytest.raises(RuntimeError, match="persona changed"):
            freeze(ledger, external)


class FakeRecruiter:
    async def assessment(self, attempt_id, path):
        assert attempt_id.startswith("fake-")
        return {
            "status": "completed",
            "report": {"summary": "Synthetic"},
            "turns": [{"speaker": "candidate"}],
        }


def fake_events(directory):
    (directory / "events.jsonl").write_text(
        json.dumps({"event": "rin_connected", "attempt_id": "fake-" + directory.name}) + "\n"
    )
    (directory / "summary.json").write_text(
        json.dumps(
            {
                "counts": {"dropped_frames": {"candidate_outbound": 0}},
                "audio_ms": {"candidate_sent": 1000, "rin_played": 1000},
                "failures": [],
            }
        )
    )


async def test_explicit_campaign_plan_and_duration_keep_original_ledger(tmp_path):
    external = prepare(tmp_path / "source")

    async def process(command, cwd, env, directory):
        assert command[command.index("--seconds") + 1] == "210"
        fake_events(directory)
        return 0, False

    with Ledger(tmp_path / "runs") as ledger:
        freeze(ledger, external)
        original = dict(ledger.state["frozen"]["plans"])
        ledger.state["frozen"]["plans"]["numeric"] = "frozen-v2-digest"
        runner = Runner(ledger, FakeRecruiter(), {}, interviewee=external, process=process)
        slot = await runner.launch(
            "numeric-strong", "submission", "strong", "http://local/i/test", plan_name="numeric", seconds=210
        )
        assert slot["valid"] and slot["plan_hash"] == "frozen-v2-digest"
        assert ledger.state["launch_count"] == 1
        assert all(ledger.state["frozen"]["plans"][k] == v for k, v in original.items())


async def test_campaign_candidate_process_does_not_inherit_api_credentials(monkeypatch, tmp_path):
    from tests import submission_validation

    async def process(command, cwd, env, directory):
        assert env == {"PATH": "/usr/bin", "RIN_TARGET_URL": "http://local/i/synthetic"}
        return 0, False

    monkeypatch.setattr(submission_validation, "bounded_process", process)
    assert await submission_validation.trusted_process(
        ["candidate"],
        tmp_path,
        {
            "PATH": "/usr/bin",
            "RIN_TARGET_URL": "http://local/i/synthetic",
            "GROQ_API_KEY": "secret",
            "JWT_SECRET": "secret",
        },
        tmp_path,
    ) == (0, False)


@pytest.mark.asyncio
async def test_concurrency_two_resume_and_explicit_rerun(tmp_path):
    external = prepare(tmp_path)
    active = maximum = starts = 0

    async def fake_process(command, cwd, env, directory):
        nonlocal active, maximum, starts
        starts += 1
        active += 1
        maximum = max(maximum, active)
        fake_events(directory)
        await asyncio.sleep(0.01)
        active -= 1
        return 0, False

    with Ledger(tmp_path / "runs") as ledger:
        freeze(ledger, external)
        runner = Runner(ledger, FakeRecruiter(), {}, external, fake_process)
        targets = {"main": "http://fixture/i/main", "heldout": "http://fixture/i/heldout"}
        first = await runner.phase("baseline", CORE, targets, concurrency=2)
        assert first["launched"] == first["valid"] == 6
        assert maximum == 2
        second = await runner.phase("baseline", CORE, targets)
        assert second["launched"] == 0
        third = await runner.phase("baseline", CORE, targets, "baseline-strong")
        assert third["launched"] == 1
        assert starts == ledger.state["launch_count"] == 7
        assert ledger.state["slots"][-1]["alias"] == "baseline-strong-rerun-1"


@pytest.mark.asyncio
async def test_persistent_failure_stops_new_launches(tmp_path):
    external = prepare(tmp_path)

    async def quota(command, cwd, env, directory):
        (directory / "stderr.log").write_text("HTTP 429 quota exhausted")
        return 1, False

    with Ledger(tmp_path / "runs") as ledger:
        freeze(ledger, external)
        runner = Runner(ledger, FakeRecruiter(), {}, external, quota)
        result = await runner.phase("baseline", CORE, {"main": "unused", "heldout": "unused"})
        assert result["launched"] == 1
        assert result["remaining"] == 5
        assert result["stopped"]
        assert not ledger.state["slots"][0]["valid"]


@pytest.mark.asyncio
async def test_phase_never_overshoots_last_budget_slot(tmp_path):
    external = prepare(tmp_path)

    async def success(command, cwd, env, directory):
        fake_events(directory)
        await asyncio.sleep(0.001)
        return 0, False

    with Ledger(tmp_path / "runs") as ledger:
        freeze(ledger, external)
        for number in range(23):
            ledger.reserve(f"old-{number}", "smoke", "strong", {})["status"] = "finished"
        ledger.save()
        runner = Runner(ledger, FakeRecruiter(), {}, external, success)
        result = await runner.phase("baseline", CORE, {"main": "unused"}, concurrency=2)
        assert result["launched"] == 1
        assert result["remaining"] == 5
        assert result["total_launches"] == 24


@pytest.mark.asyncio
async def test_spawn_failure_charges_and_stops(tmp_path):
    external = prepare(tmp_path)

    async def missing(*args):
        raise FileNotFoundError("fixture executable")

    with Ledger(tmp_path / "runs") as ledger:
        freeze(ledger, external)
        runner = Runner(ledger, FakeRecruiter(), {}, external, missing)
        result = await runner.phase("smoke", ["strong"], {"main": "unused"})
        assert result["total_launches"] == 1
        assert result["stopped"]
        assert ledger.state["slots"][0]["error_type"] == "FileNotFoundError"


@pytest.mark.asyncio
async def test_zero_candidate_turns_stop_remaining_batch(tmp_path):
    external = prepare(tmp_path)

    class EmptyRecruiter:
        async def assessment(self, attempt_id, path):
            return {"status": "completed", "report": {"summary": "No evidence"}, "turns": []}

    async def success(command, cwd, env, directory):
        fake_events(directory)
        return 0, False

    with Ledger(tmp_path / "runs") as ledger:
        freeze(ledger, external)
        runner = Runner(ledger, EmptyRecruiter(), {}, external, success)
        result = await runner.phase("baseline", CORE, {"main": "unused"})
        assert result["launched"] == 1
        assert result["valid"] == 0
        assert result["remaining"] == 5
        assert result["stopped"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "event,stopped",
    [
        ({"event": "transcript", "text": "I would monitor the worker quota."}, False),
        ({"event": "failure", "message": "Provider quota exhausted"}, True),
        ({"event": "rin_event", "event_type": "unavailable", "message": "Provider quota exhausted"}, True),
    ],
)
async def test_quota_in_normal_transcript_does_not_halt(tmp_path, event, stopped):
    external = prepare(tmp_path)

    async def success(command, cwd, env, directory):
        fake_events(directory)
        with (directory / "events.jsonl").open("a") as stream:
            stream.write(json.dumps(event) + "\n")
        return 0, False

    with Ledger(tmp_path / "runs") as ledger:
        freeze(ledger, external)
        runner = Runner(ledger, FakeRecruiter(), {}, external, success)
        result = await runner.phase("smoke", ["strong"], {"main": "unused"})
        assert result["valid"] == 1
        assert result["stopped"] is stopped


@pytest.mark.asyncio
async def test_timeout_kills_process_group_and_grace_is_bounded(tmp_path):
    started = time.monotonic()
    command = [
        sys.executable,
        "-c",
        "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        "print('started', flush=True); time.sleep(30)",
    ]
    code, timed_out = await bounded_process(
        command, tmp_path, os.environ.copy(), tmp_path, timeout=0.2, grace=0.1
    )
    assert timed_out
    assert code == -9
    assert time.monotonic() - started < 2
    assert "started" in (tmp_path / "stdout.log").read_text()


@pytest.mark.asyncio
async def test_assessment_polling_and_csrf_no_provider_calls(tmp_path):
    polls = []

    def respond(request):
        if request.url.path == "/api/health":
            return httpx.Response(
                200,
                json={"voice_configured": True, "local_development_login": True},
                headers={"set-cookie": "hirerin_csrf=synthetic; Path=/"},
            )
        if request.url.path == "/api/auth/development":
            assert request.headers["origin"] == "http://localhost:3000"
            assert request.headers["x-csrf-token"] == "synthetic"
            return httpx.Response(200, json={"ok": True})
        polls.append(request.url.path)
        return httpx.Response(200, json={"status": "completed", "report": {"summary": "Synthetic"}})

    async with httpx.AsyncClient(
        base_url="http://localhost:3000", transport=httpx.MockTransport(respond)
    ) as client:
        recruiter = Recruiter(client, "http://localhost:3000")
        await recruiter.login()
        result = await recruiter.assessment("fake", tmp_path / "assessment.json")
    assert result["status"] == "completed"
    assert polls == ["/api/attempts/fake"]
    assert json.loads((tmp_path / "assessment.json").read_text())["report"]


@pytest.mark.asyncio
async def test_assessment_uses_increasing_delays(tmp_path, monkeypatch):
    delays = []
    count = 0

    async def sleep(delay):
        delays.append(delay)

    def respond(request):
        nonlocal count
        count += 1
        return httpx.Response(
            200,
            json={"status": "processing"}
            if count < 4
            else {"status": "completed", "report": {"synthetic": True}},
        )

    monkeypatch.setattr(voice_experiments.asyncio, "sleep", sleep)
    async with httpx.AsyncClient(base_url="http://fixture", transport=httpx.MockTransport(respond)) as client:
        await Recruiter(client, "http://fixture").assessment("fake", tmp_path / "assessment.json")
    assert delays == [1, 2, 4]


@pytest.mark.asyncio
async def test_dry_preflight_never_constructs_http_client(tmp_path, monkeypatch, capsys):
    external = prepare(tmp_path)
    original_freeze = freeze
    monkeypatch.delenv("HIRERIN_LIVE", raising=False)
    monkeypatch.setattr(voice_experiments, "Ledger", lambda: Ledger(tmp_path / "runs"))
    monkeypatch.setattr(voice_experiments, "freeze", lambda ledger: original_freeze(ledger, external))

    def forbidden(*args, **kwargs):
        raise AssertionError("Dry preflight must not construct an HTTP client")

    monkeypatch.setattr(voice_experiments.httpx, "AsyncClient", forbidden)
    await voice_experiments.main_async(Namespace(phase="smoke", persona=None))
    result = json.loads(capsys.readouterr().out)
    assert result["dry_preflight"]
    assert result["total_launches"] == 0


def test_event_parser_uses_connected_attempt_and_tolerates_truncated_tail(tmp_path):
    (tmp_path / "events.jsonl").write_text(
        '{"event":"run_started","model":"fixture-model"}\n'
        '{"event":"rin_connected","attempt_id":"synthetic"}\n{"partial"'
    )
    assert parse_events(tmp_path) == ("synthetic", "fixture-model")
