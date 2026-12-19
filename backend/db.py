import hashlib
import secrets
from datetime import UTC, datetime
from pathlib import Path

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from backend.models import identifier


def now():
    return datetime.now(UTC)


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


class Conflict(Exception):
    pass


class Store:
    def __init__(self, settings):
        self.settings = settings
        self.pool = AsyncConnectionPool(
            settings.database_url,
            min_size=1,
            max_size=12,
            open=False,
            kwargs={"autocommit": True, "row_factory": dict_row},
        )

    async def open(self):
        await self.pool.open(wait=True, timeout=10)
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock(640221)")
            await conn.execute((Path(__file__).parent / "migrations/001_initial.sql").read_text())

    async def one(self, sql, params=()):
        async with self.pool.connection() as conn:
            return await (await conn.execute(sql, params)).fetchone()

    async def all(self, sql, params=()):
        async with self.pool.connection() as conn:
            return await (await conn.execute(sql, params)).fetchall()

    async def execute(self, sql, params=()):
        async with self.pool.connection() as conn:
            return await conn.execute(sql, params)

    async def transcript(self, attempt_id):
        return await self.all("SELECT * FROM turns WHERE attempt_id=%s ORDER BY sequence", (attempt_id,))

    async def attempt(self, attempt_id):
        return await self.one(
            """SELECT a.*, v.plan, v.number AS plan_number, i.recruiter_id
            FROM attempts a JOIN plan_versions v ON v.id=a.plan_version_id
            JOIN interviews i ON i.id=a.interview_id WHERE a.id=%s AND a.expires_at>now()""",
            (attempt_id,),
        )

    async def create_attempt(self, share, consent, ip_hash):
        credential, attempt_id = secrets.token_urlsafe(32), identifier()
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock(640222)")
            interview = await (
                await conn.execute("SELECT * FROM interviews WHERE share_token=%s FOR UPDATE", (share,))
            ).fetchone()
            if not interview or not interview["is_open"]:
                raise Conflict("This interview is closed to new attempts.")
            daily = await (
                await conn.execute(
                    """SELECT count(*) AS n FROM attempts a JOIN interviews i ON i.id=a.interview_id
                WHERE i.recruiter_id=%s AND a.created_at>now()-interval '24 hours'""",
                    (interview["recruiter_id"],),
                )
            ).fetchone()
            hourly = await (
                await conn.execute(
                    "SELECT count(*) AS n FROM attempts WHERE ip_hash=%s AND created_at>now()-interval '1 hour'",
                    (ip_hash,),
                )
            ).fetchone()
            if daily["n"] >= self.settings.starts_recruiter or hourly["n"] >= self.settings.starts_ip:
                raise Conflict("The interview start limit has been reached. Please try again later.")
            version = await (
                await conn.execute(
                    "SELECT id FROM plan_versions WHERE interview_id=%s ORDER BY number DESC LIMIT 1",
                    (interview["id"],),
                )
            ).fetchone()
            await conn.execute(
                """INSERT INTO attempts(id,interview_id,plan_version_id,resume_hash,ip_hash,consent)
                VALUES(%s,%s,%s,%s,%s,%s)""",
                (attempt_id, interview["id"], version["id"], digest(credential), ip_hash, Jsonb(consent)),
            )
        return attempt_id, credential

    async def claim(self, attempt_id, owner):
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock(640222)")
            attempt = await (
                await conn.execute("SELECT * FROM attempts WHERE id=%s FOR UPDATE", (attempt_id,))
            ).fetchone()
            if not attempt or attempt["expires_at"] <= now() or attempt["status"] not in ("ready", "active"):
                raise Conflict("This attempt has finished or expired.")
            if attempt["owner_id"] and attempt["lease_until"] and attempt["lease_until"] > now():
                raise Conflict(
                    "This interview is already open in another tab. Close that tab and reconnect here."
                )
            if attempt["deadline"] and attempt["deadline"] <= now():
                raise Conflict("The interview time has ended.")
            active = await (
                await conn.execute(
                    "SELECT count(*) AS n FROM attempts WHERE lease_until>now() AND owner_id IS NOT NULL", ()
                )
            ).fetchone()
            if active["n"] >= min(self.settings.active_interviews, self.settings.stt_streams):
                raise Conflict(
                    "All interview slots are busy. Please retry shortly; your clock has not started."
                )
            await conn.execute(
                """UPDATE attempts SET owner_id=%s,lease_until=now()+make_interval(secs=>%s),
                disconnected_at=NULL WHERE id=%s""",
                (owner, self.settings.lease_seconds, attempt_id),
            )

    async def heartbeat(self, attempt_id, owner):
        return await self.one(
            """UPDATE attempts SET lease_until=now()+make_interval(secs=>%s)
            WHERE id=%s AND owner_id=%s AND lease_until>now() AND status IN ('ready','active') RETURNING id""",
            (self.settings.lease_seconds, attempt_id, owner),
        )

    async def start(self, attempt_id, owner):
        return await self.one(
            """UPDATE attempts SET status='active', started_at=COALESCE(started_at,now()),
            deadline=COALESCE(deadline,now()+make_interval(secs=>(SELECT (plan->>'duration_seconds')::int FROM plan_versions WHERE id=plan_version_id)))
            WHERE id=%s AND owner_id=%s AND lease_until>now() RETURNING *""",
            (attempt_id, owner),
        )

    async def release(self, attempt_id, owner):
        await self.execute(
            """UPDATE attempts SET owner_id=NULL,lease_until=NULL,disconnected_at=now()
            WHERE id=%s AND owner_id=%s""",
            (attempt_id, owner),
        )

    async def commit_answer(
        self, attempt_id, owner, request_id, text, elapsed_ms, metadata, *, preserve_partial=False
    ):
        async with self.pool.connection() as conn, conn.transaction():
            attempt = await (
                await conn.execute("SELECT * FROM attempts WHERE id=%s FOR UPDATE", (attempt_id,))
            ).fetchone()
            if (
                not attempt
                or attempt["owner_id"] != owner
                or attempt["lease_until"] <= now()
                or attempt["status"] != "active"
                or (
                    attempt["deadline"] <= now()
                    and not (preserve_partial and metadata.get("continuation_incomplete"))
                )
            ):
                raise Conflict("The active interview connection has expired.")
            previous = await (
                await conn.execute(
                    "SELECT * FROM turns WHERE attempt_id=%s AND request_id=%s", (attempt_id, request_id)
                )
            ).fetchone()
            if previous:
                return previous, False
            # Finalization saves only confirmed pre-deadline speech, never new input.
            if preserve_partial:
                elapsed_ms = min(
                    elapsed_ms, int((attempt["deadline"] - attempt["started_at"]).total_seconds() * 1000)
                )
            turn_id = identifier()
            turn = await (
                await conn.execute(
                    """INSERT INTO turns(id,attempt_id,request_id,speaker,text,elapsed_ms,metadata)
                VALUES(%s,%s,%s,'candidate',%s,%s,%s) RETURNING *""",
                    (turn_id, attempt_id, request_id, text, elapsed_ms, Jsonb(metadata)),
                )
            ).fetchone()
            await conn.execute(
                """UPDATE attempts SET revision=revision+1,pending_turn_id=%s,response_state='pending'
                WHERE id=%s""",
                (turn_id, attempt_id),
            )
            return turn, True

    async def save_question(self, attempt_id, owner, request_id, text, generation, metadata):
        return await self.one(
            """INSERT INTO turns(id,attempt_id,request_id,speaker,text,delivery,generation,metadata,elapsed_ms)
            SELECT %s,a.id,%s,'interviewer',%s,'queued',%s,%s,
            GREATEST(0,EXTRACT(epoch FROM (now()-a.started_at))*1000)::int
            FROM attempts a WHERE a.id=%s AND a.owner_id=%s AND a.lease_until>now() AND a.status='active'
            ON CONFLICT(attempt_id,request_id) DO UPDATE SET text=excluded.text, metadata=excluded.metadata
            RETURNING *""",
            (identifier(), request_id, text, generation, Jsonb(metadata), attempt_id, owner),
        )

    async def finish(self, attempt_id, reason, owner=None):
        async with self.pool.connection() as conn, conn.transaction():
            attempt = await (
                await conn.execute("SELECT * FROM attempts WHERE id=%s FOR UPDATE", (attempt_id,))
            ).fetchone()
            if (
                not attempt
                or attempt["status"] not in ("active", "ready")
                or (owner and attempt["owner_id"] != owner)
            ):
                return False
            await conn.execute(
                """UPDATE attempts SET status='processing', ended_at=now(), finish_reason=%s,
                owner_id=NULL,lease_until=NULL,response_state='idle' WHERE id=%s""",
                (reason, attempt_id),
            )
            await conn.execute(
                "INSERT INTO evaluation_jobs(attempt_id) VALUES(%s) ON CONFLICT DO NOTHING", (attempt_id,)
            )
            return True

    async def metric(self, attempt_id, name, value, turn_id=None, kind="server"):
        await self.execute(
            """INSERT INTO diagnostics(attempt_id,turn_id,name,value,kind)
            SELECT id,%s,%s,%s,%s FROM attempts WHERE id=%s""",
            (turn_id, name, value, kind, attempt_id),
        )

    async def delete_attempt(self, attempt_id, checkpointer, stop=None):
        # Revoke first so late provider work cannot restore private data.
        await self.execute(
            "UPDATE attempts SET status='deleting',owner_id=NULL,lease_until=NULL WHERE id=%s", (attempt_id,)
        )
        if stop:
            await stop()
        await checkpointer.adelete_thread(attempt_id)
        await self.execute("DELETE FROM attempts WHERE id=%s", (attempt_id,))
