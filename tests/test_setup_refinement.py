import copy
import json

import pytest
from conftest import csrf, login

from backend.models import Plan, PlanEdit, PlanProposal, PlanRefinement
from backend.setup import apply_edits


def numeric(client):
    login(client)
    return client.get("/api/seed?version=2").json()


def test_jd_only_proposal_is_review_only_and_accepts_empty_new_draft(client, monkeypatch):
    plan = numeric(client)
    draft = client.post("/api/interviews", headers=csrf(client)).json()
    calls = []

    async def model(messages, schema, **kwargs):
        calls.append(messages)
        assert schema is PlanProposal and kwargs == {"background": True, "compact_schema": True}
        return PlanProposal(
            plan=Plan.model_validate({**plan, "role": "AI Engineer", "duration_seconds": 300}),
            assumptions=["Review the suggested priorities."],
        )

    monkeypatch.setattr(client.app.state.models, "structured", model)
    response = client.post(
        "/api/setup/suggest",
        json={
            "current": draft["draft"],
            "job_description": "Synthetic junior AI engineer job, five minute screen.",
            "revision": 7,
        },
        headers=csrf(client),
    )
    assert response.status_code == 200, response.text
    assert response.json()["plan"]["role"] == "AI Engineer" and response.json()["revision"] == 7
    payload = json.loads(calls[0][1]["content"])
    assert payload["job_description"].startswith("Synthetic")
    assert payload["time_budget"]["conversation_reserve_seconds"] == 60
    assert payload["time_budget"]["default_duration_seconds"] == 300
    assert "cap_seconds" not in payload["time_budget"]
    assert "overrides current form defaults" in calls[0][0]["content"]
    assert client.get(f"/api/interviews/{draft['id']}").json()["draft"] == draft["draft"]


@pytest.mark.parametrize(
    "duration,estimates,allowed",
    [
        (900, [450, 450], False),
        (300, [30, 60, 60, 60], True),
        (600, [60] * 8, True),
        (600, [45] * 9, True),
        (600, [60] * 9, False),
    ],
)
def test_publish_budget_preserves_headroom_without_fixed_question_counts(
    client, duration, estimates, allowed
):
    plan = numeric(client)
    plan["duration_seconds"] = duration
    template = plan["questions"][0]
    plan["questions"] = [
        {**template, "id": f"timed-{i}", "expected_seconds": seconds} for i, seconds in enumerate(estimates)
    ]
    created = client.post("/api/interviews", json=plan, headers=csrf(client))
    assert created.status_code == 200
    response = client.post(f"/api/interviews/{created.json()['id']}/publish", json={}, headers=csrf(client))
    assert response.status_code == (200 if allowed else 422)
    if not allowed:
        assert "thinking and transitions" in response.json()["detail"]
    assert (
        client.get(f"/api/interviews/{created.json()['id']}").json()["draft"]["duration_seconds"] == duration
    )


def test_refinement_updates_stable_id_only_and_never_resends_jd(client, monkeypatch):
    plan = numeric(client)
    original = copy.deepcopy(plan)
    seen = []

    async def model(messages, schema, **kwargs):
        assert schema is PlanRefinement
        seen.append(json.loads(messages[1]["content"]))
        return PlanRefinement(
            edits=[
                PlanEdit(
                    target="questions",
                    id=plan["questions"][0]["id"],
                    field="text",
                    value="Describe a practical debugging scenario.",
                )
            ]
        )

    monkeypatch.setattr(client.app.state.models, "structured", model)
    body = {
        "current": plan,
        "description": "Keep the cap and replace the theory question with debugging.",
        "refine": True,
        "job_description": "RAW_JD_SHOULD_NOT_BE_RESENT",
        "revision": 2,
    }
    first = client.post("/api/setup/suggest", json=body, headers=csrf(client))
    assert first.status_code == 200, first.text
    refined = first.json()["plan"]
    assert refined["questions"][0]["id"] == plan["questions"][0]["id"]
    assert refined["questions"][0]["text"] == "Describe a practical debugging scenario."
    for key in plan:
        if key != "questions":
            assert refined[key] == plan[key]
    assert "RAW_JD_SHOULD_NOT_BE_RESENT" not in json.dumps(seen)
    assert plan == original
    body.update(current=refined, revision=3)
    second = client.post("/api/setup/suggest", json=body, headers=csrf(client))
    assert second.status_code == 200 and seen[1]["current"] == refined
    assert first.json()["changes"] == ["questions"]
    assert second.json()["plan"] == refined and second.json()["changes"] == []


@pytest.mark.parametrize(
    "edit",
    [
        dict(target="questions", id="unknown", field="text", value="A change"),
        dict(target="plan", field="rubric_version", value=1),
        dict(target="competencies", id="reliable-writes", field="weight", value=0),
        dict(target="questions", id="checkout-retry", field="id", value="changed"),
        dict(target="competencies", operation="remove", id="reliable-writes"),
        dict(target="plan", field="duration_seconds", value=10),
    ],
)
def test_invalid_refinement_is_atomic_and_preserves_manual_plan(client, edit):
    current = Plan.model_validate(numeric(client))
    snapshot = current.model_dump()
    with pytest.raises(ValueError):
        apply_edits(current, [PlanEdit(**edit)])
    assert current.model_dump() == snapshot


def test_selective_merge_validation_checks_mapping_and_time_without_inference(client, monkeypatch):
    plan = numeric(client)

    async def model(*args, **kwargs):
        raise AssertionError("Validation cannot invoke a provider")

    monkeypatch.setattr(client.app.state.models, "structured", model)
    assert client.post("/api/setup/validate", json=plan, headers=csrf(client)).status_code == 200
    plan["questions"][0]["competency_ids"] = ["missing"]
    assert client.post("/api/setup/validate", json=plan, headers=csrf(client)).status_code == 422


def test_malformed_proposal_keeps_last_saved_draft(client, monkeypatch):
    plan = numeric(client)
    draft = client.post("/api/interviews", json=plan, headers=csrf(client)).json()

    async def model(*args, **kwargs):
        raise ValueError("Unsafe suggestion")

    monkeypatch.setattr(client.app.state.models, "structured", model)
    response = client.post(
        "/api/setup/suggest",
        json={"current": plan, "description": "Propose an updated screen."},
        headers=csrf(client),
    )
    assert response.status_code == 422
    assert client.get(f"/api/interviews/{draft['id']}").json()["draft"] == plan
