"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import styles from "./workspace.module.css";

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
    <header className={styles.header}>
      <div className={styles.headerInner}>
        <Link
          className={styles.brand}
          href="/dashboard"
          aria-label="HireRin workspace"
        >
          <span aria-hidden>R</span>hire<strong>Rin</strong>
        </Link>
        <nav className={styles.tabs} aria-label="Workspace">
          <Link
            href="/dashboard"
            aria-current={active === "results" ? "page" : undefined}
          >
            Results
          </Link>
          <Link
            href="/dashboard?view=interviews"
            aria-current={active === "interviews" ? "page" : undefined}
          >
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
    </header>
  );
}
