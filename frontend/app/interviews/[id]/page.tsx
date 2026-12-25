"use client";
import { use, useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { WorkspaceShell } from "@/components/WorkspaceShell";
import { PlanEditor } from "@/components/PlanEditor";
import { api } from "@/lib/api";
import type { Interview, Plan } from "@/lib/types";
import { timePlan } from "@/lib/time-plan";

export default function InterviewPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = use(params);
  const [row, setRow] = useState<Interview | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [form, setForm] = useState<Plan | null>(null);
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
  }, [load]);
  async function publish() {
    setBusy(true);
    setError("");
    try {
      const result = await api<{ url: string; version: number }>(
        `/interviews/${id}/publish`,
        "POST",
        { revision: row?.draft_revision ?? 0 },
      );
      setNotice(
        `Version ${result.version} is published. Your candidate link is ready.`,
      );
      setDirty(false);
      await load();
    } catch (e) {
      const text = (e as Error).message;
      setError(text);
    } finally {
      setBusy(false);
    }
  }
  const shown = row?.published_plan || form || row?.draft;
  const requiredSeconds = (shown?.questions || []).reduce(
    (sum, q) => sum + q.expected_seconds,
    0,
  );
  const budget = shown ? timePlan(shown) : null;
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
                    ? `Published version ${row.published_version}`
                    : "Unpublished draft"}
                </span>
                {row.published_version && (
                  <span className="subtle">
                    Version {row.published_version} is published
                  </span>
                )}
              </div>
              <h1>{shown?.role || "Untitled interview"}</h1>
              <p>
                {row.published_plan
                  ? "This published snapshot is read-only. Duplicate to edit."
                  : "Save your draft, review your criteria, then publish a frozen version."}
              </p>
            </div>
            <div className="actions">
              <button
                type="button"
                className="button secondary"
                aria-label="Delete interview"
                title="Delete interview"
                style={{ color: "var(--danger, #b42318)" }}
                disabled={busy}
                onClick={async () => {
                  if (
                    !window.confirm(
                      "Delete this interview template? This cannot be undone.",
                    )
                  )
                    return;
                  setBusy(true);
                  setError("");
                  try {
                    await api(`/interviews/${id}`, "DELETE");
                    location.assign("/dashboard?view=interviews");
                  } catch (e) {
                    setError((e as Error).message);
                    setBusy(false);
                  }
                }}
              >
                <svg
                  width="18"
                  height="18"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="1.7"
                  aria-hidden="true"
                >
                  <path d="M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7M14 10v7" />
                </svg>
              </button>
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
                disabled={busy || dirty || !!row.published_plan}
                onClick={() => publish()}
              >
                {row.published_plan
                  ? "Published"
                  : busy
                    ? "Publishing…"
                    : dirty
                      ? "Save draft before publishing"
                      : "Publish version ↗"}
              </button>
            </div>
          </div>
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
              {row.published_plan ? (
                <section className="panel">
                  <h2>Frozen rubric</h2>
                  {row.published_plan.competencies.map((c) => (
                    <details key={c.id}>
                      <summary>
                        {c.name} · Weight {c.weight}
                        {c.critical ? " · Critical" : ""}
                      </summary>
                      <p>{c.expectation}</p>
                      <dl>
                        {(row.published_plan?.rubric_version === 2
                          ? ([
                              "below",
                              "limited",
                              "partial",
                              "meets",
                              "exceeds",
                            ] as const)
                          : (["below", "meets", "exceeds"] as const)
                        ).map((key) => (
                          <div key={key}>
                            <dt>{key}</dt>
                            <dd>{c[key]}</dd>
                          </div>
                        ))}
                      </dl>
                      <p>{c.rationale}</p>
                    </details>
                  ))}
                  <h3>Required questions</h3>
                  {row.published_plan.questions.map((q) => (
                    <p key={q.id}>
                      {q.text}
                      {q.verbatim ? " · Verbatim" : ""}
                    </p>
                  ))}
                </section>
              ) : (
                <PlanEditor
                  key={id}
                  initial={row.draft}
                  onDirtyChange={setDirty}
                  onPlanChange={setForm}
                  onSave={async (plan: Plan) => {
                    const saved = await api<Interview>(
                      `/interviews/${id}`,
                      "PUT",
                      plan,
                      row.draft_revision ?? 0,
                    );
                    setRow({ ...row, ...saved });
                    setNotice(
                      "Draft saved. Review this saved revision before publishing.",
                    );
                  }}
                />
              )}
            </div>
            <aside className="attempts-sidebar">
              <section className="panel">
                <h2>Time plan</h2>
                <p className="subtle">
                  Up to{" "}
                  {Number.isFinite(shown?.duration_seconds)
                    ? Number(shown?.duration_seconds) / 60
                    : "—"}{" "}
                  minutes overall.
                </p>
                <p>
                  {Number.isFinite(requiredSeconds) ? requiredSeconds : "—"}{" "}
                  seconds estimated for {shown?.questions.length || 0} required{" "}
                  {shown?.questions.length === 1 ? "question" : "questions"}.
                </p>
                <small>
                  {budget?.valid && (
                    <>
                      {budget.reserve}s allowed for thinking and transitions.{" "}
                      {budget.flexible}s available beyond the required plan for
                      adaptive questions and follow-ups.{" "}
                      {budget.tight &&
                        "The required plan needs more breathing room. "}
                    </>
                  )}
                  These are planning estimates, not limits on individual
                  answers. Required questions are a minimum, not the total
                  question count.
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
                Published interviews keep their reviewed plan and rubric.
                Duplicate an interview to make changes.
              </p>
            </aside>
          </div>
        </>
      )}
    </WorkspaceShell>
  );
}
