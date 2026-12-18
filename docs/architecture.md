# Architecture

The public `/architecture` page presents the same boundaries and labels measured results separately from projections.

```mermaid
flowchart LR
  Candidate[Candidate browser] <-->|private cookie, WebSocket| Voice[FastAPI voice session]
  Voice <-->|PCM and transcript| Gnani[Gnani STT / TTS]
  Voice -->|committed turn| Controller[LangGraph controller]
  Controller --> Live[Groq streaming interviewer]
  Live --> Voice
  Voice <--> Database[(PostgreSQL)]
  Controller --> Database
  Database --> Jobs[Durable evaluation worker]
  Jobs --> Gemini[Gemini evaluator and evidence audit]
  Voice -. optional .-> Analyst[Advisory Gemini analyst]
  Analyst --> Database
  Recruiter[Recruiter workspace] --> API[Authenticated API]
  API --> Database
```

## Ownership and durability

An interview draft belongs to one recruiter. Publishing stores an immutable plan version. A shared link identifies the interview; a consented attempt binds to its published version and receives an independent random resume credential in an HTTP-only cookie. Only its hash is stored.

Each live attempt has an owner lease. A second tab is rejected; an expired process cannot commit a candidate answer under an old owner. The deployment currently runs one API process. Multi-process deployment is not claimed or enabled by Compose; provider semaphores would require distributed coordination first.

The graph thread ID is the attempt ID. Reconnection reconstructs the controller's input from committed database records, including the deadline, pending answer and delivery status. A checkpoint cannot rewind committed turns. Provider calls do not hold application database transactions open.

Candidate turns use stable request IDs. A question is saved before its audio is sent. Generated text and confirmed heard text are separate. Acknowledgements extend the confirmed prefix; an interrupted phrase is not claimed as fully heard. Raw audio is transient and unrecoverable after loss.

```mermaid
sequenceDiagram
  participant B as Browser
  participant V as Voice session
  participant D as PostgreSQL
  participant M as Model / TTS
  B->>V: candidate audio
  V->>D: commit recognized candidate turn
  V->>M: next question
  M-->>V: validated action and spoken phrases
  V->>D: persist generated question
  V-->>B: generation-tagged audio
  B->>B: speech detected: stop and flush playback
  B->>V: interrupt
  V->>V: advance generation and cancel old work
  V-->>B: clear
  Note over B,V: Old chunks and completion events cannot advance the new turn
```

## Voice and context

The Silero model and its recurrent-state handling derive from Gyaanu. The model is shared; recurrent state, buffers, transcript captures and generation state are private. Browser capture converts hardware sample rates to 16 kHz PCM16 using an AudioWorklet resampler.

Each STT capture has an isolated provider socket. This avoids reusing ambiguous late finals across answers at the cost of an instrumented socket-opening delay. Input queues are bounded. A backlog is an explicit failure requiring repetition, not silent audio loss. Recognition can still mishear technical terms; the interviewer must clarify ambiguous wording rather than silently repair it into scoring evidence.

The live prompt includes the latest detailed conversation, labelled older excerpts, active objectives, required topics and optional advisory analysis. The complete transcript remains available to final evaluation. No hidden model reasoning is stored or exposed. Oversized provider requests fail visibly instead of silently dropping rubric requirements.

The spoken path streams a validated action header followed by short phrases. Only that path speaks. A fallback to Gemini is permitted before spoken phrases have entered the output queue; a partially spoken response is never replayed through another model as though nothing happened.

Delivery confirmation and clearing pending progression are one atomic database operation. Reconnect still reconciles from the ordered transcript, including a delivered prompt whose pending flag was left behind by an older process. A saved closing message retains its finish action when replayed. Speech-provider failure advances the generation and flushes buffered playback before the UI returns to listening. An empty TTS result can retry once before any PCM is sent; partially spoken output cannot retry.

The STT capacity permit belongs to the actual provider socket, including utterances still finalizing. Active-interview admission alone cannot bound overlapping capture sockets. Cancellation releases active and waiting permits. The API remains a single process; this semaphore is not a distributed limit.

Text Auto Configure uses the existing structured provider adapter to propose ordinary draft fields and list assumptions. The reviewer selects which groups to apply. Edits made while the model request was pending are preserved. Questions and qualifications remain manual, and suggestions never save or publish themselves. Unsaved draft changes disable publication until saved.

## Evidence and background work

Final evaluation reads the complete committed transcript and frozen anchors independently of provisional analysis. Exact quotes must belong to candidate turns in the same attempt. Uncertain transcription cannot support scored claims. A separate semantic audit checks logical support, corrections and interviewer-supplied hints. One evidence repair is allowed; unresolved evidence is labelled insufficient and flagged for human review.

Finishing atomically creates one evaluation job. Jobs have leases and bounded retries; a restart can reclaim abandoned work. Human decisions are saved separately from generated assessments.

The optional analyst's schema includes attempt, source turn, plan version and revision. Advisory output is validated before persistence. Obsolete suggested probes are discarded when building live context. Analysis has no progression or playback authority.

## Scaling beyond the measured release

10,000 concurrent interviews is a projection. It needs connection routing/draining, one fenced writer per attempt, shared quota admission, dedicated bounded evaluation queues, pooled database access and measured per-session CPU/memory/network costs. Active connections, STT streams, TTS streams, model requests and tokens are independent capacity dimensions.

At an assumed two live turns/minute, 10,000 interviews would produce 20,000 live model calls/minute before optional analysis and evaluation. Provider contracts and budget are likely constraints before simply adding servers. Do not multiply capacity by API-key count. Measure one, two and five sessions before extrapolating.
