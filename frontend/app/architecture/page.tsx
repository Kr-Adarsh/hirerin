import Link from "next/link";
import { Nav } from "@/components/Nav";

export const metadata = { title: "Architecture" };
export default function Architecture() {
  return (
    <>
      <Nav />
      <main id="main" className="wrap">
        <section className="architecture-hero">
          <div className="eyebrow">Built to listen. Designed to recover.</div>
          <h1>
            One conversation.
            <br />
            Clear ownership.
          </h1>
          <p>
            Voice transport, interview progression and evidence assessment have
            different responsibilities. Keeping their boundaries explicit makes
            interruptions, recovery and private parallel sessions easier to
            verify.
          </p>
          <span className="badge">
            Implementation in development · No live capacity claim yet
          </span>
        </section>
        <section className="architecture-section">
          <h2>The working design</h2>
          <p>
            A small deployment: Next.js, one asynchronous FastAPI process,
            PostgreSQL and external speech/model providers. The interview engine
            is built for Hirerin; selected voice primitives are adapted from
            Gyaanu.
          </p>
          <figure className="diagram">
            <div className="diagram-row">
              <div className="diagram-box">
                <strong>Candidate browser</strong>
                <small>
                  Consent · AudioWorklet · Local flush
                  <br />
                  Generation-aware playback
                </small>
              </div>
              <span className="diagram-arrow" aria-hidden>
                ⇄
              </span>
              <div className="diagram-box">
                <strong>HTTPS / WebSockets</strong>
                <small>
                  Caddy → FastAPI
                  <br />
                  Private attempt credential
                </small>
              </div>
              <span className="diagram-arrow" aria-hidden>
                ⇄
              </span>
              <div className="diagram-box">
                <strong>Voice session</strong>
                <small>
                  Bounded buffers · VAD
                  <br />
                  Cancellation · Playback acknowledgements
                </small>
              </div>
            </div>
            <div className="diagram-row diagram-sub">
              <div className="diagram-box">
                <strong>Gnani</strong>
                <small>Streaming STT + TTS</small>
              </div>
              <div className="diagram-box">
                <strong>Interview controller</strong>
                <small>
                  LangGraph at turn boundaries
                  <br />
                  Deadline · Required coverage · One writer
                </small>
              </div>
              <div className="diagram-box">
                <strong>PostgreSQL</strong>
                <small>
                  Frozen plans · Committed turns
                  <br />
                  Checkpoints · Durable evaluation jobs
                </small>
              </div>
            </div>
            <figcaption>
              Audio frames stay outside LangGraph. Every mutable session object
              belongs to exactly one attempt.
            </figcaption>
          </figure>
        </section>
        <section className="architecture-section">
          <h2>One live turn, including an interruption</h2>
          <ol className="flow-list">
            <li>
              <strong>Listen & commit</strong>VAD detects speech. Gnani produces
              a transcript within an isolated capture. The candidate turn is
              saved before the next response starts.
            </li>
            <li>
              <strong>Choose the next move</strong>Groq receives the latest
              answer, bounded conversation context, frozen objectives and
              available evidence. Code validates the action boundary before
              speech.
            </li>
            <li>
              <strong>Speak & acknowledge</strong>Short phrases stream through
              TTS. The browser schedules audio and confirms completed phrases;
              generated words alone do not count as heard.
            </li>
            <li>
              <strong>Interrupt safely</strong>The browser stops and flushes
              locally. The server cancels model/TTS work and advances the
              generation. Late chunks cannot enter the new playback generation.
            </li>
          </ol>
        </section>
        <section className="architecture-section">
          <h2>Recovery starts with the committed record</h2>
          <figure className="diagram">
            <div className="diagram-row">
              <div className="diagram-box">
                <strong>Connection disappears</strong>
                <small>
                  Release ownership when possible
                  <br />
                  Otherwise expire the lease
                </small>
              </div>
              <span className="diagram-arrow" aria-hidden>
                →
              </span>
              <div className="diagram-box">
                <strong>Same private attempt</strong>
                <small>
                  Resume cookie · Same deadline
                  <br />
                  Committed answer is authoritative
                </small>
              </div>
              <span className="diagram-arrow" aria-hidden>
                →
              </span>
              <div className="diagram-box">
                <strong>Reconcile & continue</strong>
                <small>
                  Recover pending work
                  <br />
                  Repeat an unheard question honestly
                </small>
              </div>
            </div>
            <figcaption>
              Unsaved microphone audio is not recoverable. A persisted
              evaluation job can be reclaimed after a process restart.
            </figcaption>
          </figure>
        </section>
        <section className="architecture-section">
          <h2>Intelligence without competing speakers</h2>
          <div className="architecture-grid">
            <article className="panel">
              <h3>The live interviewer</h3>
              <p>
                The fast path asks, clarifies, probes or moves on. It is the
                only speaker. Code enforces authorization, timing and
                persistence; the model judges relevance and depth.
              </p>
            </article>
            <article className="panel">
              <h3>The advisory analyst</h3>
              <p>
                Gemini analysis is optional and can be disabled. Results carry
                the attempt, source turn, plan version and revision. Late
                evidence can remain useful; a stale suggested question cannot
                rewind the conversation.
              </p>
            </article>
            <article className="panel">
              <h3>Independent final evaluation</h3>
              <p>
                The evaluator rereads the full committed transcript against the
                frozen rubric. Exact quotes are checked against candidate turns,
                followed by a separate check that the evidence supports the
                claims.
              </p>
            </article>
            <article className="panel">
              <h3>Private by default</h3>
              <p>
                Recruiter data is isolated by ownership. A share link creates
                independent candidate attempts; it never grants report access.
                Raw audio is not retained. Attempt data expires after 30 days or
                earlier deletion.
              </p>
            </article>
          </div>
        </section>
        <section className="architecture-section">
          <h2>What we have measured</h2>
          <div className="panel">
            <table className="architecture-table">
              <thead>
                <tr>
                  <th>Check</th>
                  <th>Evidence type</th>
                  <th>Current result</th>
                </tr>
              </thead>
              <tbody>
                <tr>
                  <td>Two overlapping attempts from one link</td>
                  <td>Offline integration, simulated model/speech</td>
                  <td>Passed initial isolation gate</td>
                </tr>
                <tr>
                  <td>Different answers → different follow-ups</td>
                  <td>Real-model synthetic text harness</td>
                  <td>
                    Adaptive probes and strong-answer progression observed.
                    Protocol and wording failures remain documented.
                  </td>
                </tr>
                <tr>
                  <td>Duplicate tab and reconnect deadline</td>
                  <td>Offline PostgreSQL integration</td>
                  <td>Passed initial gate</td>
                </tr>
                <tr>
                  <td>Five overlapping browser audio clients</td>
                  <td>Live providers, synthetic microphone input</td>
                  <td>
                    Five reports and five attributed histories; four exact
                    markers and one model-output error. Full voice gate remains
                    failed; human listening unverified.
                  </td>
                </tr>
                <tr>
                  <td>Crash after commit and during evaluation</td>
                  <td>Actual API process kill, simulated providers</td>
                  <td>Saved answer/deadline and one report recovered</td>
                </tr>
              </tbody>
            </table>
            <p className="subtle">
              Instrumented: speech-end to estimated audible reply, interruption
              to estimated silence, turn detection, STT finalisation, model
              first phrase, TTS first audio, playback queue and event-loop lag.
              No synthetic timing is presented as live performance.
            </p>
            <p className="subtle">
              Initial synthetic voice baseline: estimated speech-end to audible
              reply median 4.95 s (2 samples). Five clients: 5.25 s (4 samples).
              Different workloads and small samples; these are not a capacity or
              p95 claim.
            </p>
          </div>
        </section>
        <section className="architecture-section">
          <h2>A path to 10,000+ concurrent interviews</h2>
          <p>
            This is a scaling design, not a demonstrated capacity. Additional
            processes require coordinated quotas, tested ownership handoff and
            measured per-session resource costs before rollout.
          </p>
          <div className="architecture-grid">
            <article className="panel">
              <h3>Route and drain connections</h3>
              <p>
                Route each live WebSocket to an owning worker. Use shared leases
                with fencing for one writer per attempt. Drain existing calls
                during rollout; reconnect from committed state after an owner
                disappears.
              </p>
            </article>
            <article className="panel">
              <h3>Bound all work</h3>
              <p>
                Separate live speech, STT streams, TTS capacity, optional
                analysis and final evaluation. Shared admission control must
                reject or defer work before clocks start when capacity is
                exhausted.
              </p>
            </article>
            <article className="panel">
              <h3>Budget provider capacity</h3>
              <p>
                Quota belongs to a provider project or organisation, not to the
                count of API keys. At two live turns per minute, 10,000
                interviews would require roughly 20,000 live model requests per
                minute before analyst or evaluation work. This is an
                illustrative assumption.
              </p>
            </article>
            <article className="panel">
              <h3>Measure database pressure</h3>
              <p>
                Keep connections out of remote waits, pool access, batch
                diagnostics and prune expired checkpoints. Profile turn writes,
                job claims and retention work. Add partitioning or separate
                worker pools only when measured pressure warrants them.
              </p>
            </article>
          </div>
        </section>
        <section className="closing">
          <h2>
            Architecture is useful when
            <br />
            the behaviour can be checked.
          </h2>
          <Link href="/sample" className="text-link">
            Inspect a synthetic assessment ↗
          </Link>
        </section>
      </main>
      <footer className="wrap footer">
        <span>HireRin. Measurements before claims.</span>
        <Link href="/privacy">Privacy & retention</Link>
        <Link href="/">Home</Link>
      </footer>
    </>
  );
}
