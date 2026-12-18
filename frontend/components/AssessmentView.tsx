"use client";
import { useState } from "react";
import { api, timeLabel } from "@/lib/api";
import type { Attempt } from "@/lib/types";

export function AssessmentView({
  attempt,
  sample = false,
  reload,
}: {
  attempt: Attempt;
  sample?: boolean;
  reload?: () => void;
}) {
  const [highlight, setHighlight] = useState<{
    id: string;
    quote: string;
  } | null>(null);
  const [decision, setDecision] = useState(
    attempt.reviewer_decision?.outcome || "needs_review",
  );
  const [note, setNote] = useState(attempt.reviewer_decision?.note || "");
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState("");
  const [deleteConfirm, setDeleteConfirm] = useState(false);
  const report = attempt.report;
  function jump(id: string, quote: string) {
    setHighlight({ id, quote });
    setTimeout(
      () =>
        document
          .getElementById(`turn-${id}`)
          ?.scrollIntoView({ behavior: "smooth", block: "center" }),
      30,
    );
  }
  const measured =
    attempt.diagnostics?.filter((d) =>
      [
        "speech_end_to_audible_ms",
        "interruption_to_silence_ms",
        "event_loop_lag_ms",
        "audio_queue_age_ms",
      ].includes(d.name),
    ) || [];
  return (
    <>
      <section className="report-heading">
        <div>
          <div className="eyebrow">
            {sample
              ? "Synthetic sample · Not a real candidate"
              : "Interview assessment"}
          </div>
          <h1>
            {sample
              ? attempt.plan.role
              : attempt.candidate_name ||
                `Candidate ${attempt.id.slice(0, 6).toUpperCase()}`}
          </h1>
          <p>
            {!sample && `${attempt.plan.role} · `}
            {attempt.plan.level} · Plan v{attempt.plan_number || 1} ·{" "}
            <span className="badge">{attempt.status.replaceAll("_", " ")}</span>
          </p>
        </div>
        <span className="subtle">
          {sample ? "Example data" : `Attempt ${attempt.id.slice(0, 8)}`}
        </span>
      </section>
      {sample && (
        <p className="notice">
          This example illustrates evidence review. It is synthetic and does not
          demonstrate live model performance.
        </p>
      )}
      {!report && (
        <section className="panel empty">
          <h2>
            {attempt.status === "report_failed"
              ? "The assessment needs another try."
              : "Your interview is saved."}
          </h2>
          <p>
            {attempt.status === "report_failed"
              ? "A provider failure prevented assessment. The transcript is available below."
              : "The assessment will appear when processing is complete. Committed answers remain available below."}
          </p>
          {attempt.status === "report_failed" && !sample && (
            <button
              className="button"
              onClick={async () => {
                await api(`/attempts/${attempt.id}/retry-report`, "POST");
                reload?.();
              }}
            >
              Retry assessment
            </button>
          )}
        </section>
      )}
      {report && (
        <>
          <section className="panel summary-panel">
            <div className="eyebrow">What the conversation showed</div>
            <h2>{report.summary}</h2>
            <div className="summary-columns">
              <div>
                <h3>Demonstrated strengths</h3>
                {report.strengths.length ? (
                  <ul>
                    {report.strengths.map((s, i) => (
                      <li key={i}>{s}</li>
                    ))}
                  </ul>
                ) : (
                  <p className="subtle">
                    No supported strengths were established.
                  </p>
                )}
              </div>
              <div>
                <h3>Gaps & useful next steps</h3>
                {report.gaps.length ? (
                  <ul>
                    {report.gaps.map((s, i) => (
                      <li key={i}>{s}</li>
                    ))}
                  </ul>
                ) : (
                  <p className="subtle">
                    Use the competency details to identify next questions.
                  </p>
                )}
              </div>
            </div>
            {report.needs_review.length > 0 && (
              <div className="notice">
                <strong>Human review needed</strong>
                <ul>
                  {report.needs_review.map((s, i) => (
                    <li key={i}>{s}</li>
                  ))}
                </ul>
              </div>
            )}
          </section>
          <div className="section-title">
            <h2>Competency evidence</h2>
            <span className="subtle">
              Coverage and performance are separate.
            </span>
          </div>
          {report.assessments.map((a) => {
            const competency = attempt.plan.competencies.find(
              (c) => c.id === a.competency_id,
            );
            return (
              <details
                className="panel competency-report"
                key={a.competency_id}
                open
              >
                <summary>
                  <div>
                    <span className="eyebrow">
                      Competency · Weight {competency?.weight || 1}
                    </span>
                    <h3>{competency?.name || a.competency_id}</h3>
                  </div>
                  <div className="inline">
                    <span
                      className={`badge ${a.rating === "insufficient_evidence" ? "" : "positive"}`}
                    >
                      {a.rating.replaceAll("_", " ")}
                    </span>
                    <span className="badge">{a.coverage}</span>
                  </div>
                </summary>
                <div className="competency-body">
                  <p>{a.summary}</p>
                  <details className="rubric">
                    <summary>View frozen scoring anchors</summary>
                    {competency && (
                      <dl>
                        <dt>Below</dt>
                        <dd>{competency.below}</dd>
                        <dt>Meets</dt>
                        <dd>{competency.meets}</dd>
                        <dt>Exceeds</dt>
                        <dd>{competency.exceeds}</dd>
                      </dl>
                    )}
                  </details>
                  <div className="evidence-grid">
                    {a.evidence.map((e, i) => (
                      <button
                        key={i}
                        className={`evidence-card ${e.kind}`}
                        onClick={() => jump(e.turn_id, e.quote)}
                      >
                        <span className="eyebrow">
                          {e.kind === "conflicting"
                            ? "Earlier / conflicting evidence"
                            : "Supporting evidence"}{" "}
                          <span aria-hidden>↗</span>
                        </span>
                        <blockquote>“{e.quote}”</blockquote>
                        <p>{e.supports}</p>
                        <small>Jump to original candidate statement →</small>
                      </button>
                    ))}
                  </div>
                  {!a.evidence.length && (
                    <p className="subtle">
                      No verified candidate evidence. This is not a zero score.
                    </p>
                  )}
                  {a.next_question && (
                    <p className="next-question">
                      <strong>A useful next question</strong>
                      <br />
                      {a.next_question}
                    </p>
                  )}
                </div>
              </details>
            );
          })}
          {report.qualifications.length > 0 && (
            <section className="panel">
              <h2>Qualifications · self-reported</h2>
              {report.qualifications.map((q, i) => (
                <p key={i}>{Object.values(q).join(" · ")}</p>
              ))}
              <small>
                Qualifications are separate from demonstrated technical ability.
              </small>
            </section>
          )}
        </>
      )}
      <div className="review-grid">
        <section className="panel transcript">
          <div className="section-title">
            <h2>Conversation record</h2>
            <span className="subtle">No retained raw audio</span>
          </div>
          {attempt.turns.length === 0 && (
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
                className={`transcript-turn ${highlight?.id === t.id ? "highlighted" : ""}`}
              >
                <div className="inline spread">
                  <span className="eyebrow">
                    {t.speaker === "candidate" ? "Candidate" : "HireRin"}
                  </span>
                  <time>{timeLabel(t.elapsed_ms)}</time>
                </div>
                <p>
                  {match >= 0 && highlight ? (
                    <>
                      {text.slice(0, match)}
                      <mark>{highlight.quote}</mark>
                      {text.slice(match + highlight.quote.length)}
                    </>
                  ) : (
                    text
                  )}
                </p>
                {t.speaker !== "candidate" && t.delivery !== "delivered" && (
                  <small className="subtle">
                    {t.delivery === "queued"
                      ? "Playback not confirmed"
                      : `Playback ${t.delivery}`}{" "}
                    ·{" "}
                    {t.heard_text
                      ? "Showing the confirmed heard portion."
                      : "Shown text was generated; it is not confirmed as heard."}
                  </small>
                )}
                {t.metadata?.uncertain === true && (
                  <small className="notice">
                    Transcription uncertain · excluded from scoring until
                    clarified
                  </small>
                )}
              </article>
            );
          })}
        </section>
        <aside>
          <section className="panel decision">
            <div className="eyebrow">Your decision</div>
            <h2>You make the call.</h2>
            <p className="subtle">
              Recorded separately from the generated assessment.
            </p>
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
                value={note}
                maxLength={4000}
                onChange={(e) => {
                  setNote(e.target.value);
                  setSaved(false);
                }}
                placeholder="What informed your decision?"
              />
            </label>
            <button
              className="button full"
              onClick={async () => {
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
                }
              }}
            >
              {saved
                ? sample
                  ? "Sample decision previewed ✓"
                  : "Decision saved ✓"
                : "Save decision"}
            </button>
            {sample && <small>This sample action stays in your browser.</small>}
            {error && (
              <p role="alert" className="error">
                {error}
              </p>
            )}
          </section>
          <details className="panel diagnostics">
            <summary>Interview diagnostics</summary>
            {sample ? (
              <p className="subtle">
                No measured latency is shown for synthetic data.
              </p>
            ) : measured.length === 0 ? (
              <p className="subtle">No measurements have been recorded yet.</p>
            ) : (
              <dl>
                {Array.from(new Set(measured.map((d) => d.name))).map(
                  (name) => {
                    const rows = measured.filter((d) => d.name === name);
                    const sorted = rows
                      .map((r) => r.value)
                      .sort((a, b) => a - b);
                    return (
                      <div key={name}>
                        <dt>{name.replaceAll("_", " ")}</dt>
                        <dd>
                          {sorted[Math.floor(sorted.length / 2)].toFixed(0)} ms
                          median{" "}
                          <small>
                            ({rows.length} samples, {rows[0].kind})
                          </small>
                        </dd>
                      </div>
                    );
                  },
                )}
              </dl>
            )}
            <p className="subtle">
              Client timing uses the audio clock and reported device latency. It
              estimates audible playback; real listening checks are still
              required.
            </p>
          </details>
          {!sample && (
            <section className="panel deletion">
              <h3>Retention</h3>
              <p className="subtle">
                Expires {new Date(attempt.expires_at).toLocaleDateString()}.
                Deleting removes the transcript, assessment and checkpoints.
              </p>
              {deleteConfirm ? (
                <>
                  <p>Delete this attempt permanently?</p>
                  <div className="actions">
                    <button
                      className="button danger-button small"
                      onClick={async () => {
                        await api(`/attempts/${attempt.id}`, "DELETE");
                        location.assign("/dashboard");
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
    </>
  );
}
