import Link from "next/link";
import { Nav } from "@/components/Nav";
import { PublicFooter } from "@/components/PublicFooter";
import {
  ComponentDiagram,
  TurnDiagram,
} from "@/components/ArchitectureDiagrams";
import styles from "@/components/public.module.css";

export const metadata = { title: "hireRin" };
export default function Architecture() {
  return (
    <>
      <Nav />
      <main id="main">
        <section className={`wrap ${styles.archHero}`}>
          <p className="eyebrow">Built to listen. Designed to recover.</p>
          <h1 className="d1">One conversation. Clear ownership.</h1>
          <p className={styles.lead}>
            Voice transport, interview progression and evidence review have
            different jobs. Keeping their boundaries explicit makes
            interruptions, recovery and private parallel sessions easier to
            verify.
          </p>
          <div className={styles.archBadges}>
            <span className="badge outline">
              One API process · Private parallel sessions
            </span>
            <span className="badge outline">
              Evidence-backed design · Human-reviewed decisions
            </span>
          </div>
          <nav className={styles.pageNav} aria-label="On this page">
            <a href="#design">Working design</a>
            <a href="#turn">One live turn</a>
            <a href="#recover">Recovery</a>
            <a href="#roles">Roles</a>
            <a href="#measured">Measured</a>
            <a href="#scale">Path to 10,000+</a>
          </nav>
        </section>
        <section id="design" className={`wrap ${styles.archSection}`}>
          <h2 className="d2">The working design</h2>
          <p className={styles.lead}>
            A small deployment: Next.js, one asynchronous FastAPI process,
            PostgreSQL and external speech and model providers.
          </p>
          <ComponentDiagram />
        </section>
        <section id="turn" className={`wrap ${styles.archSection}`}>
          <h2 className="d2">One live turn, including an interruption</h2>
          <p className={styles.lead}>
            Speech is synthesized at natural sentence boundaries. Interrupting
            is a first-class path, not an error.
          </p>
          <TurnDiagram />
          <ol className={styles.sequence}>
            <li>
              <span className="eyebrow">01 Listen and commit</span>
              <h3>Save the answer first</h3>
              <p>
                Silero detects speech; Smart Turn helps decide when an answer is
                complete. Recognition segments and provider reconnects do not
                finish the candidate’s answer. On an acoustic WAIT, a
                configurable 1.8-second total silence window allows continued
                speech. Confirmed transcription is saved before the interviewer
                interprets it.
              </p>
            </li>
            <li>
              <span className="eyebrow">02 Choose the next move</span>
              <h3>Reason over context</h3>
              <p>
                The interviewer sees the answer, frozen priorities and recent
                conversation inside a dynamic JSON schema streamed with
                spoken text last. It can keep listening silently or respond in
                the same call. Completion reviews run in the background with
                staleness fencing and reserved reply headroom so live answers
                stay snappy. Exhausted move-ons are gated before audio plays,
                farewell phrasing is reserved strictly for closing, and provider
                retries use bounded jittered backoff honoring Retry-After.
              </p>
            </li>
            <li>
              <span className="eyebrow">03 Speak and acknowledge</span>
              <h3>Distinguish heard from generated</h3>
              <p>
                The browser schedules audio and reports completed phrases and
                partial playback, accounting for device latency. Generated text
                alone is never evidence that a question was heard.
              </p>
            </li>
            <li>
              <span className="eyebrow">04 Interrupt safely</span>
              <h3>Cancel the whole generation</h3>
              <p>
                Silero confirms sustained speech before automatic interruption.
                The server cancels model and speech work, then the browser
                clears queued playback. Microphone audio continues flowing, with
                a short pre-roll preserving the start of the answer. Loudness
                alone does not cancel a question; late audio from the old
                generation is dropped.
              </p>
            </li>
          </ol>
        </section>
        <section id="recover" className={`wrap ${styles.archSection}`}>
          <h2 className="d2">
            Keep the answer, even when recognition reconnects
          </h2>
          <p className={styles.lead}>
            One candidate answer can span several recognition segments and
            provider connections. Finalized text is checkpointed progressively;
            unresolved audio stays briefly in a bounded memory buffer for
            recovery.
          </p>
          <figure className={`panel ${styles.diagram}`}>
            <div className={styles.recovery}>
              <div>
                <h3>Speech service reconnects</h3>
                <p>
                  Short recognition segments and configurable socket rotation
                  keep transport separate from the conversation. Buffered audio
                  can be transcribed through Gnani’s recovery endpoint while
                  fresh recognition continues.
                </p>
              </div>
              <div>
                <h3>Browser reconnects</h3>
                <p>
                  A private resume credential restores the original attempt and
                  deadline. Committed words survive; audio that never reached
                  the server, or memory lost in a process crash, may be
                  unavailable.
                </p>
              </div>
              <div>
                <h3>Reconcile and continue</h3>
                <p>
                  Ordered segments retain reliable text without treating a
                  service disruption as candidate behaviour. Unrecoverable
                  capture gaps advance quietly, delayed turns show a calm
                  processing state with Retry and Skip question controls, and
                  evaluation jobs resume cleanly after a restart.
                </p>
              </div>
            </div>
            <figcaption>
              Stable answer IDs protect committed progress. Recovery audio is
              transient and is never saved as a recording. Genuine gaps remain
              explicit; independently verified evidence can still be assessed.
            </figcaption>
          </figure>
        </section>
        <section id="roles" className={`wrap ${styles.archSection}`}>
          <h2 className="d2">Intelligence without competing speakers</h2>
          <div className={styles.archGrid}>
            <article className="panel">
              <h3>The live interviewer</h3>
              <p>
                A short unscored welcome waits for readiness before questions;
                the original clock continues. The fast path asks, clarifies,
                probes or moves on. It is the only speaker. Code enforces
                authorization, timing and persistence; the model judges
                relevance and depth.
              </p>
            </article>
            <article className="panel">
              <h3>The advisory analyst</h3>
              <p>
                Implemented but disabled by default. Results carry the attempt,
                source turn, plan version and revision. A stale suggested
                question cannot rewind the conversation.
              </p>
            </article>
            <article className="panel">
              <h3>Evidence-led evaluation</h3>
              <p>
                Gemini evaluates and audits the transcript by selecting numbered
                clause spans instead of retyping raw transcripts. Code
                hydrates those IDs straight into exact verbatim quotes and runs
                weighted 0–4 scoring in Python. Missing evidence stays
                unassessed; the hiring decision stays with a person.
              </p>
            </article>
            <article className="panel">
              <h3>Private by default</h3>
              <p>
                Recruiter data is isolated by ownership. A share link creates
                independent attempts; it never grants report access. Raw audio
                is not retained. Attempt data expires after 30 days or earlier
                deletion.
              </p>
            </article>
          </div>
        </section>
        <section id="measured" className={`wrap ${styles.archSection}`}>
          <h2 className="d2">Designed for the moments that matter.</h2>
          <p className={styles.lead}>
            Long answers, overlapping candidates, interruptions and corrections:
            we check the behaviours that keep an interview useful and its
            evidence trustworthy.
          </p>
          <div
            className={`panel ${styles.tableWrap}`}
            tabIndex={0}
            role="region"
            aria-label="Validation results, horizontally scrollable"
          >
            <table className={styles.table}>
              <thead>
                <tr>
                  <th scope="col">Capability</th>
                  <th scope="col">Result</th>
                  <th scope="col">How we checked</th>
                </tr>
              </thead>
              <tbody>
                <tr>
                  <td>One link. Separate conversations.</td>
                  <td>
                    Five overlapping attempts kept their answers and reports
                    separate.
                  </td>
                  <td>
                    Automated integration with simulated speech and model
                    providers
                  </td>
                </tr>
                <tr>
                  <td>Room for a complete answer</td>
                  <td>
                    Three- to five-minute simulated answers retained their words
                    in order through recognition failures and recovery.
                  </td>
                  <td>Deterministic 180–300 second speech simulations</td>
                </tr>
                <tr>
                  <td>Progress that survives a reconnect</td>
                  <td>
                    Saved answers and the original deadline survived reconnects;
                    a second tab could not take over the same attempt.
                  </td>
                  <td>Automated PostgreSQL and WebSocket integration</td>
                </tr>
                <tr>
                  <td>Questions that cover the intended skills</td>
                  <td>
                    Premature closing was redirected to an untouched competency.
                    Model claims alone could not satisfy required coverage.
                  </td>
                  <td>
                    Conversation-progression regressions with controlled model
                    responses
                  </td>
                </tr>
                <tr>
                  <td>Speech-aware interruptions</td>
                  <td>
                    Synthetic knocks, air noise and tones did not trigger Silero
                    interruption. Browser loudness alone did not discard
                    playback.
                  </td>
                  <td>
                    Real Silero inference on generated noise, plus browser
                    playback checks
                  </td>
                </tr>
                <tr>
                  <td>Assessments grounded in what was said</td>
                  <td>
                    Numbered span-ID citations produced 45/45 exact verbatim
                    quotes across three live runs with zero mismatch drops.
                  </td>
                  <td>
                    Live evaluations plus automated citation, audit and scoring
                    regressions
                  </td>
                </tr>
                <tr>
                  <td>Natural pacing on long answers</td>
                  <td>
                    A 16-turn live interview held cleanly through mid-answer
                    pauses with zero dropped frames and zero overlaps.
                  </td>
                  <td>Live voice-session run with synthetic candidate audio</td>
                </tr>
              </tbody>
            </table>
          </div>
          <p className={styles.metricsNote}>
            Verification reviewed 26 December 2026 (635 offline checks passing
            alongside live voice runs). Controlled tests establish the
            behaviours above; they do not establish large-scale production
            capacity or p95 latency guarantees.
          </p>
          <details className="panel">
            <summary>Live-provider measurements and verification scope</summary>
            <p>
              A synthetic five-session live-provider run completed with five
              separately attributed histories. Four spoken markers matched
              exactly; one was misrecognized, and one session hit a
              model-response error.
            </p>
            <p>
              In that matched-harness baseline, estimated reply latency was 5.16
              s for one client (one sample) and a median 5.00 s for five clients
              (three samples). Treat those figures as small controlled samples,
              not a production latency SLA.
            </p>
            <p>
              Automated regression suites cover the recovery and interruption
              paths, alongside live voice runs. Sustained multi-tenant load,
              device acoustics across microphones, and large-scale capacity
              benchmarks are outside this dataset.
            </p>
          </details>
          <p className={styles.metricsNote}>
            Diagnostics include estimated reply timing, turn detection, STT
            finalisation, recovery events, model first phrase, TTS first audio,
            playback queue and event-loop lag. Browser estimates and synthetic
            input do not replace a human acoustic check.
          </p>
        </section>
        <section id="scale" className={`wrap ${styles.archSection}`}>
          <h2 className="d2">A path to 10,000+ concurrent interviews</h2>
          <p>
            <span className="badge warning">Projection, not measured</span>
          </p>
          <p className={styles.lead}>
            This is a scaling design. It needs coordinated quotas, tested
            ownership handoff and measured per-session cost before rollout.
          </p>
          <div className={styles.archGrid}>
            <article className="panel">
              <h3>Route and drain connections</h3>
              <p>
                Route each WebSocket to an owning worker. Shared leases with
                fencing keep one writer per attempt. Drain existing calls during
                rollout and reconnect from committed state when an owner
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
                Quota belongs to a provider project or organisation, not the
                number of keys. At an assumed two live turns per minute, 10,000
                interviews would need roughly 20,000 live model requests per
                minute before analysis and evaluation.
              </p>
            </article>
            <article className="panel">
              <h3>Measure database pressure</h3>
              <p>
                Keep connections out of remote waits, pool access, batch
                diagnostics and prune expired checkpoints. Add partitioning or
                separate worker pools only when measured pressure warrants them.
              </p>
            </article>
          </div>
        </section>
        <section className={`wrap ${styles.closing}`}>
          <h2 className="d2">
            Architecture is useful when the behaviour can be checked.
          </h2>
          <div className={`actions ${styles.actions}`}>
            <Link className="button" href="/sample">
              Inspect a sample report
            </Link>
            <Link className="button secondary" href="/signin">
              Create an interview
            </Link>
          </div>
        </section>
      </main>
      <PublicFooter />
    </>
  );
}
