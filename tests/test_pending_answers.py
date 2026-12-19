from functools import partial

import pytest
from conftest import consent, published, query

from backend.db import Conflict, digest


def _start_owned_attempt(client, owner):
    _, share = published(client)
    attempt = consent(client, share)
    store = client.app.state.store
    client.portal.call(store.claim, attempt["id"], owner)
    started = client.portal.call(store.start, attempt["id"], owner)
    return store, started


def test_pending_continuation_merges_turn_preserves_fingerprints_and_retries_without_revision_bump(client):
    owner = "owner-append"
    store, started = _start_owned_attempt(client, owner)
    attempt_id = started["id"]
    rev0 = started["revision"]

    turn1, created1 = client.portal.call(
        partial(
            store.commit_answer,
            attempt_id,
            owner,
            "part-1",
            "Use a unique key per request.",
            1100,
            {"source": "synthetic"},
            pending=True,
        )
    )
    assert created1 is True
    assert turn1["request_id"] == "part-1"
    assert turn1["text"] == "Use a unique key per request."
    assert turn1["metadata"]["completion_state"] == "pending"
    assert turn1["metadata"]["input_fingerprints"] == {"part-1": digest("Use a unique key per request.")}

    attempt_after_1 = client.portal.call(store.attempt, attempt_id)
    assert attempt_after_1["revision"] == rev0 + 1
    assert attempt_after_1["pending_turn_id"] == turn1["id"]
    assert attempt_after_1["response_state"] == "pending"

    turn2, created2 = client.portal.call(
        partial(
            store.commit_answer,
            attempt_id,
            owner,
            "part-2",
            "Write the record inside one transaction.",
            2300,
            {"source": "synthetic"},
            pending=True,
        )
    )
    assert created2 is True
    assert turn2["id"] == turn1["id"]
    assert turn2["request_id"] == "part-1"
    assert turn2["text"] == "Use a unique key per request. Write the record inside one transaction."
    assert turn2["elapsed_ms"] == 2300
    assert turn2["metadata"]["boundary"] == "continued_capture"
    assert turn2["metadata"]["completion_state"] == "pending"
    assert turn2["metadata"]["input_fingerprints"] == {
        "part-1": digest("Use a unique key per request."),
        "part-2": digest("Write the record inside one transaction."),
    }

    attempt_after_2 = client.portal.call(store.attempt, attempt_id)
    assert attempt_after_2["revision"] == rev0 + 2
    assert attempt_after_2["pending_turn_id"] == turn1["id"]

    retry_original, created_orig = client.portal.call(
        partial(
            store.commit_answer,
            attempt_id,
            owner,
            "part-1",
            "Use a unique key per request.",
            1100,
            {"source": "synthetic"},
            pending=True,
        )
    )
    assert created_orig is False
    assert retry_original["id"] == turn1["id"]
    assert retry_original["text"] == turn2["text"]

    retry_continuation, created_cont = client.portal.call(
        partial(
            store.commit_answer,
            attempt_id,
            owner,
            "part-2",
            "Write the record inside one transaction.",
            2300,
            {"source": "synthetic"},
            pending=True,
        )
    )
    assert created_cont is False
    assert retry_continuation["id"] == turn1["id"]
    assert retry_continuation["text"] == turn2["text"]

    candidate_rows = query(
        client,
        "SELECT * FROM turns WHERE attempt_id=%s AND speaker='candidate' ORDER BY sequence",
        (attempt_id,),
    )
    assert len(candidate_rows) == 1
    assert client.portal.call(store.attempt, attempt_id)["revision"] == rev0 + 2
    client.portal.call(store.release, attempt_id, owner)


def test_changed_retry_for_original_or_continuation_part_raises_conflict(client):
    owner = "owner-conflict"
    store, started = _start_owned_attempt(client, owner)
    attempt_id = started["id"]
    rev0 = started["revision"]

    turn1, created1 = client.portal.call(
        partial(
            store.commit_answer,
            attempt_id,
            owner,
            "req-a",
            "First synthetic segment.",
            1000,
            {"source": "synthetic"},
            pending=True,
        )
    )
    assert created1 is True
    turn2, created2 = client.portal.call(
        partial(
            store.commit_answer,
            attempt_id,
            owner,
            "req-b",
            "Second synthetic segment.",
            1800,
            {"source": "synthetic"},
            pending=True,
        )
    )
    assert created2 is True
    assert turn2["id"] == turn1["id"]

    with pytest.raises(Conflict):
        client.portal.call(
            partial(
                store.commit_answer,
                attempt_id,
                owner,
                "req-a",
                "Changed first segment.",
                1000,
                {"source": "synthetic"},
                pending=True,
            )
        )

    with pytest.raises(Conflict):
        client.portal.call(
            partial(
                store.commit_answer,
                attempt_id,
                owner,
                "req-b",
                "Changed second segment.",
                1800,
                {"source": "synthetic"},
                pending=True,
            )
        )

    with pytest.raises(Conflict):
        client.portal.call(
            partial(
                store.commit_answer,
                attempt_id,
                owner,
                "req-b",
                "Changed second segment.",
                1800,
                {"source": "synthetic"},
                pending=False,
            )
        )

    rows = query(
        client,
        "SELECT * FROM turns WHERE attempt_id=%s AND speaker='candidate' ORDER BY sequence",
        (attempt_id,),
    )
    assert len(rows) == 1
    assert rows[0]["text"] == "First synthetic segment. Second synthetic segment."
    assert rows[0]["metadata"]["input_fingerprints"] == {
        "req-a": digest("First synthetic segment."),
        "req-b": digest("Second synthetic segment."),
    }
    assert client.portal.call(store.attempt, attempt_id)["revision"] == rev0 + 2
    client.portal.call(store.release, attempt_id, owner)


def test_heard_technical_question_and_saved_finish_prevent_merge_while_wait_allows_it(client):
    owner = "owner-heard"
    store, started = _start_owned_attempt(client, owner)
    attempt_id = started["id"]

    turn1, created1 = client.portal.call(
        partial(
            store.commit_answer,
            attempt_id,
            owner,
            "ans-1",
            "Initial synthetic thought.",
            900,
            {"source": "synthetic"},
            pending=True,
        )
    )
    assert created1 is True

    wait_turn = client.portal.call(
        store.save_question,
        attempt_id,
        owner,
        "q-wait",
        "Take a moment to continue.",
        1,
        {"action": "wait"},
    )
    query(
        client,
        "UPDATE turns SET heard_text=text, delivery='delivered' WHERE id=%s RETURNING id",
        (wait_turn["id"],),
    )

    turn2, created2 = client.portal.call(
        partial(
            store.commit_answer,
            attempt_id,
            owner,
            "ans-2",
            "Continued after wait prompt.",
            1900,
            {"source": "synthetic"},
            pending=True,
        )
    )
    assert created2 is True
    assert turn2["id"] == turn1["id"]
    assert turn2["text"] == "Initial synthetic thought. Continued after wait prompt."
    assert turn2["metadata"]["boundary"] == "continued_capture"

    probe_turn = client.portal.call(
        store.save_question,
        attempt_id,
        owner,
        "q-probe",
        "How do you handle duplicate retries?",
        2,
        {"action": "probe"},
    )
    query(
        client,
        "UPDATE turns SET heard_text=text, delivery='delivered' WHERE id=%s RETURNING id",
        (probe_turn["id"],),
    )

    turn3, created3 = client.portal.call(
        partial(
            store.commit_answer,
            attempt_id,
            owner,
            "ans-3",
            "Return the stored result by request key.",
            2800,
            {"source": "synthetic"},
            pending=True,
        )
    )
    assert created3 is True
    assert turn3["id"] != turn1["id"]
    assert turn3["sequence"] > probe_turn["sequence"]
    assert turn3["text"] == "Return the stored result by request key."
    assert turn3["metadata"]["input_fingerprints"] == {
        "ans-3": digest("Return the stored result by request key.")
    }

    finish_turn = client.portal.call(
        store.save_question,
        attempt_id,
        owner,
        "q-finish",
        "Thank you for your time.",
        3,
        {"action": "finish"},
    )
    assert finish_turn["heard_text"] == ""

    turn4, created4 = client.portal.call(
        partial(
            store.commit_answer,
            attempt_id,
            owner,
            "ans-4",
            "One final synthetic remark.",
            3400,
            {"source": "synthetic"},
            pending=True,
        )
    )
    assert created4 is True
    assert turn4["id"] != turn3["id"]
    assert turn4["sequence"] > finish_turn["sequence"]
    assert turn4["text"] == "One final synthetic remark."

    candidate_rows = query(
        client,
        "SELECT id FROM turns WHERE attempt_id=%s AND speaker='candidate' ORDER BY sequence",
        (attempt_id,),
    )
    assert [row["id"] for row in candidate_rows] == [turn1["id"], turn3["id"], turn4["id"]]
    client.portal.call(store.release, attempt_id, owner)


def test_unheard_interviewer_question_is_marked_superseded_by_continuation(client):
    owner = "owner-supersede"
    store, started = _start_owned_attempt(client, owner)
    attempt_id = started["id"]

    turn1, created1 = client.portal.call(
        partial(
            store.commit_answer,
            attempt_id,
            owner,
            "part-initial",
            "First half of synthetic answer.",
            1000,
            {"source": "synthetic"},
            pending=True,
        )
    )
    assert created1 is True

    heard_wait = client.portal.call(
        store.save_question,
        attempt_id,
        owner,
        "q-wait-1",
        "Go ahead.",
        1,
        {"action": "wait"},
    )
    query(
        client,
        "UPDATE turns SET heard_text=text, delivery='delivered' WHERE id=%s RETURNING id",
        (heard_wait["id"],),
    )

    unheard_probe = client.portal.call(
        store.save_question,
        attempt_id,
        owner,
        "q-probe-unheard",
        "Unheard technical follow-up question.",
        2,
        {"action": "probe"},
    )
    assert unheard_probe["heard_text"] == ""
    assert unheard_probe["delivery"] == "queued"

    turn2, created2 = client.portal.call(
        partial(
            store.commit_answer,
            attempt_id,
            owner,
            "part-cont",
            "Second half completing the answer.",
            2100,
            {"source": "synthetic"},
            pending=True,
        )
    )
    assert created2 is True
    assert turn2["id"] == turn1["id"]
    assert turn2["text"] == "First half of synthetic answer. Second half completing the answer."

    refreshed_probe = query(client, "SELECT * FROM turns WHERE id=%s", (unheard_probe["id"],))[0]
    assert refreshed_probe["metadata"].get("superseded_by_continuation") is True

    refreshed_wait = query(client, "SELECT * FROM turns WHERE id=%s", (heard_wait["id"],))[0]
    assert "superseded_by_continuation" not in refreshed_wait["metadata"]
    client.portal.call(store.release, attempt_id, owner)


def test_resolve_candidate_fences_stale_revision_owner_and_expired_lease_on_held_state(client):
    owner1 = "owner-resolve-1"
    owner2 = "owner-resolve-2"
    store, started = _start_owned_attempt(client, owner1)
    attempt_id = started["id"]
    rev0 = started["revision"]

    turn1, created1 = client.portal.call(
        partial(
            store.commit_answer,
            attempt_id,
            owner1,
            "held-part-1",
            "Partial synthetic reasoning.",
            1200,
            {"source": "synthetic"},
            pending=True,
        )
    )
    assert created1 is True
    rev1 = client.portal.call(store.attempt, attempt_id)["revision"]
    assert rev1 == rev0 + 1

    query(
        client,
        "UPDATE turns SET metadata=metadata||'{\"silence_no_response\":true}' WHERE id=%s RETURNING id",
        (turn1["id"],),
    )

    held = client.portal.call(
        partial(
            store.resolve_candidate,
            attempt_id,
            owner1,
            turn1["id"],
            rev1,
            "held",
            kind="answer",
            wait_seconds=5.5,
        )
    )
    assert held is not None
    assert held["metadata"]["completion_state"] == "held"
    assert held["metadata"]["unfinished"] is True
    assert held["metadata"]["wait_seconds"] == 5.5
    assert held["metadata"]["conversation_kind"] == "answer"
    assert "silence_no_response" not in held["metadata"]
    assert "covered_question_ids" not in held["metadata"]

    stale_rev_result = client.portal.call(
        partial(store.resolve_candidate, attempt_id, owner1, turn1["id"], rev0, "complete")
    )
    assert stale_rev_result is None

    wrong_owner_result = client.portal.call(
        partial(store.resolve_candidate, attempt_id, owner2, turn1["id"], rev1, "complete")
    )
    assert wrong_owner_result is None

    query(
        client,
        "UPDATE attempts SET lease_until=now()-interval '1 second' WHERE id=%s RETURNING id",
        (attempt_id,),
    )
    expired_lease_result = client.portal.call(
        partial(store.resolve_candidate, attempt_id, owner1, turn1["id"], rev1, "complete")
    )
    assert expired_lease_result is None

    client.portal.call(store.claim, attempt_id, owner2)
    old_owner_after_takeover = client.portal.call(
        partial(store.resolve_candidate, attempt_id, owner1, turn1["id"], rev1, "complete")
    )
    assert old_owner_after_takeover is None

    still_held = query(client, "SELECT * FROM turns WHERE id=%s", (turn1["id"],))[0]
    assert still_held["metadata"]["completion_state"] == "held"
    assert still_held["metadata"]["unfinished"] is True
    assert still_held["metadata"]["wait_seconds"] == 5.5

    resumed, created2 = client.portal.call(
        partial(
            store.commit_answer,
            attempt_id,
            owner2,
            "held-part-2",
            "Completed synthetic reasoning after reconnect.",
            2500,
            {"source": "synthetic"},
            pending=True,
        )
    )
    assert created2 is True
    assert resumed["id"] == turn1["id"]
    assert resumed["text"] == "Partial synthetic reasoning. Completed synthetic reasoning after reconnect."
    assert resumed["metadata"]["completion_state"] == "pending"
    assert "unfinished" not in resumed["metadata"]
    assert "wait_seconds" not in resumed["metadata"]

    rev2 = client.portal.call(store.attempt, attempt_id)["revision"]
    assert rev2 == rev1 + 1
    assert (
        client.portal.call(
            partial(store.resolve_candidate, attempt_id, owner2, turn1["id"], rev1, "complete")
        )
        is None
    )

    completed = client.portal.call(
        partial(store.resolve_candidate, attempt_id, owner2, turn1["id"], rev2, "complete")
    )
    assert completed is not None
    assert completed["metadata"]["completion_state"] == "complete"
    assert "unfinished" not in completed["metadata"]
    client.portal.call(store.release, attempt_id, owner2)


def test_legacy_nonpending_commit_creates_separate_turns_and_retries_once(client):
    owner = "owner-legacy"
    store, started = _start_owned_attempt(client, owner)
    attempt_id = started["id"]
    rev0 = started["revision"]

    turn1, created1 = client.portal.call(
        partial(
            store.commit_answer,
            attempt_id,
            owner,
            "legacy-1",
            "First legacy synthetic answer.",
            1000,
            {"source": "synthetic"},
        )
    )
    assert created1 is True
    assert turn1["request_id"] == "legacy-1"
    assert turn1["text"] == "First legacy synthetic answer."
    assert "completion_state" not in turn1["metadata"]
    assert turn1["metadata"]["input_fingerprints"] == {"legacy-1": digest("First legacy synthetic answer.")}
    assert client.portal.call(store.attempt, attempt_id)["revision"] == rev0 + 1

    retry1, created_r1 = client.portal.call(
        partial(
            store.commit_answer,
            attempt_id,
            owner,
            "legacy-1",
            "First legacy synthetic answer.",
            1000,
            {"source": "synthetic"},
        )
    )
    assert created_r1 is False
    assert retry1["id"] == turn1["id"]
    assert client.portal.call(store.attempt, attempt_id)["revision"] == rev0 + 1

    with pytest.raises(Conflict):
        client.portal.call(
            partial(
                store.commit_answer,
                attempt_id,
                owner,
                "legacy-1",
                "Changed legacy synthetic answer.",
                1000,
                {"source": "synthetic"},
            )
        )

    turn2, created2 = client.portal.call(
        partial(
            store.commit_answer,
            attempt_id,
            owner,
            "legacy-2",
            "Second legacy synthetic answer.",
            2000,
            {"source": "synthetic"},
        )
    )
    assert created2 is True
    assert turn2["id"] != turn1["id"]
    assert turn2["text"] == "Second legacy synthetic answer."
    assert client.portal.call(store.attempt, attempt_id)["revision"] == rev0 + 2

    retry2, created_r2 = client.portal.call(
        partial(
            store.commit_answer,
            attempt_id,
            owner,
            "legacy-2",
            "Second legacy synthetic answer.",
            2000,
            {"source": "synthetic"},
        )
    )
    assert created_r2 is False
    assert retry2["id"] == turn2["id"]

    candidate_rows = query(
        client,
        "SELECT id FROM turns WHERE attempt_id=%s AND speaker='candidate' ORDER BY sequence",
        (attempt_id,),
    )
    assert [row["id"] for row in candidate_rows] == [turn1["id"], turn2["id"]]
    assert client.portal.call(store.attempt, attempt_id)["revision"] == rev0 + 2
    client.portal.call(store.release, attempt_id, owner)
