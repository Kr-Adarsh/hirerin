import json

import pytest

from backend.controller import CLOSING, action_stream, boundaries
from backend.coverage import opportunities
from backend.seed import example_plan
from tests.test_controller import Stream


def demo_plan(mapped=True):
    original = example_plan()
    c = original.competencies[0]
    return original.model_copy(
        update={
            "competencies": [
                c.model_copy(update={"id": "py", "name": "Python Fundamentals"}),
                c.model_copy(update={"id": "ml", "name": "Machine Learning Concepts"}),
            ],
            "questions": [
                original.questions[0].model_copy(
                    update={
                        "id": "missing",
                        "text": "How do you handle missing values before training a machine learning model?",
                        "verbatim": True,
                        "competency_ids": ["py", "ml"] if mapped else [],
                    }
                ),
                original.questions[0].model_copy(
                    update={
                        "id": "regularization",
                        "text": "Explain L1 and L2 regularization.",
                        "verbatim": True,
                        "competency_ids": ["py", "ml"] if mapped else [],
                    }
                ),
            ],
        }
    )


def exchange(identity, text, *, target=None, heard=True, answer="My approach is to examine the data."):
    q = dict(
        id=identity,
        speaker="interviewer",
        text=text,
        heard_text=text if heard else "",
        delivery="delivered" if heard else "interrupted",
        metadata={
            "action": "ask",
            "objective_id": "py",
            "required_question_id": identity if identity in {"missing", "regularization"} else None,
            "assessment_opportunity_for": target,
        },
    )
    a = dict(
        id=identity + "-answer",
        speaker="candidate",
        text=answer,
        metadata={"answer_to_turn_id": identity, "completion_state": "complete"},
    )
    return [q, a]


def state(plan, turns, **extra):
    return dict(
        opportunities(plan, turns),
        coverage_authoritative=True,
        welcoming=False,
        remaining_seconds=120,
        permitted_actions=["ask", "probe", "move_on", "finish", "wait", "listen", "repeat", "clarify"],
        **extra,
    )


@pytest.mark.parametrize("mapped", [True, False])
async def test_both_ml_questions_complete_still_redirects_finish_to_python(mapped):
    plan = demo_plan(mapped)
    turns = sum((exchange(q.id, q.text) for q in plan.questions), [])
    ledger = opportunities(plan, turns)
    assert set(ledger["covered_questions"]) == {"missing", "regularization"}
    assert ledger["elicited_competencies"] == ["ml"]
    events = [
        e
        async for e in action_stream(
            Stream('{"action":"finish","objective_id":"ml"}\nGoodbye.'), [], state(plan, turns), plan
        )
    ]
    assert events[0][1].objective_id == "py" and events[0][1].action == "ask"
    assert "Python Fundamentals" in events[1][1] and all(
        CLOSING not in str(e) and "Goodbye" not in str(e) for e in events
    )


async def test_false_model_claim_cannot_cover_never_generated_question():
    plan = demo_plan()
    events = [
        e
        async for e in action_stream(
            Stream(
                json.dumps(
                    {
                        "action": "finish",
                        "objective_id": "ml",
                        "covered_question_ids": ["missing", "regularization"],
                    }
                )
            ),
            [],
            state(plan, []),
            plan,
        )
    ]
    assert events[0][1].action == "ask" and not events[0][1].covered_question_ids


def test_unheard_and_recovery_are_not_opportunities_but_explicit_skip_is():
    plan = demo_plan()
    q = plan.questions[0]
    assert not opportunities(plan, exchange(q.id, q.text, heard=False))["covered_questions"]
    assert not opportunities(plan, exchange(q.id, q.text, answer="I think I already answered"))[
        "covered_questions"
    ]
    assert opportunities(
        plan,
        exchange(
            "python",
            "For Python Fundamentals explain a function.",
            target="py",
            answer="I do not know; please skip this question.",
        ),
    )["elicited_competencies"] == ["py"]


async def test_valid_early_finish_after_both_requirements_and_opportunities():
    plan = demo_plan()
    turns = sum((exchange(q.id, q.text) for q in plan.questions), []) + exchange(
        "python", "Explain Python functions.", target="py"
    )
    events = [
        e
        async for e in action_stream(
            Stream('{"action":"finish","objective_id":"ml"}'), [], state(plan, turns), plan
        )
    ]
    assert events[0][1].action == "finish" and events[1][1] == CLOSING


@pytest.mark.parametrize("override", [{"remaining_seconds": 0}, {"candidate_requested_end": True}])
async def test_explicit_end_and_deadline_are_preserved(override):
    plan = demo_plan()
    s = state(plan, [])
    s.update(override)
    events = [e async for e in action_stream(Stream('{"action":"finish","objective_id":"ml"}'), [], s, plan)]
    assert events[0][1].action == "finish"


def test_boundary_restricts_finish_without_forcing_a_rating():
    assert (
        "finish" not in boundaries({"remaining_seconds": 60, "mandatory_pending": True})["permitted_actions"]
    )
    assert boundaries({"remaining_seconds": 0, "mandatory_pending": True})["permitted_actions"] == ["finish"]


@pytest.mark.parametrize("natural", [False, True])
def test_session_blocks_closing_until_python_and_both_ml_questions_get_opportunities(
    client, monkeypatch, natural
):
    from conftest import answer, consent, csrf, heard, login, query
    from test_reliability import socket

    async def premature(messages, provider="groq", metric=None):
        if natural and json.loads(messages[1]["content"]).get("backend_selected_competency"):
            yield '{"action":"ask","objective_id":"py","answer_decision":"advance","decision_reason":"Test an untouched competency."}\n'
            yield "In Python, how would you count repeated values in the dataset you just described?"
            return
        yield '{"action":"finish","objective_id":"ml","answer_decision":"advance","decision_reason":"Propose completion for guard verification.","covered_question_ids":["missing","regularization"]}\n'
        raise AssertionError("Closing text must not be consumed after the header.")

    monkeypatch.setattr(client.app.state.models, "stream", premature)
    login(client)
    created = client.post("/api/interviews", json=demo_plan().model_dump(), headers=csrf(client)).json()
    share = client.post(f"/api/interviews/{created['id']}/publish", json={}, headers=csrf(client)).json()[
        "share_token"
    ]
    attempt = consent(client, share)
    with socket(client, share) as ws:
        heard(ws)
        answer(ws, "I inspect missing-value patterns before choosing imputation.", "ml-first")
        events = heard(ws)
        assert any(e.get("type") == "phrase" and "Python" in e["text"] for e in events)
        python = query(
            client,
            "SELECT * FROM turns WHERE attempt_id=%s AND speaker='interviewer' ORDER BY sequence DESC LIMIT 1",
            (attempt["id"],),
        )[0]
        assert python["metadata"]["assessment_opportunity_for"] == "py"
        assert not query(
            client,
            "SELECT * FROM turns WHERE attempt_id=%s AND metadata->>'action'='finish'",
            (attempt["id"],),
        )
        answer(
            ws,
            "In Python I use a dictionary to count occurrences and a function to return the result.",
            "python-answer",
        )
        events = heard(ws)
        assert any(e.get("type") == "phrase" and "L1 and L2" in e["text"] for e in events)
        answer(ws, "L1 encourages sparse coefficients; L2 shrinks coefficients.", "ml-second")
        events = heard(ws)
        assert not any(e.get("finish") for e in events)
        assert not query(
            client,
            "SELECT id FROM turns WHERE attempt_id=%s AND metadata->>'action'='finish'",
            (attempt["id"],),
        )
        ws.send_json({"type": "end"})
        while ws.receive_json()["type"] != "completed":
            pass
    saved = query(
        client, "SELECT covered_questions,finish_reason FROM attempts WHERE id=%s", (attempt["id"],)
    )[0]
    assert set(saved["covered_questions"]) == {"missing", "regularization"}
    assert saved["finish_reason"] == "candidate_end"


@pytest.mark.parametrize(
    "question,accepted",
    [
        ("In Python, how would you count repeated values in the dataset you just described?", True),
        ("How would you handle missing values in that dataset?", False),
        ("Python Fundamentals. Thank you for your time. Can we conclude?", False),
        ("In Python, how would you count values? How would you sort them?", False),
        ("Python?", False),
        ("In Python, explain how you would count repeated values", False),
        ("", False),
    ],
)
async def test_generated_competency_question_is_validated_before_playback(question, accepted):
    plan = demo_plan()
    turns = sum((exchange(q.id, q.text) for q in plan.questions), [])
    events = [
        e
        async for e in action_stream(
            Stream(json.dumps({"action": "ask", "objective_id": "py", "spoken_text": question})),
            [],
            state(plan, turns),
            plan,
        )
    ]
    phrases = [v for k, v in events if k == "phrase"]
    assert len(phrases) == 1
    assert (phrases[0] == question) is accepted
    if not accepted:
        assert phrases[0].startswith("For Python Fundamentals,")


async def test_targeted_question_provider_failure_uses_fallback_without_partial_speech():
    from backend.providers import ProviderError

    class Failure:
        async def stream(self, messages, provider="groq"):
            yield '{"action":"ask","objective_id":"py","required_question_id":null,"input_relation":"answer","wait_seconds":null,"assessment_anchor":null,"spoken_text":"In Python, how'
            raise ProviderError("upstream_failed")

    plan = demo_plan()
    turns = sum((exchange(q.id, q.text) for q in plan.questions), [])
    events = [e async for e in action_stream(Failure(), [], state(plan, turns), plan)]
    assert [v for k, v in events if k == "phrase"][0].startswith("For Python Fundamentals,")


def test_auditor_receives_only_current_requested_targets():
    from backend.evaluation import audit_messages
    from tests.test_evaluation_retention import case

    plan, turns, report = case()
    report.assessments = report.assessments[:1]
    payload = json.loads(audit_messages(plan, report, turns)[1]["content"])
    assert len(payload["plan"]["competencies"]) == 1
    assert payload["audit_targets"][0]["identity"] == report.assessments[0].competency_id


async def test_no_recruiter_questions_still_elicits_competencies_after_introduction():
    plan = demo_plan().model_copy(update={"questions": []})
    current = state(plan, [])
    current["welcoming"] = True
    events = [
        e async for e in action_stream(Stream('{"action":"finish","objective_id":"ml"}'), [], current, plan)
    ]
    assert events[0][1].action == "ask" and events[0][1].objective_id == "py"
