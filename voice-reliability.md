# Voice reliability implementation

December 21, 2026. Changes remain **uncommitted on `dev`**. Nothing pushed, merged or deployed. Evaluation logic, prompts, rubric and score arithmetic are unchanged.

## Architecture and decisions

A logical candidate answer now owns an ordered recognition ledger, independently of individual STT captures. Provider segmentation, defensive socket rotation and recovery cannot complete the answer. Existing Silero/SmartTurn endpoints, semantic continuation, barge-in and playback generation fences remain in use.

- Gnani receives `x-max-speech-s=20` on the existing connection, with explicit English/model headers and a 300-second idle setting. Socket rotation defaults to 50 seconds; `STT_ROTATION_SECONDS=0` disables that defensive guard.
- Each capture has an independent bounded PCM ring, default 60 seconds, separate from the 64-frame realtime queue. Raw audio stays in memory and references are cleared after reconciliation/cancellation; it is never written to files or PostgreSQL.
- Provider finals progressively checkpoint into the existing candidate `turns` row as `recognizing`/unfinished. A monotonic revision and owner lease fence updates. Final answer commit updates that row; late snapshots cannot rewind it. Continuations keep the existing turn identity, with aliases fencing superseded inputs. No migration or new dependency is required.
- Recovery retranscribes the **whole buffered capture**, in ordered non-overlapping clips of at most 20 seconds, using Gnani REST. This avoids inventing sample alignment from provider VAD durations. Successful recovery atomically replaces that capture's proposed text; its earlier finalized evidence remains in provenance. Identical provider finals are idempotent; conflicting finals cannot silently overwrite an earlier checkpoint.
- No fuzzy text deduplication: intentional repetition must survive. Multiple REST chunks are marked `boundary_ambiguous`; sample intervals and original/fallback quotations remain available for subsequent evaluation work. Recognition accuracy at hard seams still needs human listening.

## Changes and failure behavior

Primary code: `backend/voice.py` (`Capture`, `SpeechInput`), `backend/recognition.py` (`SpeechRecovery`), `backend/db.py` (`save_voice_answer`), `backend/session.py` (checkpoint/reconnect/recovery flow), and the candidate/report notices. Settings are documented in `.env.example`.

An upstream close/send/finalization failure retires the old capture and releases its STT permit. Fresh live recognition continues; background recovery never calls the interruption handler or restarts the technical question. Each provider is committed immediately at its endpoint, even when ordered assembly is waiting for an older recovery. Assembly waits for earlier capture outcomes and the normal conversational endpoint, including when SmartTurn is disabled or unavailable.

Recovery has one application-wide HTTP semaphore (default 1), a two-second slot wait, a 15-second budget per failed window, at most two HTTP attempts per clip, and four recovery windows per logical answer. Authentication/quota/invalid/truncated responses are not blindly retried. Persistent failures back off, at most two finalizers are retained per input, and overload/buffer exhaustion becomes an explicit unavailable range rather than an unbounded queue or browser disconnect. WebSocket permits and REST concurrency are separately bounded; account-wide combined capacity remains a deployment acceptance check.

If recovery fails, already recognized words and their independent provenance survive. The affected capture is marked with its failure, recovery outcome and unavailable sample range; the candidate receives a notice. At the next safe pause Rin asks only for the missing part, without consulting the interviewer model or repeating the original technical question. Restated speech can proceed normally. Reconnect restores the saved progress and listens for continuation, rather than replaying the question. Pending recognition is marked incomplete at interview finish.

Structured connection logs include attempt/answer/capture identity, requested tuning, echoed handshake fields, provider request ID, close code/reason, segment identity/counts and recovery outcomes. Text/audio and credentials are excluded from logs. Transcript/provenance retains the normal attempt retention/deletion policy.

## Verification

- Full offline regression run: **446 passed, 1 opt-in live test skipped**. After cleanup/restatement refinements, the targeted voice suite passed **81 tests, 1 live test skipped**; the final provider-commit/result/permit checks passed **11 tests** rather than repeating the full suite.
- TypeScript typecheck and existing playback acknowledgement/generation checks passed; Ruff and whitespace checks passed.
- Consolidated deterministic acceptance covers 180–300-second answers, failures around 10/49/60/120 seconds, SmartTurn on/off/failure, five simultaneous isolated answers, recovery exhaustion, bounded buffers, late/duplicate/conflicting finals, stale checkpoint revisions, owner fencing, reconnect without replay, restatement, cancellation and STT/REST permit cleanup. Assertions compare complete ordered word sequences, or the retained words plus explicit unavailable ranges.
- Account compatibility: one existing synthetic 7.44-second WAV was successfully transcribed through the documented REST multipart contract (`audio_file`, `model`, `language_code`, `format`; JSON `success`/`transcript`). No candidate audio was used.
- Actual paced Gnani check: **40 seconds**, injected upstream failure at **10 seconds**, **one logical answer**, **two captures**, **one recovered capture**, and **contiguous input sample coverage**. Completed in 43.02 seconds. This verifies account/protocol interoperability and recovery, not word-perfect acoustic quality or several-minute production acceptance.

Offline commands (the suite's `client` fixture resets only the dedicated `hirerin_test` database):

```bash
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -q -p no:cacheprovider tests/test_voice_continuity.py tests/test_hybrid_turns.py tests/test_smart_turn_input.py tests/test_admission_and_finish.py tests/test_reliability.py
.venv/bin/ruff check backend tests
npm run typecheck --prefix frontend
node tests/voice_playback.cjs
```

## Remaining limits and outstanding live tests

Unrecognized audio does not survive browser/network loss or backend process death; recognized checkpoints do. There is no browser audio retransmission ring or permanent audio retention. Disabling rotation can let a capture exceed its ring; a later failure then preserves known finals but explicitly marks recovery unavailable. Recovery latency, quota pressure and short/silent clip rejection can require restatement. The original deadline continues running.

The existing evaluator still excludes whole incomplete/uncertain turns. Reliable subsegments are preserved for the next evaluation phase; this implementation does not relax scoring eligibility or certify a partially recovered answer as complete. Existing answer-length limits still apply. Acoustic cut boundaries, provider segmentation behavior and real browser/network conditions require acceptance listening.

The opt-in test below uses **real provider quota**, an existing synthetic mono PCM16 16 kHz WAV, paced input, a forced upstream send failure, and the production recovery adapter. It writes no audio or application database records and prints counts only. The repository-local cached fixture is `tests/artifacts/voice-quality/ws-single-16000.wav`; set `VOICE_FIXTURE` to another existing synthetic WAV if that ignored artifact is absent. Do not use a candidate recording.

```bash
# Normal multi-minute segmentation and defensive rotation; no injected fault.
HIRERIN_LIVE=1 VOICE_SECONDS=180 VOICE_FAIL_AT=-1 \
  .venv/bin/python -m pytest -q -s -p no:cacheprovider \
  tests/test_voice_continuity.py::test_live_gnani_answer_continuity

# Five-minute continuity with an unexpected failure at 61 seconds.
HIRERIN_LIVE=1 VOICE_SECONDS=300 VOICE_FAIL_AT=61 \
  .venv/bin/python -m pytest -q -s -p no:cacheprovider \
  tests/test_voice_continuity.py::test_live_gnani_answer_continuity

# Compare actual provider lifetime without the defensive rotation guard.
HIRERIN_LIVE=1 VOICE_SECONDS=180 VOICE_FAIL_AT=-1 VOICE_ROTATION_SECONDS=0 \
  .venv/bin/python -m pytest -q -s -p no:cacheprovider \
  tests/test_voice_continuity.py::test_live_gnani_answer_continuity
```

Run these sequentially after checking the account's available quota/capacity. Inspect sample coverage, capture states and diagnostics, then listen to a real browser interview with 2–3-minute synthetic/consented answers, deliberate pauses and interruptions. Separately validate five-interview WebSocket-plus-REST capacity on the deployed route before raising concurrency. No production capacity or perfect-transcription claim follows from the offline simulations.

Provider references: [realtime STT](https://docs.gnani.ai/api/STT/stt-websocket), [REST transcription](https://docs.gnani.ai/api/STT/speech-to-text).
