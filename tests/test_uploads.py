import asyncio
import time

import pytest
from conftest import csrf, login

from backend.uploads import extract_upload


async def test_isolated_text_parser_and_invalid_content():
    slots = asyncio.Semaphore(1)
    assert (
        await extract_upload("role.txt", b"Synthetic engineer job: build reliable APIs.", slots)
        == "Synthetic engineer job: build reliable APIs."
    )
    with pytest.raises(ValueError, match="Paste"):
        await extract_upload("role.pdf", b"%PDF-broken", slots)
    assert slots._value == 1


async def test_parser_cancellation_kills_child_and_releases_slot(monkeypatch):
    entered = asyncio.Event()

    class Process:
        returncode = None
        killed = False

        async def communicate(self, data):
            entered.set()
            await asyncio.Event().wait()

        def kill(self):
            self.killed = True
            self.returncode = -9

        async def wait(self):
            assert self.killed

    process = Process()

    async def spawn(*args, **kwargs):
        assert set(kwargs["env"]) == {"PATH", "LANG"}
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    slots = asyncio.Semaphore(1)
    task = asyncio.create_task(extract_upload("role.txt", b"Job content", slots))
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert process.killed and slots._value == 1


async def test_parser_wall_timeout_kills_real_hung_child(monkeypatch):
    monkeypatch.setattr("backend.uploads.WORKER", "import time; time.sleep(30)")
    start = time.monotonic()
    with pytest.raises(ValueError, match="limits"):
        await extract_upload("role.txt", b"Job content", asyncio.Semaphore(1))
    assert time.monotonic() - start < 9


def test_upload_is_authenticated_bounded_and_does_not_call_models_or_store_document(client, monkeypatch):
    async def model(*args, **kwargs):
        raise AssertionError("Parsing must precede inference")

    monkeypatch.setattr(client.app.state.models, "structured", model)
    path = "/api/setup/jd?filename=synthetic.txt"
    assert client.post(path, content=b"Synthetic job").status_code in (401, 403)
    login(client)
    response = client.post(
        path, content=b"Synthetic job requires reliable API debugging.", headers=csrf(client)
    )
    assert response.status_code == 200 and response.json()["text"].startswith("Synthetic job")
    assert client.get("/api/interviews").json() == []
    assert client.post(path, content=b"x" * (2 * 1024 * 1024 + 1), headers=csrf(client)).status_code == 413
    assert (
        client.post(
            "/api/setup/jd?filename=job.docx", content=b"wrong content", headers=csrf(client)
        ).status_code
        == 422
    )
