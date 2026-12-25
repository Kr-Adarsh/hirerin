"""Authoritative interview opportunities, separate from evaluation and numeric scores."""

import re

from backend.conversation import exposed, recovery_only


def requested_end(text):
    return bool(
        re.fullmatch(
            r"\s*(?:please\s+)?(?:i\s+(?:want|would like)\s+to\s+)?(?:end|stop|finish)\s+(?:the|this|my)\s+interview[.!\s]*(?:please[.!\s]*)?",
            text,
            re.I,
        )
    )


def targets_criterion(text, criterion):
    # Conservative text anchors disambiguate optional multi-criterion mappings.
    # Unclear relevance produces an explicit backend question, never inferred coverage.
    words = [
        w
        for w in re.findall(r"[a-z0-9]+", criterion.name.lower())
        if w
        not in {
            "fundamentals",
            "concepts",
            "knowledge",
            "skills",
            "basic",
            "advanced",
            "principles",
            "and",
            "of",
        }
    ]
    actual = set(re.findall(r"[a-z0-9]+", text.lower()))
    return bool(words) and set(words) <= actual


def targeted_question(text, criterion):
    """Conservative admission check for a generated coverage question, not a rating."""
    return (
        6 <= len(text.split()) <= 100
        and len(text) <= 1000
        and text.count("?") == 1
        and text.rstrip().endswith("?")
        and targets_criterion(text, criterion)
        and not re.search(
            r"\b(?:goodbye|end (?:the|this) interview|conclude|wrap up|thank you for your time)\b",
            text,
            re.I,
        )
    )


def opportunities(plan, turns, *, include_pending=False):
    required, competencies, waived, capture_failed, skipped = set(), set(), set(), set(), set()
    questions = {q.id: q for q in plan.questions}
    valid_ids = {c.id for c in plan.competencies}
    active = [t for t in turns if not t.get("metadata", {}).get("superseded_by_continuation")]
    for index, question in enumerate(active):
        meta = question.get("metadata", {})
        if (
            question["speaker"] != "interviewer"
            or meta.get("welcome")
            or meta.get("action") not in {"ask", "probe", "move_on", "repeat"}
            or not exposed(question)
        ):
            continue
        answers = []
        for following in active[index + 1 :]:
            target = following.get("metadata", {}).get("answer_to_turn_id")
            if (
                following["speaker"] == "interviewer"
                and exposed(following)
                and following.get("metadata", {}).get("action") in {"ask", "probe", "move_on"}
            ):
                break
            if following["speaker"] == "candidate" and (not target or target == question["id"]):
                answers.append(following)
        answers += [
            t
            for t in active[index + 1 :]
            if t["speaker"] == "candidate"
            and t.get("metadata", {}).get("answer_to_turn_id") == question["id"]
            and t not in answers
        ]
        engaged = any(
            t["text"].strip()
            and not recovery_only(t["text"])
            and t.get("metadata", {}).get("conversation_kind")
            not in {"introduction", "thinking", "repeat", "clarification", "recovery", "other"}
            and t.get("metadata", {}).get("completion_state")
            not in ({"held", "recognizing"} if include_pending else {"held", "recognizing", "pending"})
            for t in answers
        )
        # Keep system capture failures and explicit skips distinct from silence while
        # ensuring none of them are re-asked as unanswered mandatory items.
        skipped_silence = bool(meta.get("silence_no_response") or meta.get("silence_partial_answer"))
        is_capture_failed = bool(meta.get("capture_failed"))
        is_candidate_skipped = bool(meta.get("candidate_skipped"))
        if not (engaged or skipped_silence or is_capture_failed or is_candidate_skipped):
            continue
        configured = questions.get(meta.get("required_question_id"))
        if configured and (
            not configured.verbatim or question["text"].strip().endswith(configured.text.strip())
        ):
            if engaged and not skipped_silence:
                required.add(configured.id)
                competencies.update(
                    c.id
                    for c in plan.competencies
                    if targets_criterion(question["text"], c) or configured.competency_ids == [c.id]
                )
            elif is_capture_failed:
                capture_failed.add(configured.id)
            elif is_candidate_skipped:
                skipped.add(configured.id)
            elif skipped_silence:
                waived.add(configured.id)
        if engaged:
            # Only server-selected elicitation targets count independently of recruiter mappings.
            if len(plan.competencies) == 1:
                competencies.add(plan.competencies[0].id)
            target = meta.get("assessment_opportunity_for")
            if target in valid_ids:
                competencies.add(target)
    return {
        "covered_questions": sorted(required),
        "elicited_competencies": sorted(competencies),
        "waived_questions": sorted(waived | capture_failed | skipped),
        "capture_failed_questions": sorted(capture_failed),
        "skipped_questions": sorted(skipped),
    }


def next_unanswered_planned_question(
    plan, excluded_ids, turns, *, skip_turn_id=None, skip_lineage_id=None
):
    """Return the next unanswered planned question without wrapping or re-asking answered items."""
    excluded = set(excluded_ids)
    # Exclude any planned question already linked to a substantive answer, skipped turn, or capture failure.
    active = [t for t in turns if not t.get("metadata", {}).get("superseded_by_continuation")]
    answered_targets = {
        t.get("metadata", {}).get("answer_to_turn_id")
        for t in active
        if t["speaker"] == "candidate"
        and t["text"].strip()
        and not recovery_only(t["text"], after_recovery=bool(t.get("metadata", {}).get("after_recovery")))
        and t.get("metadata", {}).get("conversation_kind")
        not in {"introduction", "thinking", "repeat", "clarification", "recovery", "other"}
        and t.get("metadata", {}).get("completion_state") not in {"held", "recognizing"}
    }
    for turn in active:
        if turn["speaker"] != "interviewer":
            continue
        meta = turn.get("metadata", {})
        qid = meta.get("required_question_id")
        if not qid:
            continue
        if (
            meta.get("capture_failed")
            or meta.get("candidate_skipped")
            or meta.get("silence_no_response")
            or meta.get("silence_partial_answer")
            or (skip_turn_id and turn["id"] == skip_turn_id)
            or (skip_lineage_id and meta.get("question_lineage_id") == skip_lineage_id)
            or turn["id"] in answered_targets
        ):
            excluded.add(qid)
    for question in plan.questions:
        if question.id not in excluded and question.text.strip():
            return dict(
                action="ask",
                objective_id=question.competency_ids[0] if question.competency_ids else plan.competencies[0].id,
                required_question_id=question.id,
                text=question.text.strip(),
                assessment_opportunity_for=question.competency_ids[0]
                if len(question.competency_ids) == 1
                else None,
            )
    return None


def next_requirement(plan, covered, elicited):
    pending = [q for q in plan.questions if q.id not in covered]
    untouched = sorted((c for c in plan.competencies if c.id not in elicited), key=lambda c: -c.weight)
    if len(plan.competencies) == 1 and pending:
        q = pending[0]
        return dict(
            action="ask",
            objective_id=plan.competencies[0].id,
            required_question_id=q.id,
            text=q.text,
            assessment_opportunity_for=plan.competencies[0].id,
        )
    for criterion in untouched:
        matching = next(
            (
                q
                for q in pending
                if targets_criterion(q.text, criterion) or q.competency_ids == [criterion.id]
            ),
            None,
        )
        if matching:
            return dict(
                action="ask",
                objective_id=criterion.id,
                required_question_id=matching.id,
                text=matching.text,
                assessment_opportunity_for=criterion.id,
            )
        # A competency without a remaining mapped question gets its own explicit opportunity.
        return dict(
            action="ask",
            objective_id=criterion.id,
            required_question_id=None,
            text=f"For {criterion.name}, walk me through a concrete practical example and explain your approach. Focus on this requirement: {criterion.expectation[:500]}",
            assessment_opportunity_for=criterion.id,
        )
    if pending:
        q = pending[0]
        return dict(
            action="ask",
            objective_id=q.competency_ids[0] if q.competency_ids else None,
            required_question_id=q.id,
            text=q.text,
            assessment_opportunity_for=None,
        )
    return None
