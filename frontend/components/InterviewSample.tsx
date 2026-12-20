"use client";

import Link from "next/link";
import { useState } from "react";
import {
  SAMPLE_EXCHANGE_TURNS,
  formatElapsedTimestamp,
} from "@/lib/sample-exchange";
import styles from "./public.module.css";

type Slice =
  | { kind: "interviewer"; bars: number; label: string; turnId?: never }
  | { kind: "silence"; bars: number; label?: never; turnId?: never }
  | { kind: "candidate"; bars: number; label: string; turnId: "a1" | "a2" };

const slices: Slice[] = [
  { kind: "interviewer", bars: 34, label: "Question" },
  { kind: "silence", bars: 4 },
  { kind: "candidate", bars: 18, label: "Answer", turnId: "a1" },
  { kind: "silence", bars: 3 },
  { kind: "interviewer", bars: 22, label: "Follow-up" },
  { kind: "candidate", bars: 28, label: "Correction", turnId: "a2" },
  { kind: "silence", bars: 3 },
  { kind: "interviewer", bars: 32, label: "Next question" },
  { kind: "silence", bars: 25 },
];

const HIGHLIGHT_PHRASE = "enforce a unique order key in the database";

const [, earlierTurn, , correctionTurn] = SAMPLE_EXCHANGE_TURNS;

function renderTurnText(turnId: string, text: string) {
  if (turnId !== "a2") return text;
  const index = text.indexOf(HIGHLIGHT_PHRASE);
  if (index === -1) return text;
  return (
    <>
      {text.slice(0, index)}
      <span className="hl">{HIGHLIGHT_PHRASE}</span>
      {text.slice(index + HIGHLIGHT_PHRASE.length)}
    </>
  );
}

export function InterviewSample() {
  const [selected, setSelected] = useState<string | null>(null);
  function reveal(turnId: string) {
    setSelected(turnId);
    document
      .getElementById(`sample-${turnId}`)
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
        aria-label="Illustrative exchange waveform, not recorded audio"
      >
        {slices.map((slice, index) => {
          const className = `${styles.segment} ${slice.kind === "candidate" ? styles.candidateSegment : ""} ${slice.turnId === "a2" ? styles.highlightedSegment : ""}`;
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
              {slice.label && (
                <span className={styles.segmentLabel}>{slice.label}</span>
              )}
            </>
          );
          return slice.turnId ? (
            <button
              key={index}
              type="button"
              className={className}
              style={{ flex: slice.bars }}
              aria-label={`Show candidate ${slice.label.toLowerCase()}`}
              aria-pressed={selected === slice.turnId}
              onClick={() => reveal(slice.turnId)}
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
          {SAMPLE_EXCHANGE_TURNS.map((turn) => (
            <div
              key={turn.id}
              id={`sample-${turn.id}`}
              className={`${styles.turn} ${selected === turn.id ? styles.turnSelected : ""}`}
            >
              <time>{formatElapsedTimestamp(turn.elapsed_ms)}</time>
              <div>
                <p className={styles.who}>
                  {turn.speaker === "interviewer" ? "Interviewer" : "Candidate"}
                </p>
                <p>{renderTurnText(turn.id, turn.text)}</p>
              </div>
            </div>
          ))}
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
                type="button"
                className={styles.excerpt}
                aria-pressed={selected === earlierTurn.id}
                onClick={() => reveal(earlierTurn.id)}
              >
                <span>
                  <span className={styles.earlier}>Earlier</span>{" "}
                  {`“${earlierTurn.text}”`}
                </span>
                <time>{formatElapsedTimestamp(earlierTurn.elapsed_ms)}</time>
              </button>
              <button
                type="button"
                className={styles.excerpt}
                aria-pressed={selected === correctionTurn.id}
                onClick={() => reveal(correctionTurn.id)}
              >
                <span>
                  <span className={styles.supports}>Supports</span> “I&apos;d{" "}
                  <span className="hl">{HIGHLIGHT_PHRASE}</span>.”
                </span>
                <time>{formatElapsedTimestamp(correctionTurn.elapsed_ms)}</time>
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
          ? `Showing the ${selected === "a1" ? "earlier answer" : "candidate’s correction"} in context.`
          : "Select an answer or excerpt to see it in context."}
      </span>
    </div>
  );
}
