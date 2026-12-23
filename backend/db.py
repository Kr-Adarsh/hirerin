import hashlib
import secrets
from datetime import UTC, datetime
from pathlib import Path

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from backend.conversation import recovery_only
from backend.models import identifier


def now():
    return datetime.now(UTC)


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


class Conflict(Exception):
    def __init__(self, message, *, code="connection_conflict"):
        super().__init__(message)
        self.code = code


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
            for migration in sorted((Path(__file__).parent / "migrations").glob("*.sql")):
                await conn.execute(migration.read_text())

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
                    "All interview slots are busy. Please retry shortly; your clock has not started.",
                    code="capacity_full",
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
        self,
        attempt_id,
        owner,
        request_id,
        text,
        elapsed_ms,
        metadata,
        *,
        preserve_partial=False,
        pending=False,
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
                    """SELECT * FROM turns WHERE attempt_id=%s AND
                    (request_id=%s OR metadata->'input_fingerprints' ? %s)""",
                    (attempt_id, request_id, request_id),
                )
            ).fetchone()
            if previous:
                fingerprint = previous["metadata"].get("input_fingerprints", {}).get(request_id)
                if (fingerprint and fingerprint != digest(text)) or (
                    not fingerprint and previous["text"] != text
                ):
                    raise Conflict("This answer retry differs from the saved answer.")
                return previous, False
            if preserve_partial:
                elapsed_ms = min(
                    elapsed_ms, int((attempt["deadline"] - attempt["started_at"]).total_seconds() * 1000)
                )
            metadata = {**metadata, "input_fingerprints": {request_id: digest(text)}}
            continuation = None
            if pending:
                metadata["completion_state"] = "pending"
                candidate = await (
                    await conn.execute(
                        "SELECT * FROM turns WHERE attempt_id=%s AND speaker='candidate' ORDER BY sequence DESC LIMIT 1",
                        (attempt_id,),
                    )
                ).fetchone()
                prior_kind = candidate["metadata"].get("conversation_kind") if candidate else None
                new_kind = metadata.get("conversation_kind")
                if (
                    candidate
                    and candidate["metadata"].get("completion_state") in {"pending", "held", "complete"}
                    and not candidate["metadata"].get("uncertain")
                    and prior_kind not in {"thinking", "repeat", "clarification"}
                    and not (prior_kind == "introduction" and new_kind != "introduction")
                ):
                    heard = await (
                        await conn.execute(
                            """SELECT id FROM turns WHERE attempt_id=%s AND sequence>%s
                        AND speaker='interviewer' AND
                        (((heard_text!='' OR COALESCE((metadata->>'playback_ms')::float,0)>=160) AND metadata->>'action' NOT IN ('wait','listen')) OR metadata->>'action'='finish') LIMIT 1""",
                            (attempt_id, candidate["sequence"]),
                        )
                    ).fetchone()
                    if not heard:
                        continuation = candidate
            if continuation:
                text = continuation["text"] + " " + text
                if len(text) > self.settings.max_answer_chars:
                    raise Conflict("Please split this answer into shorter parts.")
                fingerprints = {
                    **continuation["metadata"].get("input_fingerprints", {}),
                    **metadata["input_fingerprints"],
                }
                metadata = {
                    **continuation["metadata"],
                    **metadata,
                    "input_fingerprints": fingerprints,
                    "boundary": "continued_capture",
                }
                metadata.pop("unfinished", None)
                metadata.pop("silence_no_response", None)
                metadata.pop("wait_seconds", None)
                turn = await (
                    await conn.execute(
                        """UPDATE turns SET text=%s,elapsed_ms=%s,metadata=%s
                    WHERE id=%s RETURNING *""",
                        (text, elapsed_ms, Jsonb(metadata), continuation["id"]),
                    )
                ).fetchone()
                # An unheard response belongs to the earlier input revision and cannot be replayed.
                await conn.execute(
                    """UPDATE turns SET metadata=metadata||'{"superseded_by_continuation":true}'
                    WHERE attempt_id=%s AND sequence>%s AND speaker='interviewer' AND heard_text='' AND COALESCE((metadata->>'playback_ms')::float,0)<160""",
                    (attempt_id, continuation["sequence"]),
                )
            else:
                turn = await (
                    await conn.execute(
                        """INSERT INTO turns(id,attempt_id,request_id,speaker,text,elapsed_ms,metadata)
                    VALUES(%s,%s,%s,'candidate',%s,%s,%s) RETURNING *""",
                        (identifier(), attempt_id, request_id, text, elapsed_ms, Jsonb(metadata)),
                    )
                ).fetchone()
            await conn.execute(
                """UPDATE attempts SET revision=revision+1,pending_turn_id=%s,response_state='pending'
                WHERE id=%s""",
                (turn["id"], attempt_id),
            )
            return turn, True

    async def begin_recovery(self, attempt_id, owner, question_id):
        """Persist an incident before notifications/playback can race a checkpoint."""
        incident = {"id": identifier(), "resolved": False}
        row = await self.one(
            """UPDATE turns t SET metadata=jsonb_set(metadata,'{recovery_incident}',
            COALESCE(metadata->'recovery_incident',%s))
            WHERE t.id=%s AND t.attempt_id=%s AND t.speaker='interviewer'
            AND EXISTS(SELECT 1 FROM attempts a WHERE a.id=t.attempt_id AND a.owner_id=%s
            AND a.lease_until>now() AND a.status='active') RETURNING metadata->'recovery_incident' AS incident""",
            (Jsonb(incident), question_id, attempt_id, owner),
        )
        return row["incident"] if row else None

    async def save_voice_answer(
        self, attempt_id, owner, text, elapsed_ms, metadata, *, final=False, ending=False
    ):
        """Progress is revisioned, owner-fenced, and never starts interviewer work."""
        answer_id = metadata["voice_answer_id"]
        request_id = "voice:" + answer_id
        async with self.pool.connection() as conn, conn.transaction():
            attempt = await (
                await conn.execute("SELECT * FROM attempts WHERE id=%s FOR UPDATE", (attempt_id,))
            ).fetchone()
            if (
                not attempt
                or attempt["owner_id"] != owner
                or attempt["lease_until"] <= now()
                or attempt["status"] != "active"
            ):
                raise Conflict("The active interview connection has expired.")
            existing = await (
                await conn.execute(
                    "SELECT * FROM turns WHERE attempt_id=%s AND (request_id=%s OR metadata->'voice_aliases' ? %s)",
                    (attempt_id, request_id, answer_id),
                )
            ).fetchone()
            # Establish recovery context BEFORE the first checkpoint can merge
            # this identity into an older substantive answer. PostgreSQL owns it,
            # including across reconnects and overlapping checkpoint/final writes.
            recovery = None
            if not existing:
                recovery = await (
                    await conn.execute(
                        """SELECT id,metadata FROM turns WHERE attempt_id=%s AND speaker='interviewer'
                        AND metadata->>'recovery_prompt'='true' ORDER BY sequence DESC LIMIT 1""",
                        (attempt_id,),
                    )
                ).fetchone()
            if existing:
                for key in ("after_recovery", "recovery_incident_id"):
                    if key in existing["metadata"]:
                        metadata = {**metadata, key: existing["metadata"][key]}
            if not existing and metadata.get("answer_to_turn_id"):
                anchor = await (
                    await conn.execute(
                        "SELECT metadata->'recovery_incident' AS incident FROM turns WHERE id=%s AND attempt_id=%s",
                        (metadata["answer_to_turn_id"], attempt_id),
                    )
                ).fetchone()
                if anchor and anchor["incident"]:
                    metadata = {
                        **metadata,
                        "after_recovery": True,
                        "recovery_incident_id": anchor["incident"]["id"],
                    }
            if not existing and recovery and not metadata.get("after_recovery"):
                newer_question = await (
                    await conn.execute(
                        """SELECT id FROM turns WHERE attempt_id=%s AND speaker='interviewer'
                        AND sequence>(SELECT sequence FROM turns WHERE id=%s)
                        AND metadata->>'action' IN ('ask','probe','move_on','clarify','finish')
                        AND metadata->>'recovery_prompt' IS DISTINCT FROM 'true'
                        AND (heard_text!='' OR COALESCE((metadata->>'playback_ms')::float,0)>=160)
                        LIMIT 1""",
                        (attempt_id, recovery["id"]),
                    )
                ).fetchone()
                if not newer_question:
                    metadata = {
                        **metadata,
                        "after_recovery": True,
                        "recovery_incident_id": recovery["metadata"].get(
                            "recovery_incident_id", recovery["id"]
                        ),
                    }
                    if not metadata.get("answer_to_turn_id") and recovery["metadata"].get("recovery_target"):
                        metadata["answer_to_turn_id"] = recovery["metadata"]["recovery_target"]
            if metadata.get("after_recovery"):
                # A provisional 'please continue' may later grow into a mixed
                # substantive answer. Reclassify the full current capture each time.
                metadata = dict(metadata)
                if recovery_only(text, after_recovery=True):
                    metadata["conversation_kind"] = "recovery"
                    metadata["recovery_resolution"] = "acknowledged"
                elif metadata.get("conversation_kind") == "recovery":
                    metadata.pop("conversation_kind")
                    metadata["recovery_resolution"] = "continued"
                else:
                    metadata["recovery_resolution"] = "continued"
            if existing and (
                existing["metadata"].get("voice_answer_id") != answer_id
                or metadata["voice_revision"] <= existing["metadata"].get("voice_revision", -1)
            ):
                return existing, False
            # Never persist empty provisional checkpoints as phantom candidate turns.
            if not existing and not text.strip():
                return None, False
            if existing and not text.strip() and existing["text"].strip():
                text = existing["text"]
            if metadata.get("after_recovery"):
                await conn.execute(
                    """UPDATE turns SET metadata=jsonb_set(metadata,'{recovery_incident,resolved}','true')
                    WHERE attempt_id=%s AND metadata->'recovery_incident'->>'id'=%s""",
                    (attempt_id, metadata.get("recovery_incident_id")),
                )
            prefix, prefix_segments = "", []
            row_id, row_request = answer_id, request_id
            aliases = [answer_id]
            if existing:
                row_id, row_request = existing["id"], existing["request_id"]
                aliases = existing["metadata"].get("voice_aliases", [answer_id])
                prefix = existing["metadata"].get("voice_prefix", "")
                prefix_segments = existing["metadata"].get("voice_prefix_segments", [])
                if existing["metadata"].get("answer_to_turn_id"):
                    metadata = {**metadata, "answer_to_turn_id": existing["metadata"]["answer_to_turn_id"]}
                if existing["metadata"].get("conversation_kind") == "introduction":
                    metadata = {**metadata, "conversation_kind": "introduction"}
            else:
                prior = await (
                    await conn.execute(
                        "SELECT * FROM turns WHERE attempt_id=%s AND speaker='candidate' ORDER BY sequence DESC LIMIT 1",
                        (attempt_id,),
                    )
                ).fetchone()
                prior_kind = prior["metadata"].get("conversation_kind") if prior else None
                new_kind = metadata.get("conversation_kind")
                prior_target = prior["metadata"].get("answer_to_turn_id") if prior else None
                new_target = metadata.get("answer_to_turn_id")
                targets_compatible = not (prior_target and new_target and prior_target != new_target)
                excluded_kinds = {"thinking", "repeat", "clarification", "recovery", "other"}
                if (
                    prior
                    and prior["text"].strip()
                    and targets_compatible
                    and prior["metadata"].get("completion_state") in {"pending", "held", "complete"}
                    and not prior["metadata"].get("uncertain")
                    and prior_kind not in excluded_kinds
                    and new_kind not in excluded_kinds
                    and not metadata.get("after_recovery")
                    and not (prior_kind == "introduction" and new_kind != "introduction")
                ):
                    heard = await (
                        await conn.execute(
                            """SELECT id FROM turns WHERE attempt_id=%s AND sequence>%s AND speaker='interviewer'
                        AND (((heard_text!='' OR COALESCE((metadata->>'playback_ms')::float,0)>=160) AND metadata->>'action' NOT IN ('wait','listen'))
                        OR metadata->>'action'='finish') LIMIT 1""",
                            (attempt_id, prior["sequence"]),
                        )
                    ).fetchone()
                    if not heard:
                        prefix = prior["text"]
                        prefix_segments = prior["metadata"].get("voice_prefix_segments", []) + prior[
                            "metadata"
                        ].get("recognition_segments", [])
                        row_id, row_request = prior["id"], prior["request_id"]
                        aliases = list(
                            dict.fromkeys(prior["metadata"].get("voice_aliases", []) + [answer_id])
                        )
                        await conn.execute(
                            """UPDATE turns SET metadata=metadata||'{"superseded_by_continuation":true}'
                            WHERE attempt_id=%s AND sequence>%s AND speaker='interviewer' AND heard_text='' AND COALESCE((metadata->>'playback_ms')::float,0)<160""",
                            (attempt_id, prior["sequence"]),
                        )
            text = (prefix + " " + text).strip()
            metadata = {
                **metadata,
                "voice_prefix": prefix,
                "voice_prefix_segments": prefix_segments,
                "voice_aliases": aliases,
                "completion_state": "pending"
                if final and not ending
                else "complete"
                if final
                else "recognizing",
            }
            if not final:
                metadata["unfinished"] = True
            if len(text) > self.settings.max_answer_chars:
                text = text[: self.settings.max_answer_chars]
                metadata.update(uncertain=True, continuation_incomplete=True, text_limit_reached=True)
            elapsed_ms = min(
                elapsed_ms, int((attempt["deadline"] - attempt["started_at"]).total_seconds() * 1000)
            )
            row = await (
                await conn.execute(
                    """INSERT INTO turns(id,attempt_id,request_id,speaker,text,elapsed_ms,metadata)
                VALUES(%s,%s,%s,'candidate',%s,%s,%s)
                ON CONFLICT(attempt_id,request_id) DO UPDATE SET text=excluded.text,
                elapsed_ms=excluded.elapsed_ms,metadata=excluded.metadata RETURNING *""",
                    (row_id, attempt_id, row_request, text, elapsed_ms, Jsonb(metadata)),
                )
            ).fetchone()
            await conn.execute(
                """UPDATE attempts SET revision=revision+1,pending_turn_id=%s,response_state=%s WHERE id=%s""",
                (row["id"], "pending" if final else "recognizing", attempt_id),
            )
            return row, True

    async def resolve_candidate(
        self, attempt_id, owner, turn_id, revision, state, kind=None, wait_seconds=None
    ):
        metadata = {"completion_state": state}
        if state in {"held", "incomplete"}:
            metadata["unfinished"] = True
        if state == "held":
            metadata["wait_seconds"] = wait_seconds
        if kind:
            metadata["conversation_kind"] = kind
        return await self.one(
            """WITH owned AS (SELECT id FROM attempts WHERE id=%s AND owner_id=%s
            AND lease_until>now() AND status='active' AND deadline>now() AND revision=%s FOR UPDATE)
            UPDATE turns t SET metadata=(t.metadata-'unfinished'-'silence_no_response')||%s
            FROM owned WHERE t.id=%s AND t.attempt_id=owned.id RETURNING t.*""",
            (attempt_id, owner, revision, Jsonb(metadata), turn_id),
        )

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
            # Preserve finalized, verified candidate speech that was only awaiting live model
            # classification when the interview closed; keep uncertain/unfinished/held/recognizing incomplete.
            await conn.execute(
                """UPDATE turns SET metadata=metadata||'{"completion_state":"complete"}'
                WHERE attempt_id=%s AND speaker='candidate'
                AND metadata->>'completion_state'='pending'
                AND COALESCE((metadata->>'uncertain')::boolean,false)=false
                AND COALESCE((metadata->>'continuation_incomplete')::boolean,false)=false
                AND COALESCE((metadata->>'unfinished')::boolean,false)=false
                AND COALESCE(metadata->>'acoustic_endpoint','') IN ('complete','wait')
                AND btrim(text)!=''""",
                (attempt_id,),
            )
            await conn.execute(
                """UPDATE turns SET metadata=metadata||'{"completion_state":"incomplete","unfinished":true}'
                WHERE attempt_id=%s AND speaker='candidate' AND metadata->>'completion_state' IN ('pending','held','recognizing')""",
                (attempt_id,),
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
