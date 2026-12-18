"""Small one-versus-five benchmark with simulated providers, never live capacity."""

import json
import resource
import statistics
import time
from contextlib import ExitStack
from pathlib import Path


def summarize(values):
    ordered = sorted(values)
    return {
        "samples": len(values),
        "median_ms": round(statistics.median(values), 2),
        "p95_ms": round(ordered[min(len(ordered) - 1, int((len(ordered) - 1) * 0.95))], 2)
        if len(ordered) >= 20
        else None,
    }


# Keep benchmark logic in pytest so it shares the isolated database and fixtures.
def test_simulated_one_vs_five(client):
    from conftest import answer, consent, heard, published
    from test_reliability import socket

    from backend.app import cookie_name
    from backend.models import identifier

    _, share = published(client)
    output = []
    for count in (1, 5):
        identities = []
        for _ in range(count):
            client.cookies.delete(cookie_name(share))
            attempt = consent(client, share)
            identities.append((attempt["id"], client.cookies.get(cookie_name(share))))
        elapsed = []
        cpu = time.process_time()
        started = time.monotonic()
        with ExitStack() as stack:
            sessions = [stack.enter_context(socket(client, share, cookie)) for _, cookie in identities]
            for ws in sessions:
                heard(ws)
            for round_index in range(10):
                starts = []
                for index, ws in enumerate(sessions):
                    starts.append(time.monotonic())
                    answer(ws, f"SESSION-{index}: a unique database key. Round {round_index}.", identifier())
                for index, ws in enumerate(sessions):
                    heard(ws)
                    elapsed.append((time.monotonic() - starts[index]) * 1000)
            for ws in sessions:
                ws.send_json({"type": "end"})
            for ws in sessions:
                while ws.receive_json()["type"] != "completed":
                    pass
        output.append(
            {
                "sessions": count,
                "reply_completion": summarize(elapsed),
                "elapsed_seconds": round(time.monotonic() - started, 3),
                "process_cpu_seconds": round(time.process_time() - cpu, 3),
                "process_peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                "speech": "simulated",
                "model": "simulated",
                "browser_audio": False,
            }
        )
    path = Path("tests/artifacts/benchmark.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"type": "offline-simulated-provider-benchmark", "results": output}, indent=2))
    print(json.dumps(output, indent=2))
