# hireRin reliability investigation

Investigation date: December 21, 2026, Asia/Kolkata. Scope: the current `dev` checkout, recent history and reflog, existing uncommitted changes, the local application database, available local logs/artifacts, and current Gnani documentation. This is an investigation, not an implementation or deployment.

## 1. Findings and recommended direction

The voice and evaluation problems interact, but they have several distinct causes. Fixing the approximately one-minute disconnect alone will not make assessment reliable.

1. **The committed voice implementation allows an STT transport failure to terminate the candidate WebSocket.** A normally closed provider receiver becomes `stt_closed_early`; a later microphone frame rethrows the failed capture task's exception. `VoiceSession.run()` has no local recovery around that feed, and the application closes the browser connection with 1011. I reproduced the exception path with a fake provider. The precise reason Gnani closed the historical connection at approximately 61 seconds is **not independently established** by the available logs.
2. **Anti-gravity's uncommitted patch is useful containment, but does not fulfill the long-answer requirement. Recommendation: modify it before accepting it as the solution.** It catches three feed failures and rotates captures at 50 rather than 90 seconds. A simulated 192-second clean answer stays together with SmartTurn available. Without SmartTurn, the same answer is published as separate chunks while speech continues. On unexpected failure, an uncertain prefix is published separately, and untranscribed audio from the failed capture has no replay path. The added regression test checks only the immediate catch and state transition.
3. **The local `a6663f89` AI answer was recorded and is currently eligible for assessment.** Its missing rating is explained by persisted citation-validation failures, not by the answer being absent or flagged uncertain. Its problem-solving assessment also explicitly uses “I think I already answered” as adverse evidence after a repeated question. That is an actual fairness defect in the saved report.
4. **Reliable pieces can be unnecessarily excluded.** Transport completeness, semantic completeness and transcription reliability are represented largely by flags on a whole candidate turn. One failed continuation makes an otherwise valid assembled prefix uncertain and unscorable. A technically complete answer still pending the interviewer's semantic decision becomes `incomplete` at finish and is also excluded. Outgoing `clarify`, `repeat` and `wait` actions can classify the entire preceding candidate turn as non-substantive.
5. **Validation is stronger against over-credit than against under-credit.** Assessed criteria receive condition-level audit checks. An `insufficient_evidence` criterion has no mandatory corresponding condition check or evidence search. An auditor can therefore accept an unjustified omission without Python detecting it. Retention protects independently accepted ratings, but can preserve an unfair low rating as well as a fair one.
6. **Current code is not a complete restoration of a 3:30 PM version.** The nearest checkpoint is `ec3a70d`, December 20 at 15:21:47 IST; its evaluation implementation matches `e0089ef` at 15:03. Current code restores Gemini auditing and removes subsequent counterexample/citation-reference machinery, while retaining later per-target retention, quote normalization, introduction exclusions and other changes. Documentation still describes parts of the removed Groq audit.

Retain the existing FastAPI/LangGraph/PostgreSQL architecture. Introduce a durable logical answer with independently tracked recognition segments, a bounded transient audio recovery buffer, and recovery that does not release the conversational floor. Improve evidence eligibility and audit missing assessments in both directions. Do not change weights or raise scores to compensate for missing data.

## 2. Scope, evidence and limits

### Checkout and working tree

- Branch: `dev`; HEAD: `5a77f10e8b56b8453d084b34f5a730d65ef2ba22`.
- `master` points at `24f6737`, the later merge of these changes. A branch/commit does not establish what is loaded in the local process or deployed on Azure.
- At entry, three files were modified: `backend/app.py` (+1 line), `backend/voice.py` (+16/-3), and `tests/test_reliability.py` (+52).
- These modifications were reviewed and left intact. Only this requested report was added. No application code, prompts, configuration, database records, Git references or deployment were changed.
- Fingerprint of the three-file diff at inspection: SHA-256 `3e4e0c68c7e66bb34dba61b219e4ff9a1076a83de8fa6d6e4062e4e55da7207a`.

### Evidence inspected

- Current backend, microphone/playback client, candidate recovery UI, report UI, database schema, deployment routing and focused tests.
- Git log, relevant diffs and reflog, including original commit identities before history cleanup.
- Read-only PostgreSQL queries against the configured **local** `hirerin` database. Connections explicitly used `default_transaction_read_only=on`.
- Full selected transcripts, frozen plans, saved reports and diagnostics for `a6663f89d1be4b91be880c24c26e0e6f` and `fc2c0d8cce2e4683acc1602dc0798c75`.
- The prefix `7ca94708` was not present locally. Searches in local private reports and test artifacts found no matching exports for these three prefixes.
- `/tmp/hirerin-api-current.log`, `/tmp/hirerin-quick-api.log`, and `/tmp/hirerin-release-api.log` exist, but their available contents do not record the relevant attempt/error sequence. Their file modification times end before the selected later interviews. No production host was accessed.
- Prior private engineering findings were used as historical context, not as independent proof. In particular, prior synthetic success and earlier model-quality experiments do not prove real long-form reliability.
- Current primary provider reference: [Gnani realtime STT protocol](https://docs.gnani.ai/api/STT/stt-websocket), consulted during this investigation.

### Important limitations

There is no retained original candidate audio for these attempts, no raw provider event/close trace, no per-capture ID in persisted diagnostics, and no runtime build/prompt fingerprint on the attempts. The exact historical audio content, provider close reason, duration of the failed STT socket, browser close code, and exact model audit outputs cannot be reconstructed from the database alone. The prior 61/62-second measurements remain supplied observations, not newly measured facts.

No new paid provider calls or live candidate interviews were started. The new failure experiments used fake providers and accelerated audio frames. They establish code behavior, not acoustic quality, provider uptime, network performance or production capacity.

## 3. Current architecture and lifecycle

### 3.1 Plan, attempt and ownership

Recruiters publish immutable `plan_versions`. An attempt binds to a frozen plan, including role, level, questions, criterion anchors, weights and rubric version. A private resume cookie authorizes reconnection; a database owner lease prevents concurrent owners. The original deadline is assigned once and survives reconnects.

`backend/app.py:create_app()` creates one Store, LangGraph controller, model client, TTS output, shared STT semaphore, session registry and evaluation/maintenance workers. The supported deployment has one API process. Defaults are five active interviews, five STT streams, five TTS streams and two in-flight model requests per configured pool. Local settings inspected had those capacity values and SmartTurn enabled; this does not verify Azure settings.

Key references:

| Responsibility | Current code reference |
|---|---|
| Application lifecycle and shared resources | `backend/app.py:66`, `create_app.lifespan` |
| Frozen plan and rubric contracts | `backend/models.py:15`, `Competency`, `Question`, `Plan` |
| Transcript source of truth | `backend/db.py:57`, `Store.transcript`; migrations `001_initial.sql` |
| Owner claim, admission and lease | `backend/db.py:105`, `claim`, `heartbeat`, `start`, `release` |
| Answer idempotency and continuation merge | `backend/db.py:157`, `commit_answer` |
| Semantic completion metadata | `backend/db.py:276`, `resolve_candidate` |
| Atomic finish/evaluation enqueue | `backend/db.py:305`, `finish` |

### 3.2 Browser microphone and transport

`frontend/lib/voice.ts:VoiceClient` acquires the microphone with echo cancellation, noise suppression and gain control. `frontend/public/pcm-worklet.js` resamples into 16 kHz mono frames. `VoiceClient.frame()` converts these into little-endian PCM16 and sends them over the candidate WebSocket. Silence is sent too; muting sends zeros and a control message.

There is **no browser answer-audio replay buffer, sample sequence or audio receipt acknowledgement**. Frames produced while the client is inactive, disconnected, or has a suspended/closed audio context are discarded. `bufferedAmount > 64000` causes reconnect: roughly two seconds of PCM is the browser backlog threshold, not recoverable storage.

On socket close the client flushes playback and retries with exponential backoff, capped at eight consecutive failed connection attempts. A successful `ready` resets that counter; repeated failures after successful reconnections can continue throughout an interview. The microphone can remain open during reconnect, but that does not mean its audio is retained or sent.

The candidate UI warns that committed answers are saved and unsaved words may require continuing. `answer_saved` acknowledges a committed transcript turn, not every provider transcript segment or audio frame.

References: `frontend/lib/voice.ts:203` (`frame`), `:271` (`connect`), `:412` (`onclose`); `frontend/app/i/[share]/page.tsx` (`answer_saved`, recovery notices, Retry saved turn).

### 3.3 Local speech detection and provider capture

`VoiceSession.run()` feeds each browser binary message directly into `SpeechInput.feed()` (`backend/session.py:1135`). The latter splits input into 1,024-byte frames: 512 samples, or 32 ms.

Local Silero VAD starts a capture after approximately 128 ms of detected speech. A six-frame preroll retains up to 192 ms. The last 250 frames, eight seconds, are retained for SmartTurn. **That eight-second history is for acoustic inference; it is not a recovery buffer.**

Each `Capture` opens an isolated Gnani STT WebSocket. The code is capture-scoped, but the provider socket can carry multiple utterances: it tracks a set of `speech_start` utterance IDs and multiple finalized transcript segments.

Current requested headers include English `en-IN`, Prisma v3.0, 16 kHz, VAD threshold 0.7, minimum speech 160 ms, minimum silence 900 ms and maximum segment speech 90 seconds. The handshake checks sample rate and chunk size; it does not persist the complete effective provider configuration or request ID.

The provider-send queue holds 64 frames, approximately 2.048 seconds. It paces transmission in real time and rejects frames older than two seconds. A capture waits up to 1.5 seconds for an STT slot, up to five seconds for connection/hello, and up to three seconds for a send. These bounds prevent unbounded queues but do not retain lost audio.

`Capture._run.receive()` stores only final transcript events; events explicitly marked `is_final=False` are ignored. There is no persisted interim text. `Capture.partial()` is misleadingly named: it returns already-finalized pieces available in memory, with blanket `uncertain=True`; it does not recover the current untranscribed utterance.

References: `backend/voice.py:53` (`Capture`), `:108` (`_run`), `:139` (`receive`), `:228` (`partial`), `:240` (`SpeechInput`), `:366` (`feed`).

### 3.4 Endpointing and assembling an answer

With SmartTurn available, initial silence around 0.64 seconds starts an acoustic assessment using the last eight seconds. COMPLETE ends the capture. WAIT allows continuation until about 1.8 seconds of total silence, then commits the capture for the live interviewer to make a semantic decision. Unavailable/failed SmartTurn falls back to the approximately 1.1-second VAD silence endpoint.

Capture finalizers are serialized by `result_lock`. Their results accumulate in `SpeechInput.segments` while speech is still busy. `_result()` joins the text and propagates metadata onto one candidate turn. Normal continuation can subsequently merge into the same durable candidate row if no intervening substantive interviewer text was confirmed heard. Input fingerprints guard retries.

Critically, finalized provider pieces and completed internal captures are not necessarily persisted while an answer continues. They can remain only in memory until the logical answer publishes. Process death during a multi-minute answer can therefore lose previously recognized text too.

### 3.5 Semantic decisions, questions and playback

LangGraph currently supplies policy boundaries and checkpointing, not audio transport or a complex multi-node interview planner. The Groq live interviewer receives frozen rubric context, eight recent turns in full, up to twelve older 300-character excerpts, and question/probe history. It emits a JSON action header followed by speech. Gemini is a fallback before a first spoken phrase enters the output queue.

`listen` silently holds an unfinished thought. Other actions resolve the pending candidate input and may mark it as thinking/repeat/clarification. Required verbatim questions and repeats substitute saved text. Probe counts are based on distinct delivered, answered questions. A consecutive probe budget can reset after an ask/move-on; it is not a global criterion budget or a proof of sufficient rubric coverage.

Question text is saved before TTS. TTS uses one reusable connection per response, generation tags fence stale audio, and browser `played`/`delivered` acknowledgements advance `heard_text`. Clearing pending progression and confirming delivery is atomic. A partial spoken phrase has no word-level acknowledgement; the entire phrase may remain unconfirmed if interrupted before its acknowledgement.

References: `backend/controller.py:29` (`boundaries`), `:119` (`question_progress`), `:183` (`live_context`), `:302` (`action_stream`); `backend/session.py:343` (`respond`), `:823` (`acknowledge`), `:835` (`delivered`); `frontend/lib/voice.ts:345` (playback acknowledgements).

### 3.6 Finish and evaluation

Finish marks the attempt processing and atomically enqueues an evaluation job. Pending/held candidate turns are changed to incomplete/unfinished. Evaluation workers lease jobs for three minutes, retry provider failures on a bounded schedule, then mark persistent failures `report_failed`. Reports are generated from committed database turns, not browser audio or an acoustic recording.

There is no separate deterministic evidence extractor. The evaluator model selects evidence and proposes ratings together. Python validates identity, quotation, reliability and report structure; a second model invocation audits selected anchors; one semantic repair is allowed.

Current evaluation and audit both use Gemini. Numeric reports retain independently accepted criteria across a semantic repair; unresolved targets become insufficient evidence. Python computes all score arithmetic. Legacy rubric v1 reports keep legacy labels.

References: `backend/evaluation.py:493` (`evaluate`), `:659` (`EvaluationWorker`); `backend/providers.py:304` (`structured`); `backend/scoring.py:48` (`summarize`).

## 4. Relevant history and potential regressions

All times below are IST on December 20 unless otherwise stated. Commit messages alone were not treated as proof of their implementation.

| Checkpoint | Relevant behavior/change |
|---|---|
| December 19 `33b0c71` | Reduced voice latency; continued-answer and capture-finalization protection. |
| December 19 `21ed939`, `e43052e`, `ca55959` | SmartTurn, thinking/silence behavior, acoustic/semantic completion and failure-evidence preservation. The whole-turn incomplete/uncertain representation predates the current patch. |
| December 19 `94a80e5` | Versioned numeric 0–4 scoring with weighted Python aggregation. |
| `e0089ef`, 15:03 | Tighter condition-level evidence review and recovery-state protection. Evaluation still used Gemini audit, exact quotes and one repair. |
| `ec3a70d`, 15:21:47 | Nearest commit to the reported 3:30 PM baseline. Evaluation and evaluation models are unchanged from `e0089ef`. There is no 15:30 commit in the examined 14:45–16:00 history window. |
| `deefe8b`, 19:36 | Welcome/readiness plus independent Groq numeric audit, counterexample checks, citation-reference indirection and capacity fallback. Prior private experiments measured a narrow over-credit improvement, with remaining limitations. |
| `49e3cde` | Per-target validation/retention: a rejected criterion or qualification need not wipe the entire report; rejection histories become review notes. |
| `1e9dbf5` | Gemini numeric audit restored; counterexample and citation-reference machinery removed. Introduction/welcome exclusions, intro continuation boundary and quote snapping added/retained. |
| `5a77f10` | STT English selection, lost-audio wording in evaluator policy, idempotent GET retry and report UI cleanup. This does not implement STT reconnection. |
| Uncommitted | Feed-error catch, 50-second capture rotation, top-level provider warning and one immediate-rollover test. |

The final three commits share an author timestamp of 23:06:03 because history was cleaned up. The reflog preserves original commits `7015ab8` (21:33), `f7f4d54` (22:29), and `87a02d0`/`7a50b0a` (22:52/22:53), plus resets and the final amend. The earlier low-scoring attempt started at 22:32:59, and the later one at 23:07:06. They therefore straddle source changes, but without a runtime fingerprint it is unsafe to assert the exact loaded revision of each server.

**Consequences for interpreting a rollback:** current behavior is a hybrid of the earlier evaluator architecture and later fixes. Returning wholesale to `ec3a70d` would also remove useful retention and recovery fixes. Conversely, keeping the current Gemini-only audit relinquishes the model diversity of the later independent audit. Neither historical synthetic results nor a single 75-point interview settles that trade-off.

`docs/architecture.md` and related walkthrough text still describe Groq numeric auditing, counterexample/citation machinery and capacity fallback that are absent from current `evaluate()`. Update those descriptions alongside an eventual implementation; they currently mislead incident investigation.

## 5. Voice diagnosis: confirmed behavior and remaining hypotheses

### 5.1 Confirmed exception propagation

The committed path is:

```text
provider receiver ends normally before local capture ends
  → Capture._run sees receiver.done()
  → ProviderError("stt_closed_early")
  → Capture.run stores exception and fails its task
  → next Capture.feed calls task.result() and rethrows
  → SpeechInput.feed propagates
  → VoiceSession.run propagates after finally/cleanup
  → app.voice catches ProviderError and closes browser WebSocket 1011
  → browser reconnects; server reconstructs committed state
```

Code: `backend/voice.py:66–69`, `:168–170`; `backend/session.py:1135`, `:1207`; `backend/app.py:744–750`.

An abnormal WebSocket close, send error or timeout can instead become `stt_failed`. Provider `error` events become `stt_provider_error`. The error names distinguish application paths, but current code throws away the original close code/reason and provider message, so `stt_failed` does not identify one cause.

The fake provider experiment returned a finalized segment and then ended normally. Feeding subsequent audio produced `stt_closed_early`; the salvage result contained only that earlier segment, marked uncertain. This independently verifies the application mechanism described in the prior investigation. It does not prove why the real provider closed.

### 5.2 Provider behavior does not establish a universal 60-second speech limit

The current [Gnani protocol reference](https://docs.gnani.ai/api/STT/stt-websocket) describes multi-utterance streaming, a 15-minute session cap and a separate default 60-second idle timeout. It describes `x-max-speech-s` as a segment-transcription boundary, with a 5–120-second range, and recommends 20–30-second segmentation for monologues. A per-utterance error may leave a session open. Older `lang_code`/`x-model` spellings remain accepted.

Thus “single-utterance socket expires after 60 seconds” is not a confirmed general provider contract. Plausible explanations include the idle timer's actual implementation during a long open segment, account/service-version behavior, provider VAD not recognizing ongoing speech, a proxy timeout, or a backend/provider fault. Capture age, last `speech_start`/`processing`/final timestamps and the raw close reason would distinguish these. Merely increasing `x-max-speech-s` is not a defensible fix.

### 5.3 What survives each failure

| Data/state | Current location | Effect of an STT failure or reconnect |
|---|---|---|
| Audio still in the browser worklet / produced while disconnected | Transient browser memory | No replay; frames not sent while inactive are dropped. |
| Browser WebSocket backlog | Browser transport | A close discards unsent audio; no sequence-based reconciliation. |
| Capture's queued PCM | In-memory queue, at most 64 frames | Old capture is retired; queue is not transferred/replayed. |
| PCM already sent but not transcribed | Provider only; local history contains at most eight seconds | No authoritative replay window; can be lost entirely. |
| Non-final/interim STT text | Ignored by receiver | Not available for salvage or report review. |
| Provider-finalized pieces in active capture | `Capture.finalized` | Best-effort salvage on orderly cleanup; whole salvage marked uncertain. Process death loses it. |
| Successful earlier captures within ongoing answer | `SpeechInput.segments` | Can remain memory-only; failure publishes them together with blanket uncertainty/incompleteness. |
| Committed pending/held candidate answer | `turns` row | Durable, but scoring excludes it until resolved; finish can mark it incomplete. |
| Complete committed candidate turn | `turns` row | Durable and reused on reconnect; no audio retransmission required. |
| Generated question and confirmed heard prefix | `turns.text`, `heard_text`, delivery | Durable; resume may replay an interrupted/unconfirmed question. |
| Attempt plan, clock, lease and progression | PostgreSQL | Preserved/fenced; deadline continues during disruptions. |

The existing recovery is considerably better than losing every turn, but **durable after an answer ends** is not equivalent to **durable throughout a long answer**.

### 5.4 Finalization and shutdown gaps

- `Capture.finish()` enqueues a sentinel, drains queued audio and sends `commit`. It waits for finals and a quiet period. A closed receiver is treated as failure even if it already emitted usable finals; normal finalization then loses the distinction between known complete pieces and an uncertain tail.
- `SpeechInput._finish()` salvages provider finals on a ProviderError, joins all pending segments and publishes `incomplete=True`. `_result()` then makes the entire result uncertain. There is no per-span confidence or missing-audio boundary.
- `SpeechInput.close()` sets closed, cancels capture/finalizers and salvages only existing final text. It does not flush live audio through the provider. Sudden process death cannot run this cleanup at all.
- `finish_pending()` has a direct `capture.feed()` call for leftover padded audio outside the new feed catch. That path can still fail. Explicit End has a ten-second bounded flush; deadline finish instead has a short close/salvage path. Errors and deadline fencing can leave only partial data.
- Catching all provider errors as recoverable would also be wrong: authentication, configuration, invalid audio and exhausted capacity require different handling. Recovery must classify failures explicitly.

## 6. Assessment of Anti-gravity's uncommitted changes

### 6.1 Exact change and immediate benefit

`backend/voice.py:412–426` catches `stt_closed_early`, `stt_capture_closed` and `stt_failed` from an existing capture's `feed()`, provided fewer than two finalizers exist. It adds the triggering frame to preroll, ends the capture as a segment and continues accepting input. `:441` lowers the time threshold from 90 to 50 seconds. `backend/app.py:745` adds a top-level warning. The test at `tests/test_reliability.py:287` asserts capture detachment, one preroll frame and collecting state.

These are reasonable containment ideas: stop treating an ordinary STT lifetime event as loss of the whole interview transport; keep the failed frame; rotate before a suspected boundary. The top-level warning should be retained, with structured attempt/capture context and diagnostics added later.

### 6.2 Measured gaps

| Offline experiment | Result in current working tree | Implication |
|---|---|---|
| Committed HEAD, feed throws early close | Exception escapes `SpeechInput.feed()` | Original crash path reproduced. |
| Patched feed, early close with available partial | Feed survives; partial is published uncertain/incomplete; later speech publishes separately | Transport survival improved; logical answer continuity and reliable-prefix preservation are incomplete. |
| Clean 192-second speech, SmartTurn available | Four captures joined into one final result after pause, no error | Clean-path long-answer assembly works in this controlled schedule. |
| Same speech, SmartTurn unavailable | Three segment results publish while speech continues; fourth after pause | Transport rollover is incorrectly allowed to release the candidate's floor in fallback mode. |
| Valid prefix plus a failed continuation | Combined prefix/tail becomes uncertain and `reliable()` returns false | Valid finalized content is excluded along with the failed part. |

The 192-second tests use accelerated 32 ms frames with fake VAD/captures. They do not measure real-time sockets or word loss at a hard boundary.

### 6.3 Why it is insufficient

1. **No recovery of the failed capture's untranscribed audio.** Keeping one failed frame and subsequent preroll cannot recover the previous seconds or minute. Already queued frames and an in-flight provider utterance remain unrecoverable.
2. **Recovery invokes the existing failure finalizer.** That finalizer publishes incomplete text and calls `VoiceSession.error()`, which interrupts response work and emits a retry/repeat-oriented error. It is not a transparent segmentation operation. A recoverable socket rollover needs a separate lifecycle outcome from an unrecoverable answer gap.
3. **Logical holding depends on acoustic-model availability.** Both timed rollover and caught failure use `bool(smart)`. VAD fallback should change how silence is detected, not whether uninterrupted speech belongs to the same answer. The fallback defect existed at the older 90-second rollover too; the patch brings it forward to 50 seconds.
4. **Hard cuts have no overlap/context strategy.** The code preserves sequential frames at a normal boundary, but cannot guarantee recognition of a word split across two independent STT/VAD contexts. This is an acoustic risk requiring a real-audio test, not proof that frames are currently dropped at every cut.
5. **Capacity still propagates fatally.** `too_many_pending_captures`, `stt_busy`, `stt_backlog`, provider error events and other close/finalization outcomes are not recovered by this catch. Delayed finalization can leave multiple sockets/permits occupied, making a new capture fail within 1.5 seconds. Five admitted interviews do not imply spare capacity for five simultaneous rotations.
6. **New-capture preroll feeds and finish-time feed remain outside the catch.** The test does not cover those paths or await a successful continuation.
7. **Fifty seconds is a heuristic, not an observed effective provider lifetime.** It counts fed audio duration, not elapsed socket time. It may avoid the reported event under normal pacing without explaining or tolerating all provider failures.
8. **No durable checkpoints, bounded retry policy or recovery budget.** Repeated failures can produce many fragments, repeated error messages and loss of scoring eligibility without ever closing the browser socket.

### 6.4 Recommendation

**Modify, do not discard wholesale, and do not merge/deploy unchanged as a complete fix.** Keep early-failure isolation and a conservative rollover guard. Make transport rotation independent of SmartTurn, preserve a stable logical answer across rotations, checkpoint reliable segments, and recover or explicitly mark missing audio. Replace the immediate-only regression test with end-to-end input/result and slot-lifecycle assertions. Leave the patch intact until implementation is authorized.

## 7. Direct comparison of the local attempts

### 7.1 Frozen rubric and arithmetic

Both attempts have the same relevant two-criterion, junior-level, five-minute rubric: Foundational AI Knowledge (`comp_1`, weight 2) and Problem Solving and Adaptability (`comp_2`, weight 1), with one allowed follow-up depth. AI “meets” asks for accurate explanation in simple terms; problem-solving “meets” asks for a manageable breakdown and shared reasoning.

| Saved result | `a6663f89` | `fc2c0d8c` |
|---|---|---|
| Start | 22:32:59 IST | 23:07:06 IST |
| Finish reason | `interviewer_complete` | `interviewer_complete` |
| AI rating | Unassessed after validation failure | 3/4 |
| Problem-solving rating | 1/4 | 3/4 |
| Weighted coverage | 33.333% | 100% |
| Earned | 8.333 points | 75 points |
| Final score | **None** | 75/100 |
| Possible interval | 8.333–75 | 75–75 |
| Persisted required topics addressed | Only `q_2` | Only `q_2` |

The low result is not mathematically a final score of 8.3/100. It is an incomplete assessment with 8.3 earned points and an unresolved 66.7%-weight criterion. `summarize()` calculates these values correctly. Competency coverage is weighted assessed coverage, not the fraction of interview questions asked or answered. Both reports warn about unconfirmed required topics despite different competency coverage.

### 7.2 `a6663f89`: AI answer was available

Candidate turn `394c8f3ed7914ee8ac4dcf809a9ba4ea` contains 880 characters contrasting explicit programming instructions with learning patterns from datasets. It is a merged continuation with `uncertain=False` and `completion_state=complete`. Current `reliable()` returns true, and the turn remains in the evaluator transcript.

The saved report records:

- Pass 1: invalid candidate evidence for `comp_1`, and an invalid qualification quote.
- Pass 2: condition evidence for `comp_1` was not an exact reliable candidate quote.
- Final criterion summary: the proposed rating could not be validated; recorded answers remain for human review.

Thus the immediate recorded explanation for insufficient evidence is a **model citation/audit failure**, not absence of an AI answer. The precise proposed quotes and proposed AI rating are not retained. We cannot determine whether rejection was caused by harmless punctuation/casing, non-Latin STT artifacts, wrong IDs, actual paraphrase, or unsupported semantics without the intermediate outputs. The current exact-span repair addresses some of these possibilities, but was introduced around these attempts and cannot retroactively repair this saved report.

The answer also contains imprecise analogies and language. Its presence does not automatically entitle it to a 3 or 4; an evidence-grounded review must compare its reasoning against the actual frozen descriptions. What is indefensible is labeling the available record as if the skill had simply never been answered, without distinguishing validation failure from candidate evidence shortage.

### 7.3 `a6663f89`: question replay and unfair interpretation

| Relative time | Persisted event |
|---|---|
| 02:39.093 | Short initial learning-an-agents-tool answer completed. |
| 02:40.709 | Probe `d3b747db…`: “Could you walk me through the specific steps you took to learn how to run multiple agents concurrently?” Saved with `heard_text=''`, delivery interrupted. |
| Following interval | An STT connection metric exists around 22:35:44; no intervening candidate answer is persisted. |
| 03:46.254 | The identical probe is saved again as `25658eaf…` and delivered. Difference from first probe: 65.545 seconds. |
| 03:55.216 | Candidate turn `9ed85cad…`: “I think I already answered”, complete and not marked as a social/technical event. |
| 03:56.127 | Closing generated. |

This independently confirms the duplicate question and absence of a saved answer in between. It is consistent with the reported disconnection/lost-answer sequence. The roughly 65.5-second gap is **question-to-question time**, not a measured 65.5-second capture lifetime.

The saved 1/4 assessment cites “I think I already answered” as supporting evidence that the candidate failed to share a process. Its summary says the candidate “refused to elaborate”, and `needs_review` describes reluctance. That inference is not supported by the technical record. The initial tool-learning answer is vague enough to justify further probing, but the missing follow-up cannot fairly establish refusal or inability.

Current code now explicitly tells the evaluator to treat this phrase after replay/interruption as possible lost audio. That is useful but only prompt-level protection. A complete, unflagged social utterance still passes `reliable()`, as confirmed offline. The audit has no mandatory disruption review target, so it can still certify a low rating based on such a quote.

No `provider_error` diagnostic is recorded for this attempt. That does not disprove an STT failure: errors escaping `run()` bypass `VoiceSession.error()` and its database error metrics. The new application warning still does not persist a disruption event for this path.

### 7.4 `fc2c0d8c`: better evidence, not a controlled regression test

The candidate's AI turn `35bd2c48…` contains 1,148 characters, including examples such as deterministic application workflows and house-price prediction. Problem-solving has an initial learning approach plus a later 560-character project/framework answer (`8c371311…`). Those are more recorded details than in the low attempt's initial 216-character tool-learning answer.

Its saved report retains both 3/4 ratings, yielding exactly 75. It records a first-pass `comp_2` audit quotation rejection, then successful retained/repaired output. One `empty_transcript` service error is recorded during the introduction, and three live model fallbacks occurred. The introduction is excluded, while the later technical turns remain eligible. This shows that a disruption warning need not mechanically lower every score.

However, 100% coverage proves neither acoustic completeness nor semantic correctness. The problem-solving evidence cited in the final report emphasizes learning by building projects. The rubric asks for a breakdown and reasoning; a reviewer should check whether the later answer establishes that level rather than treating framework names or project-based learning as sufficient by themselves. I have not assigned an alternative grade without a calibrated human review.

These attempts vary in candidate wording, retained content, failure location, and likely code revision. Their difference cannot be attributed solely to switching auditors, citation normalization or the STT language change.

## 8. Evaluation reliability: where evidence is lost or misinterpreted

### 8.1 Transcript construction and eligibility are different gates

`evaluation_transcript()` (`backend/evaluation.py:102`) removes superseded turns, welcome/introduction turns and interviewer turns without heard text. It keeps other candidate turns with metadata, including uncertain/incomplete ones. The model is instructed not to score these, and citation validation rejects them using `reliable()`.

`reliable()` (`:77`) rejects whole turns for uncertainty, unfinished/incomplete continuation, pending/held/incomplete completion state, or thinking/repeat/clarification/introduction kinds. This intentionally prevents unsupported negative judgments. It also cannot represent “these two complete claims are reliable; a later clause is missing.”

Current transcript UI shows candidate text without explaining all these gates. It visibly labels `uncertain`, but not every held/pending/unfinished or semantic-classification reason. A recruiter can therefore see a genuine answer and an insufficient-evidence result without understanding its exclusion. References: `frontend/components/AssessmentView.tsx:489–533`.

### 8.2 Transport completeness is conflated with evidential reliability

`_result()` ORs uncertainty across all internal segments, and incomplete forces uncertainty for the entire assembled answer. The offline prefix experiment confirms that a good finalized first section becomes ineligible when a later capture fails. Earlier recognized text is preserved for human reading, but discarded for scoring.

The right response is not to trust an untranscribed tail. Preserve the known-good spans with provenance, mark the actual gap, and decide whether a claim depends on the missing material. In particular, a missing correction or negation can change an earlier claim's meaning. An incomplete answer should never be promoted wholesale to complete, and a technical gap should never become evidence of candidate error.

### 8.3 Semantic completion and scoring validity are too tightly coupled

Candidate inputs are saved `pending` until the live interviewer decides how to respond. A generation failure, interrupted decision or candidate ending before resolution can leave a fully transcribed thought pending. `Store.finish()` marks pending/held inputs incomplete and unfinished, and evaluation rejects them.

Conversely, `respond()` derives `conversation_kind` from the **outgoing** action: wait → thinking, repeat → repeat, clarify → clarification. A real technical statement followed by a clarification question may be excluded in full. The future design should classify candidate content independently from the interviewer's chosen response and distinguish an unfinished sentence from a partial but assessable technical answer.

### 8.4 Citation validation and repair

`validate_evidence()` verifies frozen IDs, candidate source, exact substring, reliability, numeric status, supporting evidence for 3/4, and qualification citations. Zero requires some earlier heard interviewer text, but not a criterion-matched, fully delivered question. Semantic linkage still rests on the model.

`snap_quotes()` maps punctuation/case variants back to the source span before validation. This is practical for STT punctuation, and it helps avoid rejecting a good answer because a model recased it. However, current normalization drops meaningful non-alphanumeric characters. **Confirmed example:** `exact_span('value = limit', 'value != limit')` returns `'value != limit'`. This is a source-matching regression for technical evidence. Exact final substrings do not prove that the original proposed claim was word-and-operator identical.

Preserve operators and other meaning-bearing symbols. Prefer source-selected quotation IDs or explicit verified offsets. A citation failure should trigger citation-only repair when semantics are otherwise supported, rather than unnecessarily reopening the full grade. Distinguish citation failure, semantic rejection and unavailable evidence in stored outcomes.

### 8.5 Auditing omissions and low ratings

`rating_checks()` generates checks only for selected numeric ratings. `scoped_audit()` requires those checks plus explicit self-reported qualifications. An insufficient criterion needs a useful next question but no mandatory search over relevant reliable answers. An offline fake evaluator can return insufficient evidence for a supplied reliable answer, receive an empty audit, and finish with 0% coverage.

This is a control gap, not proof that every insufficient report is wrong. Add a requirement to explain why relevant reliable material cannot establish **any** published level, with cited available evidence and a specific missing condition. Audit adverse claims and social/technical-disruption interpretations, including ratings 1/2, as carefully as high ratings. Do not force a number when the evidence does not support one.

The existing first-accepted-rating retention prevents unrelated repair damage, which is valuable. It also freezes a low rating within the repair. Same-model evaluator/auditor passes are separate invocations, but are not independent model families and can share interpretation errors. Restore model diversity only if calibrated replay measurements justify its latency, quota and complexity; do not equate diversity with correctness.

### 8.6 Descriptive answers and rubric quality

No code path explicitly requires executable code or a formula. Descriptive explanations should count when they establish the frozen anchor's reasoning. Current policies already say equivalent reasoning counts and lower supported levels should be considered before insufficient evidence.

Risks remain: full-anchor “every mandatory condition” requirements can erase a descriptive answer's supported parts; anchors may combine multiple independent conditions; or a lower anchor may describe actual confusion while a candidate demonstrated a coherent but narrower concept. That does not imply either a high score or demonstrated confusion. The evaluator must compare levels explicitly and explain the actual deficiency.

Review the published rubric for observable, level-appropriate and distinguishable anchors. “Clear verbal communication” also appears as a self-reported qualification in these plans, though a transcript cannot establish acoustic delivery and the report quotes are not explicit self-reports of experience. Separate qualifications from demonstrated criteria and avoid judging accent/hesitation or STT grammar. Changes to a rubric apply prospectively through a new frozen version.

### 8.7 Aggregation, output and operational failures

- `summarize()` uses exact `Fraction` arithmetic before output conversion. Missing assessment weight affects coverage/range, not an invented zero. I found no arithmetic explanation for these two outcomes.
- A completed session can have incomplete assessment coverage. The UI correctly distinguishes final score from partial earned points, but needs clearer criterion-level validation-versus-evidence reasons.
- `needs_review` preserves some rejection text, but audit conditions, intermediate proposed grades/quotes, model/prompt versions and repaired outputs are not stored. A later investigation cannot determine which exact quote was rejected.
- Accepted ratings live only in the current `evaluate()` invocation. A provider/schema failure during a later audit/repair aborts that invocation; a durable job retry regenerates earlier results too. There is no persisted validated checkpoint across job retries.
- All structured outputs use a 3,000-token output budget. Large valid plans allow twelve criteria and extensive condition/quote content. Truncation/schema failure and repeated regeneration are plausible operational risks, especially for audit output; not established as causes of these two attempts.
- An evaluation job has a lease but no per-claim completion token/renewal fencing. A sufficiently slow evaluation with multiple schema repairs, timeouts and waits can outlive three minutes; multi-worker expansion would require stronger completion ownership. Current single-worker deployment reduces, but does not remove restart/long-job concerns.

## 9. Interview progression and related defects

### 9.1 Recovery replay is explainable but needs context

Reconnect silently listens after a delivered question. An interrupted/unconfirmed question may be replayed. In `a6663f89` the original probe has no heard acknowledgement and no saved answer, so replay follows existing recovery policy. The system cannot infer the candidate's lost spoken response from that state.

Question text shown in the report may be generated rather than confirmed heard; the UI labels this. Empty `heard_text` is lack of confirmation, not proof no sound reached the candidate. Phrase-level acknowledgements are conservative during barge-in. Use a stable question identity and explicit replay/disruption reason so subsequent social comments cannot be mistaken for failure to answer a new technical probe.

### 9.2 Finish can accept coverage that the session later refuses

`action_stream()` validates a finish against the model's claimed `covered_question_ids` (`backend/controller.py:343–350`). Later, `respond()` filters claimed coverage against required questions generated but never confirmed heard (`backend/session.py:674–699`). These are different sets.

An offline check using the selected rubric confirms that finish can be accepted with `q_2` stored addressed and a new model claim that unheard `q_1` is covered. The session can subsequently reject `q_1` coverage, yet the finish action is still delivered. This is a reachable progression inconsistency; it is consistent with both saved reports having only `q_2` covered, but exact historical action headers are unavailable.

Resolve authoritative coverage before authorizing finish. Permit a transparent “unaddressed due to disruption/time” outcome rather than fabricating coverage or trapping candidates in replay loops.

### 9.3 Follow-ups and silence

The live policy asks for concrete, non-leading follow-ups, respects thinking time and tells Rin to change objective or finish after an already-answered statement. Probe budgets and required-topic scheduling help, but are not condition-level evidence planning. Older relevant detail is excerpted; equivalence/repetition checks are model instructions rather than deterministic question identity checks.

Silence check-in and advance use microphone freshness and explicit timers, which is useful. However, historical records contain check-ins and attempted probes interrupted while answers later continued. A transport rotation must never arm the same mechanism as a semantic thinking pause. Preserve the existing generation fences and cancellation protections while separating these states.

The first low attempt closed around four minutes into a five-minute interview after the already-answered reply. This obeyed one conversation policy but left an unresolved technical incident and missing answer. Time is a cap and should not be filled pointlessly; nonetheless recovery should first acknowledge the issue and offer continuation of the affected answer rather than convert it into refusal and closure.

### 9.4 Diagnostics miss the failure that matters

`VoiceSession.error()` records error counters, but top-level feed errors take the application exception path. Thus `EvaluationWorker`'s count of `provider_error` is an incomplete disruption signal. Model fallbacks likewise have separate counters. Metric timestamps are written in batches approximately every five seconds, so they are not exact event timestamps. Some metrics retain `turn_id=None`, and capture duration/close events are absent.

Persist transport incidents at their origin with attempt, logical answer, capture and sample range, and attach the relevant incident summary to evaluation. A global warning alone does not tell the evaluator which evidence is unavailable.

## 10. Recommended implementation approach and alternatives

### 10.1 Recommended staged approach

Keep capture-scoped recognition and the existing conversation controller. Add a small answer/recognition-segment state machine underneath `VoiceSession`, rather than replacing the application with a new realtime framework.

**A. Contain transport failure without completing an answer.** Introduce explicit outcomes for rotation, recoverable provider failure, finalization failure and unrecoverable audio gap. A rotation keeps the same logical answer and candidate floor regardless of SmartTurn availability. Only actual speech/silence/semantic decisions finish a conversational turn. Cancel obsolete endpoint work and retain generation fencing.

**B. Bound the amount of unrecognized speech at risk.** Request shorter provider segments or periodic commits during long monologues and persist validated final segments as they arrive. Keep a conservative planned socket rotation below the observed failure boundary until the provider behavior is understood. A reasonable starting experiment is 20–30-second recognition checkpoints and a 45–50-second socket guard, not a claimed final production tuning. Exercise commit-while-streaming semantics against the actual account before relying on them.

**C. Keep a bounded PCM buffer for the active/unresolved recognition window.** Associate frames with sample offsets and a stable logical answer/capture ID. Release buffered audio only when the corresponding recognized window is reconciled. Buffering must be independent of the tiny realtime send queue. At 16 kHz PCM16, audio is 32,000 bytes/second: 30 seconds is 0.96 MB, 50 seconds 1.6 MB, three minutes 5.76 MB per interview, before copies and overhead. Cap active and recovery windows and pending work explicitly.

**D. Recover the failed window separately while live capture continues.** Open a fresh live capture and recover only the buffered unresolved window, with a bounded same-provider retry or a verified file-transcription fallback. An optional second STT provider is appropriate only after an adapter/contract, privacy review and measured acceptance exist. It is not currently configured.

Do not dump a minute of PCM into `Capture.frames` or burst it into a realtime provider: that violates both queue bounds and the paced-stream design. Replaying old audio at realtime pace on the same live stream cannot catch up with new speech. A bounded file-transcription job or separate recovery stream avoids that deadlock, at the cost of latency/capacity. Check the actual fallback endpoint's current file/duration limits before splitting recovery chunks.

Use sample intervals and stable segment identity to assemble recovery in order. Replace/reconcile a recovered window atomically; do not append its duplicate recognized prefix. If overlap is needed at hard cuts, keep it small and explicit. Text suffix/prefix matching alone can erase intentional repetition; ambiguous seams should remain marked for targeted confirmation. Prefer natural pauses near a planned cut and test words spanning boundaries.

**E. Persist recognized text before final conversational completion.** Extend the existing turn metadata or add a narrowly scoped answer-segment table with stable IDs, sample ranges, provider-final status, source, gaps, and revision. Keep the existing aggregate candidate turn/report schema where practical. The segment ledger must be transactional/idempotent and allow one frozen ordered evidence view after completion. Do not treat a transport boundary as a new interview answer.

**F. Score reliable claims with explicit incompleteness context.** Preserve independently verified spans. A missing tail remains unavailable; a partial but complete technical proposition can support only the conditions it actually establishes. Do not issue adverse inferences from lost audio, replay management, silence or refusal invented from a social response. Add criterion-level causes such as not elicited, recognition unavailable, citation validation failed and semantically insufficient, while retaining the existing assessed/insufficient outer scoring contract if possible.

### 10.2 Recovery budget and user experience

Allow bounded retries with backoff/jitter and a per-answer/time budget. Stop seamless recovery when buffers, time or provider capacity are exhausted. Tell the candidate promptly that recognition is interrupted, identify the saved portion and ask to continue/restate only the affected part. Do not claim the entire answer is saved merely because the browser transport remains connected.

Keep deadline behavior explicit. The current clock continues during failures. Consider a capped, server-owned allowance for measured technical downtime if the product policy permits; do not silently reset the whole clock or let repeated failures consume all remaining answering time. Record any allowance and its reason.

For network loss, a server buffer protects only audio received by the API. Add a small in-memory browser retransmission ring with sequence/receipt acknowledgements if seamless brief browser-network recovery is required. That can be a later phase. Surviving full page refresh/browser crash or backend process death with the **unrecognized tail** requires explicit temporary durable audio storage; current no-audio-retention policy cannot promise that. Recognized-text checkpoints still substantially improve crash recovery.

Transient buffering and durable audio retention are different product/privacy decisions. Keep buffers short-lived, out of logs, erase after reconciliation/end/deletion, and update disclosures if retention/storage behavior changes.

### 10.3 Alternatives and trade-offs

| Approach | Benefit | Limitation / recommendation |
|---|---|---|
| Only catch feed errors and rotate at 50 s | Small change; avoids one browser reconnect path | Loses unrecognized audio, splits fallback answers, does not solve evidence eligibility. Containment only. |
| Shorter provider segments on existing socket | Less unrecognized speech at risk, fewer handshake/context cuts | Requires verified provider semantics, persisted finals and recovery anyway. Recommended alongside the existing capture design. |
| Periodic rolling capture sockets | Reuses current isolation boundary; avoids suspected socket age | Extra connections/permits, boundary recognition risk, no protection without buffering. Retain as a defensive guard initially. |
| One persistent STT socket for the whole interview | Lower handshake overhead; provider multi-utterance support | Attribution of late finals, interruptions, idle/session expiry and cross-answer bleed become more complex. Do not adopt as the first fix. |
| Dual STT providers continuously | Redundancy and cross-checking | Doubled stream usage/cost and transcript arbitration/privacy complexity. Disproportionate initially. |
| Buffered failed-window retranscription | Recovers words that no transcript ever captured | Recovery latency, quota, possible transcript differences; requires ordered reconciliation and bounded storage. Recommended failure path. |
| Keep partial transcripts only | Low effort; helps manual review | Cannot recover missing words and does not preserve reliable-prefix scoring with current flags. Necessary but insufficient. |
| Replace voice stack/framework | Could supply transport abstractions | Does not itself fix evidence policy, idempotency or grading calibration. No current justification for a rewrite. |

### 10.4 Evaluation changes with the highest value

1. Audit every criterion, including omissions and low ratings. Require a comparison with supported lower levels and identify actual missing conditions without inventing knowledge.
2. Separate exact-source repair from semantic reassessment. Normalize harmless spacing/casing carefully while preserving operators and meaning; source offsets/IDs are preferable to model retyping.
3. Give evaluator and auditor the same authoritative reliable-span view and scoped disruption facts. Keep uncertain text as explicitly restricted context where needed, rather than letting it contaminate narrative judgments.
4. Preserve scoped retention. Persist validated checkpoints/rejection reasons across worker retries where feasible, with a fingerprint of the transcript, rubric, evaluator/auditor model and prompt version.
5. Make “proposed rating could not be validated” distinguishable from “candidate did not demonstrate a level.” Preserve candidate evidence for review without presenting the failed model proposal as a valid grade.
6. Calibrate semantic changes on a labeled replay set covering descriptive answers, short correct answers, genuine errors, partial explanations, self-corrections and disruption. Measure under-credit and over-credit separately. Do not choose an evaluator by maximizing average scores.

## 11. Prioritized implementation and verification plan

### P0 — Reproducibility and containment

- Add structured provider-close/failure events and runtime build/prompt/config fingerprints. Include effective Gnani handshake configuration and provider request ID, with secrets excluded.
- Fix the patched fallback rotation so uninterrupted speech is never published solely because a transport segment ended. Keep the logical answer ID through all rotations/failures and disarm obsolete acoustic tasks.
- Close the remaining fatal feed/finalizer boundaries with an explicit recoverability policy. Release failed sockets/permits exactly once; bound finalizers and retries.
- Persist recognition checkpoints and implement a bounded audio recovery path before claiming no-loss long answers. Mark actual gaps if recovery is unavailable.
- Prevent disruption/social-management statements from being adverse performance evidence. Make the “already answered after replay” case a regression fixture at input classification, evaluator and audit boundaries.

**Acceptance:** 180-second and 300-second continuous speech with failures at 10/49/60/120 seconds must retain all accepted segments in order, preserve an honest gap if any audio is unrecovered, avoid spontaneous question replay, and avoid a final technical judgment based on a recovery utterance. SmartTurn on/off/unavailable/timeout must all preserve the same logical floor.

### P1 — Fair evidence and evaluation recovery

- Introduce reliable-span/segment eligibility without blanket promotion of incomplete audio; distinguish transcription validity from conversational completion.
- Audit omissions and all adverse claims; make citation repair preserve otherwise valid independently checked targets.
- Correct symbol-destructive quotation normalization.
- Resolve authoritative topic coverage before accepting finish. Tag replays with stable source-question and incident IDs.
- Persist scoped evaluation trace/checkpoints with retention/deletion behavior, and show exclusion/failure reasons in the report.

**Acceptance:** The known AI answer in `a6663f89` must remain visible as available evidence; an unsupported citation must produce an explicit validation outcome, not silently represent an unanswered skill. “I think I already answered” must not substantiate reluctance. Genuine wrong mechanisms must still receive supported low ratings. The higher-scoring example must also be checked for unjustified over-credit.

### P2 — Capacity, acoustics and operational quality

- Test all five admitted sessions rotating together under slow finalization, handshake delay, quota errors and recovery load. Set admission/overlap capacity from measurements; do not merely raise limits.
- Evaluate whether periodic commits reduce the need for socket rotation; compare boundary-word recognition and latency using human-reviewed synthetic/consented audio.
- Add browser audio acknowledgements/ring buffer if brief network-loss continuity is required. Decide separately whether durable temporary audio is needed for process/browser crash guarantees.
- Review rubric anchor quality, context truncation/probe planning and model-family choice using controlled labeled replays.
- Align architecture documentation with implementation and strengthen evaluation job lease fencing before adding workers.

### Verification matrix

| Area | Required cases and assertions |
|---|---|
| Long answer | 60, 120, 180, 300 s; continuous speech and natural pauses; no premature response or question advancement. |
| Provider lifecycle | Normal close, abnormal close, recoverable error event, idle expiry, late final, repeated final, missing index, close after final, send timeout and failed commit. |
| Preservation | Unique recognizable clauses before/at/after cuts; exact frame/sample accounting; reliable prefix retained; lost gap explicit; no duplicate or reordered text. |
| Acoustic fallback | SmartTurn disabled, missing model, inference timeout/busy, WAIT/COMPLETE races; transport lifecycle independent of endpoint classifier. |
| Capacity | All admitted sessions rotate simultaneously; old permits held through teardown; recovery bounded; no queue growth or cross-session audio. |
| Cancellation | Speech during finalization/model/TTS, mute/unmute, End during capture, deadline during recovery, deletion/revoke, process restart. |
| Reconnect | Fully delivered question resumes silently; partial question replay is identified; answer IDs and committed segments survive; sequence replay idempotent. |
| Evidence fairness | Technical disruption, social response, descriptive explanation, genuine wrong answer, incomplete last clause, explicit pass, corrected misconception, technical symbols, unasked criterion. |
| Evaluation repair | Wrong quote/ID, semantic rejection, one bad qualification, schema/provider failure during repair, omission audit, accepted-target persistence. |
| Reporting | Weighted coverage/ranges correct; no final score on incomplete coverage; exclusion/validation cause visible; exact citation jump works. |

Use deterministic provider fault injection first, then a bounded real-provider protocol run, then browser/human acoustic acceptance on the deployed path. A unit test that catches one exception is not sufficient evidence for the long-answer guarantee.

## 12. Verification performed in this investigation

### Existing focused tests

**179 passed in 2.62 seconds** across:

```text
tests/test_speech_input.py
tests/test_stt_result.py
tests/test_smart_turn_input.py
tests/test_turn_detection.py
tests/test_evidence_validation.py
tests/test_numeric_evaluation.py
tests/test_anchor_audit.py
tests/test_evaluation_retention.py
tests/test_scoring.py
tests/test_controller.py
tests/test_interviewer_context.py
tests/test_evaluation.py
tests/test_reliability.py::test_early_stt_close_rolls_over_without_crashing_feed
```

Command used `PYTHONDONTWRITEBYTECODE=1` and `-p no:cacheprovider`. No database-resetting `client` fixture was invoked. The full application suite was intentionally not run: that fixture drops/recreates the test database schema, and the requested scope allowed non-destructive diagnostics. These tests are implementation contracts using fixtures, not model-quality or real-provider acceptance.

The restricted sandbox stalled even a minimal asyncio thread/shutdown check. Equivalent selected tests and simulations completed outside that sandbox with automatic approval. The two stalled investigation processes were stopped. This was an execution-environment issue, not counted as an application failure.

### Additional isolated experiments

Temporary diagnostic scripts compared HEAD source loaded into an isolated module with the working-tree class and fake captures. They confirmed the failure/rotation/prefix behaviors listed in Sections 5–6; a fake provider confirmed early-close propagation after a real `Capture` receiver ended; pure evaluation checks confirmed unassessed-target audit omission and symbol-destroying quote normalization; a fake interviewer confirmed finish acceptance on later-rejected coverage.

Both saved local reports passed current deterministic `validate_evidence()` checks. This is expected for stored fallbacks and exact valid quotations, and **does not certify their semantic fairness**. In particular, deterministic validation accepts the saved social utterance as reliable; the adverse interpretation is a semantic failure.

Selected attempt exports and scripts were kept under `/tmp/hirerin-investigation/`, outside the repository. They contain interview data and are temporary diagnostic material, not files to commit or publicly share. This report includes only necessary excerpts and identifiers.

## 13. Runtime diagnostics and decisions still needed

1. **The Azure attempt `7ca94708`:** a redacted authenticated report export containing its frozen plan, ordered turns/metadata, diagnostics and correlated backend logs. No candidate resume cookies, API keys or authentication tokens are needed.
2. **Original close traces:** provider request/capture ID, exact close code/reason, last event and final timestamps, socket monotonic age, audio samples sent/queued, last detected speech, effective idle/segment settings and whether any proxy intervened.
3. **Deployment provenance:** server/image Git SHA, dirty-tree/build fingerprint, start time, worker count, provider settings/SDK or protocol version, proxy route and timeout configuration. Local source alone cannot establish production behavior.
4. **One controlled account-specific protocol experiment:** continuous 180–300-second synthetic speech; vary segment cap and explicit idle timeout; record whether periodic commits/finals leave the socket open; test planned rotation and close-after-final behavior. This requires provider quota and should be bounded and logged when authorized for implementation/verification.
5. **Recognition quality at seams:** human-reviewed synthetic or consented recordings with numbers, negation, acronyms and self-corrections spanning cut boundaries, including quiet speech and realistic microphone conditions.
6. **Intermediate evaluation evidence:** model/prompt versions and redacted structured proposals/audit conditions from both passes. Current report notes identify the class of failure but cannot identify the rejected quote itself.
7. **Product guarantee:** whether protection is required only across STT expiration/failure, or also browser network loss, refresh/crash and backend process death; and whether capped technical downtime compensation or short-lived durable audio is acceptable.
8. **Calibrated reference judgments:** human anchor-based review of both selected attempts and matched synthetic cases. Keep legitimate standards fixed and measure false insufficiency and false confidence separately.

The immediate engineering priority is durable, honest answer continuity. Reliable scoring depends on preserving what was actually said and representing precisely which parts were heard, recognized, complete and validated.
