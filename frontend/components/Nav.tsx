"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { Brand } from "./Brand";
import styles from "./public.module.css";

export function Nav() {
  const [authenticated, setAuthenticated] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    api<{ id?: string; name?: string; email?: string }>(
      "/auth/me",
      "GET",
      undefined,
      undefined,
      controller.signal,
    )
      .then((account) => {
        if (account && (account.id || account.email || account.name)) {
          setAuthenticated(true);
        }
      })
      .catch(() => {});
    return () => controller.abort();
  }, []);

  return (
    <header className="wrap">
      <div className={styles.topnav}>
        <Brand />
        <nav aria-label="Main navigation">
          <Link className={styles.navLink} href="/#how">
            How it works
          </Link>
          <Link className={styles.navLink} href="/sample">
            Sample report
          </Link>
          <Link className={styles.navLink} href="/architecture">
            Architecture
          </Link>
          <Link className={styles.navLink} href="/privacy">
            Privacy
          </Link>
          {authenticated ? (
            <Link className="button small" href="/dashboard">
              Open workspace
            </Link>
          ) : (
            <>
              <Link className="button quiet small" href="/signin">
                Sign in
              </Link>
              <Link
                className={`button small ${styles.navCreate}`}
                href="/signin"
              >
                Create an interview
              </Link>
            </>
          )}
        </nav>
      </div>
    </header>
  );
}
