import json

import pytest

from backend.controller import action_stream
from backend.providers import ProviderError
from backend.seed import example_plan


class Stream:
    def __init__(self, output):
        self.output = output

    async def stream(self, messages, provider="groq"):
        for index in range(0, len(self.output), 3):
            yield self.output[index : index + 3]


def state(covered=None):
    return {
        "permitted_actions": ["ask", "probe", "clarify", "wait", "move_on", "finish"],
        "covered_questions": covered or [],
        "remaining_seconds": 100,
    }


@pytest.mark.parametrize("separator", ["\n", "", " ", "\r\n"])
async def test_header_framing_does_not_depend_on_newlines(separator):
    header = json.dumps(
        {
            "action": "probe",
            "objective_id": "reliable-writes",
            "required_question_id": None,
            "covered_question_ids": [],
        }
    )
    events = [
        event
        async for event in action_stream(
            Stream(header + separator + "What happens if both writes race?"), [], state(), example_plan()
        )
    ]
    assert events[0][0] == "action"
    assert "".join(value for kind, value in events if kind == "phrase") == "What happens if both writes race?"


async def test_already_addressed_verbatim_item_can_be_reported_without_error():
    output = (
        json.dumps(
            {
                "action": "finish",
                "objective_id": "reliable-writes",
                "required_question_id": None,
                "covered_question_ids": ["checkout-retry"],
            }
        )
        + "Thank you."
    )
    events = [
        event async for event in action_stream(Stream(output), [], state(["checkout-retry"]), example_plan())
    ]
    assert events[0][1].action == "finish"


async def test_model_cannot_mark_an_unasked_verbatim_requirement_as_complete():
    output = (
        json.dumps(
            {
                "action": "finish",
                "objective_id": "reliable-writes",
                "required_question_id": None,
                "covered_question_ids": ["checkout-retry"],
            }
        )
        + "Thank you."
    )
    with pytest.raises(ProviderError, match="temporarily unavailable"):
        _ = [event async for event in action_stream(Stream(output), [], state(), example_plan())]


async def test_duplicate_keys_and_unknown_objectives_are_not_spoken():
    outputs = [
        '{"action":"ask","action":"finish"}Do not speak this.',
        '{"action":"ask","objective_id":"other-role"}Do not speak this.',
    ]
    for output in outputs:
        seen = []
        with pytest.raises(ProviderError):
            async for event in action_stream(Stream(output), [], state(), example_plan()):
                seen.append(event)
        assert not seen


async def test_first_token_timing_is_recorded_once_per_model_request():
    output = (
        json.dumps(
            {
                "action": "probe",
                "objective_id": "reliable-writes",
                "required_question_id": None,
                "covered_question_ids": [],
            }
        )
        + "What happens if both writes race?"
    )
    calls = []

    async def first_token():
        calls.append(True)

    _ = [
        event
        async for event in action_stream(Stream(output), [], state(), example_plan(), on_token=first_token)
    ]
    assert len(calls) == 1


async def test_selected_verbatim_question_uses_frozen_text_instead_of_model_paraphrase():
    output = (
        json.dumps(
            {
                "action": "ask",
                "objective_id": "reliable-writes",
                "required_question_id": "checkout-retry",
                "covered_question_ids": [],
            }
        )
        + "A model paraphrase must not be spoken."
    )
    events = [event async for event in action_stream(Stream(output), [], state(), example_plan())]
    assert [value for kind, value in events if kind == "phrase"] == [example_plan().questions[0].text]


async def test_verbatim_override_closes_upstream_model_stream_immediately():
    closed = []

    class Provider:
        async def stream(self, messages, provider="groq"):
            try:
                yield json.dumps({"action": "ask", "required_question_id": "checkout-retry"})
                yield "A paraphrase that should not be consumed."
            finally:
                closed.append(True)

    _ = [event async for event in action_stream(Provider(), [], state(), example_plan())]
    assert closed == [True]
