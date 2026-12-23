import json

from conftest import answer, consent, heard, published
from test_reliability import socket


def test_session_passes_configured_probe_budget_through_graph_and_resets_after_a_new_aspect(
    client, monkeypatch
):
    states = []

    async def stream(messages, provider="groq", metric=None):
        state = json.loads(messages[1]["content"])["state"]
        states.append(state)
        action = "probe" if "probe" in state["permitted_actions"] else "move_on"
        yield json.dumps(
            {
                "action": action,
                "answer_decision": "probe" if action == "probe" else "advance",
                "unresolved_aspect": "The next concrete scenario",
                "decision_reason": "Explore the next fixture scenario.",
                "objective_id": "reliable-writes",
                "assessment_anchor": "exceeds" if len(states) >= 4 else "expectation",
                "spoken_text": f"What would you consider in situation {len(states)}?",
            }
        )

    monkeypatch.setattr(client.app.state.models, "stream", stream)
    _, share = published(client)
    consent(client, share)
    with socket(client, share) as ws:
        heard(ws)
        for index in range(5):
            answer(ws, f"A confirmed response {index}.", f"progress-{index}")
            heard(ws)
        assert [s["probe_budget_remaining"] for s in states] == [3, 2, 1, 0, 3]
        assert "probe" not in states[3]["permitted_actions"]
        assert "probe" in states[4]["permitted_actions"]
        ws.send_json({"type": "end"})
        while ws.receive_json()["type"] != "completed":
            pass
