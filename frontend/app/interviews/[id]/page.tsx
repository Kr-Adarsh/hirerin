"use client";
import { use, useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { WorkspaceShell } from "@/components/WorkspaceShell";
import { PlanEditor } from "@/components/PlanEditor";
import { api } from "@/lib/api";
import type { Interview, Plan } from "@/lib/types";

export default function InterviewPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = use(params);
  const [row, setRow] = useState<Interview | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [warning, setWarning] = useState(false);
  const [busy, setBusy] = useState(false);
  const [dirty, setDirty] = useState(false);
  const load = useCallback(
    () =>
      api<Interview>(`/interviews/${id}`)
        .then(setRow)
        .catch((e) => setError(e.message)),
    [id],
  );
  useEffect(() => {
    load();
    const timer = setInterval(load, 10000);
    return () => clearInterval(timer);
  }, [load]);
  async function publish(ack = false) {
    setBusy(true);
    setError("");
    try {
      const result = await api<{ url: string; version: number }>(
        `/interviews/${id}/publish`,
        "POST",
        { acknowledge_time_warning: ack },
      );
      setNotice(
        `Version ${result.version} is published. Your candidate link is ready.`,
      );
      setWarning(false);
      await load();
    } catch (e) {
      const text = (e as Error).message;
      setError(text);
      setWarning(text.includes("time budget"));
    } finally {
      setBusy(false);
    }
  }
  return (
    <WorkspaceShell section="interviews">
      <Link href="/dashboard?view=interviews" className="back">
        ← All interviews
      </Link>
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
      {notice && (
        <p role="status" className="notice">
          {notice}
        </p>
      )}
      {!row ? (
        <div className="panel skeleton" />
      ) : (
        <>
          <div className="page-heading">
            <div>
              <div className="inline">
                <span className="badge">
                  {row.published_version
                    ? `Draft for version ${row.published_version + 1}`
                    : "Unpublished draft"}
                </span>
                {row.published_version && (
                  <span className="subtle">
                    Version {row.published_version} is published
                  </span>
                )}
              </div>
              <h1>{row.draft.role}</h1>
              <p>
                Save your draft, review your criteria, then publish a frozen
                version.
              </p>
            </div>
            <div className="actions">
              <button
                className="button secondary"
                onClick={async () => {
                  const copy = await api<Interview>(
                    `/interviews/${id}/duplicate`,
                    "POST",
                  );
                  location.assign(`/interviews/${copy.id}`);
                }}
              >
                Duplicate
              </button>
              <button
                className="button"
                disabled={busy || dirty}
                onClick={() => publish()}
              >
                {busy
                  ? "Publishing…"
                  : dirty
                    ? "Save draft before publishing"
                    : "Publish version ↗"}
              </button>
            </div>
          </div>
          {warning && (
            <div className="notice">
              <p>
                All required items will remain in the published plan. Incomplete
                coverage will be visible in the report.
              </p>
              <button
                className="button secondary small"
                disabled={dirty || busy}
                onClick={() => publish(true)}
              >
                Acknowledge and publish
              </button>
            </div>
          )}
          {row.share_token && (
            <section className="share-bar panel">
              <div>
                <span className="badge positive">
                  {row.is_open
                    ? "Open for new attempts"
                    : "Closed to new attempts"}
                </span>
                <p className="share-link">
                  {typeof window !== "undefined" ? location.origin : ""}/i/
                  {row.share_token}
                </p>
              </div>
              <div className="actions">
                <button
                  className="button secondary small"
                  onClick={async () => {
                    try {
                      await navigator.clipboard.writeText(
                        `${location.origin}/i/${row.share_token}`,
                      );
                      setNotice("Candidate link copied.");
                    } catch {
                      setError("Copy the candidate link shown above.");
                    }
                  }}
                >
                  Copy link
                </button>
                <Link
                  className="button secondary small"
                  href={`/i/${row.share_token}`}
                  target="_blank"
                >
                  Try interview ↗
                </Link>
                {row.is_open && (
                  <button
                    className="text-button"
                    onClick={async () => {
                      await api(`/interviews/${id}/close`, "POST");
                      await load();
                    }}
                  >
                    Close link
                  </button>
                )}
              </div>
            </section>
          )}
          <div className="setup-grid">
            <div>
              <PlanEditor
                key={id}
                initial={row.draft}
                onDirtyChange={setDirty}
                onSave={async (plan: Plan) => {
                  await api(`/interviews/${id}`, "PUT", plan);
                  setNotice(
                    "Draft saved. Publish a new version to apply changes to new attempts.",
                  );
                  await load();
                }}
              />
            </div>
            <aside className="attempts-sidebar">
              <section className="panel">
                <h2>Time plan</h2>
                <p className="subtle">
                  Up to {row.draft.duration_seconds / 60} minutes overall.
                </p>
                <p>
                  {row.draft.questions.reduce(
                    (sum, q) => sum + q.expected_seconds,
                    0,
                  )}{" "}
                  seconds estimated for {row.draft.questions.length} required
                  items.
                </p>
                <small>
                  The remaining time is shared between adaptive follow-ups and
                  other competencies. This is an estimate, not a fixed script.
                </small>
              </section>
              <section className="panel">
                <div className="inline spread">
                  <h2>Attempts</h2>
                  <span className="badge">{row.attempts?.length || 0}</span>
                </div>
                <p className="subtle">
                  Each candidate gets a private interview. Open an attempt to
                  review its evidence.
                </p>
                {!row.attempts?.length && (
                  <p className="empty-small">
                    No attempts yet. Share the published link when you’re ready.
                  </p>
                )}
                {row.attempts?.map((a, i) => (
                  <Link
                    className="attempt-row"
                    key={a.id}
                    href={`/attempts/${a.id}?returnTo=${encodeURIComponent(`/dashboard?interview=${id}`)}`}
                  >
                    <div>
                      <strong>Attempt {row.attempts!.length - i}</strong>
                      <small>{new Date(a.created_at).toLocaleString()}</small>
                    </div>
                    <span className="badge">
                      {a.status.replaceAll("_", " ")} →
                    </span>
                  </Link>
                ))}
                <div className="divider" />
                <small id="versions">
                  Published versions:{" "}
                  {row.versions?.map((v) => `v${v.number}`).join(", ") ||
                    "None"}
                </small>
              </section>
              <p className="subtle side-note">
                Existing attempts keep their original plan and rubric, even when
                you publish changes.
              </p>
            </aside>
          </div>
        </>
      )}
    </WorkspaceShell>
  );
}
