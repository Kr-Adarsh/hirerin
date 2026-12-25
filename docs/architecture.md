# Architecture

This walkthrough follows one interview from browser microphone input to audited assessment evidence. The public `/architecture` page mirrors these same boundaries and separates implemented behavior from scaling projections.

![hireRin system architecture](../assets/overview-detailed.svg)

## Ownership, Config, and Turn Durability

A recruiter authors a draft under save/publish revision fencing: publishing freezes an immutable plan version at that exact saved revision, and unsaved edits block publication. Published settings are read-only; changing them requires duplicating into a fresh draft identity with a new share link while existing attempts stay bound to their original version. Optional Auto Configure uses one instructions input for generation and refinement, plus optional transient text-based PDF, DOCX, or TXT intake. Explicit recruiter instructions override draft defaults (including duration and reserve calculations); general screens cover core fundamentals for the stated role and level unless a specialization is requested. A genuinely blank editable draft can be populated directly with undo; existing drafts use a compact selective preview. Stale-edit guards preserve manual changes made while a proposal is in flight, and suggestions never save or publish automatically.

Each candidate attempt binds to one published version and receives an independent random resume credential in an HTTP-only cookie; PostgreSQL stores only its hash. Active sessions enforce three fences: a 30-second owner lease that rejects concurrent tabs and stale processes, the current turn revision, and the interview deadline.

PostgreSQL is the source of truth; raw audio is transient and unrecoverable. The LangGraph thread ID matches the attempt ID, and reconnect reconstructs controller input and durable pending answers from committed database rows so checkpoints never rewind committed turns. On refresh, the browser resolves the consented attempt before onboarding, restores audio automatically where permitted, and otherwise offers one Resume action. Network loss uses at most eight backoff retries; an abrupt backend crash may require the existing owner lease to expire first. Fully delivered questions resume listening silently; partial playback can replay the question without repeating the greeting. Unsaved speech is not reconstructed, and the continuation notice stays visible until a confirmed answer. Provider calls never hold database transactions open. Candidate turns use stable request IDs, and generated questions are persisted before audio streams.

A fresh attempt starts with a durable, unscored welcome and readiness pause. The candidate can speak readiness or select Begin questions; spoken interpretation uses the existing interviewer invocation. The welcome invites a brief introduction, with an explicit option to skip ahead to questions. Introduction turns are excluded from assessment evidence. Reconnecting during the welcome resumes its pause silently; a persisted technical question never reopens the greeting. The original deadline continues throughout.

Keeping generated question text separate from the confirmed heard prefix matters for fair assessment. If a candidate interrupts mid-sentence or audio drops, playback acknowledgements only advance the heard prefix—the unheard tail is never treated as asked, and a `0` (incorrect) rating cannot be assigned unless an earlier heard interviewer question is on record.

## Speech, Turn Detection, and Interruption

Browser audio capture uses an `AudioWorklet` resampler to convert hardware rates to 16 kHz PCM16 input, while interviewer speech returns at 24 kHz output. A shared Silero VAD model runs locally in the API process alongside private per-session recurrent state, audio buffers, and generation counters.

Longer fixed silence timeouts create an awkward trade-off: waiting too long after a finished answer makes the conversation feel sluggish, while cutting off too early interrupts mid-thought pauses. Even with local acoustic detection, prosody and pauses alone cannot tell whether a thought is finished—nor is conversational completeness the same as technical correctness.

On speech pause, Silero VAD pairs with `SmartTurn v3.2` (`0.5` threshold):

- **Acoustic `COMPLETE` fastpath**: Normal completed turns route straight to the interviewer with no separate classifier call and no added inference.
- **Acoustic `WAIT`**: Open-sounding pauses wait up to `1.8s` of total silence (past the `0.64s` initial endpoint and `1.1s` VAD fallback) before running the same interviewer invocation.
- **Semantic `listen` vs. response**: On either acoustic path, the interviewer inspects the latest turn and decides whether the thought is actually unfinished. If unfinished, it emits `action="listen"` with an empty `spoken_text`—silently holding the floor without an acknowledgment or question progression. If the thought is conversationally complete—even when flawed or partial—it proceeds to respond.
- **Resumed speech**: New candidate speech cancels pending continuation timers, stale model work, and queued TTS audio.

*Illustrative example*: If a candidate pauses after *"I'd check the cache first, and then—"* (`WAIT` up to `1.8s`), the interviewer can emit `listen` and remain silent; if they finish with *"I'd just read the database twice"* and stop, the answer is conversationally complete despite its flaw, so the interviewer moves on to probe it.

To keep candidate answers from bleeding into one another, STT uses **capture-scoped** Gnani sockets—one isolated socket per capture—to separate recognition finals cleanly. TTS scopes one Gnani connection to the entire **response**, keeping prosody smooth across streamed sentence chunks. Buffered audio can recover through Gnani's recovery endpoint while live capture continues. Unrecoverable capture gaps are recorded internally and skipped cleanly so the interview keeps moving without blaming the candidate; a subtle **Skip question** control stays available throughout.

Every outgoing audio frame carries a generation tag. On candidate speech or interrupt, the browser flushes local playback and notifies the server; the voice session increments the generation, cancels stale work, and sends a clear signal so stale chunks and completion events cannot advance the new turn. The browser confirms all completed phrase prefixes before final delivery, even when playback timers fire out of order. Delivery confirmation and clearing pending progression happen in one atomic write. Fallback between live providers (`LIVE_INTERVIEW`, defaulting to Groq with Gemini fallback) is permitted only before any spoken **phrase** enters the output queue, whereas a single empty-TTS retry is distinct and permitted only before any **PCM audio** is sent; partially spoken output never replays or retries. Parsed action metadata is staged until the first spoken phrase (or completion of a silent `listen` turn), so a failed stream cannot mutate progression before fallback. When both live providers stall, the UI stays in an honest processing state with recovery controls instead of silently returning to `listening`.

```mermaid
sequenceDiagram
  participant B as Browser 16k in / 24k out
  participant V as Voice Session
  participant DB as PostgreSQL
  participant M as Interviewer and TTS
  B->>V: candidate audio
  alt Acoustic COMPLETE fastpath
    V->>DB: commit turn with owner, revision and deadline fence
    V->>M: invoke interviewer
  else Acoustic WAIT up to 1.8s silence
    Note over B,V: Resumed speech cancels pending WAIT and stale work
    V->>DB: commit turn on timeout
    V->>M: invoke interviewer
  end
  alt Semantic listen for unfinished thought
    M-->>V: action listen with empty spoken_text
    Note over B,V: No audio and no progression, keep listening
  else Semantic response for complete thought
    M-->>V: structured JSON stream with spoken_text last
    V->>DB: save generated question before audio
    V-->>B: generation-tagged audio from response-scoped TTS
    B->>B: candidate speaks, flush local playback
    B->>V: interrupt
    V->>V: bump generation and cancel stale work
    V-->>B: clear stale chunks and events
  end
```

## Live Policy, Context, and Experimental Analyst

The live prompt includes the latest 8 turns in full, up to 12 older excerpts (labelled as excerpts), frozen competency priorities, answered-probe counts, and policy constraints. Action boundaries restrict permitted actions based on remaining probe budget, whether a `listen` continuation is eligible, and the interview deadline clock.

The streaming interviewer conforms to a dynamic provider-enforced JSON schema (`build_live_turn_schema`) streamed as a single object with `spoken_text` last and parsed incrementally with duplicate-key rejection. Verbatim required questions are substituted directly by the controller, `repeat` replays saved text, uncertain STT terms trigger a `clarify` turn without guessing technical words, and a pre-audio gate ensures `move_on` cannot speak farewell phrasing or strand an interview when no question slots remain. Farewell language is strictly reserved for `action="finish"`. Clear skips and `"I don't know"` answers move on to a different aspect instead of re-probing, and repeated thin replies stop drilling deeper once a topic has been followed up.

To keep live turns responsive, completion reviews run asynchronously in the background after required questions are covered, fenced by `(source_turn_id, revision, plan_version_id)` so any new candidate turn immediately invalidates stale results. Any fallback synchronous check preserves reply headroom (`live_reply_reserve_seconds=3.5s`) inside the live recovery budget. Provider calls share quota-aware rolling-window routing and a bounded exponential backoff with jitter (`RetryBudget`, respecting `Retry-After`), with separate live (`0.25–1.5s`, 3 attempts) and background (`0.75–6.0s`, 2 attempts) retry budgets.

An optional advisory analyst (`ANALYST_ENABLED=false` by default) is implemented as an experimental, read-only background hint keyed by attempt, source turn, plan version, and revision. It has no playback or progression authority, and obsolete probe hints are discarded.

## Rubric Scoring, Exact Evidence, and Audit

Finishing an interview atomically enqueues one durable evaluation job. Background workers claim jobs under `FOR UPDATE SKIP LOCKED` with 3-minute leases and separate failure boundaries: schema/provider call handling with bounded retries at the model boundary, at most one semantic repair pass during evaluation, and durable job retries across process restarts before marking an attempt `report_failed`. Maintenance sweeps close expired or abandoned sessions and enforce 30-day retention or earlier recruiter deletion.

Final evaluation reads the complete committed transcript, excluding superseded turns and using `heard_text` for interviewer turns:

- **Scoring scale**: Integer ratings `0` (demonstrably incorrect), `1` (limited), `2` (partial), `3` (meets), and `4` (exceeds), kept separate from `insufficient_evidence` (`rating=None`).
- **Numbered span-ID citations & semantic audit**: Eligible candidate transcript segments are split into numbered clause/sentence spans (`s1`, `s2`, …) with exact character offsets into `turn["text"]`, never crossing gaps, conflicts, or restricted speech. **Gemini** runs both evaluation (`SpanEvaluation`) and condition-level semantic auditing (`SpanAudit`) by selecting `span_ids` rather than retyping noisy speech-to-text transcripts. Python immediately hydrates cited `span_ids` back into exact verbatim `(turn_id, quote)` entries—merging strictly contiguous adjacent spans cleanly while keeping non-adjacent excerpts separate—so persisted report schemas stay clean and citation mismatches cannot drop valid answers. Each condition must have direct or equivalent support; missing, inferred, contradicted, or interviewer-only support triggers repair or lowers the rating to the highest fully supported published level. Unresolved claims fall back to `insufficient_evidence` for human review.
- **Python-owned math & review flags**: Python normalizes competency weights using exact `Fraction` arithmetic. Full coverage produces a `final_score`; incomplete coverage reports `coverage`, `earned` points, a `[possible_min, possible_max]` range, and no `final_score`. Any critical criterion below `3` or unassessed raises a review flag for human review rather than auto-rejecting. Qualifications and recruiter hiring decisions are stored separately.

*Illustrative example*: With two equal-weight criteria (50% each), scoring `3` (`meets`) on one and `insufficient_evidence` on the other yields `50%` coverage, `37.5` earned points, a `37.5`–`87.5` range, and no `final_score`.

Results use one server-owned presentation mapping for the list and report: incomplete evidence takes precedence, then critical shortfalls, mixed evidence, and score bands. Labels are descriptive; recruiter decisions remain separate.

A future stable share link may point to the latest published version, while each started attempt stays pinned to its original version. This is deferred; publication and duplication semantics are unchanged.

## Scaling Path and Release Checks

The current deployment runs a **single API process** with in-process capacity defaults (`active_interviews=5`, `stt_streams=5`, `tts_streams=5`, `provider_inflight=2`). **10,000 concurrent interviews is a proposed scaling path only**, not a measured capability. Scaling beyond one process requires:

- **Multi-dimensional admission & distributed coordination**: Separate admission across WebSockets, capture-scoped STT sockets, response-scoped TTS streams, and LLM requests/tokens, backed by distributed owner leases and distributed quota ledgers before enabling multiple API workers.
- **Stateful routing & bounded queues**: Sticky session routing with graceful WebSocket draining for live audio and VAD state, plus bounded queues that fail cleanly instead of dropping frames.
- **Storage & database load**: Shared durable PostgreSQL and checkpointer storage with connection pooling sized for turn commits, atomic delivery updates, job polling, and retention sweeps.

*Illustrative arithmetic (assumed, unmeasured)*: At an assumed rate of 2 live turns per minute, 10,000 concurrent interviews generate 20,000 live LLM calls per minute before optional analyst, evaluation, audit, or repair requests. Provider rate limits and contracts constrain scale before compute alone; no production capacity or p95 latency is claimed.

Before public release, remaining verification checks include human listening and real-browser acceptance, provider capacity and data-retention verification, Google OAuth, and HTTPS audio/cookie checks.

## Source Entrypoints

- `backend/config.py`: `Settings`, `Settings.validate`
- `backend/controller.py`: `InterviewState`, `boundaries`, `make_controller`, `live_context`, `question_progress`, `action_stream`, `speech_boundary`
- `backend/evaluation.py`: `reliable`, `evaluation_transcript`, `validate_evidence`, `evaluate`, `scored_report`, `insufficient_report`, `EvaluationWorker`
- `backend/scoring.py`: `summarize`, `assessment_label`
