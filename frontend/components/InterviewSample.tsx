"use client";

import Link from "next/link";
import { useState } from "react";
import styles from "./public.module.css";

const slices = [
  { kind: "interviewer", bars: 34, label: "Question" },
  { kind: "silence", bars: 4 },
  { kind: "candidate", bars: 18, label: "Answer", turn: "earlier" },
  { kind: "silence", bars: 3 },
  { kind: "interviewer", bars: 14, label: "Follow-up", interrupted: true },
  { kind: "candidate", bars: 28, label: "Correction", turn: "correction" },
  { kind: "silence", bars: 3 },
  { kind: "interviewer", bars: 32, label: "Next question" },
  { kind: "silence", bars: 2 },
  { kind: "candidate", bars: 14 },
  { kind: "silence", bars: 25 },
];

export function InterviewSample() {
  const [selected, setSelected] = useState<string | null>(null);
  function reveal(turn: string) {
    setSelected(turn);
    document
      .getElementById(`sample-${turn}`)
      ?.scrollIntoView({ block: "nearest" });
  }
  return (
    <div className={`panel ${styles.sample}`}>
      <div className={styles.sampleHeading}>
        <div className={styles.sampleTitle}>
          <h2>Backend engineer, mid-level</h2>
          <span className="badge outline">
            Synthetic sample, not a real candidate
          </span>
        </div>
        <div className={styles.legend} aria-hidden="true">
          <span>
            <i />
            Interviewer
          </span>
          <span>
            <i className={styles.candidateKey} />
            Candidate
          </span>
          <span>
            <i className={styles.evidenceKey} />
            Evidence
          </span>
        </div>
      </div>
      <div
        className={styles.ribbon}
        role="group"
        aria-label="Synthetic conversation timeline. Select an answer to see its evidence."
      >
        {slices.map((slice, index) => {
          const className = `${styles.segment} ${slice.kind === "candidate" ? styles.candidateSegment : ""} ${slice.turn === "correction" ? styles.highlightedSegment : ""}`;
          const contents = (
            <>
              {Array.from({ length: slice.bars }, (_, bar) => {
                const envelope =
                  Math.sin((Math.PI * (bar + 0.5)) / slice.bars) ** 0.6;
                const amplitude =
                  0.4 +
                  0.6 * Math.abs(Math.sin((bar + 1) * 12.9898 + index * 4.1));
                return (
                  <i
                    key={bar}
                    aria-hidden="true"
                    style={{
                      height:
                        slice.kind === "silence"
                          ? 3
                          : Math.max(5, Math.round(44 * envelope * amplitude)),
                      opacity: slice.kind === "silence" ? 0.3 : 1,
                    }}
                  />
                );
              })}
              {slice.interrupted && (
                <span className={styles.segmentTop}>Interrupted</span>
              )}
              {slice.label && (
                <span className={styles.segmentLabel}>{slice.label}</span>
              )}
            </>
          );
          return slice.turn ? (
            <button
              key={index}
              className={className}
              style={{ flex: slice.bars }}
              aria-label={`Show candidate ${slice.label.toLowerCase()}`}
              aria-pressed={selected === slice.turn}
              onClick={() => reveal(slice.turn!)}
            >
              {contents}
            </button>
          ) : (
            <div
              key={index}
              className={className}
              style={{ flex: slice.bars }}
              aria-hidden="true"
            >
              {contents}
            </div>
          );
        })}
      </div>
      <div className={styles.sampleGrid}>
        <section aria-labelledby="sample-conversation">
          <h3 id="sample-conversation">What was said</h3>
          <div className={styles.turn}>
            <time>0:00</time>
            <div>
              <p className={styles.who}>Interviewer</p>
              <p>
                A checkout request times out. How would you prevent a retry from
                charging the customer twice?
              </p>
            </div>
          </div>
          <div
            id="sample-earlier"
            className={`${styles.turn} ${selected === "earlier" ? styles.turnSelected : ""}`}
          >
            <time>0:12</time>
            <div>
              <p className={styles.who}>Candidate</p>
              <p>I’d check whether the order exists before charging.</p>
            </div>
          </div>
          <div className={styles.turn}>
            <time>0:21</time>
            <div>
              <p className={styles.who}>
                Interviewer{" "}
                <span className={styles.interrupted}>Interrupted at 0:26</span>
              </p>
              <p>
                Suppose two requests both finish that check before either wr…
              </p>
            </div>
          </div>
          <div
            id="sample-correction"
            className={`${styles.turn} ${selected === "correction" ? styles.turnSelected : ""}`}
          >
            <time>0:27</time>
            <div>
              <p className={styles.who}>Candidate</p>
              <p>
                Wait, that check alone isn’t enough. I’d{" "}
                <span className="hl">
                  enforce a unique order key in the database
                </span>
                .
              </p>
            </div>
          </div>
        </section>
        <section aria-labelledby="sample-assessment">
          <h3 id="sample-assessment">What the report says</h3>
          <div className={styles.reportPreview}>
            <span className="badge positive">Correction credited</span>
            <p>
              The unique key closes the local race. It says nothing about the
              payment provider, so provider idempotency and reconciliation are
              marked not tested.
            </p>
            <div className={styles.excerpts}>
              <button
                className={styles.excerpt}
                aria-pressed={selected === "earlier"}
                onClick={() => reveal("earlier")}
              >
                <span>
                  <span className={styles.earlier}>Earlier</span> “I’d check
                  whether the order exists…”
                </span>
                <time>0:12</time>
              </button>
              <button
                className={styles.excerpt}
                aria-pressed={selected === "correction"}
                onClick={() => reveal("correction")}
              >
                <span>
                  <span className={styles.supports}>Supports</span> “
                  <span className="hl">…unique order key in the database.</span>
                  ”
                </span>
                <time>0:27</time>
              </button>
            </div>
            <div className={styles.coverage}>
              <span className="badge outline">
                Provider idempotency: not tested
              </span>
              <span className="badge outline">Reconciliation: not tested</span>
            </div>
            <Link href="/sample" className={styles.sampleLink}>
              Open the full sample report
            </Link>
          </div>
        </section>
      </div>
      <span className="subtle" role="status">
        {selected
          ? `Showing the ${selected === "earlier" ? "earlier answer" : "candidate’s correction"} in context.`
          : "Select an excerpt to see the original answer in context."}
      </span>
    </div>
  );
}
