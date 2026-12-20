# Architecture

This walkthrough follows one interview from browser microphone input to audited assessment evidence. The public `/architecture` page mirrors these same boundaries and separates implemented behavior from scaling projections.

```mermaid
flowchart LR
  Browser["Candidate browser (16k in / 24k out)"] <-->|"Cookie + WebSocket"| Voice["FastAPI voice session (local VAD + SmartTurn v3.2)"]
  Voice <-->|"Capture STT / response TTS"| Gnani["Gnani speech"]
  Voice -->|"Committed turn"| Controller["LangGraph controller"]
  Controller -->|"Frozen context"| Live["Groq live interviewer"]
  Live -->|"Action header + phrases"| Voice
  Voice <--> DB[(PostgreSQL)]
  Controller --> DB
  DB --> Worker["Durable evaluation worker"]
  Worker --> Gemini["Gemini evaluator"]
  Worker --> Audit["Groq condition-level audit (numeric rubrics)"]
  Voice -. "Experimental, off by default" .-> Analyst["Advisory Gemini analyst"]
  Recruiter["Recruiter workspace"] --> API["Authenticated API"]
  API --> DB
```

## Ownership, Config, and Turn Durability

A recruiter authors a draft under save/publish revision fencing: publishing freezes an immutable plan version at that exact saved revision, and unsaved edits block publication. Published settings are read-only; changing them requires duplicating into a fresh draft identity with a new share link while existing attempts stay bound to their original version. Optional Auto Configure uses one instructions input for generation and refinement, plus optional transient text-based PDF, DOCX, or TXT intake. A genuinely blank editable draft can be populated directly with undo; existing drafts use a compact selective preview. Stale-edit guards preserve manual changes made while a proposal is in flight, questions and qualifications remain manually controlled unless accepted, and suggestions never save or publish automatically.

Each candidate attempt binds to one published version and receives an independent random resume credential in an HTTP-only cookie; PostgreSQL stores only its hash. Active sessions enforce three fences: a 30-second owner lease that rejects concurrent tabs and stale processes, the current turn revision, and the interview deadline.

PostgreSQL is the source of truth; raw audio is transient and unrecoverable. The LangGraph thread ID matches the attempt ID, and reconnect reconstructs controller input and durable pending answers from committed database rows so checkpoints never rewind committed turns. On refresh, the browser resolves the consented attempt before onboarding, restores audio automatically where permitted, and otherwise offers one Resume action. Network loss uses at most eight backoff retries; an abrupt backend crash may require the existing owner lease to expire first. Fully delivered questions resume listening silently; partial playback can replay the question without repeating the greeting. Unsaved speech is not reconstructed, and the continuation notice stays visible until a confirmed answer. Provider calls never hold database transactions open. Candidate turns use stable request IDs, and generated questions are persisted before audio streams.

A fresh attempt starts with a durable, unscored welcome and readiness pause. The candidate can speak readiness or select Begin questions; spoken interpretation uses the existing interviewer invocation. Longer screens may offer a brief optional introduction when the required-question budget leaves room. Introduction turns are excluded from assessment evidence. Reconnecting during the welcome resumes its pause silently; a persisted technical question never reopens the greeting. The original deadline continues throughout.

Keeping generated question text separate from the confirmed heard prefix matters for fair assessment. If a candidate interrupts mid-sentence or audio drops, playback acknowledgements only advance the heard prefix—the unheard tail is never treated as asked, and a `0` (incorrect) rating cannot be assigned unless an earlier heard interviewer question is on record.

## Speech, Turn Detection, and Interruption

Browser audio capture uses an `AudioWorklet` resampler to convert hardware rates to 16 kHz PCM16 input, while interviewer speech returns at 24 kHz output. A shared Silero VAD model runs locally in the API process alongside private per-session recurrent state, audio buffers, and generation counters.

Longer fixed silence timeouts create an awkward trade-off: waiting too long after a finished answer makes the conversation feel sluggish, while cutting off too early interrupts mid-thought pauses. Even with local acoustic detection, prosody and pauses alone cannot tell whether a thought is finished—nor is conversational completeness the same as technical correctness.

On speech pause, Silero VAD pairs with `SmartTurn v3.2` (`0.5` threshold):

- **Acoustic `COMPLETE` fastpath**: Normal completed turns route straight to the interviewer with no separate classifier call and no added inference.
- **Acoustic `WAIT`**: Open-sounding pauses wait up to `1.8s` of total silence (past the `0.64s` initial endpoint and `1.1s` VAD fallback) before running the same interviewer invocation.
- **Semantic `listen` vs. response**: On either acoustic path, the interviewer inspects the latest turn and decides whether the thought is actually unfinished. If unfinished, it emits only a single-line JSON header with `action="listen"` and zero spoken phrases—silently holding the floor without an acknowledgment or question progression. If the thought is conversationally complete—even when flawed or partial—it proceeds to respond.
- **Resumed speech**: New candidate speech cancels pending continuation timers, stale model work, and queued TTS audio.

*Illustrative example*: If a candidate pauses after *"I'd check the cache first, and then—"* (`WAIT` up to `1.8s`), the interviewer can emit `listen` and remain silent; if they finish with *"I'd just read the database twice"* and stop, the answer is conversationally complete despite its flaw, so the interviewer moves on to probe it.

To keep candidate answers from bleeding into one another, STT uses **capture-scoped** Gnani sockets—one isolated socket per capture—designed to isolate late recognition finals at the cost of socket-opening delay. By contrast, earlier per-phrase TTS requests could reset prosody and repeat connection setup at phrase boundaries; scoping one Gnani TTS connection to the entire **response** reduces phrase-boundary resets and preserves punctuation across streamed chunks. Bounded input queues fail visibly and ask the candidate to repeat rather than silently dropping audio.

Every outgoing audio frame carries a generation tag. On candidate speech or interrupt, the browser flushes local playback and notifies the server; the voice session increments the generation, cancels stale work, and sends a clear signal so stale chunks and completion events cannot advance the new turn. The browser confirms all completed phrase prefixes before final delivery, even when playback timers fire out of order. Delivery confirmation and clearing pending progression happen in one atomic write. Fallback from Groq to Gemini is permitted only before any spoken **phrase** enters the output queue, whereas a single empty-TTS retry is distinct and permitted only before any **PCM audio** is sent; partially spoken output never replays or retries. Action headers are staged until the first phrase, or the completion of a silent listen decision, so a failed primary stream cannot mutate progression before fallback. These are implemented architecture rules—not semantic guarantees or human acoustic acceptance—and network, provider, and speech-recognition failures can still occur.

```mermaid
sequenceDiagram
  participant B as Browser (16k in / 24k out)
  participant V as Voice Session (local VAD + SmartTurn)
  participant DB as PostgreSQL
  participant M as Interviewer / Response TTS
  B->>V: candidate audio
  alt Acoustic COMPLETE fastpath
    V->>DB: commit turn (owner/revision/deadline fenced)
    V->>M: invoke interviewer (no extra classifier)
  else Acoustic WAIT (up to 1.8s total silence)
    Note over B,V: Resumed speech invalidates pending WAIT / stale work
    V->>DB: commit turn on timeout
    V->>M: same interviewer invocation
  end
  alt Semantic listen (thought unfinished)
    M-->>V: JSON header action="listen" only
    Note over B,V: Zero audio, no question progression; keep listening
  else Semantic response (thought complete)
    M-->>V: action header + streamed phrases
    V->>DB: save generated question before audio
    V-->>B: generation-tagged audio (response-scoped TTS)
    B->>B: candidate speaks -> flush local playback
    B->>V: interrupt
    V->>V: bump generation, cancel stale work
    V-->>B: clear (stale chunks/events ignored)
  end
```

## Live Policy, Context, and Experimental Analyst

The live prompt includes the latest 8 turns in full, up to 12 older excerpts (capped and labelled as excerpts), frozen competency priorities, answered-probe counts, and policy constraints. Action boundaries restrict permitted actions based on remaining probe budget, whether a `listen` continuation is eligible, and the interview deadline clock.

The streaming interviewer emits a single-line JSON header before any spoken phrases, and only that path speaks. Verbatim required questions are substituted directly by the controller, `repeat` replays saved text, uncertain STT terms trigger a `clarify` turn without guessing technical words, and `finish` is blocked while required topics remain and time is left.

An optional advisory analyst (`ANALYST_ENABLED=false` by default) is implemented as an experimental, read-only background hint keyed by attempt, source turn, plan version, and revision. It has no playback or progression authority, and obsolete probe hints are discarded.

## Rubric v2 Scoring, Exact Evidence, and Audit

Finishing an interview atomically enqueues one durable evaluation job. Background workers claim jobs under `FOR UPDATE SKIP LOCKED` with 3-minute leases and separate failure boundaries: schema/provider call handling at the model boundary, at most one semantic evidence repair pass during evaluation, and bounded durable job retries across process restarts before marking an attempt `report_failed`. Maintenance sweeps also close expired or abandoned sessions and enforce 30-day retention or earlier recruiter deletion.

Final evaluation reads the complete committed transcript, excluding superseded turns and using `heard_text` for interviewer turns:

- **Rubric v2 scale**: Integer ratings `0` (demonstrably incorrect), `1` (limited), `2` (partial), `3` (meets), and `4` (exceeds), kept separate from `insufficient_evidence` (`rating=None`). Legacy v1 plans and reports keep their original labels and are never converted.
- **Exact citations & semantic audit**: Every assessed rating requires exact substrings from reliable candidate turns (excluding uncertain, unfinished, or non-substantive turns), supporting quotes for `3`/`4`, and a prior heard interviewer question for `0`. For numeric rubrics, the existing Groq model independently audits the Gemini evaluator; legacy reports retain their Gemini audit. Preflight capacity failures fall back to Gemini with an explicit human-review note, without increasing limits. The semantic audit returns transient condition-level checks for each selected published rating and explicit self-report. Each condition must have direct or equivalent support with exact reliable candidate quotes; missing, inferred, contradicted or interviewer-only support triggers the existing repair path. Auditors can select IDs referring to already verified quotations; unknown references or altered quotes still fail exact-source validation. These checks do not change the stored rubric or report schema. One repair pass is allowed; unresolved claims fall back to an insufficient-evidence report for human review.
- **Python-owned math & review flags**: Python normalizes competency weights using exact `Fraction` arithmetic. Full coverage produces a `final_score`; incomplete coverage reports `coverage`, `earned` points, a `[possible_min, possible_max]` range, and no `final_score`. Any critical criterion below `3` or unassessed raises a review flag for human review rather than auto-rejecting. Qualifications and recruiter hiring decisions are stored separately.

*Illustrative example*: With two equal-weight criteria (50% each), scoring `3` (`meets`) on one and `insufficient_evidence` on the other yields `50%` coverage, `37.5` earned points, a `37.5`–`87.5` range, and no `final_score`.

The semantic check can still overreach. A matched synthetic payments answer was previously over-credited `[3,3]` instead of `[3,2]`: webhooks and reconciliation were mistaken for explicit safe-retry and unresolved-outcome guarantees. The independent audit challenged that inference, and a real repair produced `[3,2]`, preserving demonstrated partial credit. Functional revalidation used those recorded real provider outputs; it was not a new end-to-end live run. A separate fresh live audit accepted a fully supported positive control without citation errors. This is a narrow measured improvement, not proof across arbitrary roles or every multi-condition anchor. Human review remains necessary.

Results use one server-owned presentation mapping for the list and report: incomplete evidence takes precedence, then critical shortfalls, mixed evidence and score bands. Labels are descriptive; recruiter decisions remain separate.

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
