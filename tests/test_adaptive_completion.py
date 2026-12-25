"""Synthetic regression shaped by ebdda167: three answers cannot be a finish checklist."""

import asyncio
import json

import pytest

from backend.controller import CLOSING, live_context
from backend.controller import action_stream as raw_action_stream
from backend.models import Competency, CompletionAudit, Plan, Question


async def action_stream(*args, **kwargs):
    async for event in raw_action_stream(*args, **kwargs):
        if event[0] != "completion_review":
            yield event


def supported_audit(payload):
    checks = []
    for target in payload["targets"]:
        question = next(
            q
            for q in reversed(payload["questions"])
            if q["objective_id"] == target["competency_id"] and q["answered_by"]
        )
        answer = next(a for a in payload["candidate_answers"] if a["id"] == question["answered_by"][-1])
        checks.append(
            dict(
                competency_id=target["competency_id"],
                anchor=target["anchor"],
                disposition="supported",
                conditions=[
                    dict(
                        condition=condition,
                        basis="direct",
                        evidence=[
                            dict(
                                turn_id=answer["id"],
                                quote=answer["evidence_spans"][0]["text"],
                                supports="Independent reasoning establishes this published condition.",
                            )
                        ],
                    )
                    for condition in target["mandatory_conditions"]
                ],
            )
        )
    return CompletionAudit(
        decision="finish",
        reason="All published aspects have independently supported candidate evidence.",
        checks=checks,
    )


def frozen_plan():
    return Plan(
        role="Junior AI Engineer",
        level="Junior",
        duration_seconds=900,
        follow_up_depth=2,
        competencies=[
            Competency(
                id="ml",
                name="Foundational AI Concepts",
                expectation="Explain learning paradigms and model evaluation.",
                below="Confuses learning paradigms.",
                meets="Distinguishes model types and evaluation metrics.",
                exceeds="Explains practical metric trade-offs.",
            ),
            Competency(
                id="python",
                name="Python and API Integration",
                expectation="Explain Python API requests, JSON handling and validation.",
                below="Cannot explain JSON handling.",
                meets="Parses and validates an API response.",
                exceeds="Handles invalid responses and rate limits.",
            ),
            Competency(
                id="prompt",
                name="Prompt Engineering",
                expectation="Structure prompts and verify outputs.",
                below="Cannot structure a prompt.",
                meets="Explains clear prompts and validation.",
                exceeds="Explains practical iteration and failure handling.",
            ),
        ],
        questions=[
            Question(
                id="q1",
                text="Explain supervised and unsupervised learning with examples?",
                competency_ids=["ml"],
                expected_seconds=60,
            ),
            Question(
                id="q2",
                text="How would you handle a JSON API response in Python?",
                competency_ids=["python"],
                expected_seconds=60,
            ),
            Question(
                id="q3",
                text="How would you prompt an LLM for consistent JSON?",
                competency_ids=["prompt"],
                expected_seconds=90,
            ),
        ],
    )


def exchange(cid, identity, text, answer, *, action="ask", required=None, **meta):
    return [
        dict(
            id=identity,
            speaker="interviewer",
            text=text,
            heard_text=text,
            delivery="delivered",
            metadata=dict(action=action, objective_id=cid, required_question_id=required),
        ),
        dict(
            id=identity + "-a",
            speaker="candidate",
            text=answer,
            metadata=dict(answer_to_turn_id=identity, completion_state="complete", **meta),
        ),
    ]


def three_answers(plan):
    answers = [
        "One uses labeled data, the other unlabeled data.",
        "I would parse JSON and use Pydantic.",
        "I would provide a JSON example and validate the result.",
    ]
    return sum(
        [
            exchange(c.id, q.id, q.text, a, required=q.id)
            for c, q, a in zip(plan.competencies, plan.questions, answers)
        ],
        [],
    )


def context(plan, turns, **overrides):
    state = dict(
        coverage_authoritative=True,
        remaining_seconds=660,
        covered_questions=[q.id for q in plan.questions],
        elicited_competencies=[c.id for c in plan.competencies],
        permitted_actions=["ask", "probe", "clarify", "move_on", "finish", "wait", "listen", "repeat"],
    )
    state.update(overrides)
    messages = live_context({"plan": plan.model_dump()}, turns, state)
    return state, messages


def review(plan, **overrides):
    return [
        dict(
            competency_id=c.id,
            disposition="sufficient",
            answer_ids=[q.id + "-a"],
            reason="The comprehensive answer explains the published expectations and practical trade-offs.",
            **overrides.get(c.id, {}),
        )
        for c, q in zip(plan.competencies, plan.questions)
    ]


class Provider:
    def __init__(self, header, audit=None):
        self.header, self.calls, self.closed = header, [], []
        self.audit, self.audit_calls = audit, []

    async def stream(self, messages, provider="groq"):
        self.calls.append(provider)
        try:
            yield json.dumps(self.header)
            raise AssertionError("Generated closing must not be consumed, persisted or spoken")
        finally:
            self.closed.append(provider)

    async def structured(self, messages, schema, **kwargs):
        assert self.closed == self.calls, "The live provider permit must be released before reviewing"
        assert schema is CompletionAudit and kwargs == {"background": False, "compact_schema": True}
        payload = json.loads(messages[1]["content"])
        self.audit_calls.append(payload)
        if self.audit:
            return self.audit(payload)
        target = payload["targets"][0]
        return CompletionAudit(
            decision="continue",
            competency_id=target["competency_id"],
            anchor=target["anchor"],
            question=self.header.get("continuation_question")
            or "How would you check that the proposed approach works in practice?",
            reason="Relevant published aspects remain untested despite correct primary answers.",
        )


@pytest.mark.parametrize("provider", ["groq", "gemini"])
@pytest.mark.parametrize(
    "case", ["missing", "brief", "false_evidence", "primary_only_ceiling", "question_skip"]
)
async def test_early_finish_redirects_to_meaningful_depth_before_any_closing(provider, case):
    plan = frozen_plan()
    turns = three_answers(plan)
    header = dict(
        action="finish",
        objective_id="ml",
        continuation_question="How would you decide whether a trained model works well on new data?",
    )
    if case == "brief":
        header["completion_review"] = review(plan)
        header["completion_review"][0]["disposition"] = "open"
        header["completion_review"][0]["reason"] = (
            "Correct definition, but evaluation and practical application remain untested."
        )
    elif case == "false_evidence":
        header["completion_review"] = review(plan)
        header["completion_review"][0]["answer_ids"] = ["invented-answer"]
    elif case == "primary_only_ceiling":
        header["completion_review"] = review(plan)
        header["completion_review"][0]["disposition"] = "exhausted"
    elif case == "question_skip":
        turns[1]["text"] = "Please skip this question."
        header["completion_review"] = review(plan)
        header["completion_review"][0]["disposition"] = "declined"
    state, messages = context(plan, turns)
    model = Provider(header)
    events = [e async for e in action_stream(model, messages, state, plan, provider=provider)]
    assert events[0][1].action == "move_on" and events[0][1].objective_id == "ml"
    assert events[1][1] == header["continuation_question"]
    assert all(CLOSING not in str(e) for e in events)
    assert model.calls == model.closed == [provider]
    assert state["finish_guard"] == "redirected_to_exploration"
    assert all(not fact["adaptive_answer_ids"] for fact in state["exploration"])


@pytest.mark.parametrize("provider", ["groq", "gemini"])
@pytest.mark.parametrize(
    "case", ["comprehensive", "repeated_difficulty", "topic_skip", "deadline", "candidate_end", "little_time"]
)
async def test_evidence_linked_early_completion_and_legitimate_exceptions(provider, case):
    plan = frozen_plan()
    turns = three_answers(plan)
    # One comprehensive answer can establish breadth; there is no minimum question count.
    turns[1]["text"] = (
        "Labels distinguish supervised learning. I separate train and test sets and compare precision and recall for asymmetric costs."
    )
    turns[3]["text"] = (
        "I check status, parse the response JSON, validate types with Pydantic, and handle invalid payloads and rate limits."
    )
    turns[5]["text"] = (
        "I define the output schema, provide examples, validate outputs, then iterate on failed cases without trusting prompt compliance."
    )
    reviews = review(plan)
    overrides = {}
    if case == "repeated_difficulty":
        turns[1]["text"] = "I don't know how to evaluate a model."
        turns += exchange(
            "ml",
            "depth",
            "How would you check the predictions on a new dataset?",
            "I am still unsure and cannot explain how I would check the predictions.",
            action="probe",
        )
        reviews[0].update(
            disposition="exhausted",
            answer_ids=["q1-a", "depth-a"],
            reason="A neutral practical opportunity confirmed the present limit; no useful different line remains at this level.",
        )
    elif case == "topic_skip":
        turns[1]["text"] = "Please skip this topic; I am not familiar with machine learning."
        reviews[0].update(
            disposition="declined",
            reason="The candidate explicitly declined this whole topic; other competencies have substantive evidence.",
        )
    elif case == "deadline":
        overrides["remaining_seconds"] = 0
    elif case == "candidate_end":
        overrides["candidate_requested_end"] = True
    elif case == "little_time":
        overrides["remaining_seconds"] = 25
    state, messages = context(plan, turns, **overrides)
    header = dict(action="finish", objective_id="ml")
    if case not in {"deadline", "candidate_end", "little_time"}:
        header["completion_review"] = reviews
    model = Provider(header, audit=supported_audit)
    events = [e async for e in action_stream(model, messages, state, plan, provider=provider)]
    assert events[0][1].action == "finish" and events[1][1] == CLOSING
    assert model.calls == model.closed == [provider]


@pytest.mark.parametrize("provider", ["groq", "gemini"])
async def test_noise_recovery_unheard_and_incomplete_answers_cannot_justify_saturation(provider):
    plan = frozen_plan()
    for bad in [dict(uncertain=True), dict(conversation_kind="recovery"), dict(unfinished=True)]:
        turns = three_answers(plan)
        turns[1]["metadata"].update(bad)
        state, messages = context(plan, turns)
        model = Provider(dict(action="finish", objective_id="ml", completion_review=review(plan)))
        events = [e async for e in action_stream(model, messages, state, plan, provider=provider)]
        assert events[0][1].action == "move_on"


def test_prompt_retains_candidate_support_rubric_and_time_without_a_question_quota():
    plan = frozen_plan()
    state, messages = context(plan, three_answers(plan))
    assert state["finish_review_required"]
    assert "correct but brief" in messages[0]["content"]
    assert "neutral clarification" in messages[0]["content"]
    assert "Do not pad time or impose question quotas" in messages[0]["content"]
    comps = json.loads(messages[1]["content"])["competencies"]
    assert {c["id"] for c in comps} == {c.id for c in plan.competencies}
    assert all(not ({"below", "limited", "partial"} & set(c)) for c in comps)
    active_id = state.get("objective_id") or (state.get("answer_context") or {}).get("objective_id")
    if active_id:
        active = next(c for c in comps if c["id"] == active_id)
        assert active["meets"] and active["exceeds"]


@pytest.mark.parametrize("provider", ["groq", "gemini"])
async def test_broad_skip_is_respected_but_tool_unfamiliarity_does_not_waive_a_competency(provider):
    plan = frozen_plan()
    turns = three_answers(plan)
    turns[1]["text"] = "Please skip this topic."
    turns[3]["text"] = "I am not familiar with that validation library, but I can explain JSON parsing."
    state, messages = context(plan, turns)
    assert not state["exploration"][1]["declined_answer_ids"]
    model = Provider(
        dict(
            action="finish",
            objective_id="python",
            continuation_question="How would you check the parsed response before using its values?",
        )
    )
    events = [e async for e in action_stream(model, messages, state, plan, provider=provider)]
    assert events[0][1].action == "move_on" and events[0][1].objective_id == "python"
    assert "parsed response" in events[1][1]


@pytest.mark.parametrize("provider", ["groq", "gemini"])
async def test_completion_cannot_take_the_floor_from_an_unfinished_continuation(provider):
    plan = frozen_plan()
    state, messages = context(plan, three_answers(plan), turn_completion_required=True)
    model = Provider(
        dict(
            action="finish", objective_id="ml", input_relation="continuation", completion_review=review(plan)
        )
    )
    events = [e async for e in action_stream(model, messages, state, plan, provider=provider)]
    assert len(events) == 1 and events[0][1].action == "listen"


@pytest.mark.parametrize("provider", ["groq", "gemini"])
@pytest.mark.parametrize(
    "defect",
    [
        "missing_anchor",
        "invented_quote",
        "inferred",
        "duplicate",
        "unasked_ceiling",
        "unavailable",
        "timeout",
    ],
)
async def test_unverified_finish_audit_cannot_reinstate_the_shallow_sufficiency_bypass(provider, defect):
    from backend.providers import ProviderError

    plan = frozen_plan()
    state, messages = context(plan, three_answers(plan))

    def invalid(payload):
        if defect == "unavailable":
            raise ProviderError("minute_quota")
        if defect == "timeout":
            raise TimeoutError
        audit = supported_audit(payload)
        if defect == "missing_anchor":
            audit.checks.pop()
        elif defect == "invented_quote":
            audit.checks[0].conditions[0].evidence[0].quote = "Words the candidate never said."
        elif defect == "inferred":
            audit.checks[0].conditions[0].basis = "inferred"
        elif defect == "duplicate":
            audit.checks.append(audit.checks[0])
        elif defect == "unasked_ceiling":
            audit.checks[0].disposition = "ceiling"
            audit.checks[0].question_ids = ["never-asked"]
        return audit

    model = Provider(dict(action="finish", objective_id="ml", completion_review=review(plan)), audit=invalid)
    # Without a model-generated continuation, never emit CLOSING or a canned template;
    # raise retryable response_delayed with regeneration feedback for a fresh LLM question.
    with pytest.raises(ProviderError):
        _ = [e async for e in action_stream(model, messages, state, plan, provider=provider)]
    assert state.get("generation_feedback")
    assert len(model.audit_calls) == 1 and model.closed == [provider]


@pytest.mark.parametrize("provider", ["groq", "gemini"])
async def test_unasked_higher_anchor_gets_a_natural_followup_even_when_live_interviewer_claims_sufficient(
    provider,
):
    plan = frozen_plan()
    state, messages = context(plan, three_answers(plan))

    def find_headroom(payload):
        assert any(t["competency_id"] == "python" and t["anchor"] == "exceeds" for t in payload["targets"])
        return CompletionAudit(
            decision="continue",
            competency_id="python",
            anchor="exceeds",
            question="What would your application do if the external service returned an unusable response?",
            reason="JSON parsing was explained; the published invalid-response handling condition has not been elicited.",
        )

    model = Provider(
        dict(action="finish", objective_id="prompt", completion_review=review(plan)), audit=find_headroom
    )
    events = [e async for e in action_stream(model, messages, state, plan, provider=provider)]
    assert events[0][1].objective_id == "python" and "unusable response" in events[1][1]
    assert state["completion_audit"]["anchor"] == "exceeds"


async def test_simultaneous_reviews_release_the_shared_live_permits_before_requesting_review():
    permits = asyncio.Semaphore(2)
    live_started = asyncio.Event()
    count = 0

    class SharedProvider(Provider):
        async def stream(self, messages, provider="gemini"):
            nonlocal count
            async with permits:
                count += 1
                if count == 2:
                    live_started.set()
                await live_started.wait()
                yield json.dumps(self.header)

        async def structured(self, messages, schema, **kwargs):
            async with permits:
                return CompletionAudit(
                    decision="continue",
                    competency_id="python",
                    anchor="exceeds",
                    question="What would your application do if the response could not be used?",
                    reason="The published invalid-response handling condition remains untested.",
                )

    async def run_one():
        plan = frozen_plan()
        state, messages = context(plan, three_answers(plan))
        model = SharedProvider(dict(action="finish", objective_id="ml"))
        return [e async for e in action_stream(model, messages, state, plan, provider="gemini")]

    async with asyncio.timeout(1):
        results = await asyncio.gather(run_one(), run_one())
    assert all(result[0][1].action == "move_on" for result in results)
    assert permits._value == 2


async def test_candidate_interruption_cancels_review_before_any_question_or_closing_is_emitted():
    entered, cancelled = asyncio.Event(), asyncio.Event()

    class WaitingProvider(Provider):
        async def structured(self, *args, **kwargs):
            try:
                entered.set()
                await asyncio.Event().wait()
            finally:
                cancelled.set()

    plan = frozen_plan()
    state, messages = context(plan, three_answers(plan))
    model = WaitingProvider(dict(action="finish", objective_id="ml"))
    emitted = []

    async def consume():
        async for event in action_stream(model, messages, state, plan):
            emitted.append(event)

    task = asyncio.create_task(consume())
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cancelled.is_set() and not emitted and model.closed == ["groq"]


async def test_cached_completion_review_avoids_live_llm_wait():
    from backend.exploration import audit_completion

    plan = frozen_plan()
    state = {
        "remaining_seconds": 300,
        "cached_completion_review": {
            "source_turn_id": "a1",
            "revision": 3,
            "plan_version_id": "pv1",
            "attention_id": None,
            "question": None,
            "audit": {"decision": "finish", "reason": "All aspects verified."},
            "finish_guard": "anchor_reviewed",
            "generation_feedback": None,
        },
    }

    class NeverCalled:
        async def structured(self, *args, **kwargs):
            raise AssertionError("Cached review should avoid calling the model")

    metrics = []

    async def metric(name, value):
        metrics.append((name, value))

    criterion, question = await audit_completion(NeverCalled(), [], state, plan, metric=metric)
    assert (criterion, question) == (None, None)
    assert state["finish_guard"] == "anchor_reviewed"
    assert ("completion_review_cache_hit", 1) in metrics


async def test_sync_completion_review_skips_when_reply_reserve_leaves_insufficient_time():
    from backend.exploration import audit_completion

    plan = frozen_plan()
    state, _ = context(plan, three_answers(plan))
    state["completion_review_remaining"] = lambda: 0.8  # e.g., 4.3s left - 3.5s reply_reserve
    state["completion_review_timeout"] = 5.5

    class NeverCalled:
        async def structured(self, *args, **kwargs):
            raise AssertionError("Review must skip cleanly instead of starving live reply")

    metrics = []

    async def metric(name, value):
        metrics.append((name, value))

    await audit_completion(NeverCalled(), [], state, plan, metric=metric)
    assert state["completion_audit"]["validation"] == "review_skipped_budget"
    assert ("completion_review_unavailable", 1) in metrics


async def test_move_on_with_exhausted_slots_verifies_and_finishes_before_audio():
    from backend.models import build_live_turn_schema

    plan = frozen_plan().model_copy(update={"follow_up_depth": 0})
    state, messages = context(plan, three_answers(plan))
    state["cached_completion_review"] = {
        "source_turn_id": "a3",
        "revision": 4,
        "plan_version_id": "pv1",
        "attention_id": None,
        "question": None,
        "audit": {"decision": "finish", "reason": "All aspects covered."},
        "finish_guard": "anchor_reviewed",
        "generation_feedback": None,
    }
    schema = build_live_turn_schema(plan, state)
    assert "ONLY allowed when action='finish'" in schema["properties"]["spoken_text"]["description"]

    model = Provider(
        dict(
            action="move_on",
            objective_id="prompt",
            input_relation="answer",
            assessment_anchor="meets",
            spoken_text="Thank you for your time today.",
        )
    )
    metrics = []

    async def metric(name, value):
        metrics.append((name, value))

    events = [event async for event in action_stream(model, messages, state, plan, metric=metric)]
    assert ("completion_review_cache_hit", 1) in metrics
    assert any(k == "action" and v.action == "finish" for k, v in events)
    assert any(k == "phrase" and v == CLOSING for k, v in events)
    assert not any(k == "phrase" and "Thank you for your time today." in v for k, v in events)
