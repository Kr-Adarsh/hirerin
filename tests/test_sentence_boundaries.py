import asyncio
import json
from contextlib import aclosing

import pytest

from backend.controller import action_stream, speech_boundary
from backend.seed import example_plan


class ChunkStream:
    def __init__(self, chunks):
        self.chunks = chunks

    async def stream(self, messages, provider="groq"):
        for chunk in self.chunks:
            yield chunk


def make_state():
    return {
        "permitted_actions": ["ask", "probe", "clarify", "wait", "move_on", "finish"],
        "covered_questions": [],
        "remaining_seconds": 100,
    }


def make_payload(text, action="probe"):
    return json.dumps({"action": action, "objective_id": "reliable-writes", "spoken_text": text})


def chunk_text(text, size):
    return [text[i : i + size] for i in range(0, len(text), size)]


async def collect_phrases(chunks):
    events = [event async for event in action_stream(ChunkStream(chunks), [], make_state(), example_plan())]
    return [value for kind, value in events if kind == "phrase"]


@pytest.mark.parametrize("chunk_size", [1, 200])
async def test_ellipsis_stays_one_phrase(chunk_size):
    question = "Wait... how would you recover if a retry times out?"
    phrases = await collect_phrases(chunk_text(make_payload(question), chunk_size))
    assert phrases == [question]


async def test_meridiem_abbreviation_stays_one_phrase():
    question = "If a batch runs at 9 p.m. and retries collide, what happens?"
    phrases = await collect_phrases(chunk_text(make_payload(question), 5))
    assert phrases == [question]


async def test_capitalized_abbreviations_and_mrs_stay_one_phrase():
    questions = [
        "E.g. a lost response, how would you reconcile it?",
        "If you compare retries Vs. queues, what breaks?",
        "How would Mrs. Lee guard against duplicate writes?",
    ]
    splits = {}
    for question in questions:
        phrases = await collect_phrases(chunk_text(make_payload(question), 4))
        if phrases != [question]:
            splits[question] = phrases
    assert not splits


async def test_lowercase_single_letter_sentence_end_splits():
    text = "Select option a. What would you try?"
    phrases = await collect_phrases(chunk_text(make_payload(text), 4))
    assert phrases == ["Select option a.", "What would you try?"]


async def test_long_sentence_fallback_tradeoff_across_chunks():
    sentence1 = (
        "Suppose your checkout service persists an order before calling the payment provider, "
        "and a network partition drops the response right after the provider commits, "
        "so the client retries with the same idempotency key during a sudden peak traffic spike in checkout?"
    )
    sentence2 = "What fails first?"
    assert len(sentence1) > 240
    comma_cut = sentence1.index("commits,") + len("commits,")
    single_chunk = await collect_phrases([make_payload(sentence1 + " " + sentence2)])
    prefix = '{"action":"probe","objective_id":"reliable-writes","required_question_id":null,"input_relation":"answer","wait_seconds":null,"assessment_anchor":null,"spoken_text":"'
    paused_at_240 = await collect_phrases([prefix + sentence1[:240], sentence1[240:] + " " + sentence2 + '"}'])
    assert single_chunk == [sentence1, sentence2]
    assert paused_at_240 == [
        sentence1[:comma_cut],
        sentence1[comma_cut:].strip(),
        sentence2,
    ]


async def test_existing_guards_and_multi_sentence_split():
    guarded = "If a retry fails, e.g. timeout, or Dr. Lee checks a 2.5s U.S. budget, what happens?"
    assert await collect_phrases(chunk_text(make_payload(guarded), 4)) == [guarded]

    multi = "What fails first? How would you detect it?"
    assert await collect_phrases(chunk_text(make_payload(multi), 4)) == [
        "What fails first?",
        "How would you detect it?",
    ]


async def test_quoted_sentence_keeps_quote_and_streams_before_eof():
    gate, closed = asyncio.Event(), []

    class Provider:
        async def stream(self, messages, provider="groq"):
            try:
                yield '{"action":"probe","objective_id":"reliable-writes","required_question_id":null,"input_relation":"answer","wait_seconds":null,"assessment_anchor":null,"spoken_text":"She asked \\"what fails?\\" '
                await gate.wait()
                yield 'How would you answer?"}'
            finally:
                closed.append(True)

    async with aclosing(action_stream(Provider(), [], make_state(), example_plan())) as stream:
        assert (await anext(stream))[0] == "action"
        assert await anext(stream) == ("phrase", 'She asked "what fails?"')
        assert not gate.is_set()
    assert closed == [True]


def test_long_output_clause_and_space_fallback():
    no_punct_under_240 = "word " * 40
    assert len(no_punct_under_240) < 240
    assert speech_boundary(no_punct_under_240) == 0

    comma_at_150 = "a" * 150 + ", " + "b" * 100
    assert len(comma_at_150) >= 240
    assert speech_boundary(comma_at_150) == 151

    long_no_clause = "x" * 470 + " " + "y" * 30
    assert len(long_no_clause) > 480
    assert speech_boundary(long_no_clause) == 470
