"""Focused regressions for early replies and evidence integrity; no live providers."""

import asyncio
import json

import httpx
import pytest
from conftest import consent, csrf, heard, login, query
from test_hybrid_turns import Harness
from test_reliability import socket
from test_silence import listening

from backend.config import Settings
from backend.conversation import recovery_only
from backend.evaluation import (
    audit_errors,
    audit_messages,
    eligible_quote,
    evaluate,
    evidence_spans,
    exact_span,
    qualification_targets,
    reconcile_audit_evidence,
    retained_report,
    scoped_audit,
    snap_quotes,
    validate_evidence,
)
from backend.models import AuditCheck, ConditionEvidence, Evidence, EvidenceAudit, NumericEvaluation, Plan
from backend.providers import ProviderError
from backend.recognition import SpeechRecovery
from backend.turn_detection import Endpoint
from backend.voice import SpeechInput
from tests.evaluation_fixtures import accepted_audit
from tests.test_numeric_evaluation import plan, result, turn


def receive_until(ws, predicate):
    events = []
    while True:
        event = ws.receive_json()
        assert event["type"] != "error", event
        events.append(event)
        if predicate(event):
            return events


@pytest.mark.parametrize("relation", ["answer", "continuation", "repeat"])
def test_early_reply_preserves_question_context_and_association(client, monkeypatch, relation):
    harness = Harness(
        client,
        monkeypatch,
        [0.98, 0.98],
        ["The initial account.", "I learned voice agents by building a practical project."],
        [
            {"action": "ask", "required_question_id": "new-tool"},
            {"action": "probe", "input_relation": relation},
        ],
    )
    login(client)
    data = client.get("/api/seed").json()
    data["questions"].append(
        {**data["questions"][0], "id": "new-tool", "text": "Tell me about learning a completely new tool."}
    )
    interview = client.post("/api/interviews", json=data, headers=csrf(client)).json()
    share = client.post(f"/api/interviews/{interview['id']}/publish", json={}, headers=csrf(client)).json()[
        "share_token"
    ]
    attempt = consent(client, share)
    original = client.app.state.speech.stream

    async def speech(text, metric):
        # Realistic audio duration for the progress ceiling, not the 10 ms general fixture.
        async for _ in original(text, metric):
            yield b"\0\0" * 16000

    monkeypatch.setattr(client.app.state.speech, "stream", speech)
    with socket(client, share) as ws:
        heard(ws)
        session = listening(client, attempt["id"])
        initial_id = query(
            client,
            "SELECT id FROM turns WHERE attempt_id=%s AND speaker='interviewer' ORDER BY sequence DESC LIMIT 1",
            (attempt["id"],),
        )[0]["id"]
        harness.feed(session, 4, True)
        harness.feed(session, 25)
        events = receive_until(ws, lambda e: e["type"] == "audio")
        audio = events[-1]
        phrase = next(e for e in events if e["type"] == "phrase")
        # Stale generation and values exceeding sent audio must not manufacture heard text.
        ws.send_json(
            dict(type="playback_progress", generation=-1, phrase_id=audio["phrase_id"], audio_ms=10000)
        )
        ws.send_json(
            dict(
                type="playback_progress",
                generation=audio["generation"],
                phrase_id=audio["phrase_id"],
                audio_ms=350,
            )
        )
        ws.send_json({"type": "interrupt"})
        receive_until(ws, lambda e: e["type"] == "clear")
        harness.feed(session, 4, True)
        harness.feed(session, 25)
        heard(ws)
        listening(client, attempt["id"])
        rows = query(
            client,
            "SELECT * FROM turns WHERE attempt_id=%s AND speaker='candidate' ORDER BY sequence",
            (attempt["id"],),
        )
        assert len(rows) == 2, "A new question reply must not overwrite/append to the old answer."
        assert rows[0]["text"] == "The initial account."
        assert rows[1]["text"] == "I learned voice agents by building a practical project."
        question = query(client, "SELECT * FROM turns WHERE id=%s", (phrase["turn_id"],))[0]
        assert question["heard_text"] == "" and question["metadata"]["playback_ms"] == 350
        assert not question["metadata"].get("superseded_by_continuation")
        assert rows[1]["metadata"]["answer_to_turn_id"] == (
            initial_id if relation == "continuation" else question["id"]
        )
        assert any(
            t["id"] == question["id"] and "not fully confirmed heard" in t["text"]
            for t in harness.calls[-1]["recent_transcript"]
        )
        covered = query(client, "SELECT covered_questions FROM attempts WHERE id=%s", (attempt["id"],))[0][
            "covered_questions"
        ]
        assert ("new-tool" in covered) == (relation == "answer")
        if relation == "repeat":
            assert not evidence_spans(rows[1])


@pytest.mark.parametrize(
    ("proposed", "source"),
    [
        ("value = limit", "value != limit"),
        ("value < limit", "value > limit"),
        ("the probability is 0.5", "the probability is 05"),
        ("I do not retry", "I do retry"),
        ("cost is -5", "cost is 5"),
    ],
)
def test_citation_repair_cannot_change_technical_meaning(proposed, source):
    assert exact_span(proposed, source) is None


def partial_answer():
    prefix = "I would enforce a database unique key."
    return turn(
        "answer",
        prefix + " But if the provider failed I would",
        uncertain=True,
        continuation_incomplete=True,
        completion_state="incomplete",
        recognition_segments=[
            {"capture_id": "good", "state": "final", "text": prefix, "uncertain": False},
            {
                "capture_id": "lost",
                "state": "gap",
                "text": "But if the provider failed I would",
                "uncertain": True,
                "unavailable_range": [32000, 64000],
            },
        ],
    )


def test_partial_evidence_requires_exact_span_and_independent_audit():
    candidate = partial_answer()
    report = result(2)
    assert not validate_evidence(report, plan(), [candidate])
    assert eligible_quote(candidate, report.assessments[0].evidence[0].quote)
    assert not eligible_quote(candidate, "But if the provider failed I would")
    transcript = [dict(candidate, evidence_spans=evidence_spans(candidate))]
    audit = accepted_audit(audit_messages(plan(), report, transcript))
    assert any("independent" in e for e in audit_errors(audit, plan(), report, [candidate]))
    audit.checks[0].conditions[0].gap_independent = True
    assert not audit_errors(audit, plan(), report, [candidate])
    report.assessments[0].rating = 0
    assert validate_evidence(report, plan(), [candidate])
    report.assessments[0].rating = 2
    report.assessments[0].evidence[0].kind = "conflicting"
    assert validate_evidence(report, plan(), [candidate])


async def test_verified_partial_answer_remains_assessable_without_trusting_missing_tail():
    candidate = partial_answer()

    class Models:
        async def structured(self, messages, schema, **kwargs):
            from backend.models import SpanAudit
            from tests.evaluation_fixtures import accepted_span_audit, span_eval_from_report

            if schema is SpanAudit:
                audit = accepted_span_audit(messages)
                audit.checks[0].conditions[0].gap_independent = True
                return audit
            payload = json.loads(messages[1]["content"])
            assert (
                payload["transcript"][0]["evidence_spans"][0]["text"]
                == "I would enforce a database unique key."
            )
            return span_eval_from_report(result(2), messages)

    report = await evaluate(
        Models(), {"plan": plan().model_dump(), "finish_reason": "candidate_end"}, [candidate]
    )
    assert report.scoring.final_score == 50
    assert any("verified" in reason for reason in report.needs_review)


@pytest.mark.parametrize(
    "text",
    ["I think I already answered", "Ok, so this question I already answered, ah, and you are re asking me."],
)
def test_recovery_comments_never_support_technical_ratings(text):
    report = result(1)
    report.assessments[0].evidence[0].quote = text
    assert not evidence_spans(turn("answer", text))
    assert validate_evidence(report, plan(), [turn("answer", text)])
    mixed = turn("answer", "I would enforce a database unique key. " + text)
    assert eligible_quote(mixed, "I would enforce a database unique key.")
    assert not eligible_quote(mixed, text)


def test_descriptive_quote_repair_and_omission_review_are_source_grounded():
    report = result(2)
    report.assessments[0].evidence[0].turn_id = "wrong-id"
    report.assessments[0].evidence[0].quote = "i would enforce a database unique key"
    candidates = [turn("answer", "I would enforce a database. Unique key.")]
    snap_quotes(report, candidates)
    assert not validate_evidence(report, plan(), candidates)
    assert report.assessments[0].evidence[0].turn_id == "answer"
    assert report.assessments[0].evidence[0].quote == "I would enforce a database. Unique key"
    report.assessments[0].rating = None
    report.assessments[0].status = "insufficient_evidence"
    report.assessments[0].evidence = []
    assert audit_errors(EvidenceAudit(), plan(), report, candidates)
    transcript = [dict(candidates[0], evidence_spans=evidence_spans(candidates[0]))]
    audit = accepted_audit(audit_messages(plan(), report, transcript))
    assert not audit_errors(audit, plan(), report, candidates)
    audit.checks[0].reviewed_turn_ids = []
    assert audit_errors(audit, plan(), report, candidates)


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (200, {"success": True, "transcript": "   "}, "stt_recovery_empty"),
        (200, {"success": True, "truncated": True, "transcript": "cut"}, "stt_recovery_truncated"),
        (200, [], "stt_recovery_invalid"),
        (200, {"success": True, "transcript": 123}, "stt_recovery_invalid"),
    ],
)
async def test_speech_recovery_classifies_provider_responses(status, body, expected):
    recovery = SpeechRecovery(Settings(gnani_key="fixture"))

    def handler(request):
        return httpx.Response(status, json=body)

    await recovery.client.aclose()
    recovery.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(ProviderError) as exc:
            await recovery.transcribe(b"\x01\x00" * 1600)
        assert exc.value.code == expected
    finally:
        await recovery.close()


async def test_speech_recovery_http_error_is_failed_not_timeout():
    recovery = SpeechRecovery(Settings(gnani_key="fixture"))

    def handler(request):
        raise httpx.ConnectError("boom", request=request)

    await recovery.client.aclose()
    recovery.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(ProviderError) as exc:
            await recovery.transcribe(b"\x01\x00" * 1600)
        assert exc.value.code == "stt_recovery_failed"
    finally:
        await recovery.close()


@pytest.mark.parametrize(
    ("text", "after_recovery", "expected"),
    [
        ("I don't know what was lost", True, True),
        ("Sure, I think I spoke everything. I don't know what was lost.", False, True),
        ("The connection dropped because TCP timed out.", False, False),
        ("The connection dropped because TCP timed out.", True, False),
        ("I already answered, but models learn from data.", False, False),
        ("I already answered, but models learn from data.", True, False),
    ],
)
def test_recovery_classification_respects_technical_content(text, after_recovery, expected):
    assert recovery_only(text, after_recovery=after_recovery) is expected


def test_short_meaningful_answer_and_empty_captures_do_not_loop(client, monkeypatch):
    harness = Harness(
        client,
        monkeypatch,
        [0.98, 0.98, 0.98],
        ["LRU cache", ProviderError("empty_transcript"), ProviderError("empty_transcript")],
        [{"action": "probe", "input_relation": "answer"}],
    )
    login(client)
    data = client.get("/api/seed").json()
    interview = client.post("/api/interviews", json=data, headers=csrf(client)).json()
    share = client.post(f"/api/interviews/{interview['id']}/publish", json={}, headers=csrf(client)).json()[
        "share_token"
    ]
    attempt = consent(client, share)

    class EmptyRecovery:
        async def transcribe(self, pcm):
            raise ProviderError("stt_recovery_empty")

    with socket(client, share) as ws:
        heard(ws)
        session = listening(client, attempt["id"])
        session.input.recovery = EmptyRecovery()
        harness.feed(session, 4, True)
        harness.feed(session, 25)
        heard(ws)
        listening(client, attempt["id"])
        harness.feed(session, 4, True)
        harness.feed(session, 25)
        harness.feed(session, 4, True)
        harness.feed(session, 25)
        client.portal.call(asyncio.sleep, 0.05)
        rows = query(
            client,
            "SELECT text, metadata FROM turns WHERE attempt_id=%s AND speaker='candidate' ORDER BY sequence",
            (attempt["id"],),
        )
        assert [r["text"] for r in rows] == ["LRU cache"]
        assert not rows[0]["metadata"].get("continuation_incomplete")
        assert len(harness.calls) == 1
        prompts = query(
            client,
            "SELECT metadata FROM turns WHERE attempt_id=%s AND speaker='interviewer' AND metadata->>'recovery_prompt'='true'",
            (attempt["id"],),
        )
        assert prompts == []


def test_genuine_empty_gap_prompts_once_and_does_not_loop(client, monkeypatch):
    harness = Harness(
        client,
        monkeypatch,
        [0.98, 0.98],
        [ProviderError("stt_failed"), ProviderError("stt_failed")],
        [],
    )
    login(client)
    data = client.get("/api/seed").json()
    interview = client.post("/api/interviews", json=data, headers=csrf(client)).json()
    share = client.post(f"/api/interviews/{interview['id']}/publish", json={}, headers=csrf(client)).json()[
        "share_token"
    ]
    attempt = consent(client, share)

    class EmptyRecovery:
        async def transcribe(self, pcm):
            raise ProviderError("stt_recovery_empty")

    with socket(client, share) as ws:
        heard(ws)
        session = listening(client, attempt["id"])
        session.input.recovery = EmptyRecovery()
        harness.feed(session, 4, True)
        harness.feed(session, 25)
        first = []
        while True:
            event = ws.receive_json()
            first.append(event)
            if event["type"] == "phrase_end":
                ws.send_json(
                    {"type": "played", "generation": event["generation"], "phrase_id": event["phrase_id"]}
                )
            if event["type"] == "response_end":
                ws.send_json(
                    {"type": "delivered", "generation": event["generation"], "turn_id": event["turn_id"]}
                )
                break
        assert not any(e["type"] == "phrase" and "could not be captured" in e["text"] for e in first)
        assert any(e["type"] == "error" and e["code"] == "stt_failed" for e in first)
        while True:
            ev = ws.receive_json()
            if ev["type"] == "completed":
                assert ev["finish_reason"] == "capture_unavailable_exhausted"
                break
        assert not query(
            client,
            "SELECT id FROM turns WHERE attempt_id=%s AND speaker='candidate'",
            (attempt["id"],),
        )
        prompts = query(
            client,
            "SELECT id FROM turns WHERE attempt_id=%s AND speaker='interviewer' AND metadata->>'recovery_prompt'='true'",
            (attempt["id"],),
        )
        assert len(prompts) == 0


async def test_rotation_preserves_inflight_endpoint_decision_and_speech_cancels_stale():
    started = asyncio.Event()
    release = asyncio.Event()

    class VAD:
        def probability(self, frame):
            return 0.9 if frame[0] else 0.0

    class SlowEndpoint:
        available = True

        async def assess(self, pcm):
            started.set()
            await release.wait()
            return Endpoint("COMPLETE", 12, 0.95)

    class RotatingCapture:
        def __init__(self):
            self.voice_record = {
                "capture_id": "c1",
                "state": "open",
                "start_sample": 0,
                "end_sample": 0,
                "events": [],
            }

        def feed(self, frame):
            pass

        def end(self):
            pass

        async def finish(self):
            return "recognized answer", {"source": "gnani", "uncertain": False}

        async def close(self):
            pass

    answers = []

    async def noop(*_args, **_kwargs):
        pass

    async def on_result(text, metadata):
        answers.append((text, metadata))

    speech = SpeechInput(
        Settings(smart_turn_enabled=True), noop, on_result, noop, noop, vad=VAD(), endpoint=SlowEndpoint()
    )
    speech.capture = RotatingCapture()
    speech.in_speech = False
    speech.version = 1
    speech.decision = asyncio.create_task(speech.decide(1, b"\x00" * 1024))
    await started.wait()
    speech.end_capture("segment")
    assert not speech.decision.cancelled() and speech.transport_pending
    release.set()
    await speech.decision
    await asyncio.gather(*list(speech.finalizers))
    assert answers and answers[0][0] == "recognized answer"
    assert not speech.transport_pending
    # Stale decision must still be cancelled when genuine speech resumes.
    started.clear()
    release.clear()
    speech.capture = RotatingCapture()
    speech.silence = 0.5
    speech.version = 2
    stale = asyncio.create_task(speech.decide(2, b"\x00" * 1024))
    speech.decision = stale
    await started.wait()
    await speech.feed(b"\x01\x00" * 512)
    await asyncio.sleep(0)
    assert stale.cancelled()
    await speech.close()


def test_save_voice_answer_respects_targets_and_never_creates_empty_phantom(client):
    login(client)
    data = client.get("/api/seed").json()
    interview = client.post("/api/interviews", json=data, headers=csrf(client)).json()
    share = client.post(f"/api/interviews/{interview['id']}/publish", json={}, headers=csrf(client)).json()[
        "share_token"
    ]
    attempt = consent(client, share)
    with socket(client, share) as ws:
        heard(ws)
        owner_id = query(client, "SELECT owner_id FROM attempts WHERE id=%s", (attempt["id"],))[0]["owner_id"]

        async def run():
            store = client.app.state.store
            empty, created = await store.save_voice_answer(
                attempt["id"],
                owner_id,
                "   ",
                100,
                {"voice_answer_id": "v-empty", "voice_revision": 1, "answer_to_turn_id": "q1"},
                final=False,
            )
            assert empty is None and not created
            first, c1 = await store.save_voice_answer(
                attempt["id"],
                owner_id,
                "Use a unique key.",
                200,
                {"voice_answer_id": "v1", "voice_revision": 1, "answer_to_turn_id": "q1", "uncertain": True},
                final=True,
            )
            assert first and c1
            assert not first["metadata"].get("continuation_incomplete")
            keep, _ = await store.save_voice_answer(
                attempt["id"],
                owner_id,
                "",
                300,
                {"voice_answer_id": "v1", "voice_revision": 2, "answer_to_turn_id": "q1"},
                final=True,
            )
            assert keep["id"] == first["id"] and keep["text"] == "Use a unique key."
            second, _ = await store.save_voice_answer(
                attempt["id"],
                owner_id,
                "Different question reply.",
                400,
                {"voice_answer_id": "v2", "voice_revision": 1, "answer_to_turn_id": "q2"},
                final=True,
            )
            assert second["id"] != first["id"]
            rec, _ = await store.save_voice_answer(
                attempt["id"],
                owner_id,
                "I don't know what was lost",
                500,
                {
                    "voice_answer_id": "v3",
                    "voice_revision": 1,
                    "answer_to_turn_id": "q2",
                    "conversation_kind": "recovery",
                    "after_recovery": True,
                },
                final=True,
            )
            assert rec["id"] != second["id"]

        client.portal.call(run)


def test_evidence_continuity_across_adjacent_verified_segments_and_hard_boundaries():
    # Adjacent verified finals merge even without terminal punctuation.
    adjacent = turn(
        "t1",
        "I enforce a unique key at the database level",
        uncertain=True,
        recognition_segments=[
            {"capture_id": "a", "state": "final", "text": "I enforce a unique key", "uncertain": False},
            {"capture_id": "b", "state": "final", "text": "at the database level", "uncertain": False},
        ],
    )
    assert eligible_quote(adjacent, "I enforce a unique key at the database level")
    # Real gap blocks merging.
    gapped = turn(
        "t2",
        "I enforce a unique key at the database level",
        uncertain=True,
        recognition_segments=[
            {"capture_id": "a", "state": "final", "text": "I enforce a unique key", "uncertain": False},
            {"capture_id": "g", "state": "gap", "text": "", "uncertain": True, "unavailable_range": [10, 20]},
            {"capture_id": "b", "state": "final", "text": "at the database level", "uncertain": False},
        ],
    )
    assert eligible_quote(gapped, "I enforce a unique key")
    assert not eligible_quote(gapped, "unique key at the database")
    # Conflicting final and ambiguous boundary block merging.
    conflicted = turn(
        "t3",
        "First clean part. Conflicted part.",
        uncertain=True,
        recognition_segments=[
            {"capture_id": "a", "state": "final", "text": "First clean part.", "uncertain": False},
            {
                "capture_id": "b",
                "state": "final",
                "text": "Conflicted part.",
                "uncertain": False,
                "conflicting_final_seen": True,
            },
        ],
    )
    assert eligible_quote(conflicted, "First clean part.")
    assert not eligible_quote(conflicted, "Conflicted part.")
    ambiguous = turn(
        "t4",
        "Part one. Part two.",
        uncertain=True,
        recognition_segments=[
            {
                "capture_id": "a",
                "state": "recovered",
                "text": "Part one. Part two.",
                "uncertain": False,
                "boundary_ambiguous": True,
                "recovery_parts": [{"text": "Part one."}, {"text": "Part two."}],
            }
        ],
    )
    assert eligible_quote(ambiguous, "Part one.")
    assert not eligible_quote(ambiguous, "Part one. Part two.")


async def test_qualification_ids_reconciled_evidence_retained_narrative_and_clean_warnings():
    base = plan().model_dump()
    base["qualifications"] = ["Two years working with PostgreSQL"]
    frozen = Plan.model_validate(base)
    qids = qualification_targets(frozen)
    assert qids == {"qual_1": "Two years working with PostgreSQL"}
    first_report = NumericEvaluation.model_validate(
        {
            **result(3).model_dump(),
            "summary": "Strong idempotency design with clear reconciliation.",
            "strengths": ["Database unique constraint prevents duplicates."],
            "gaps": [],
            "qualifications": [
                {
                    "requirement": "Two years working with PostgreSQL",
                    "status": "self_reported",
                    "turn_id": "ans",
                    "quote": "database unique key",
                }
            ],
        }
    )
    assert first_report.assessments[0].evidence[0].quote == "I would enforce a database unique key."
    # Check deterministic qual_1 resolution in scoped_audit and evidence reconciliation.
    candidate_exact = turn(
        "ans",
        "I would enforce a database unique key. I pass the same idempotency key to the provider. I reconcile timeouts with a job.",
    )
    audit = EvidenceAudit(
        checks=[
            AuditCheck(
                target="criterion",
                reviewed_turn_ids=["ans"],
                identity=frozen.competencies[0].id,
                description=frozen.competencies[0].meets,
                conditions=[
                    ConditionEvidence(
                        condition="Uses a durable unique key or atomic write",
                        basis="direct",
                        evidence=[
                            Evidence(
                                turn_id="ans",
                                quote="I would enforce a database unique key.",
                                supports="Explains durable uniqueness.",
                            )
                        ],
                    ),
                    ConditionEvidence(
                        condition="provider idempotency to make retries safe",
                        basis="direct",
                        evidence=[
                            Evidence(
                                turn_id="ans",
                                quote="I pass the same idempotency key to the provider.",
                                supports="Explains provider idempotency.",
                            ),
                            Evidence(
                                turn_id="ans",
                                quote="I reconcile timeouts with a job.",
                                supports="Shows timeout reconciliation.",
                                kind="supporting",
                            ),
                        ],
                    ),
                ],
            ),
            AuditCheck(
                target="qualification",
                identity="qual_1",
                description="Two years working with PostgreSQL",
                conditions=[
                    ConditionEvidence(
                        condition="Two years working with PostgreSQL",
                        basis="missing",
                        evidence=[],
                    )
                ],
            ),
        ]
    )
    issues = scoped_audit(audit, frozen, first_report, [candidate_exact])
    assert ("criterion", frozen.competencies[0].id) not in issues
    assert ("qualification", "Two years working with PostgreSQL") in issues
    reconciled = first_report.assessments[0].model_copy(deep=True)
    reconcile_audit_evidence(reconciled, audit, [candidate_exact])
    assert any(e.quote == "I reconcile timeouts with a job." for e in reconciled.evidence)
    retained = retained_report(
        frozen,
        first_report,
        {frozen.competencies[0].id: reconciled},
        {},
        issues,
    )
    assert retained.summary == "Strong idempotency design with clear reconciliation."
    assert retained.strengths == ["Database unique constraint prevents duplicates."]
    assert any(
        "Unresolved qualification Two years working with PostgreSQL" in r for r in retained.needs_review
    )

    # Verify repaired Pass-1 errors stay out of needs_review and clean disruptions don't escalate.
    calls = {"n": 0}

    class Models:
        async def structured(self, messages, schema, **kwargs):
            from backend.models import SpanAudit
            from tests.evaluation_fixtures import accepted_span_audit, span_eval_from_report

            if schema is SpanAudit:
                return accepted_span_audit(messages)
            calls["n"] += 1
            if calls["n"] == 1:
                bad = result(3)
                bad.assessments[0].evidence[0].quote = "invented quote"
                return span_eval_from_report(bad, messages)
            good = result(3)
            good.assessments[0].evidence[0].turn_id = "ans"
            return span_eval_from_report(good, messages)

    clean = await evaluate(
        Models(),
        {
            "id": "offline-clean",
            "plan": plan().model_dump(),
            "finish_reason": "interviewer_complete",
            "covered_questions": [q.id for q in plan().questions],
            "disruption_count": 2,
        },
        [candidate_exact],
    )
    assert clean.scoring.final_score == 75
    assert not any("Pass 1" in r for r in clean.needs_review)
    assert not any("service disruption" in r for r in clean.needs_review)
    assert len(clean.needs_review) == len(set(clean.needs_review))


def test_clarify_action_does_not_restrict_technical_candidate_evidence(client, monkeypatch):
    harness = Harness(
        client,
        monkeypatch,
        [0.98],
        ["I use idempotency keys backed by a unique database constraint."],
        [{"action": "clarify", "input_relation": "answer"}],
    )
    login(client)
    data = client.get("/api/seed").json()
    interview = client.post("/api/interviews", json=data, headers=csrf(client)).json()
    share = client.post(f"/api/interviews/{interview['id']}/publish", json={}, headers=csrf(client)).json()[
        "share_token"
    ]
    attempt = consent(client, share)
    with socket(client, share) as ws:
        heard(ws)
        session = listening(client, attempt["id"])
        harness.feed(session, 4, True)
        harness.feed(session, 25)
        heard(ws)
        listening(client, attempt["id"])
        row = query(
            client,
            "SELECT * FROM turns WHERE attempt_id=%s AND speaker='candidate' ORDER BY sequence DESC LIMIT 1",
            (attempt["id"],),
        )[0]
        assert row["metadata"].get("conversation_kind") is None
        assert eligible_quote(row, "idempotency keys backed by a unique database constraint")
