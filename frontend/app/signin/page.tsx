"use client";
import { useEffect, useState } from "react";
import Link from "next/link";
import { Brand } from "@/components/Brand";
import { api } from "@/lib/api";
import styles from "@/components/public.module.css";

export default function SignIn() {
  const [health, setHealth] = useState<{
    google_configured: boolean;
    local_development_login: boolean;
  } | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    api("/auth/me")
      .then(() => location.replace("/dashboard"))
      .catch(() => {});
    api<typeof health>("/health")
      .then(setHealth)
      .catch((e) => setError(e.message));
  }, []);
  async function developmentLogin() {
    setBusy(true);
    setError("");
    try {
      await api("/auth/development", "POST");
      location.assign("/dashboard");
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  }
  return (
    <div className={styles.authPage}>
      <header className="wrap">
        <div className={styles.authHeader}>
          <Brand />
          <Link href="/sample">Open the sample report</Link>
        </div>
      </header>
      <main id="main" className={`wrap ${styles.authMain}`}>
        <section aria-labelledby="sign-in-title">
          <h1 id="sign-in-title" className="d2">
            Sign in
          </h1>
          <p className={styles.authIntro}>
            For recruiters and reviewers. Candidates never need an account.
          </p>
          <div className={styles.authActions}>
            {error && (
              <p role="alert" className="error">
                {error}
              </p>
            )}
            {!health && !error && (
              <p role="status" className="subtle">
                Checking sign-in options…
              </p>
            )}
            {health?.google_configured && (
              <a className="button full" href="/api/auth/google">
                <span className={styles.google} aria-hidden="true">
                  G
                </span>
                Continue with Google
              </a>
            )}
            {health && !health.google_configured && (
              <p className="notice">
                Google sign-in is being configured. You can explore the public
                sample assessment now.
              </p>
            )}
            {health?.local_development_login && (
              <button
                className="button secondary full"
                disabled={busy}
                onClick={developmentLogin}
              >
                {busy ? "Signing in…" : "Local development sign-in"}
              </button>
            )}
          </div>
          <small>
            Your plans, candidate interviews and reports stay private to your
            account.
          </small>
          <hr />
          <p className="subtle">
            Just looking? <Link href="/sample">Open the sample report</Link> to
            explore the evidence. It contains synthetic data.
          </p>
        </section>
        <aside className={`panel ${styles.authAside}`} aria-label="Why hireRin">
          <h2>Every judgement links back to the candidate’s own words.</h2>
          <blockquote>
            “Right, that check alone isn’t enough.{" "}
            <span className="hl">
              I’d enforce a unique order key in the database.
            </span>
            ”
          </blockquote>
          <p>Synthetic example from the sample report</p>
        </aside>
      </main>
    </div>
  );
}
