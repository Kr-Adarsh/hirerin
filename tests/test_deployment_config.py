from dataclasses import replace

import pytest
from fastapi import Depends
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from backend.app import create_app
from backend.config import Settings
from backend.security import csrf_check


def settings(**values):
    base = Settings(
        database_url="postgresql://synthetic:unused@db/synthetic",
        jwt_secret="synthetic-deployment-secret-with-at-least-32-characters",
        public_origin="https://interviews.example.test",
        cookie_secure=True,
        trusted_origins=(),
        local_login=False,
    )
    return replace(base, **values)


@pytest.mark.parametrize(
    "origin",
    [
        "*",
        "https://*.example.test",
        "https://example.test/path",
        "https://user@example.test",
        "https://example.test?x=1",
        "https://example.test#fragment",
        "https://example.test:bad",
        "ftp://example.test",
        "https://example.test bad",
    ],
)
def test_invalid_deployment_origins_fail_startup(origin):
    with pytest.raises(RuntimeError, match="exact HTTP"):
        replace(settings(), public_origin=origin).validate()


def test_https_cannot_trust_http_and_wildcards():
    for origin in ["http://other.example.test", "*"]:
        with pytest.raises(RuntimeError):
            settings(trusted_origins=(origin,)).validate()


def test_configured_origins_share_cors_and_csrf_policy():
    configured = settings(trusted_origins=("https://review.example.test",))
    configured.validate()
    app = create_app(configured, run_workers=False)
    app.state.settings = configured

    @app.patch("/api/probe", dependencies=[Depends(csrf_check)])
    def probe():
        return {"ok": True}

    # No lifespan/DB/providers are needed to exercise middleware and request guards.
    client = TestClient(app)
    client.cookies.set("hirerin_csrf", "synthetic-token")
    for origin in configured.allowed_origins:
        preflight = client.options(
            "/api/probe",
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "PATCH",
                "Access-Control-Request-Headers": "Content-Type,X-CSRF-Token,If-Match",
            },
        )
        assert preflight.status_code == 200
        assert preflight.headers["access-control-allow-origin"] == origin
        assert preflight.headers["access-control-allow-credentials"] == "true"
        assert (
            client.patch(
                "/api/probe", headers={"origin": origin, "x-csrf-token": "synthetic-token"}
            ).status_code
            == 200
        )
        assert client.patch("/api/probe", headers={"origin": origin}).status_code == 403
    evil = "https://untrusted.example.test"
    denied = client.options("/api/probe", headers={"Origin": evil, "Access-Control-Request-Method": "PATCH"})
    assert denied.status_code == 400
    assert "access-control-allow-origin" not in denied.headers
    assert (
        client.patch("/api/probe", headers={"origin": evil, "x-csrf-token": "synthetic-token"}).status_code
        == 403
    )
    for origin in [evil, "null", ""]:
        with pytest.raises(WebSocketDisconnect) as error:
            with client.websocket_connect("/api/candidate/synthetic/voice", headers={"origin": origin}):
                pytest.fail("Untrusted WebSocket origin was accepted.")
        assert error.value.code == 1008
