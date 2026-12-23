import json

import pytest

from backend.controller import CLOSING, action_stream
from backend.providers import ProviderError
from backend.seed import example_plan


class Stream:
    def __init__(self, output):
        self.output = output

    async def stream(self, messages, provider="groq"):
        for index in range(0, len(self.output), 3):
            yield self.output[index : index + 3]


async def test_finish_uses_neutral_closing_and_closes_stream_before_unverified_claims():
    closed = []

    class Provider:
        async def stream(self, messages, provider="groq"):
            try:
                yield '{"action":"finish","objective_id":"reliable-writes"}'
                raise AssertionError("The unsupported model closing must not be consumed")
            finally:
                closed.append(True)

    events = [e async for e in action_stream(Provider(), [], state(["checkout-retry"]), example_plan())]
    assert [v for k, v in events if k == "phrase"] == [CLOSING]
    assert closed == [True]


def state(covered=None):
    return {
        "permitted_actions": ["ask", "probe", "clarify", "wait", "move_on", "finish"],
        "covered_questions": covered or [],
        "remaining_seconds": 100,
    }


@pytest.mark.parametrize("indent", [0, 2])
async def test_json_formatting_does_not_affect_streaming_speech(indent):
    payload = json.dumps(
        {
            "action": "probe",
            "objective_id": "reliable-writes",
            "required_question_id": None,
            "spoken_text": "What happens if both writes race?",
        },
        indent=indent or None,
    )
    events = [event async for event in action_stream(Stream(payload), [], state(), example_plan())]
    assert events[0][0] == "action"
    assert "".join(value for kind, value in events if kind == "phrase") == "What happens if both writes race?"


async def test_already_addressed_verbatim_item_can_be_reported_without_error():
    output = json.dumps(
        {
            "action": "finish",
            "objective_id": "reliable-writes",
            "required_question_id": None,
            "spoken_text": "Thank you.",
        }
    )
    events = [
        event async for event in action_stream(Stream(output), [], state(["checkout-retry"]), example_plan())
    ]
    assert events[0][1].action == "finish"


async def test_model_cannot_mark_an_unasked_verbatim_requirement_as_complete():
    output = json.dumps(
        {
            "action": "finish",
            "objective_id": "reliable-writes",
            "required_question_id": None,
            "covered_question_ids": ["checkout-retry"],
            "spoken_text": "Thank you.",
        }
    )
    with pytest.raises(ProviderError, match="temporarily unavailable"):
        _ = [event async for event in action_stream(Stream(output), [], state(), example_plan())]


async def test_duplicate_keys_and_unknown_objectives_are_not_spoken():
    outputs = [
        '{"action":"ask","action":"finish","spoken_text":"Do not speak this."}',
        '{"action":"ask","objective_id":"other-role","spoken_text":"Do not speak this."}',
    ]
    for output in outputs:
        seen = []
        with pytest.raises(ProviderError):
            async for event in action_stream(Stream(output), [], state(), example_plan()):
                seen.append(event)
        assert not seen


async def test_first_token_timing_is_recorded_once_per_model_request():
    output = json.dumps(
        {
            "action": "probe",
            "objective_id": "reliable-writes",
            "required_question_id": None,
            "spoken_text": "What happens if both writes race?",
        }
    )
    calls = []

    async def first_token():
        calls.append(True)

    _ = [
        event
        async for event in action_stream(Stream(output), [], state(), example_plan(), on_token=first_token)
    ]
    assert len(calls) == 1


async def test_omitted_objective_resolves_to_current_objective_for_progress_tracking():
    context = {**state(), "objective_id": "reliable-writes"}
    events = [
        event
        async for event in action_stream(
            Stream('{"action":"probe","spoken_text":"What happens on retry?"}'), [], context, example_plan()
        )
    ]
    assert events[0][1].objective_id == "reliable-writes"


async def test_selected_verbatim_question_uses_frozen_text_instead_of_model_paraphrase():
    output = json.dumps(
        {
            "action": "ask",
            "objective_id": "reliable-writes",
            "required_question_id": "checkout-retry",
            "spoken_text": "A model paraphrase must not be spoken.",
        }
    )
    events = [event async for event in action_stream(Stream(output), [], state(), example_plan())]
    assert [value for kind, value in events if kind == "phrase"] == [example_plan().questions[0].text]


async def test_verbatim_override_closes_upstream_model_stream_immediately():
    closed = []

    class Provider:
        async def stream(self, messages, provider="groq"):
            try:
                yield '{"action":"ask","objective_id":"reliable-writes","required_question_id":"checkout-retry","input_relation":"answer","wait_seconds":null,"assessment_anchor":null,"spoken_text":"A paraphrase '
                yield 'that should not be consumed."}'
            finally:
                closed.append(True)

    _ = [event async for event in action_stream(Provider(), [], state(), example_plan())]
    assert closed == [True]


async def test_streamed_question_stays_whole_across_token_boundaries_and_decimals():
    question = (
        "If the original transaction was committed but its response was lost, "
        "how would you recover its result using a 2.5 second retry deadline?"
    )
    output = json.dumps({"action": "probe", "objective_id": "reliable-writes", "spoken_text": question})
    events = [event async for event in action_stream(Stream(output), [], state(), example_plan())]
    assert [text for kind, text in events if kind == "phrase"] == [question]


async def test_complete_sentence_streams_before_provider_finishes_and_cancellation_closes_it():
    import asyncio
    from contextlib import aclosing

    gate, closed = asyncio.Event(), []

    class Provider:
        async def stream(self, messages, provider="groq"):
            try:
                yield '{"action":"probe","objective_id":"reliable-writes","required_question_id":null,"input_relation":"answer","wait_seconds":null,"assessment_anchor":null,"spoken_text":"What happens on retry? '
                await gate.wait()
                yield 'How would you recover?"}'
            finally:
                closed.append(True)

    async with aclosing(action_stream(Provider(), [], state(), example_plan())) as stream:
        assert (await anext(stream))[0] == "action"
        assert await anext(stream) == ("phrase", "What happens on retry?")
        assert not gate.is_set()
    assert closed == [True]


async def test_repeat_uses_saved_text_without_model_rephrasing_or_new_coverage():
    output = json.dumps(
        {"action": "repeat", "covered_question_ids": ["checkout-retry"], "spoken_text": "A new question?"}
    )
    context = state(["checkout-retry"])
    context["permitted_actions"].append("repeat")
    context["repeat_turn"] = {
        "text": "How would your own approach handle a lost result?",
        "metadata": {"objective_id": "reliable-writes"},
    }
    events = [event async for event in action_stream(Stream(output), [], context, example_plan())]
    assert events[0][1].action == "repeat" and events[0][1].covered_question_ids == []
    assert events[1] == ("phrase", context["repeat_turn"]["text"])
