"use client";

import { Suspense, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { WorkspaceShell } from "@/components/WorkspaceShell";
import { api } from "@/lib/api";
import type { Interview, Plan, ResultRow } from "@/lib/types";
import styles from "@/components/workspace.module.css";
import {
  ResultsTable,
  InterviewsTable,
  statuses,
  assessmentLabels,
  reference,
} from "@/components/WorkspaceTables";

export default function Dashboard() {
  return (
    <Suspense
      fallback={<div className={styles.loading}>Loading workspace…</div>}
    >
      <Workspace />
    </Suspense>
  );
}

function Workspace() {
  const router = useRouter();
  const params = useSearchParams();
  const view = params.get("view") === "interviews" ? "interviews" : "results";
  const q = params.get("q") || "";
  const role = params.get("role") || "";
  const status = params.get("status") || "";
  const assessment = params.get("assessment") || "";
  const scope = params.get("interview") || "";
  const rawVersion = params.get("version") || "";
  const parsedVersion = Number(rawVersion);
  const version =
    scope && Number.isInteger(parsedVersion) && parsedVersion > 0
      ? String(parsedVersion)
      : "";
  const planStatus = params.get("planStatus") || "";
  const page = Math.min(
    4000,
    Math.max(0, Math.floor(Number(params.get("page")) || 0)),
  );
  const [search, setSearch] = useState(q);
  const [interviews, setInterviews] = useState<Interview[] | null>(null);
  const [result, setResult] = useState<{
    items: ResultRow[];
    has_more: boolean;
  } | null>(null);
  const [planError, setPlanError] = useState("");
  const [resultError, setResultError] = useState("");
  const [actionError, setActionError] = useState("");
  const [busy, setBusy] = useState(false);
  const [working, setWorking] = useState("");
  const [copied, setCopied] = useState("");
  const [loading, setLoading] = useState(true);
  const [revision, setRevision] = useState(0);
  const searchTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(() => {
    setSearch(q);
  }, [q]);
  useEffect(
    () => () => {
      if (searchTimer.current) clearTimeout(searchTimer.current);
    },
    [],
  );
  useEffect(() => {
    let active = true;
    api<Interview[]>("/interviews")
      .then((rows) => {
        if (active) {
          setInterviews(rows);
          setPlanError("");
        }
      })
      .catch((e) => {
        if (active) setPlanError(e.message);
      });
    return () => {
      active = false;
    };
  }, [revision]);
  useEffect(() => {
    if (view !== "results") return;
    let active = true;
    setLoading(true);
    const query = new URLSearchParams({
      q,
      role,
      status,
      interview: scope,
      offset: String(page * 25),
    });
    if (assessment) query.set("assessment", assessment);
    if (scope && version) query.set("version", version);
    const timer = setTimeout(() => {
      api<{ items: ResultRow[]; has_more: boolean }>(`/results?${query}`)
        .then((rows) => {
          if (active) {
            setResult(rows);
            setResultError("");
          }
        })
        .catch((e) => {
          if (active) setResultError(e.message);
        })
        .finally(() => {
          if (active) setLoading(false);
        });
    }, 120);
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [q, role, status, assessment, scope, version, page, view, revision]);
  useEffect(() => {
    const refresh = () => {
      if (!document.hidden) setRevision((n) => n + 1);
    };
    const timer = setInterval(refresh, 15000);
    window.addEventListener("focus", refresh);
    return () => {
      clearInterval(timer);
      window.removeEventListener("focus", refresh);
    };
  }, []);
  function filter(patch: Record<string, string>) {
    if (searchTimer.current) clearTimeout(searchTimer.current);
    const query = new URLSearchParams(window.location.search);
    const nextPatch: Record<string, string> = {
      page: "",
      q: search,
      ...patch,
    };
    if (
      Object.hasOwn(patch, "interview") &&
      patch.interview !== scope &&
      !Object.hasOwn(patch, "version")
    ) {
      nextPatch.version = "";
    }
    const nextScope = Object.hasOwn(nextPatch, "interview")
      ? nextPatch.interview
      : scope;
    if (!nextScope) nextPatch.version = "";
    for (const [key, value] of Object.entries(nextPatch))
      value ? query.set(key, value) : query.delete(key);
    window.history.replaceState(
      null,
      "",
      `/dashboard${query.size ? `?${query}` : ""}`,
    );
  }
  function searchFor(value: string) {
    setSearch(value);
    if (searchTimer.current) clearTimeout(searchTimer.current);
    searchTimer.current = setTimeout(() => filter({ q: value }), 250);
  }
  function clearFilters() {
    setSearch("");
    if (searchTimer.current) clearTimeout(searchTimer.current);
    window.history.replaceState(
      null,
      "",
      `/dashboard${view === "interviews" ? "?view=interviews" : ""}`,
    );
  }
  async function create(example = false) {
    setBusy(true);
    setActionError("");
    try {
      const seed = example ? await api<Plan>("/seed?version=2") : undefined;
      const row = await api<Interview>("/interviews", "POST", seed);
      router.push(`/interviews/${row.id}`);
    } catch (e) {
      setActionError((e as Error).message);
      setBusy(false);
    }
  }
  async function change(row: Interview, action: "duplicate" | "close") {
    setWorking(row.id);
    setActionError("");
    try {
      const response = await api<Interview>(
        `/interviews/${row.id}/${action}`,
        "POST",
      );
      if (action === "duplicate") router.push(`/interviews/${response.id}`);
      else setRevision((n) => n + 1);
    } catch (e) {
      setActionError((e as Error).message);
    } finally {
      setWorking("");
    }
  }
  async function copy(row: Interview) {
    try {
      await navigator.clipboard.writeText(
        `${location.origin}/i/${row.share_token}`,
      );
      setCopied(row.id);
    } catch {
      setActionError(
        "Your browser could not copy the link. Open Configure to copy it manually.",
      );
    }
  }
  const roles = Array.from(
    new Set([
      ...(interviews || []).map((i) => i.draft.role),
      ...(result?.items || []).map((i) => i.role),
      ...(role ? [role] : []),
    ]),
  ).sort();
  const plans = interviews?.filter(
    (row) =>
      `${row.draft.role} ${row.draft.level} ${reference(row.id)}`
        .toLowerCase()
        .includes(q.toLowerCase()) &&
      (!planStatus ||
        (planStatus === "open"
          ? row.is_open
          : planStatus === "closed"
            ? !row.is_open && !!row.share_token
            : !row.share_token)),
  );
  const selected = interviews?.find((i) => i.id === scope);
  const versionNumbers = scope
    ? Array.from(
        new Set([
          ...(selected?.versions?.map((v) => v.number) || []),
          ...(selected?.published_version
            ? Array.from(
                { length: selected.published_version },
                (_, idx) => idx + 1,
              )
            : []),
          ...(result?.items
            .filter((r) => r.interview_id === scope)
            .map((r) => r.plan_number) || []),
          ...(version ? [Number(version)] : []),
        ]),
      )
        .filter((n) => Number.isInteger(n) && n > 0)
        .sort((a, b) => a - b)
    : [];
  const error = actionError || (view === "results" ? resultError : planError);
  const filtered = !!(
    q ||
    role ||
    status ||
    assessment ||
    scope ||
    version ||
    planStatus
  );
  const returnTo = `/dashboard${params.size ? `?${params}` : ""}`;
  const createButton = (
    <div className="actions">
      <button
        className={styles.primary}
        onClick={() => create()}
        disabled={busy}
      >
        <span aria-hidden>＋</span>
        {busy ? "Creating…" : "Create interview"}
      </button>
      <button
        className="button secondary"
        disabled={busy}
        onClick={() => create(true)}
      >
        Use backend example
      </button>
    </div>
  );
  return (
    <WorkspaceShell section={view}>
      <div className={styles.heading}>
        <div>
          <h1>{view === "results" ? "Results" : "Interviews"}</h1>
          <p>
            {view === "results"
              ? "Candidate interviews, newest first."
              : "Manage your plans and candidate links."}
          </p>
        </div>
        {interviews?.length !== 0 && createButton}
      </div>
      {error && (
        <div role="alert" className={styles.error}>
          {error}
          <button
            onClick={() => {
              setActionError("");
              setRevision((n) => n + 1);
            }}
          >
            Try again
          </button>
          <Link href="/signin">Sign in</Link>
        </div>
      )}
      <div className={styles.toolbar}>
        <label className={styles.search}>
          <span className={styles.sr}>
            {view === "results" ? "Search results" : "Search interviews"}
          </span>
          <svg
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth="1.7"
            aria-hidden
          >
            <circle cx="10.5" cy="10.5" r="6.5" />
            <path d="m16 16 4.5 4.5" />
          </svg>
          <input
            type="search"
            placeholder={
              view === "results"
                ? "Search candidates or roles…"
                : "Search interviews…"
            }
            value={search}
            maxLength={120}
            onChange={(e) => searchFor(e.target.value)}
          />
        </label>
        {view === "results" && (
          <label className={styles.filter}>
            <span className={styles.sr}>Filter by role</span>
            <select
              value={role}
              onChange={(e) => filter({ role: e.target.value })}
            >
              <option value="">All roles</option>
              {roles.map((r) => (
                <option key={r}>{r}</option>
              ))}
            </select>
          </label>
        )}
        <label className={styles.filter}>
          <span className={styles.sr}>Filter by status</span>
          <select
            value={view === "results" ? status : planStatus}
            onChange={(e) =>
              filter({
                [view === "results" ? "status" : "planStatus"]: e.target.value,
              })
            }
          >
            <option value="">All statuses</option>
            {view === "results" ? (
              Object.entries(statuses).map(([key, label]) => (
                <option value={key} key={key}>
                  {label}
                </option>
              ))
            ) : (
              <>
                <option value="open">Open</option>
                <option value="closed">Closed</option>
                <option value="draft">Draft</option>
              </>
            )}
          </select>
        </label>
        {view === "results" && (
          <label className={styles.filter}>
            <span className={styles.sr}>Filter by assessment</span>
            <select
              value={assessment}
              onChange={(e) => filter({ assessment: e.target.value })}
            >
              <option value="">All assessments</option>
              {assessmentLabels.map((label) => (
                <option value={label} key={label}>
                  {label === "Prepared" ? "Assessment ready" : label}
                </option>
              ))}
            </select>
          </label>
        )}
        {view === "results" && scope && (
          <label className={styles.filter}>
            <span className={styles.sr}>Filter by interview version</span>
            <select
              value={version}
              onChange={(e) => filter({ version: e.target.value })}
            >
              <option value="">All versions</option>
              {versionNumbers.map((v) => (
                <option value={String(v)} key={v}>
                  Version {v}
                </option>
              ))}
            </select>
          </label>
        )}
        {filtered && (
          <button className={styles.reset} onClick={clearFilters}>
            Clear filters
          </button>
        )}
      </div>
      {scope && view === "results" && (
        <div className={styles.scope}>
          Results for {selected?.draft.role || "selected interview"}
          <button onClick={() => filter({ interview: "", version: "" })}>
            Show all interviews
          </button>
        </div>
      )}
      <section
        className={styles.list}
        aria-label={
          view === "results" ? "Interview results" : "Interview plans"
        }
        aria-busy={view === "results" ? loading : !interviews}
      >
        {(view === "results" ? !result : !interviews) && !error ? (
          <div className={styles.loading} role="status">
            Loading {view}…
          </div>
        ) : view === "results" && result?.items.length ? (
          <>
            <ResultsTable rows={result.items} returnTo={returnTo} />
            <div className={styles.pagination}>
              <span>
                {loading
                  ? "Updating…"
                  : `Showing ${page * 25 + 1}–${page * 25 + result.items.length}`}
              </span>
              <div>
                <button
                  className={styles.secondary}
                  disabled={!page || loading}
                  onClick={() => filter({ page: String(page - 1) })}
                >
                  Previous
                </button>
                <button
                  className={styles.secondary}
                  disabled={!result.has_more || loading}
                  onClick={() => filter({ page: String(page + 1) })}
                >
                  Next
                </button>
              </div>
            </div>
          </>
        ) : view === "interviews" && plans?.length ? (
          <InterviewsTable
            plans={plans}
            copied={copied}
            working={working}
            copy={copy}
            change={change}
          />
        ) : !error && !(view === "results" && loading) ? (
          <div className={styles.empty}>
            <div className={styles.emptyIcon} aria-hidden>
              ▤
            </div>
            <h2>
              {filtered
                ? "No matching results"
                : view === "interviews"
                  ? "Create your first interview"
                  : "No interviews to review yet"}
            </h2>
            <p>
              {filtered
                ? "Try another search or clear your filters."
                : interviews?.length
                  ? "Share a candidate link from Interviews. Completed conversations will appear here."
                  : "Set up an interview, share its link, and review each candidate here."}
            </p>
            {filtered ? (
              <button className={styles.secondary} onClick={clearFilters}>
                Clear filters
              </button>
            ) : interviews?.length ? (
              <Link
                href="/dashboard?view=interviews"
                className={styles.secondary}
              >
                Go to interviews
              </Link>
            ) : (
              createButton
            )}
            {!filtered && (
              <Link className={styles.example} href="/sample">
                Explore an example assessment ↗
              </Link>
            )}
          </div>
        ) : null}
      </section>
    </WorkspaceShell>
  );
}
