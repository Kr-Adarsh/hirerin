import asyncio
import contextlib
import hashlib
import logging
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

import jwt
from authlib.integrations.httpx_client import AsyncOAuth2Client
from fastapi import Depends, FastAPI, HTTPException, Query, Request, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field, ValidationError
from starlette.websockets import WebSocketDisconnect

from backend.config import Settings
from backend.controller import make_controller
from backend.db import Conflict, Store, digest, now
from backend.evaluation import EvaluationWorker
from backend.models import Consent, Decision, Plan, SetupRequest, identifier
from backend.providers import Models, ProviderError
from backend.recognition import SpeechRecovery
from backend.scoring import AssessmentLabel, assessment_label
from backend.security import CSRF_COOKIE, SESSION_COOKIE, csrf_check, current_recruiter, sign_in
from backend.seed import example_plan
from backend.session import VoiceSession
from backend.setup import suggest_setup
from backend.uploads import extract_upload
from backend.voice import SpeechOutput

log = logging.getLogger(__name__)
CONSENT_VERSION = "2026-12-v2"
# Computed when the process imports code, not on a health request after files change.
RUNTIME_REVISION = hashlib.sha256(
    b"".join(p.name.encode() + p.read_bytes() for p in sorted(Path(__file__).parent.glob("*.py")))
).hexdigest()[:16]


class ProfileUpdate(BaseModel):
    name: str = Field(min_length=1, max_length=120)


class Publish(BaseModel):
    acknowledge_time_warning: bool = False
    revision: int = Field(default=0, ge=0)


def cookie_name(share):
    return "hirerin_resume_" + digest(share)[:16]


def candidate_view(attempt):
    plan = Plan.model_validate(attempt["plan"])
    result = {
        "id": attempt["id"],
        "status": attempt["status"],
        "role": plan.role,
        "duration_seconds": plan.duration_seconds,
        "deadline": attempt["deadline"],
        "server_time": now(),
        "consent_version": CONSENT_VERSION,
        "expires_at": attempt["expires_at"],
        "finish_reason": attempt["finish_reason"],
    }
    return result


def create_app(settings=None, model_factory=Models, speech_factory=SpeechOutput, run_workers=True):
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app):
        settings.validate()
        store = Store(settings)
        await store.open()
        # Deployment currently supports one API process; ownership leases still fence reconnects after a crash.
        checkpointer = AsyncPostgresSaver(store.pool)
        await checkpointer.setup()
        models = model_factory(settings, store)
        speech = speech_factory(settings)
        app.state.settings, app.state.store = settings, store
        app.state.models, app.state.speech = models, speech
        app.state.checkpointer, app.state.graph = checkpointer, make_controller(checkpointer)
        app.state.sessions = {}
        app.state.stt_slots = asyncio.Semaphore(settings.stt_streams)
        app.state.speech_recovery = SpeechRecovery(settings) if settings.stt_recovery_enabled else None
        app.state.upload_slots = asyncio.Semaphore(2)
        worker = EvaluationWorker(store, models, checkpointer, app.state.sessions)
        app.state.worker = worker
        tasks = (
            [asyncio.create_task(worker.run()), asyncio.create_task(worker.maintain())] if run_workers else []
        )
        try:
            yield
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await models.close()
            if app.state.speech_recovery:
                await app.state.speech_recovery.close()
            await store.pool.close()

    app = FastAPI(title="Hirerin", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.allowed_origins),
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "X-CSRF-Token", "If-Match"],
    )

    @app.exception_handler(Conflict)
    async def conflict(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.middleware("http")
    async def privacy_headers(request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        if not request.cookies.get(CSRF_COOKIE):
            response.set_cookie(
                CSRF_COOKIE,
                secrets.token_urlsafe(24),
                secure=settings.cookie_secure,
                samesite="lax",
                max_age=86400,
            )
        return response

    @app.get("/api/health")
    async def health(request: Request):
        await request.app.state.store.one("SELECT 1 AS ok")
        return {
            "status": "ok",
            "runtime_revision": RUNTIME_REVISION,
            "voice_protocol": 2,
            "voice_configured": request.app.state.models.ready,
            "google_configured": bool(settings.google_client_id and settings.google_client_secret),
            "local_development_login": settings.local_login,
        }

    @app.get("/api/auth/google")
    async def google_start(request: Request):
        if not settings.google_client_id or not settings.google_client_secret:
            raise HTTPException(503, "Google sign-in is not configured yet.")
        state, nonce = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
        verifier = secrets.token_urlsafe(48)
        async with AsyncOAuth2Client(
            settings.google_client_id,
            settings.google_client_secret,
            scope="openid email profile",
            redirect_uri=settings.public_origin + "/api/auth/callback",
            code_challenge_method="S256",
        ) as client:
            url, _ = client.create_authorization_url(
                "https://accounts.google.com/o/oauth2/v2/auth",
                state=state,
                nonce=nonce,
                code_verifier=verifier,
            )
        response = RedirectResponse(url)
        flow = jwt.encode(
            {
                "state": state,
                "nonce": nonce,
                "verifier": verifier,
                "iat": now(),
                "exp": now().timestamp() + 600,
                "iss": "hirerin",
                "aud": "oauth",
            },
            settings.jwt_secret,
            algorithm="HS256",
        )
        response.set_cookie(
            "hirerin_oauth", flow, httponly=True, secure=settings.cookie_secure, samesite="lax", max_age=600
        )
        return response

    @app.get("/api/auth/callback")
    async def google_callback(request: Request, state: str = "", code: str = "", error: str = ""):
        try:
            flow = jwt.decode(
                request.cookies.get("hirerin_oauth", ""),
                settings.jwt_secret,
                algorithms=["HS256"],
                issuer="hirerin",
                audience="oauth",
                options={"require": ["exp", "iat", "state", "nonce", "verifier"]},
            )
            if error or not code or not secrets.compare_digest(flow["state"], state):
                raise ValueError("invalid OAuth state")
            async with AsyncOAuth2Client(
                settings.google_client_id,
                settings.google_client_secret,
                redirect_uri=settings.public_origin + "/api/auth/callback",
            ) as client:
                token = await client.fetch_token(
                    "https://oauth2.googleapis.com/token",
                    code=code,
                    code_verifier=flow["verifier"],
                    grant_type="authorization_code",
                )
                keys = (await client.get("https://www.googleapis.com/oauth2/v3/certs")).json()
                header = jwt.get_unverified_header(token["id_token"])
                key_data = next(k for k in keys["keys"] if k.get("kid") == header.get("kid"))
                signing_key = jwt.PyJWK.from_dict(key_data, algorithm="RS256")
                claims = jwt.decode(
                    token["id_token"],
                    signing_key.key,
                    algorithms=["RS256"],
                    audience=settings.google_client_id,
                    issuer=["https://accounts.google.com", "accounts.google.com"],
                    leeway=30,
                    options={"require": ["exp", "iat", "iss", "aud", "sub", "nonce"]},
                )
                if not secrets.compare_digest(claims["nonce"], flow["nonce"]):
                    raise ValueError("invalid nonce")
                if not claims.get("email_verified"):
                    raise ValueError("unverified email")
        except Exception as exc:
            log.warning("google_signin_failed type=%s", type(exc).__name__)
            raise HTTPException(401, "Google sign-in could not be verified. Please try again.") from None
        response = RedirectResponse(settings.public_origin + "/dashboard", status_code=303)
        response.delete_cookie("hirerin_oauth")
        await sign_in(
            request.app.state.store,
            settings,
            response,
            claims["sub"],
            claims["email"],
            claims.get("name", claims["email"]),
        )
        return response

    @app.post("/api/auth/development", dependencies=[Depends(csrf_check)])
    async def development_login(request: Request):
        if not settings.local_login:
            raise HTTPException(404)
        response = JSONResponse({"ok": True})
        await sign_in(
            request.app.state.store,
            settings,
            response,
            "local-development",
            "developer@example.test",
            "Local developer",
        )
        return response

    @app.get("/api/auth/me")
    async def me(recruiter=Depends(current_recruiter)):
        return recruiter

    @app.patch("/api/auth/me", dependencies=[Depends(csrf_check)])
    async def update_profile(request: Request, profile: ProfileUpdate, recruiter=Depends(current_recruiter)):
        name = profile.name.strip()
        if not name:
            raise HTTPException(422, "Enter your name.")
        return await request.app.state.store.one(
            "UPDATE recruiters SET name=%s WHERE id=%s RETURNING id,name,email",
            (name, recruiter["id"]),
        )

    @app.post("/api/auth/logout", dependencies=[Depends(csrf_check)])
    async def logout(request: Request, recruiter=Depends(current_recruiter)):
        token = jwt.decode(
            request.cookies[SESSION_COOKIE],
            settings.jwt_secret,
            algorithms=["HS256"],
            audience="recruiter",
            issuer="hirerin",
        )
        await request.app.state.store.execute("DELETE FROM auth_sessions WHERE id=%s", (token["sid"],))
        response = JSONResponse({"ok": True})
        response.delete_cookie(SESSION_COOKIE)
        return response

    @app.get("/api/seed")
    async def seed(version: int = Query(default=1, ge=1, le=2), recruiter=Depends(current_recruiter)):
        plan = example_plan().model_dump()
        if version == 2:
            plan["rubric_version"] = 2
            plan["competencies"][0].update(
                limited="Identifies a retry key but cannot explain where it is enforced.",
                partial="Explains a durable local unique key but leaves provider recovery unresolved.",
                rationale="The example role owns checkout writes and recovery.",
            )
            plan["questions"][0]["competency_ids"] = ["reliable-writes"]
        return plan

    @app.post("/api/setup/suggest", dependencies=[Depends(csrf_check)])
    async def setup_suggestion(request: Request, body: SetupRequest, recruiter=Depends(current_recruiter)):
        try:
            return await suggest_setup(request.app.state.models, body)
        except (ValidationError, ValueError):
            raise HTTPException(
                422,
                "The suggestion could not be applied safely. Your draft and previous preview are unchanged.",
            ) from None
        except ProviderError as exc:
            raise HTTPException(503, str(exc)) from None

    @app.post("/api/setup/validate", dependencies=[Depends(csrf_check)])
    async def validate_setup(plan: Plan, recruiter=Depends(current_recruiter)):
        if plan.publish_warnings():
            raise HTTPException(422, plan.publish_warnings()[0])
        return plan.model_dump()

    @app.post("/api/setup/jd", dependencies=[Depends(csrf_check)])
    async def extract_job(
        request: Request, filename: str = Query(max_length=200), recruiter=Depends(current_recruiter)
    ):
        from backend.intake import MAX_BYTES

        chunks, size = [], 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > MAX_BYTES:
                raise HTTPException(413, "The file exceeds 2 MiB. Paste a shorter job description instead.")
            chunks.append(chunk)
        try:
            return {"text": await extract_upload(filename, b"".join(chunks), request.app.state.upload_slots)}
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    @app.get("/api/interviews")
    async def interviews(request: Request, recruiter=Depends(current_recruiter)):
        return await request.app.state.store.all(
            """SELECT i.*, (SELECT count(*) FROM attempts a WHERE a.interview_id=i.id) AS attempt_count,
            (SELECT count(*) FROM attempts a WHERE a.interview_id=i.id AND a.report IS NOT NULL
                AND a.status IN ('completed','incomplete') AND a.expires_at>now()) AS completed_count,
            (SELECT max(number) FROM plan_versions v WHERE v.interview_id=i.id) AS published_version
            FROM interviews i WHERE recruiter_id=%s ORDER BY created_at DESC""",
            (recruiter["id"],),
        )

    @app.get("/api/results")
    async def results(
        request: Request,
        q: str = Query(default="", max_length=120),
        role: str = Query(default="", max_length=120),
        interview: str = Query(default="", max_length=64),
        assessment: AssessmentLabel | Literal[""] = "",
        version: int | None = Query(default=None, ge=1),
        status: Literal["", "ready", "in_progress", "incomplete", "processing", "failed", "not_started"] = "",
        offset: int = Query(default=0, ge=0, le=100000),
        limit: int = Query(default=25, ge=1, le=100),
        recruiter=Depends(current_recruiter),
    ):
        # List metadata only. Transcript/report access still goes through the owned attempt route.
        sql = """WITH visible AS (
                SELECT a.id,a.interview_id,a.consent->>'display_name' AS candidate_name,
                    v.plan->>'role' AS role,v.plan->>'level' AS level,v.number AS plan_number,
                    a.created_at,a.started_at,a.ended_at,a.finish_reason,
                    a.reviewer_decision->>'outcome' AS decision,a.report IS NOT NULL AS report_ready,
                    a.report->'scoring' AS scoring,a.report->>'summary' AS key_finding,
                    a.report->'assessments' AS assessments,
                    CASE WHEN a.report->'scoring' IS NULL AND jsonb_array_length(a.report->'assessments')=1
                        THEN a.report->'assessments'->0->>'rating' END AS legacy_rating,
                    CASE a.status WHEN 'completed' THEN 'ready' WHEN 'active' THEN 'in_progress'
                        WHEN 'ready' THEN 'not_started' WHEN 'report_failed' THEN 'failed'
                        ELSE a.status END AS status
                FROM attempts a JOIN interviews i ON i.id=a.interview_id
                JOIN plan_versions v ON v.id=a.plan_version_id
                WHERE i.recruiter_id=%s AND a.expires_at>now() AND a.status!='deleting'
            ) SELECT * FROM visible WHERE (%s='' OR interview_id=%s) AND (%s='' OR role=%s)
                AND (%s='' OR status=%s)
                AND (%s::int IS NULL OR plan_number=%s)
                AND (%s='' OR strpos(lower(coalesce(candidate_name,'')||' '||role||' '||id),lower(%s))>0)
                ORDER BY coalesce(ended_at,started_at,created_at) DESC,id DESC LIMIT %s OFFSET %s"""
        params = (
            recruiter["id"],
            interview,
            interview,
            role,
            role,
            status,
            status,
            version,
            version,
            q.strip(),
            q.strip(),
        )
        rows, scanned, skipped = [], 0, 0
        # Label filtering uses the same Python policy as the report. Scan small metadata
        # pages only when needed, stopping once this result page and its sentinel are found.
        while True:
            batch = await request.app.state.store.all(
                sql, (*params, 100 if assessment else limit + 1, scanned if assessment else offset)
            )
            for row in batch:
                brief = {"scoring": row["scoring"], "assessments": row.pop("assessments") or []}
                state = "completed" if row["status"] == "ready" else row["status"]
                row["assessment_label"] = assessment_label(brief if row["report_ready"] else None, state)
                if assessment and row["assessment_label"] != assessment:
                    continue
                if assessment and skipped < offset:
                    skipped += 1
                    continue
                rows.append(row)
                if len(rows) > limit:
                    break
            if not assessment or len(rows) > limit or len(batch) < 100:
                break
            scanned += len(batch)
        return {"items": rows[:limit], "has_more": len(rows) > limit}

    @app.post("/api/interviews", dependencies=[Depends(csrf_check)])
    async def create_interview(
        request: Request, plan: Plan | None = None, recruiter=Depends(current_recruiter)
    ):
        draft = (
            plan.model_dump()
            if plan
            else {
                "rubric_version": 2,
                "role": "Untitled interview",
                "level": "Junior",
                "context": "",
                "duration_seconds": 300,
                "language": "en",
                "competencies": [],
                "questions": [],
                "qualifications": [],
                "difficulty": "Match the stated level",
                "tone": "Calm, direct and attentive",
                "follow_up_depth": 3,
                "guidance": "",
            }
        )
        return await request.app.state.store.one(
            "INSERT INTO interviews(id,recruiter_id,draft) VALUES(%s,%s,%s) RETURNING *",
            (identifier(), recruiter["id"], Jsonb(draft)),
        )

    async def owned_interview(store, interview_id, recruiter):
        row = await store.one(
            "SELECT * FROM interviews WHERE id=%s AND recruiter_id=%s", (interview_id, recruiter["id"])
        )
        if not row:
            raise HTTPException(404, "Interview not found.")
        return row

    @app.get("/api/interviews/{interview_id}")
    async def interview_detail(request: Request, interview_id: str, recruiter=Depends(current_recruiter)):
        store = request.app.state.store
        row = await owned_interview(store, interview_id, recruiter)
        row["attempts"] = await store.all(
            """SELECT id,status,created_at,started_at,ended_at,plan_version_id,finish_reason
            FROM attempts WHERE interview_id=%s ORDER BY created_at DESC""",
            (interview_id,),
        )
        row["versions"] = await store.all(
            "SELECT id,number,created_at FROM plan_versions WHERE interview_id=%s ORDER BY number DESC",
            (interview_id,),
        )
        row["published_version"] = row["versions"][0]["number"] if row["versions"] else None
        if row["versions"]:
            version = await store.one(
                "SELECT plan FROM plan_versions WHERE id=%s", (row["versions"][0]["id"],)
            )
            row["published_plan"] = version["plan"]
        return row

    @app.put("/api/interviews/{interview_id}", dependencies=[Depends(csrf_check)])
    async def edit_interview(
        request: Request, interview_id: str, plan: Plan, recruiter=Depends(current_recruiter)
    ):
        try:
            revision = int(request.headers.get("if-match", "0"))
        except ValueError:
            raise HTTPException(422, "A valid saved revision is required.") from None
        async with request.app.state.store.pool.connection() as conn, conn.transaction():
            row = await (
                await conn.execute(
                    "SELECT * FROM interviews WHERE id=%s AND recruiter_id=%s FOR UPDATE",
                    (interview_id, recruiter["id"]),
                )
            ).fetchone()
            if not row:
                raise HTTPException(404, "Interview not found.")
            if row["share_token"]:
                raise Conflict("Published interviews are read-only. Duplicate to edit.")
            if row["draft_revision"] != revision:
                raise Conflict("This draft changed in another tab. Reload before saving.")
            return await (
                await conn.execute(
                    "UPDATE interviews SET draft=%s,draft_revision=draft_revision+1,updated_at=now() WHERE id=%s RETURNING *",
                    (Jsonb(plan.model_dump()), interview_id),
                )
            ).fetchone()

    @app.delete("/api/interviews/{interview_id}", dependencies=[Depends(csrf_check)])
    async def delete_interview(request: Request, interview_id: str, recruiter=Depends(current_recruiter)):
        async with request.app.state.store.pool.connection() as conn, conn.transaction():
            row = await (
                await conn.execute(
                    "SELECT id FROM interviews WHERE id=%s AND recruiter_id=%s FOR UPDATE",
                    (interview_id, recruiter["id"]),
                )
            ).fetchone()
            if not row:
                raise HTTPException(404, "Interview not found.")
            used = await (
                await conn.execute("SELECT id FROM attempts WHERE interview_id=%s LIMIT 1", (interview_id,))
            ).fetchone()
            if used:
                raise HTTPException(
                    409,
                    "This interview has candidate records. Close its link instead; existing interviews and reports must be preserved.",
                )
            await conn.execute("DELETE FROM interviews WHERE id=%s", (interview_id,))
        return {"deleted": True}

    @app.post("/api/interviews/{interview_id}/duplicate", dependencies=[Depends(csrf_check)])
    async def duplicate_interview(request: Request, interview_id: str, recruiter=Depends(current_recruiter)):
        row = await owned_interview(request.app.state.store, interview_id, recruiter)
        version = await request.app.state.store.one(
            "SELECT plan FROM plan_versions WHERE interview_id=%s ORDER BY number DESC LIMIT 1",
            (interview_id,),
        )
        return await request.app.state.store.one(
            "INSERT INTO interviews(id,recruiter_id,draft) VALUES(%s,%s,%s) RETURNING *",
            (identifier(), recruiter["id"], Jsonb(version["plan"] if version else row["draft"])),
        )

    @app.post("/api/interviews/{interview_id}/publish", dependencies=[Depends(csrf_check)])
    async def publish(
        request: Request, interview_id: str, body: Publish, recruiter=Depends(current_recruiter)
    ):
        store = request.app.state.store
        async with store.pool.connection() as conn, conn.transaction():
            row = await (
                await conn.execute(
                    "SELECT * FROM interviews WHERE id=%s AND recruiter_id=%s FOR UPDATE",
                    (interview_id, recruiter["id"]),
                )
            ).fetchone()
            if not row:
                raise HTTPException(404)
            if row["draft_revision"] != body.revision:
                raise Conflict("The reviewed draft changed. Reload and review it before publishing.")
            if row["share_token"]:
                existing = await (
                    await conn.execute(
                        "SELECT id,number FROM plan_versions WHERE interview_id=%s ORDER BY number DESC LIMIT 1",
                        (interview_id,),
                    )
                ).fetchone()
                return {
                    "version_id": existing["id"],
                    "version": existing["number"],
                    "share_token": row["share_token"],
                    "url": settings.public_origin + "/i/" + row["share_token"],
                }
            try:
                plan = Plan.model_validate(row["draft"])
            except ValidationError:
                raise HTTPException(
                    422, "Complete the role, rubric and scoring descriptions before publishing."
                ) from None
            warnings = plan.publish_warnings()
            if warnings:
                return JSONResponse({"detail": warnings[0], "warnings": warnings}, status_code=422)
            number = (
                await (
                    await conn.execute(
                        "SELECT COALESCE(max(number),0)+1 AS n FROM plan_versions WHERE interview_id=%s",
                        (interview_id,),
                    )
                ).fetchone()
            )["n"]
            version_id = identifier()
            await conn.execute(
                "INSERT INTO plan_versions(id,interview_id,number,plan) VALUES(%s,%s,%s,%s)",
                (version_id, interview_id, number, Jsonb(plan.model_dump())),
            )
            share = row["share_token"] or secrets.token_urlsafe(24)
            await conn.execute(
                "UPDATE interviews SET share_token=%s,is_open=true,updated_at=now() WHERE id=%s",
                (share, interview_id),
            )
        return {
            "version_id": version_id,
            "version": number,
            "share_token": share,
            "url": settings.public_origin + "/i/" + share,
        }

    @app.post("/api/interviews/{interview_id}/close", dependencies=[Depends(csrf_check)])
    async def close_link(request: Request, interview_id: str, recruiter=Depends(current_recruiter)):
        await owned_interview(request.app.state.store, interview_id, recruiter)
        await request.app.state.store.execute(
            "UPDATE interviews SET is_open=false WHERE id=%s", (interview_id,)
        )
        return {"ok": True}

    async def owned_attempt(store, attempt_id, recruiter):
        attempt = await store.attempt(attempt_id)
        if not attempt or attempt["recruiter_id"] != recruiter["id"]:
            raise HTTPException(404, "Attempt not found.")
        return attempt

    @app.get("/api/attempts/{attempt_id}")
    async def report(request: Request, attempt_id: str, recruiter=Depends(current_recruiter)):
        store = request.app.state.store
        attempt = await owned_attempt(store, attempt_id, recruiter)
        attempt["assessment_label"] = assessment_label(attempt["report"], attempt["status"])
        attempt["candidate_name"] = attempt["consent"].get("display_name")
        for private in ("resume_hash", "ip_hash", "owner_id", "lease_until"):
            attempt.pop(private, None)
        attempt["turns"] = await store.transcript(attempt_id)
        attempt["diagnostics"] = await store.all(
            "SELECT name,value,kind,turn_id,created_at FROM diagnostics WHERE attempt_id=%s ORDER BY id LIMIT 5000",
            (attempt_id,),
        )
        return attempt

    @app.put("/api/attempts/{attempt_id}/decision", dependencies=[Depends(csrf_check)])
    async def decision(
        request: Request, attempt_id: str, body: Decision, recruiter=Depends(current_recruiter)
    ):
        await owned_attempt(request.app.state.store, attempt_id, recruiter)
        await request.app.state.store.execute(
            "UPDATE attempts SET reviewer_decision=%s WHERE id=%s",
            (Jsonb({**body.model_dump(), "at": now().isoformat()}), attempt_id),
        )
        return {"ok": True}

    @app.post("/api/attempts/{attempt_id}/retry-report", dependencies=[Depends(csrf_check)])
    async def retry_report(request: Request, attempt_id: str, recruiter=Depends(current_recruiter)):
        await owned_attempt(request.app.state.store, attempt_id, recruiter)
        await request.app.state.store.execute(
            "UPDATE attempts SET status='processing' WHERE id=%s AND status='report_failed'", (attempt_id,)
        )
        await request.app.state.store.execute(
            "UPDATE evaluation_jobs SET status='pending',attempts=0,available_at=now() WHERE attempt_id=%s AND status='failed'",
            (attempt_id,),
        )
        return {"ok": True}

    @app.delete("/api/attempts/{attempt_id}", dependencies=[Depends(csrf_check)])
    async def delete_attempt(request: Request, attempt_id: str, recruiter=Depends(current_recruiter)):
        await owned_attempt(request.app.state.store, attempt_id, recruiter)
        session = request.app.state.sessions.get(attempt_id)
        await request.app.state.store.delete_attempt(
            attempt_id, request.app.state.checkpointer, session.revoke if session else None
        )
        return {"ok": True}

    async def candidate_attempt(connection, share):
        credential = connection.cookies.get(cookie_name(share), "")
        row = await connection.app.state.store.one(
            """SELECT a.id FROM attempts a JOIN interviews i ON i.id=a.interview_id
            WHERE i.share_token=%s AND a.resume_hash=%s AND a.expires_at>now() AND a.status!='deleting'""",
            (share, digest(credential)),
        )
        return await connection.app.state.store.attempt(row["id"]) if row else None

    @app.get("/api/candidate/{share}")
    async def candidate_info(request: Request, share: str):
        store = request.app.state.store
        row = await store.one(
            """SELECT i.is_open,i.recruiter_id,v.plan,r.name AS recruiter_name FROM interviews i
            JOIN recruiters r ON r.id=i.recruiter_id
            JOIN LATERAL(SELECT plan FROM plan_versions WHERE interview_id=i.id ORDER BY number DESC LIMIT 1) v ON true
            WHERE i.share_token=%s""",
            (share,),
        )
        if not row:
            raise HTTPException(404, "This interview link was not found.")
        resume = await candidate_attempt(request, share)
        visible_plan = resume["plan"] if resume else row["plan"]
        return {
            "role": visible_plan["role"],
            "level": visible_plan["level"],
            "duration_seconds": visible_plan["duration_seconds"],
            "is_open": row["is_open"],
            "recruiter_name": row["recruiter_name"],
            "language": "en",
            "consent_version": CONSENT_VERSION,
            "retention_days": 30,
            "resume": candidate_view(resume) if resume else None,
        }

    @app.post("/api/candidate/{share}/consent", dependencies=[Depends(csrf_check)])
    async def consent(request: Request, share: str, body: Consent):
        existing = await candidate_attempt(request, share)
        if existing:
            return candidate_view(existing)
        if not request.app.state.models.ready:
            raise HTTPException(503, "Voice services are not configured. Please contact the recruiter.")
        # Do not trust forwarded IP headers from arbitrary clients. Caddy passes the direct peer address.
        peer = request.headers.get("x-hirerin-client-ip") if settings.trust_proxy else None
        peer = peer or (request.client.host if request.client else "unknown")
        ip_hash = hashlib.sha256((settings.jwt_secret + peer).encode()).hexdigest()
        attempt_id, credential = await request.app.state.store.create_attempt(
            share, {**body.model_dump(), "at": now().isoformat()}, ip_hash
        )
        from fastapi.encoders import jsonable_encoder

        response = JSONResponse(
            jsonable_encoder(candidate_view(await request.app.state.store.attempt(attempt_id)))
        )
        response.set_cookie(
            cookie_name(share),
            credential,
            httponly=True,
            secure=settings.cookie_secure,
            samesite="lax",
            max_age=30 * 86400,
        )
        return response

    @app.websocket("/api/candidate/{share}/voice")
    async def voice(websocket: WebSocket, share: str):
        if websocket.headers.get("origin") not in settings.allowed_origins:
            await websocket.close(code=1008)
            return
        attempt = await candidate_attempt(websocket, share)
        if not attempt or not attempt["consent"].get("accepted"):
            await websocket.close(code=1008)
            return
        await websocket.accept()
        if attempt["deadline"] and attempt["deadline"] <= now() and attempt["status"] in {"ready", "active"}:
            await websocket.app.state.store.finish(attempt["id"], "deadline")
            attempt = await websocket.app.state.store.attempt(attempt["id"])
        if attempt["status"] not in {"ready", "active"}:
            await websocket.send_json({"type": "completed", "finish_reason": attempt["finish_reason"]})
            await websocket.close(code=1000)
            return
        session = VoiceSession(
            websocket,
            websocket.app.state.store,
            websocket.app.state.models,
            websocket.app.state.speech,
            websocket.app.state.graph,
            settings,
        )
        try:
            await session.run(attempt["id"])
        except Conflict as exc:
            with contextlib.suppress(RuntimeError, WebSocketDisconnect):
                await websocket.send_json(
                    {"type": "error", "code": exc.code, "message": str(exc), "retryable": True}
                )
                await websocket.close(code=1008)
        except ProviderError as exc:
            log.warning("voice_provider_error code=%s", exc.code)
            with contextlib.suppress(RuntimeError, WebSocketDisconnect):
                await websocket.send_json(
                    {"type": "error", "code": exc.code, "message": str(exc), "retryable": True}
                )
                await websocket.close(code=1011)
        except (WebSocketDisconnect, RuntimeError):
            pass
        except Exception as exc:
            log.error("voice_connection_failed type=%s", type(exc).__name__)
            with contextlib.suppress(RuntimeError, WebSocketDisconnect):
                await websocket.close(code=1011)

    return app


app = create_app()
