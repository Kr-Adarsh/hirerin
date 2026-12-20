import pytest
from conftest import answer, consent, heard, published, query
from test_reliability import socket

from backend.controller import INTRODUCTION
from backend.seed import example_plan


@pytest.mark.parametrize("repeat", [False, True])
def test_fixed_opening_introduces_once_preserves_required_text_and_repeat_does_not_reintroduce(
    client, repeat
):
    _, share = published(client)
    attempt = consent(client, share)
    with socket(client, share) as ws:
        events = heard(ws)
        text = " ".join(e["text"] for e in events if e["type"] == "phrase")
        required = example_plan().questions[0].text
        assert text == f"{INTRODUCTION} {required}"
        if repeat:
            ws.send_json({"type": "repeat"})
            repeated = heard(ws)
            assert [e["text"] for e in repeated if e["type"] == "phrase"] == [required]
        answer(ws, "I would use a unique database key.", "opening-answer")
        next_events = heard(ws)
        assert not any(INTRODUCTION in e.get("text", "") for e in next_events)
        rows = query(client, "SELECT covered_questions FROM attempts WHERE id=%s", (attempt["id"],))
        assert rows[0]["covered_questions"] == ["checkout-retry"]
        ws.send_json({"type": "end"})
        while ws.receive_json()["type"] != "completed":
            pass


def test_unpublished_extra_wording_cannot_satisfy_verbatim_requirement(client):
    _, share = published(client)
    attempt = consent(client, share)
    with socket(client, share) as ws:
        heard(ws)
        query(
            client,
            "UPDATE turns SET text='A paraphrased question' WHERE attempt_id=%s RETURNING id",
            (attempt["id"],),
        )
        answer(ws, "I would use a unique database key.", "paraphrase-answer")
        heard(ws)
        assert (
            query(client, "SELECT covered_questions FROM attempts WHERE id=%s", (attempt["id"],))[0][
                "covered_questions"
            ]
            == []
        )
        ws.send_json({"type": "end"})
        while ws.receive_json()["type"] != "completed":
            pass


def test_refresh_of_partial_opening_replays_question_without_reintroducing_rin(client):
    _, share = published(client)
    attempt = consent(client, share)
    with socket(client, share) as ws:
        while ws.receive_json()["type"] != "phrase":
            pass
    with socket(client, share) as ws:
        events = heard(ws)
        assert [e["text"] for e in events if e["type"] == "phrase"] == [example_plan().questions[0].text]
        ws.send_json({"type": "end"})
        while ws.receive_json()["type"] != "completed":
            pass
    rows = query(
        client,
        "SELECT heard_text FROM turns WHERE attempt_id=%s AND speaker='interviewer' ORDER BY sequence",
        (attempt["id"],),
    )
    assert rows[0]["heard_text"] == "" and INTRODUCTION not in rows[1]["heard_text"]
