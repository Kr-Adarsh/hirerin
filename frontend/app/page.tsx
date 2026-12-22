import Link from "next/link";
import { Nav } from "@/components/Nav";
import { InterviewSample } from "@/components/InterviewSample";
import { PublicFooter } from "@/components/PublicFooter";
import styles from "@/components/public.module.css";

export default function Home() {
  return (
    <>
      <Nav />
      <main id="main">
        <section className={`wrap ${styles.hero}`}>
          <h1 className="d1">A first-round interview that actually listens.</h1>
          <p className={styles.lead}>
            Describe the role and share one link. Candidates talk to an AI
            interviewer that follows their answers, pauses, interruptions and
            corrections included. You get evidence-linked assessments that
            connect each evaluated skill to the candidate’s own words.
          </p>
          <div className={`actions ${styles.actions}`}>
            <Link className="button" href="/signin">
              Create an interview
            </Link>
            <Link className="button secondary" href="/sample">
              Read a sample report
            </Link>
          </div>
          <p className={styles.heroNote}>
            English for now · Up to 30 minutes · Candidates need no account
          </p>
        </section>
        <section
          className={`wrap ${styles.sampleSection}`}
          aria-label="Meet Rin"
        >
          <InterviewSample />
        </section>
        <section id="how" className={`wrap ${styles.section}`}>
          <h2 className="d2">
            Three steps, and nothing for the candidate to install.
          </h2>
          <div className={styles.steps}>
            <div>
              <span className={styles.stepNumber}>1</span>
              <h3>Set the bar</h3>
              <p>
                Pick the role, level and time cap. Edit the evaluation criteria
                and define five observable levels, from below to exceeding the
                bar. The plan is frozen when you publish, so every candidate is
                judged against the same criteria.
              </p>
              <div className={`panel ${styles.miniPanel}`}>
                <div>
                  <small>0 · Below the bar</small>
                  <p>Relies on a check before a write.</p>
                </div>
                <div>
                  <small>1 · Limited</small>
                  <p>Names a key without explaining its guarantee.</p>
                </div>
                <div>
                  <small>2 · Partial</small>
                  <p>
                    Identifies an operation key; leaves enforcement unclear.
                  </p>
                </div>
                <div>
                  <small>3 · Meets the bar</small>
                  <p>Enforces uniqueness in the database.</p>
                </div>
                <div>
                  <small>4 · Exceeds the bar</small>
                  <p>Also explains collision handling and a trade-off.</p>
                </div>
              </div>
            </div>
            <div>
              <span className={styles.stepNumber}>2</span>
              <h3>Share one link</h3>
              <p>
                Each candidate gets a private attempt with its own history and
                report. A refresh keeps the deadline, and a dropped connection
                can resume from the committed record.
              </p>
              <div className={`panel ${styles.miniPanel}`}>
                <span className={styles.miniLink}>
                  Your published interview link
                </span>
                <div className={styles.coverage}>
                  <span className="badge positive">
                    One link, private attempts
                  </span>
                  <span className="badge">No candidate account</span>
                </div>
              </div>
            </div>
            <div>
              <span className={styles.stepNumber}>3</span>
              <h3>Check the evidence</h3>
              <p>
                Judgements carry exact quotes from the candidate’s turns,
                matched against the stored transcript. What wasn’t tested says
                so. Your decision is recorded separately from the generated
                assessment.
              </p>
              <div className={`panel ${styles.miniPanel}`}>
                <small>Supporting evidence · Synthetic example</small>
                <p>
                  “I’d{" "}
                  <span className="hl">
                    enforce a unique order key in the database
                  </span>
                  .”
                </p>
                <Link href="/sample" className={styles.sampleLink}>
                  View the original statement
                </Link>
              </div>
            </div>
          </div>
        </section>
        <section className={`wrap ${styles.section}`}>
          <div className={styles.principles}>
            <h2 className="d2">
              It shows its work, and says so when it has none.
            </h2>
            <ul>
              <li>
                <h3>Corrections count</h3>
                <p>
                  A candidate who revises an answer is credited for the better
                  one. The earlier evidence stays visible next to it.
                </p>
              </li>
              <li>
                <h3>Missing is not zero</h3>
                <p>
                  Coverage and performance are separate. An area that wasn’t
                  tested stays visible, never quietly counted as a fail.
                </p>
              </li>
              <li>
                <h3>Quotes are verified</h3>
                <p>
                  An excerpt appears in a report only after it matches a stored
                  candidate turn, and the claim it supports is checked too.
                </p>
              </li>
              <li>
                <h3>Private by default</h3>
                <p>
                  No raw audio is kept. Attempt data expires after 30 days, and
                  the recruiter can delete an attempt earlier.
                </p>
              </li>
            </ul>
          </div>
        </section>
        <section className={`wrap ${styles.section}`}>
          <div className={styles.measurement}>
            <div>
              <h2 className="d2">Built for the whole conversation.</h2>
              <p className={styles.lead}>
                Private parallel attempts. Long answers preserved through
                recognition recovery. Assessments checked against the evidence.
                See how we verify the behaviours behind the experience.
              </p>
              <Link className="button secondary" href="/architecture">
                Read the architecture
              </Link>
            </div>
            <ul>
              <li>
                <span className="badge positive">Live</span>
                <span>
                  Real providers with synthetic input. Failures and sample sizes
                  stay visible.
                </span>
              </li>
              <li>
                <span className="badge">Simulated</span>
                <span>
                  Controlled delays and failures. Useful for recovery, not a
                  capacity claim.
                </span>
              </li>
              <li>
                <span className="badge warning">Projected</span>
                <span>
                  A scaling design to investigate, separate from measured
                  results.
                </span>
              </li>
            </ul>
          </div>
        </section>
        <section className={`wrap ${styles.closing}`}>
          <h2 className="d2">Meet Rin on your own terms.</h2>
          <p>
            Explore the sample, then create an interview with criteria that
            matter to your role.
          </p>
          <div className={`actions ${styles.actions}`}>
            <Link className="button" href="/signin">
              Create an interview
            </Link>
            <Link className="button secondary" href="/sample">
              Explore the sample report
            </Link>
          </div>
        </section>
      </main>
      <PublicFooter />
    </>
  );
}
