"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import styles from "./workspace.module.css";
import { Brand } from "./Brand";

export function WorkspaceHeader({
  section,
}: {
  section?: "results" | "interviews";
}) {
  const pathname = usePathname();
  const active =
    section || (pathname.startsWith("/interviews/") ? "interviews" : "results");
  const [account, setAccount] = useState<{
    name: string;
    email: string;
  } | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    api<{ name: string; email: string }>("/auth/me")
      .then(setAccount)
      .catch(() => {});
  }, []);
  async function logout() {
    try {
      await api("/auth/logout", "POST");
      location.assign("/signin");
    } catch (e) {
      setError((e as Error).message);
    }
  }
  return (
    <aside className={styles.header} aria-label="Recruiter workspace">
      <div className={styles.headerInner}>
        <Brand href="/dashboard" label="HireRin workspace" />
        <nav className={styles.tabs} aria-label="Workspace">
          <Link
            href="/dashboard"
            aria-current={active === "results" ? "page" : undefined}
          >
            <svg viewBox="0 0 24 24" aria-hidden>
              <circle cx="9" cy="8" r="3" />
              <path d="M3 20c0-7 12-7 12 0M17 5a3 3 0 0 1 0 6M18 14c2 1 3 3 3 6" />
            </svg>
            Results
          </Link>
          <Link
            href="/dashboard?view=interviews"
            aria-current={active === "interviews" ? "page" : undefined}
          >
            <svg viewBox="0 0 24 24" aria-hidden>
              <path d="M5 5h14M5 12h14M5 19h9" />
            </svg>
            Interviews
          </Link>
        </nav>
        <details className={styles.account}>
          <summary aria-label="Account menu">
            <span className={styles.accountAvatar} aria-hidden>
              {account?.name.slice(0, 1) || "A"}
            </span>
            <span>Account</span>
            <span aria-hidden>⌄</span>
          </summary>
          <div className={styles.menu}>
            {account && (
              <div className={styles.accountInfo}>
                <strong>{account.name}</strong>
                <small>{account.email}</small>
              </div>
            )}
            <Link href="/sample">Example assessment</Link>
            <Link href="/architecture">How HireRin works</Link>
            <button onClick={logout}>Sign out</button>
            {error && <p role="alert">{error}</p>}
          </div>
        </details>
      </div>
    </aside>
  );
}
