import json

import pytest

from backend.controller import action_stream, boundaries
from backend.models import Competency, Plan, Question
from backend.providers import ProviderError


def sample_plan():
    return Plan(
        role="Systems Engineer",
        level="Mid-level",
        context="Generic service reliability discussion.",
        competencies=[
            Competency(
                id="topic-a",
                name="Service reliability",
                expectation="Explain failure handling and recovery.",
                below="Ignores failure modes.",
                meets="Handles basic retries and timeouts.",
                exceeds="Explains trade-offs and recovery paths.",
            )
        ],
        questions=[
            Question(
                id="topic-q",
                verbatim=False,
                expected_seconds=90,
                text="How do you handle a failed downstream call?",
            )
        ],
    )


def make_state(
    *,
    permitted_actions=None,
    covered_questions=None,
    remaining_seconds=120,
    objective_id="topic-a",
):
    actions = (
        boundaries({"remaining_seconds": remaining_seconds})["permitted_actions"]
        if permitted_actions is None
        else permitted_actions
    )
    return {
        "permitted_actions": actions,
        "covered_questions": list(covered_questions or []),
        "remaining_seconds": remaining_seconds,
        "objective_id": objective_id,
    }


class ChunkProvider:
    def __init__(self, chunks):
        self.chunks = chunks

    async def stream(self, messages, provider="groq"):
        for chunk in self.chunks:
            yield chunk


async def test_fragmented_header_only_listen_is_accepted():
    header = json.dumps(
        {
            "action": "listen",
            "objective_id": "topic-a",
            "required_question_id": None,
            "spoken_text": "",
        }
    )
    chunks = [header[i : i + 5] for i in range(0, len(header), 5)] + ["  \n"]
    events = [e async for e in action_stream(ChunkProvider(chunks), [], make_state(), sample_plan())]
    assert len(events) == 1
    kind, action = events[0]
    assert kind == "action"
    assert action.action == "listen"
    assert action.objective_id == "topic-a"


async def test_listen_discards_same_chunk_trailing_speech_and_closes_upstream_immediately():
    closed = []

    class TrailingProvider:
        async def stream(self, messages, provider="groq"):
            try:
                yield (
                    '{"action":"listen","objective_id":"topic-a","required_question_id":null,'
                    '"input_relation":"continuation","wait_seconds":null,"assessment_anchor":null,'
                    '"spoken_text":"Do not speak this trailing question. Keep going?"}'
                )
            finally:
                closed.append(True)

    events = [e async for e in action_stream(TrailingProvider(), [], make_state(), sample_plan())]
    assert len(events) == 1
    assert events[0][0] == "action"
    assert events[0][1].action == "listen"
    assert closed == [True]


async def test_listen_cannot_advance_covered_question_ids():
    header = json.dumps(
        {
            "action": "listen",
            "objective_id": "topic-a",
            "covered_question_ids": ["topic-q"],
            "spoken_text": "",
        }
    )
    events = [e async for e in action_stream(ChunkProvider([header]), [], make_state(), sample_plan())]
    assert len(events) == 1
    assert events[0][0] == "action"
    assert events[0][1].action == "listen"
    assert events[0][1].covered_question_ids == []


async def test_forbidden_listen_when_not_permitted_raises_without_emitting():
    output = json.dumps({"action": "listen", "objective_id": "topic-a", "spoken_text": "Unwanted text."})
    for forbidden_state in (
        make_state(permitted_actions=["ask", "probe", "clarify", "wait", "move_on", "finish"]),
        make_state(remaining_seconds=0),
    ):
        seen = []
        with pytest.raises(ProviderError):
            async for event in action_stream(ChunkProvider([output]), [], forbidden_state, sample_plan()):
                seen.append(event)
        assert not seen


@pytest.mark.parametrize(
    ("action_name", "spoken"),
    [
        ("probe", "What happens to the request if the worker restarts?"),
        ("ask", "How do you handle a failed downstream call?"),
    ],
)
async def test_ordinary_completed_ask_and_probe_emit_action_and_phrase(action_name, spoken):
    payload = json.dumps(
        {
            "action": action_name,
            "objective_id": "topic-a",
            "required_question_id": "topic-q" if action_name == "ask" else None,
            "spoken_text": spoken,
        }
    )
    chunks = [payload[:30], payload[30:]]
    events = [e async for e in action_stream(ChunkProvider(chunks), [], make_state(), sample_plan())]
    assert events[0][0] == "action"
    assert events[0][1].action == action_name
    assert "".join(v for k, v in events if k == "phrase") == spoken


async def test_wait_preserves_brief_spoken_acknowledgment():
    ack = "Take your time."
    payload = json.dumps(
        {
            "action": "wait",
            "objective_id": "topic-a",
            "wait_seconds": 15,
            "covered_question_ids": ["topic-q"],
            "spoken_text": ack,
        }
    )
    events = [
        e async for e in action_stream(ChunkProvider([payload[:25], payload[25:]]), [], make_state(), sample_plan())
    ]
    assert events[0][0] == "action"
    assert events[0][1].action == "wait"
    assert events[0][1].wait_seconds == 15
    assert events[0][1].covered_question_ids == []
    assert [v for k, v in events if k == "phrase"] == [ack]
