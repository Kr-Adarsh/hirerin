import json

from backend.controller import boundaries, live_context, question_progress
from backend.models import Competency, Plan


def plan():
    return Plan(
        role="Data Analyst",
        level="Senior",
        context="Explain changes in a subscription business.",
        follow_up_depth=1,
        guidance="Focus on decisions under incomplete data.",
        competencies=[
            Competency(
                id="analysis",
                name="Decision quality",
                expectation="Check data quality, explain uncertainty and communicate a decision.",
                below="Assumes an observed change proves causation.",
                meets="Checks the data and distinguishes correlation from causation.",
                exceeds="Designs a credible experiment and discusses the cost of uncertainty.",
                weight=2,
            )
        ],
    )


def turn(identity, speaker, text, *, action="probe", delivery="delivered", heard=None, uncertain=False):
    return {
        "id": identity,
        "speaker": speaker,
        "text": text,
        "heard_text": text if heard is None else heard,
        "delivery": delivery,
        "metadata": {"action": action, "objective_id": "analysis", "uncertain": uncertain},
    }


def context(turns, frozen=None):
    return json.loads(
        live_context(
            {"plan": frozen or plan().model_dump()},
            turns,
            {"remaining_seconds": 137, "covered_questions": []},
        )[1]["content"]
    )


def test_arbitrary_role_frozen_anchors_level_and_depth_are_available_without_recruiter_draft():
    frozen = plan().model_dump()
    draft = plan()
    draft.competencies[0].meets = "A changed unpublished expectation"
    result = context([], frozen)
    assert result["competencies"] == [
        {k: c[k] for k in ("id", "name", "weight", "expectation")} for c in frozen["competencies"]
    ]
    assert "A changed unpublished expectation" not in json.dumps(result)
    assert result["level"] == "Senior" and result["follow_up_depth"] == 1
    assert result["guidance"] == frozen["guidance"]
    assert result["phase"] == "opening"
    assert result["state"]["remaining_seconds"] == 137


def test_prompt_coverage_name_matches_action_contract_without_mutating_controller_state():
    state = {"covered_questions": ["an-addressed-item"], "remaining_seconds": 80}
    messages = live_context({"plan": plan().model_dump()}, [], state)
    exposed = json.loads(messages[1]["content"])["state"]
    assert exposed["covered_question_ids"] == ["an-addressed-item"]
    assert "covered_questions" not in exposed
    assert state == {"covered_questions": ["an-addressed-item"], "remaining_seconds": 80}


def test_probe_progress_counts_distinct_answered_delivered_questions_and_labels_partial_playback():
    turns = [
        turn("q1", "interviewer", "How would you validate that change?"),
        turn("a1", "candidate", "I would compare source totals."),
        turn("repeat", "interviewer", "How would you validate that change?"),
        turn("a2", "candidate", "I already answered that."),
        turn("partial", "interviewer", "Invented unheard suffix", delivery="interrupted", heard="What if"),
        turn("a3", "candidate", "Let me finish."),
        turn("unheard", "interviewer", "Never spoken", heard="", delivery="interrupted"),
        turn("clarify", "interviewer", "Could you restate that?", action="clarify"),
        turn("a4", "candidate", "I said source totals."),
        turn("wait", "interviewer", "Take your time.", action="wait"),
        turn("a5", "candidate", "I would check missing records."),
        turn("uncertain", "interviewer", "How do you communicate uncertainty?"),
        turn("a6", "candidate", "Unconfirmed words", uncertain=True),
        turn("pending", "interviewer", "How would you act on it?"),
    ]
    result = context(turns)
    assert result["answered_probes"] == {"analysis": 1}
    by_id = {t["turn_id"]: t for t in result["objective_history"]}
    assert next(
        t["text"] for t in result["recent_transcript"] + result["older_excerpts"] if t["id"] == "partial"
    ) == ("[Playback interrupted; wording generated, not fully confirmed heard] Invented unheard suffix")
    assert "unheard" not in by_id
    assert by_id["q1"]["answered_by"] == ["a1"]
    assert by_id["pending"]["answered_by"] == []


def test_a_full_question_after_interruption_can_count_once_when_answered():
    result = context(
        [
            turn("p", "interviewer", "What evidence would change your mind?", delivery="interrupted"),
            turn("a", "candidate", "I didn't hear it."),
            turn("q", "interviewer", "What evidence would change your mind?"),
            turn("b", "candidate", "An experiment with an opposite effect."),
        ]
    )
    assert result["answered_probes"] == {"analysis": 1}


def test_progress_survives_recent_history_window_without_inventing_a_semantic_summary():
    turns = []
    for index in range(15):
        turns.extend(
            [
                turn(f"q{index}", "interviewer", f"Question {index}?"),
                turn(f"a{index}", "candidate", f"Answer {index}."),
            ]
        )
    result = context(turns)
    assert result["answered_probes"] == {"analysis": 15}
    assert len(result["objective_history"]) == 12 and len(result["recent_transcript"]) == 8
    assert result["objective_history"][0]["turn_id"] == "q3"
    assert result["phase"] == "conversation"


def test_configured_depth_limits_a_probe_run_without_consuming_repeats_or_interruptions():
    turns = [
        turn("q", "interviewer", "How would you check that?"),
        turn("a", "candidate", "I would check the source totals."),
        turn("r", "interviewer", "How would you check that?"),
        turn("b", "candidate", "As I said, the source totals."),
        turn("p", "interviewer", "What if a record", delivery="interrupted"),
        turn("c", "candidate", "Give me a moment."),
        turn("w", "interviewer", "Take your time.", action="wait"),
        turn("d", "candidate", "I haven't finished."),
    ]
    _, _, run = question_progress(plan(), turns)
    assert run == {"objective_id": "analysis", "count": 1}
    state = {"remaining_seconds": 150, "probe_budget_remaining": plan().follow_up_depth - run["count"]}
    actions = boundaries(state)["permitted_actions"]
    assert "probe" not in actions and {"move_on", "ask", "clarify", "repeat"}.issubset(actions)
    turns += [
        turn("new", "interviewer", "How would you communicate this uncertainty?", action="move_on"),
        turn("e", "candidate", "I would explain the remaining range."),
    ]
    assert question_progress(plan(), turns)[2]["count"] == 2
    assert "probe" in boundaries({**state, "probe_budget_remaining": 1})["permitted_actions"]


def test_zero_depth_still_allows_primary_questions_and_expiry_allows_only_finish():
    state = {"remaining_seconds": 150, "probe_budget_remaining": 0}
    assert "ask" in boundaries(state)["permitted_actions"]
    assert boundaries({**state, "remaining_seconds": 0})["permitted_actions"] == ["finish"]


def test_merged_continuation_supersedes_unheard_probe_without_consuming_depth():
    turns = [
        turn("q", "interviewer", "How would you retain the conversation?", action="ask"),
        turn(
            "a",
            "candidate",
            "I retain rolling summaries and recent messages, and verify them against source turns.",
        ),
        turn("obsolete", "interviewer", "How would you summarize?", heard="", delivery="interrupted"),
    ]
    turns[-1]["metadata"]["superseded_by_continuation"] = True
    result = context(turns)
    assert result["answered_probes"] == {"analysis": 0}
    assert result["objective_evidence"][0]["candidate_turn_ids"] == ["a"]
    assert "obsolete" not in json.dumps(result)
    assert result["coverage_is_not_mastery"] is True
    assert "verify them against source turns" in result["recent_transcript"][-1]["text"]


def test_uncertain_or_held_answer_is_visible_without_marking_objective_as_answered():
    turns = [
        turn("q", "interviewer", "How would you verify that?"),
        turn("a", "candidate", "A partial thought"),
    ]
    turns[-1]["metadata"]["completion_state"] = "held"
    result = context(turns)
    assert result["answered_probes"] == {"analysis": 0}
    assert result["criteria_without_recorded_answered_question"] == ["analysis"]
    assert result["objective_history"][0]["unconfirmed_answer_ids"] == ["a"]
