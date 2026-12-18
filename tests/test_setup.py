from conftest import csrf, published

from backend.models import SetupSuggestion
from backend.providers import ProviderError


def test_suggestion_is_authenticated_review_only_and_keeps_manual_requirements(client, monkeypatch):
    interview, _ = published(client)
    original = interview["draft"]
    calls = []

    async def structured(messages, schema, **kwargs):
        calls.append(kwargs)
        assert schema is SetupSuggestion
        return SetupSuggestion(
            **{
                **{k: original[k] for k in SetupSuggestion.model_fields if k != "assumptions"},
                "role": "Data engineer",
                "assumptions": ["Review the proposed role change."],
            }
        )

    monkeypatch.setattr(client.app.state.models, "structured", structured)
    body = {"description": "We need a data engineer for pipelines.", "current": original}
    response = client.post("/api/setup/suggest", json=body, headers=csrf(client))
    assert response.status_code == 200
    assert response.json()["role"] == "Data engineer"
    assert "questions" not in response.json() and "qualifications" not in response.json()
    assert client.get(f"/api/interviews/{interview['id']}").json()["draft"] == original
    assert calls == [{"background": True}]
    client.cookies.delete("hirerin_session")
    assert client.post("/api/setup/suggest", json=body, headers=csrf(client)).status_code == 401


def test_suggestion_failure_leaves_draft_usable(client, monkeypatch):
    interview, _ = published(client)

    async def unavailable(*args, **kwargs):
        raise ProviderError("provider_quota")

    monkeypatch.setattr(client.app.state.models, "structured", unavailable)
    response = client.post(
        "/api/setup/suggest",
        json={"description": "Interview a data engineer.", "current": interview["draft"]},
        headers=csrf(client),
    )
    assert response.status_code == 503
    assert client.get(f"/api/interviews/{interview['id']}").json()["draft"] == interview["draft"]
