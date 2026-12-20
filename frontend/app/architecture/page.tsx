import Link from "next/link";
import { Nav } from "@/components/Nav";
import { PublicFooter } from "@/components/PublicFooter";
import {
  ComponentDiagram,
  TurnDiagram,
} from "@/components/ArchitectureDiagrams";
import styles from "@/components/public.module.css";

export const metadata = { title: "Architecture" };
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
              Local build · Release checks open
            </span>
            <span className="badge outline">
              No concurrency claim beyond the measured checks below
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
            PostgreSQL and external speech and model providers. Selected voice
            primitives are adapted from Gyaanu; interview progression is built
            for hireRin.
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
                Silero VAD and Smart Turn suggest an endpoint. On an acoustic
                WAIT, a configurable 1.8-second total silence window allows
                continued speech. Confirmed transcription is saved before the
                interviewer interprets it.
              </p>
            </li>
            <li>
              <span className="eyebrow">02 Choose the next move</span>
              <h3>Reason over context</h3>
              <p>
                The existing interviewer sees the answer, frozen priorities and
                conversation. It can keep listening silently or respond in the
                same invocation. Completed answers need no extra classification
                call. Code enforces ownership, persistence and deadlines.
              </p>
            </li>
            <li>
              <span className="eyebrow">03 Speak and acknowledge</span>
              <h3>Distinguish heard from generated</h3>
              <p>
                The browser schedules audio and confirms completed phrases.
                Generated text alone is never evidence that a question was
                heard.
              </p>
            </li>
            <li>
              <span className="eyebrow">04 Interrupt safely</span>
              <h3>Cancel the whole generation</h3>
              <p>
                The browser flushes locally. The server cancels model and speech
                work, and late chunks from that generation are dropped.
              </p>
            </li>
          </ol>
        </section>
        <section id="recover" className={`wrap ${styles.archSection}`}>
          <h2 className="d2">Recovery starts from the committed record</h2>
          <figure className={`panel ${styles.diagram}`}>
            <div className={styles.recovery}>
              <div>
                <h3>Connection disappears</h3>
                <p>
                  Release ownership when possible, otherwise expire the lease.
                  Unsaved microphone audio cannot be recovered.
                </p>
              </div>
              <div>
                <h3>Same private attempt</h3>
                <p>
                  The resume credential brings back the original attempt and
                  deadline. Committed turns remain authoritative.
                </p>
              </div>
              <div>
                <h3>Reconcile and continue</h3>
                <p>
                  Recover pending work and repeat an unheard question honestly.
                  Persisted evaluation jobs can be reclaimed after a restart.
                </p>
              </div>
            </div>
            <figcaption>
              A graph checkpoint cannot rewind a committed answer. Stable answer
              IDs and evaluation jobs prevent duplicate work.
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
                question cannot rewind the conversation. An
                enabled-versus-disabled live comparison remains outstanding.
              </p>
            </article>
            <article className="panel">
              <h3>Independent final evaluation</h3>
              <p>
                The evaluator rereads the full committed transcript against the
                frozen rubric. For numeric rubrics, Gemini evaluates and the
                existing Groq model audits independently. Exact quotes are
                checked against candidate turns, followed by a condition-level
                audit of the selected rating descriptions and explicit
                qualifications. New rubrics use ratings 0–4 with Python-owned
                weighted scoring. Missing evidence stays unassessed: incomplete
                coverage has no final score. Legacy reports keep their original
                labels. Model judgment can still overinterpret an answer; human
                review remains necessary.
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
          <h2 className="d2">What has been measured</h2>
          <p className={styles.lead}>
            Live, replayed and simulated results are kept apart. Nothing here
            establishes production capacity or p95 latency.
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
                  <th scope="col">Check</th>
                  <th scope="col">Evidence type</th>
                  <th scope="col">Result</th>
                </tr>
              </thead>
              <tbody>
                <tr>
                  <td>Two overlapping attempts from one link</td>
                  <td>Offline integration, simulated model and speech</td>
                  <td>Passed initial isolation gate</td>
                </tr>
                <tr>
                  <td>Different answers lead to different follow-ups</td>
                  <td>Real-model synthetic text</td>
                  <td>
                    Adaptive probes observed. Protocol and wording failures
                    remain documented.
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
                    failed.
                  </td>
                </tr>
                <tr>
                  <td>Crash after commit and during evaluation</td>
                  <td>Actual API process kill, simulated providers</td>
                  <td>Saved answer and deadline kept; one report recovered</td>
                </tr>
              </tbody>
            </table>
          </div>
          <p className="notice">
            Historical synthetic baseline: estimated speech-end to audible reply
            median 4.95 s (2 samples); five clients 5.25 s (4 samples).
            Different workloads and small samples: these are not a capacity or
            p95 claim.
          </p>
          <p className={styles.metricsNote}>
            Instrumented: speech-end to estimated audible reply, interruption to
            estimated silence, turn detection, STT finalisation, model first
            phrase, TTS first audio, playback queue and event-loop lag. Browser
            estimates and synthetic input do not replace a human acoustic check.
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
