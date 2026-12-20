import Link from "next/link";
import type { Interview, ResultRow } from "@/lib/types";
import styles from "./workspace.module.css";

export const statuses: Record<ResultRow["status"], string> = {
  ready: "Ready",
  in_progress: "In progress",
  incomplete: "Incomplete",
  processing: "Processing",
  failed: "Failed",
  not_started: "Not started",
};
export const assessmentLabels = [
  "Strong",
  "Prepared",
  "Developing",
  "Mixed evidence",
  "Significant gaps",
  "Needs review",
  "Incomplete",
] as const;
export const assessmentLabelText = (label: string) =>
  label === "Prepared" ? "Assessment ready" : label;
const assessmentTone = (label: string) => {
  if (label === "Strong" || label === "Prepared")
    return styles.assessmentPositive;
  if (label === "Incomplete" || label === "Needs review")
    return styles.assessmentReview;
  if (label === "Significant gaps") return styles.assessmentLow;
  return styles.assessmentNeutral;
};
const decisions: Record<string, string> = {
  advance: "Advance",
  reject: "Reject",
  needs_review: "Needs review",
};
const date = (value: string) =>
  new Date(value).toLocaleDateString(undefined, {
    day: "numeric",
    month: "short",
    year: "numeric",
  });
const time = (value: string) =>
  new Date(value).toLocaleTimeString(undefined, {
    hour: "numeric",
    minute: "2-digit",
  });
export const reference = (id: string) => id.slice(0, 6).toUpperCase();

export function ResultsTable({
  rows,
  returnTo,
}: {
  rows: ResultRow[];
  returnTo: string;
}) {
  return (
    <table className={styles.table}>
      <thead>
        <tr>
          <th scope="col">Candidate</th>
          <th scope="col">Interview</th>
          <th scope="col">Session</th>
          <th scope="col">Assessment</th>
          <th scope="col">Decision</th>
          <th scope="col">
            <span className={styles.sr}>Open result</span>
          </th>
        </tr>
      </thead>
      <tbody>
        {rows.map((row) => {
          const name = row.candidate_name || `Candidate ${reference(row.id)}`;
          const when = row.ended_at || row.started_at || row.created_at;
          const preserveStatusText =
            row.status === "processing" ||
            row.status === "failed" ||
            row.status === "not_started" ||
            row.status === "in_progress";
          const primaryLabel = preserveStatusText
            ? statuses[row.status] || row.status
            : row.assessment_label;
          const badgeClass = preserveStatusText
            ? styles[row.status] || ""
            : primaryLabel
              ? assessmentTone(primaryLabel)
              : styles[row.status] || "";
          const legacyText = row.legacy_rating
            ? row.legacy_rating.replaceAll("_", " ")
            : "";
          return (
            <tr key={row.id}>
              <td className={styles.identityCell}>
                <div className={styles.person}>
                  <span className={styles.avatar} aria-hidden>
                    {row.candidate_name
                      ? row.candidate_name
                          .split(/\s+/)
                          .slice(0, 2)
                          .map((n) => n[0])
                          .join("")
                      : "—"}
                  </span>
                  <div>
                    <strong>{name}</strong>
                    <small>Ref. {reference(row.id)}</small>
                  </div>
                </div>
              </td>
              <td className={styles.interviewCell}>
                <strong>{row.role}</strong>
                <small>
                  {row.level} · v{row.plan_number}
                </small>
              </td>
              <td className={styles.timeCell}>
                {date(when)}
                <small>
                  {time(when)} ·{" "}
                  {row.ended_at
                    ? "Finished"
                    : row.started_at
                      ? "Started"
                      : "Joined"}
                  {!preserveStatusText &&
                    row.assessment_label &&
                    ` · ${statuses[row.status] || row.status}`}
                </small>
              </td>
              <td className={styles.statusCell}>
                <span className={`${styles.status} ${badgeClass}`}>
                  {(primaryLabel ? assessmentLabelText(primaryLabel) : "") ||
                    (row.scoring
                      ? row.scoring.complete
                        ? `${row.scoring.final_score?.toFixed(1)} / 100`
                        : "Assessment incomplete"
                      : statuses[row.status] || row.status)}
                </span>
                {row.scoring && (
                  <small>Coverage {row.scoring.coverage.toFixed(1)}%</small>
                )}
                {row.scoring && row.scoring.critical_flags.length > 0 && (
                  <small className={styles.criticalFlag}>
                    Critical requirement flagged
                  </small>
                )}
                {!row.scoring && row.legacy_rating && (
                  <small>
                    {primaryLabel &&
                    primaryLabel.toLowerCase() === legacyText.toLowerCase()
                      ? "Legacy rubric"
                      : `${legacyText} · Legacy rubric`}
                  </small>
                )}
              </td>
              <td className={styles.decisionCell}>
                <span
                  className={row.decision ? styles.decision : styles.undecided}
                >
                  {row.decision ? decisions[row.decision] : "Not recorded"}
                </span>
              </td>
              <td className={styles.actionCell}>
                <Link
                  className={styles.reportLink}
                  href={`/attempts/${row.id}?returnTo=${encodeURIComponent(returnTo)}`}
                >
                  {row.report_ready ? "View report" : "View status"}
                  <span aria-hidden> ↗</span>
                  <span className={styles.sr}> for {name}</span>
                </Link>
              </td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

export function InterviewsTable({
  plans,
  copied,
  working,
  copy,
  change,
}: {
  plans: Interview[];
  copied: string;
  working: string;
  copy: (row: Interview) => void;
  change: (row: Interview, action: "duplicate" | "close") => void;
}) {
  return (
    <table className={`${styles.table} ${styles.planTable}`}>
      <thead>
        <tr>
          <th scope="col">Interview</th>
          <th scope="col">Version</th>
          <th scope="col">Updated</th>
          <th scope="col">Completed</th>
          <th scope="col">Status</th>
          <th scope="col">
            <span className={styles.sr}>Plan actions</span>
          </th>
        </tr>
      </thead>
      <tbody>
        {plans.map((row) => (
          <tr key={row.id}>
            <td className={styles.planCell}>
              <Link
                href={
                  row.share_token
                    ? `/dashboard?interview=${row.id}`
                    : `/interviews/${row.id}`
                }
              >
                <strong>{row.draft.role}</strong>
                <small>
                  {row.draft.level} · {row.draft.duration_seconds / 60} min ·
                  Ref. {reference(row.id)}
                </small>
              </Link>
            </td>
            <td className={styles.versionCell}>
              {row.published_version ? `v${row.published_version}` : "Draft"}
            </td>
            <td className={styles.updatedCell}>
              {date(row.updated_at || row.created_at)}
              <small>{time(row.updated_at || row.created_at)}</small>
            </td>
            <td className={styles.countCell}>
              {row.completed_count || 0}
              <small>assessments</small>
            </td>
            <td className={styles.availabilityCell}>
              <span
                className={`${styles.status} ${row.is_open ? styles.ready : ""}`}
              >
                {row.is_open ? "Open" : row.share_token ? "Closed" : "Draft"}
              </span>
            </td>
            <td className={styles.planActionsCell}>
              <div className={styles.planActions}>
                {row.share_token && (
                  <button
                    onClick={() => copy(row)}
                    aria-label={`Copy candidate link for ${row.draft.role}, ${reference(row.id)}`}
                  >
                    {copied === row.id ? "Copied ✓" : "Copy link"}
                  </button>
                )}
                <Link href={`/interviews/${row.id}`}>Configure</Link>
                <details className={styles.more}>
                  <summary
                    aria-label={`More actions for ${row.draft.role}, ${reference(row.id)}`}
                  >
                    ···
                  </summary>
                  <div className={styles.menu}>
                    <Link href={`/dashboard?interview=${row.id}`}>
                      View results
                    </Link>
                    <button
                      disabled={working === row.id}
                      onClick={() => change(row, "duplicate")}
                    >
                      Duplicate interview
                    </button>
                    {row.is_open && (
                      <button
                        disabled={working === row.id}
                        onClick={() => change(row, "close")}
                      >
                        Close to new candidates
                      </button>
                    )}
                    <Link href={`/interviews/${row.id}#versions`}>
                      Version history
                    </Link>
                  </div>
                </details>
              </div>
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
