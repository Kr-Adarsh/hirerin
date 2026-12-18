"use client";
import { useEffect, useState } from "react";
import Link from "next/link";
import { Nav } from "@/components/Nav";
import { api } from "@/lib/api";
import type { Interview, Plan } from "@/lib/types";

export default function Dashboard() {
  const [interviews, setInterviews] = useState<Interview[] | null>(null);
  const [name, setName] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    Promise.all([
      api<{ name: string }>("/auth/me"),
      api<Interview[]>("/interviews"),
    ])
      .then(([me, rows]) => {
        setName(me.name.split(" ")[0]);
        setInterviews(rows);
      })
      .catch((e) => setError(e.message));
  }, []);
  async function create() {
    setBusy(true);
    try {
      const plan = await api<Plan>("/seed");
      const row = await api<Interview>("/interviews", "POST", plan);
      location.assign(`/interviews/${row.id}`);
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  }
  return (
    <>
      <Nav recruiter />
      <main id="main" className="wrap workspace">
        <div className="page-heading">
          <div>
            <div className="eyebrow">YOUR WORKSPACE</div>
            <h1>
              {name
                ? `${name}, make the first round count.`
                : "Your interviews."}
            </h1>
            <p>Set the bar. Start a conversation. Review what matters.</p>
          </div>
          <button className="button" disabled={busy} onClick={create}>
            {busy ? "Creating…" : "+ Create interview"}
          </button>
        </div>
        {error && (
          <div role="alert" className="error">
            {error} <Link href="/signin">Sign in →</Link>
          </div>
        )}
        {!interviews && !error && (
          <div className="panel skeleton" aria-label="Loading interviews" />
        )}
        {interviews?.length === 0 && (
          <section className="empty panel">
            <span className="empty-icon" aria-hidden>
              ↗
            </span>
            <h2>A good conversation starts here.</h2>
            <p>
              Create your first interview with an editable backend-engineer
              example.
              <br />
              Change the role and criteria to make it yours.
            </p>
            <button className="button" disabled={busy} onClick={create}>
              Create your first interview
            </button>
            <Link className="text-link" href="/sample">
              Or inspect a sample assessment →
            </Link>
          </section>
        )}
        <div className="interview-grid">
          {interviews?.map((row) => (
            <Link
              key={row.id}
              href={`/interviews/${row.id}`}
              className="panel interview-card"
            >
              <div className="inline spread">
                <span className={`badge ${row.is_open ? "positive" : ""}`}>
                  {row.is_open
                    ? "Published · Open"
                    : row.share_token
                      ? "Closed"
                      : "Draft"}
                </span>
                <span aria-hidden>↗</span>
              </div>
              <h2>{row.draft.role}</h2>
              <p>
                {row.draft.level} · {row.draft.duration_seconds / 60} min ·
                English
              </p>
              <div className="card-bottom">
                <span>
                  {row.attempt_count}{" "}
                  {Number(row.attempt_count) === 1 ? "attempt" : "attempts"}
                </span>
                <span>
                  {row.draft.competencies.length}{" "}
                  {row.draft.competencies.length === 1
                    ? "competency"
                    : "competencies"}
                </span>
              </div>
            </Link>
          ))}
        </div>
        <div className="workspace-foot">
          <Link href="/sample">View synthetic sample</Link>
          <button
            className="text-button"
            onClick={async () => {
              await api("/auth/logout", "POST");
              location.assign("/");
            }}
          >
            Sign out
          </button>
        </div>
      </main>
    </>
  );
}
