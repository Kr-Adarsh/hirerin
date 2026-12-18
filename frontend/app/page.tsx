import Link from "next/link";
import { Nav } from "@/components/Nav";

export default function Home() {
  return (
    <>
      <Nav />
      <main id="main">
        <section className="hero wrap">
          <div className="eyebrow">
            <span className="status-dot" /> A thoughtful first round
          </div>
          <h1>
            Good interviews
            <br />
            start with <em>listening.</em>
          </h1>
          <p className="hero-copy">
            An AI voice interviewer that follows the answer.
            <br />
            Set your criteria, share a link, and review the evidence.
          </p>
          <div className="actions">
            <Link className="button" href="/signin">
              Create an interview <span aria-hidden>↗</span>
            </Link>
            <Link className="button secondary" href="/sample">
              Explore an assessment →
            </Link>
          </div>
          <p className="subtle hero-note">
            English interviews · Up to 30 minutes · No candidate account needed
          </p>
          <div className="conversation-preview">
            <div className="preview-top">
              <span className="eyebrow">THE CONVERSATION</span>
              <span className="badge">A correction matters</span>
            </div>
            <div className="preview-turn">
              <span className="avatar">H</span>
              <div>
                <small>HIRERIN</small>
                <p>
                  What if both requests pass that check before either writes?
                </p>
              </div>
            </div>
            <div className="preview-turn candidate">
              <span className="avatar">C</span>
              <div>
                <small>CANDIDATE · SYNTHETIC EXAMPLE</small>
                <p>
                  Right, that check alone isn’t enough. I’d enforce a unique
                  order key in the database.
                </p>
              </div>
            </div>
            <div className="evidence-note">
              <span aria-hidden>↳</span> The assessment credits the correction,
              and keeps the earlier evidence.
            </div>
          </div>
        </section>
        <section className="wrap features">
          <div>
            <span className="step">01 / SET THE BAR</span>
            <h2>
              Your criteria.
              <br />A consistent starting point.
            </h2>
            <p>
              Define what a good answer demonstrates. Review the plan before
              anyone joins.
            </p>
          </div>
          <div>
            <span className="step">02 / LET THEM THINK</span>
            <h2>
              A conversation
              <br />
              with room to adapt.
            </h2>
            <p>
              Relevant follow-ups, pauses and corrections. One focused question
              at a time.
            </p>
          </div>
          <div>
            <span className="step">03 / CHECK THE EVIDENCE</span>
            <h2>
              Understand why.
              <br />
              Make your own decision.
            </h2>
            <p>
              Trace assessments to candidate statements. Missing evidence stays
              visible.
            </p>
          </div>
        </section>
        <section className="wrap closing">
          <h2>
            The first round deserves more
            <br />
            than a transcript and a score.
          </h2>
          <Link className="text-link" href="/sample">
            See what a useful assessment looks like ↗
          </Link>
        </section>
      </main>
      <footer className="wrap footer">
        <span>hirerin. Built to listen.</span>
        <Link href="/privacy">Privacy & retention</Link>
        <Link href="/architecture">How it works</Link>
      </footer>
    </>
  );
}
