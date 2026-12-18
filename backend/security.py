import secrets
from datetime import timedelta

import jwt
from fastapi import HTTPException, Request

from backend.db import now
from backend.models import identifier

SESSION_COOKIE = "hirerin_session"
CSRF_COOKIE = "hirerin_csrf"


def csrf_check(request: Request):
    if request.headers.get("origin") != request.app.state.settings.public_origin:
        raise HTTPException(403, "Request origin is not allowed.")
    cookie, header = request.cookies.get(CSRF_COOKIE, ""), request.headers.get("x-csrf-token", "")
    if not cookie or not secrets.compare_digest(cookie, header):
        raise HTTPException(403, "Refresh the page and try again.")


async def current_recruiter(request: Request):
    settings = request.app.state.settings
    try:
        claims = jwt.decode(
            request.cookies.get(SESSION_COOKIE, ""),
            settings.jwt_secret,
            algorithms=["HS256"],
            issuer="hirerin",
            audience="recruiter",
            options={"require": ["exp", "iat", "iss", "aud", "sub", "sid"]},
        )
    except jwt.InvalidTokenError:
        raise HTTPException(401, "Sign in to continue.") from None
    row = await request.app.state.store.one(
        """SELECT r.id,r.name,r.email FROM recruiters r
        JOIN auth_sessions s ON s.recruiter_id=r.id WHERE s.id=%s AND r.id=%s AND s.expires_at>now()""",
        (claims["sid"], claims["sub"]),
    )
    if not row:
        raise HTTPException(401, "Your session has expired. Sign in again.")
    return row


async def sign_in(store, settings, response, sub, email, name):
    recruiter = await store.one(
        """INSERT INTO recruiters(id,google_sub,email,name) VALUES(%s,%s,%s,%s)
        ON CONFLICT(google_sub) DO UPDATE SET email=excluded.email,name=excluded.name RETURNING *""",
        (identifier(), sub, email, name),
    )
    session_id = identifier()
    expiry = now() + timedelta(days=1)
    await store.execute(
        "INSERT INTO auth_sessions(id,recruiter_id,expires_at) VALUES(%s,%s,%s)",
        (session_id, recruiter["id"], expiry),
    )
    token = jwt.encode(
        {
            "iss": "hirerin",
            "aud": "recruiter",
            "sub": recruiter["id"],
            "sid": session_id,
            "iat": now(),
            "exp": expiry,
        },
        settings.jwt_secret,
        algorithm="HS256",
    )
    response.set_cookie(
        SESSION_COOKIE, token, httponly=True, secure=settings.cookie_secure, samesite="lax", max_age=86400
    )
    response.set_cookie(
        CSRF_COOKIE, secrets.token_urlsafe(24), secure=settings.cookie_secure, samesite="lax", max_age=86400
    )
    return recruiter
