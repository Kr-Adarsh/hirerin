"use client";
import { useEffect, useState } from "react";
import { api, timeLabel } from "@/lib/api";
import { assessmentLabelText } from "@/components/WorkspaceTables";
import type { Attempt } from "@/lib/types";
import styles from "./assessment.module.css";

const ratings: Record<string, string> = {
  below: "Below the bar",
  meets: "Meets the bar",
  exceeds: "Exceeds the bar",
  insufficient_evidence: "Insufficient evidence",
};
const coverage: Record<string, string> = {
  untested: "Not covered",
  partial: "Partial coverage",
  covered: "Full coverage",
};

export function AssessmentView({
  attempt,
  sample = false,
  reload,
}: {
  attempt: Attempt;
  sample?: boolean;
  reload?: () => void;
}) {
  const [tab, setTab] = useState("overview");
  const [highlight, setHighlight] = useState<{
    id: string;
    quote: string;
  } | null>(null);
  const [decision, setDecision] = useState(
    attempt.reviewer_decision?.outcome || "needs_review",
  );
  const [note, setNote] = useState(attempt.reviewer_decision?.note || "");
  const [saved, setSaved] = useState(false),
    [busy, setBusy] = useState(false),
    [error, setError] = useState(""),
    [deleteConfirm, setDeleteConfirm] = useState(false);
  const report = attempt.report;
  const score = report?.scoring;
  const statusPreservesText = [
    "processing",
    "failed",
    "report_failed",
    "not_started",
    "in_progress",
  ].includes(attempt.status);
  const assessmentLabel =
    report && !statusPreservesText ? attempt.assessment_label : undefined;
  const assessmentDisplay = assessmentLabel
    ? assessmentLabelText(assessmentLabel)
    : undefined;
  const assessmentBadgeClass =
    assessmentLabel === "Strong" || assessmentLabel === "Prepared"
      ? "badge positive"
      : "badge";
  const competencyName = (id: string, fallback = "Criterion") =>
    attempt.plan.competencies.find((c) => c.id === id)?.name || fallback;
  const formatNeedsReview = (text: string) => {
    let resolved = text;
    for (const c of attempt.plan.competencies) {
      const escaped = c.id.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
      resolved = resolved.replace(
        new RegExp(`(^|[^a-zA-Z0-9_-])${escaped}(?=$|[^a-zA-Z0-9_-])`, "g"),
        (_match, prefix: string) => prefix + c.name,
      );
    }
    return resolved;
  };
  const points = (value: number) =>
    new Intl.NumberFormat(undefined, { maximumFractionDigits: 1 }).format(
      value,
    );
  useEffect(() => {
    const sync = () =>
      setTab(
        new URLSearchParams(location.search).get("tab") === "transcript"
          ? "transcript"
          : "overview",
      );
    sync();
    window.addEventListener("popstate", sync);
    return () => window.removeEventListener("popstate", sync);
  }, []);
  function openTab(value: string) {
    setTab(value);
    const query = new URLSearchParams(location.search);
    value === "overview" ? query.delete("tab") : query.set("tab", value);
    window.history.replaceState(
      null,
      "",
      location.pathname + (query.size ? "?" + query : "") + location.hash,
    );
  }
  function jump(id: string, quote: string) {
    setHighlight({ id, quote });
    openTab("transcript");
  }
  useEffect(() => {
    if (tab === "transcript" && highlight)
      document.getElementById(`turn-${highlight.id}`)?.scrollIntoView({
        behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches
          ? "auto"
          : "smooth",
        block: "center",
      });
  }, [tab, highlight]);
  const measured =
    attempt.diagnostics?.filter((d) => d.name.endsWith("_ms")) || [];
  const serviceEvents =
    attempt.diagnostics?.filter((d) => !d.name.endsWith("_ms")) || [];
  const date = new Date(attempt.created_at).toLocaleDateString(undefined, {
    day: "numeric",
    month: "short",
    year: "numeric",
  });
  return (
    <div className={styles.report}>
      <header className={styles.heading}>
        <div>
          <div className="inline">
            <span className="badge">
              {assessmentLabel
                ? `Session: ${attempt.status.replaceAll("_", " ")}`
                : attempt.status.replaceAll("_", " ")}
            </span>
            {assessmentDisplay && (
              <span
                className={assessmentBadgeClass}
                aria-label={`Assessment: ${assessmentDisplay}`}
              >
                {assessmentDisplay}
              </span>
            )}
            {sample && (
              <span className="badge">
                Synthetic sample · Not a real candidate
              </span>
            )}
          </div>
          <h1>
            {sample
              ? attempt.plan.role
              : attempt.candidate_name ||
                `Candidate ${attempt.id.slice(0, 6).toUpperCase()}`}
          </h1>
          <p>
            {!sample && `${attempt.plan.role} · `}
            {attempt.plan.level} · Plan version {attempt.plan_number || 1} ·{" "}
            {date} · English
          </p>
        </div>
        <a className="button secondary" href="#decision">
          Record decision
        </a>
      </header>
      <nav className={styles.tabs} aria-label="Assessment views">
        <button
          aria-current={tab === "overview" ? "page" : undefined}
          onClick={() => openTab("overview")}
        >
          Overview
        </button>
        <button
          aria-current={tab === "transcript" ? "page" : undefined}
          onClick={() => openTab("transcript")}
        >
          Transcript
        </button>
      </nav>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <div className={styles.layout}>
        <div className={styles.content}>
          {!report && (
            <section className="panel">
              <h2>
                {attempt.status === "report_failed"
                  ? "The assessment needs another try."
                  : "Your interview is saved."}
              </h2>
              <p>
                {attempt.status === "report_failed"
                  ? "The transcript is available. A provider failure prevented assessment."
                  : "The assessment will appear when processing is complete. Committed answers remain available."}
              </p>
              {attempt.status === "report_failed" && !sample && (
                <button
                  className="button"
                  disabled={busy}
                  onClick={async () => {
                    setBusy(true);
                    try {
                      await api(`/attempts/${attempt.id}/retry-report`, "POST");
                      reload?.();
                    } catch (e) {
                      setError((e as Error).message);
                    } finally {
                      setBusy(false);
                    }
                  }}
                >
                  Retry assessment
                </button>
              )}
            </section>
          )}
          {tab === "overview" && report && (
            <>
              {score && (
                <section className="panel" aria-label="Weighted assessment">
                  {assessmentDisplay && (
                    <div className="inline">
                      <span
                        className={assessmentBadgeClass}
                        aria-label={`Assessment: ${assessmentDisplay}`}
                      >
                        {assessmentDisplay}
                      </span>
                    </div>
                  )}
                  <h2>
                    {score.complete
                      ? `${points(score.final_score!)} / 100`
                      : "Assessment incomplete"}
                  </h2>
                  <p>
                    Coverage {points(score.coverage)}%
                    {!score.complete &&
                      ` · ${points(score.earned)} points out of ${points(score.coverage)} assessed`}
                  </p>
                  {score.critical_flags.length > 0 && (
                    <p className="notice">
                      Critical requirements need human review:{" "}
                      {score.critical_flags
                        .map((id) => competencyName(id, "Critical criterion"))
                        .join(", ")}
                    </p>
                  )}
                  <details>
                    <summary>Score details</summary>
                    <p>
                      {score.possible_min !== score.possible_max && (
                        <>
                          Possible interval {points(score.possible_min)}–
                          {points(score.possible_max)} / 100.{" "}
                        </>
                      )}
                      Meets expectations on every criterion gives 75 / 100; no
                      automatic hiring cutoff.
                    </p>
                    {score.unresolved.map((id) => (
                      <p key={id}>
                        {competencyName(id, "Unresolved criterion")}:{" "}
                        {report.assessments.find((a) => a.competency_id === id)
                          ?.next_question ||
                          "Gather evidence against the frozen criterion."}
                      </p>
                    ))}
                  </details>
                </section>
              )}
              <section className={`panel summary-panel ${styles.summary}`}>
                {!score && assessmentDisplay && (
                  <div className="inline">
                    <span
                      className={assessmentBadgeClass}
                      aria-label={`Assessment: ${assessmentDisplay}`}
                    >
                      {assessmentDisplay}
                    </span>
                  </div>
                )}
                <span className="eyebrow">What the conversation showed</span>
                <h2>{report.summary}</h2>
                <div className={styles.summaryColumns}>
                  <div>
                    <h3>Demonstrated</h3>
                    {report.strengths.length ? (
                      <ul>
                        {report.strengths.map((value, i) => (
                          <li key={i}>{value}</li>
                        ))}
                      </ul>
                    ) : (
                      <p>No supported strengths were established.</p>
                    )}
                  </div>
                  <div>
                    <h3>Gaps &amp; next questions</h3>
                    {report.gaps.length ? (
                      <ul>
                        {report.gaps.map((value, i) => (
                          <li key={i}>{value}</li>
                        ))}
                      </ul>
                    ) : (
                      <p>
                        Use the criterion evidence to identify next questions.
                      </p>
                    )}
                  </div>
                </div>
                {report.needs_review.length > 0 && (
                  <div className="notice">
                    <strong>Needs human review</strong>
                    <ul>
                      {report.needs_review.map((value, i) => (
                        <li key={i}>{formatNeedsReview(value)}</li>
                      ))}
                    </ul>
                  </div>
                )}
              </section>
              <div className={styles.sectionHeading}>
                <h2>Evaluation criteria</h2>
                <p>
                  Coverage and performance are separate. Missing evidence is
                  never a zero.
                </p>
              </div>
              {report.assessments.map((a, index) => {
                const skill = attempt.plan.competencies.find(
                  (c) => c.id === a.competency_id,
                );
                return (
                  <details
                    key={a.competency_id}
                    className={`panel ${styles.competency}`}
                    open={index === 0}
                  >
                    <summary>
                      <div>
                        <span className="eyebrow">
                          {score
                            ? `${points(score.weights[a.competency_id] || 0)}% of total`
                            : `Weight ${skill?.weight || 1}`}
                        </span>
                        <h3>{skill?.name || `Criterion ${index + 1}`}</h3>
                      </div>
                      <div className={styles.badges}>
                        {a.status !== "insufficient_evidence" && (
                          <span className="badge">
                            {a.status
                              ? "Assessed"
                              : coverage[a.coverage || ""] || a.coverage}
                          </span>
                        )}
                        <span
                          className={`badge ${(typeof a.rating === "number" ? a.rating >= 3 : a.rating === "meets" || a.rating === "exceeds") ? "positive" : ""}`}
                        >
                          {typeof a.rating === "number"
                            ? `${a.rating} / 4 · ${["Demonstrably incorrect", "Limited", "Partial", "Meets", "Exceeds"][a.rating]}`
                            : ratings[a.rating || "insufficient_evidence"] ||
                              a.rating}
                        </span>
                      </div>
                    </summary>
                    <div className={styles.competencyBody}>
                      <p>{a.summary}</p>
                      <div className={styles.evidence}>
                        {a.evidence.map((e, i) => (
                          <button
                            key={i}
                            onClick={() => jump(e.turn_id, e.quote)}
                            className={
                              e.kind === "conflicting" ? styles.conflicting : ""
                            }
                          >
                            <span className="eyebrow">
                              {e.kind === "conflicting"
                                ? "Earlier / conflicting evidence"
                                : "Supporting evidence"}
                            </span>
                            <blockquote>
                              “<mark>{e.quote}</mark>”
                            </blockquote>
                            <p>{e.supports}</p>
                            <small>
                              Jump to{" "}
                              {timeLabel(
                                attempt.turns.find((t) => t.id === e.turn_id)
                                  ?.elapsed_ms || 0,
                              )}{" "}
                              in the record →
                            </small>
                          </button>
                        ))}
                      </div>
                      {!a.evidence.length && (
                        <p className="subtle">
                          No verified candidate evidence. This is not a zero
                          score.
                        </p>
                      )}
                      <details className={styles.anchors}>
                        <summary>Scoring guide</summary>
                        {skill && (
                          <dl>
                            {(attempt.plan.rubric_version === 2
                              ? ([
                                  "below",
                                  "limited",
                                  "partial",
                                  "meets",
                                  "exceeds",
                                ] as const)
                              : (["below", "meets", "exceeds"] as const)
                            ).map((level) => (
                              <div key={level}>
                                <dt>
                                  {attempt.plan.rubric_version === 2
                                    ? `${["below", "limited", "partial", "meets", "exceeds"].indexOf(level)} · ${level}`
                                    : ratings[level]}
                                </dt>
                                <dd>{skill[level]}</dd>
                              </div>
                            ))}
                          </dl>
                        )}
                      </details>
                      {a.next_question && (
                        <div className={styles.next}>
                          <strong>Useful next question</strong>
                          <p>{a.next_question}</p>
                        </div>
                      )}
                    </div>
                  </details>
                );
              })}
              {report.qualifications.length > 0 && (
                <section className="panel">
                  <h2>Qualifications · self-reported</h2>
                  {report.qualifications.map((q, i) => (
                    <div key={i}>
                      <p>
                        <strong>{q.requirement}</strong> ·{" "}
                        {q.status?.replaceAll("_", " ")}
                      </p>
                      {q.quote && q.turn_id && (
                        <button
                          type="button"
                          className="text-button"
                          onClick={() => jump(q.turn_id, q.quote)}
                        >
                          “{q.quote}” · View candidate statement
                        </button>
                      )}
                    </div>
                  ))}
                  <small>
                    Qualifications are separate from demonstrated technical
                    ability.
                  </small>
                </section>
              )}
            </>
          )}
          {tab === "transcript" && (
            <section className={`panel ${styles.transcript}`}>
              <div className={styles.sectionHeading}>
                <h2>Conversation record</h2>
                <p>Transcript and timestamps only. No audio retained.</p>
                {highlight && (
                  <button
                    className="text-button"
                    onClick={() => openTab("overview")}
                  >
                    ← Back to assessment
                  </button>
                )}
              </div>
              {!attempt.turns.length && (
                <p className="subtle">No committed turns yet.</p>
              )}
              {attempt.turns.map((t) => {
                const text =
                  t.speaker === "candidate" ? t.text : t.heard_text || t.text;
                const match =
                  highlight?.id === t.id ? text.indexOf(highlight.quote) : -1;
                return (
                  <article
                    key={t.id}
                    id={`turn-${t.id}`}
                    className={`${styles.turn} ${highlight?.id === t.id ? styles.highlighted : ""}`}
                  >
                    <div className="inline spread">
                      <strong>
                        {t.speaker === "candidate"
                          ? "Candidate"
                          : "Interviewer"}
                      </strong>
                      <time>{timeLabel(t.elapsed_ms)}</time>
                    </div>
                    <p>
                      {!text.trim() && t.speaker === "candidate" ? (
                        <em className="subtle">
                          No speech recognized in this capture.
                        </em>
                      ) : match >= 0 && highlight ? (
                        <>
                          {text.slice(0, match)}
                          <mark>{highlight.quote}</mark>
                          {text.slice(match + highlight.quote.length)}
                        </>
                      ) : (
                        text
                      )}
                    </p>
                    {t.speaker !== "candidate" &&
                      t.delivery !== "delivered" && (
                        <small>
                          Playback {t.delivery} ·{" "}
                          {t.heard_text
                            ? "Showing the confirmed heard portion."
                            : "Generated text; not confirmed as heard."}
                        </small>
                      )}
                    {(() => {
                      if (t.speaker !== "candidate") return null;
                      const segs = Array.isArray(
                        t.metadata?.recognition_segments,
                      )
                        ? (t.metadata.recognition_segments as {
                            state?: string;
                          }[])
                        : [];
                      const hasGap = segs.some((s) => s?.state === "gap");
                      const hasRecovered = segs.some(
                        (s) => s?.state === "recovered",
                      );
                      const kind = t.metadata?.conversation_kind;
                      return (
                        <>
                          {kind === "recovery" && (
                            <small>
                              Conversation / audio recovery note · excluded from
                              scoring.
                            </small>
                          )}
                          {hasGap && (
                            <p className="notice">
                              Some speech could not be recovered. Independently
                              verified portions remain eligible; missing speech
                              is not counted against the candidate.
                            </p>
                          )}
                          {!hasGap && hasRecovered && (
                            <small>
                              Speech recovered · evidence checks still apply.
                            </small>
                          )}
                          {!hasGap &&
                            t.metadata?.uncertain === true &&
                            kind !== "recovery" && (
                              <p className="notice">
                                Some wording is uncertain. Only independently
                                verified portions can support scoring.
                              </p>
                            )}
                        </>
                      );
                    })()}
                  </article>
                );
              })}
            </section>
          )}
        </div>
        <aside className={styles.sidebar}>
          <section id="decision" className={`panel ${styles.decision}`}>
            <span className="eyebrow">Your decision</span>
            <h2>You make the call.</h2>
            <p>Recorded separately from the generated assessment.</p>
            {attempt.reviewer_decision && (
              <p className={styles.recorded}>
                Recorded:{" "}
                {attempt.reviewer_decision.outcome.replaceAll("_", " ")}
              </p>
            )}
            <label>
              Outcome
              <select
                value={decision}
                onChange={(e) => {
                  setDecision(e.target.value);
                  setSaved(false);
                }}
              >
                <option value="needs_review">Needs review</option>
                <option value="advance">Advance</option>
                <option value="reject">Reject</option>
              </select>
            </label>
            <label>
              Reviewer note
              <textarea
                rows={4}
                maxLength={4000}
                value={note}
                onChange={(e) => {
                  setNote(e.target.value);
                  setSaved(false);
                }}
                placeholder="What informed your decision?"
              />
            </label>
            <button
              className="button full"
              disabled={busy}
              onClick={async () => {
                setBusy(true);
                setError("");
                try {
                  if (!sample)
                    await api(`/attempts/${attempt.id}/decision`, "PUT", {
                      outcome: decision,
                      note,
                    });
                  setSaved(true);
                } catch (e) {
                  setError((e as Error).message);
                } finally {
                  setBusy(false);
                }
              }}
            >
              {busy
                ? "Saving…"
                : saved
                  ? sample
                    ? "Sample decision previewed ✓"
                    : "Decision saved ✓"
                  : "Save decision"}
            </button>
            {saved && (
              <p role="status">
                {sample
                  ? "This sample decision stays in your browser."
                  : "Decision saved."}
              </p>
            )}
            {sample && !saved && (
              <small>This sample action stays in your browser.</small>
            )}
          </section>
          <details className={`panel ${styles.diagnostics}`}>
            <summary>Interview diagnostics</summary>
            {sample ? (
              <p>No measured latency is shown for synthetic data.</p>
            ) : !measured.length ? (
              <p>No latency samples were recorded for this attempt.</p>
            ) : (
              <dl>
                {Array.from(new Set(measured.map((d) => d.name))).map(
                  (name) => {
                    const values = measured.filter((d) => d.name === name);
                    const sorted = values
                      .map((d) => d.value)
                      .sort((a, b) => a - b);
                    return (
                      <div key={name}>
                        <dt>{name.replaceAll("_", " ")}</dt>
                        <dd>
                          {sorted[Math.floor(sorted.length / 2)].toFixed(0)} ms
                          median{" "}
                          <small>
                            ({values.length} samples, {values[0].kind})
                          </small>
                        </dd>
                      </div>
                    );
                  },
                )}
              </dl>
            )}
            <p>
              Client timing estimates playback using the audio clock and
              reported device latency. It does not replace real listening.
            </p>
            {!sample && serviceEvents.length > 0 && (
              <details>
                <summary>Speech and service events</summary>
                <p>
                  These events help troubleshoot speech and service activity.
                  Review concerns above identify unresolved assessment issues;
                  an event count alone is not candidate evidence.
                </p>
                <dl>
                  {Array.from(new Set(serviceEvents.map((d) => d.name))).map(
                    (name) => {
                      const values = serviceEvents.filter(
                        (d) => d.name === name,
                      );
                      return (
                        <div key={name}>
                          <dt>{name.replaceAll("_", " ")}</dt>
                          <dd>
                            Latest value: {values[values.length - 1].value}{" "}
                            <small>
                              ({values.length} records, {values[0].kind})
                            </small>
                          </dd>
                        </div>
                      );
                    },
                  )}
                </dl>
              </details>
            )}
          </details>
          {!sample && (
            <section className={`panel ${styles.retention}`}>
              <h3>Retention</h3>
              <p>
                Expires {new Date(attempt.expires_at).toLocaleDateString()}.
                Deletion removes the transcript, assessment and checkpoints.
              </p>
              {deleteConfirm ? (
                <>
                  <p>Delete this attempt permanently?</p>
                  <div className="actions">
                    <button
                      disabled={busy}
                      className="button danger-button small"
                      onClick={async () => {
                        setBusy(true);
                        try {
                          await api(`/attempts/${attempt.id}`, "DELETE");
                          location.assign("/dashboard");
                        } catch (e) {
                          setError((e as Error).message);
                          setBusy(false);
                        }
                      }}
                    >
                      Delete attempt
                    </button>
                    <button
                      className="text-button"
                      onClick={() => setDeleteConfirm(false)}
                    >
                      Cancel
                    </button>
                  </div>
                </>
              ) : (
                <button
                  className="text-button danger"
                  onClick={() => setDeleteConfirm(true)}
                >
                  Delete earlier
                </button>
              )}
            </section>
          )}
        </aside>
      </div>
    </div>
  );
}
