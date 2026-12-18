"use client";
import { useEffect, useState } from "react";
import Link from "next/link";
import { Nav } from "@/components/Nav";
import { api } from "@/lib/api";

export default function SignIn() {
  const [health, setHealth] = useState<{
    google_configured: boolean;
    local_development_login: boolean;
  } | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    api<typeof health>("/health")
      .then(setHealth)
      .catch((e) => setError(e.message));
  }, []);
  return (
    <>
      <Nav />
      <main id="main" className="auth-card panel">
        <div className="eyebrow">YOUR RECRUITING WORKSPACE</div>
        <h1>Welcome to hirerin.</h1>
        <p>
          Sign in and create your first interview. Your plans, candidate
          interviews and reports stay private to your account.
        </p>
        {error && (
          <p role="alert" className="error">
            {error}
          </p>
        )}
        {health?.google_configured ? (
          <a className="button full" href="/api/auth/google">
            <span className="google-g" aria-hidden>
              G
            </span>{" "}
            Continue with Google
          </a>
        ) : (
          <p className="notice">
            Google sign-in is being configured. You can explore the public
            sample assessment now.
          </p>
        )}
        {health?.local_development_login && (
          <button
            className="button secondary full"
            onClick={async () => {
              try {
                await api("/auth/development", "POST");
                location.assign("/dashboard");
              } catch (e) {
                setError((e as Error).message);
              }
            }}
          >
            Local development sign-in
          </button>
        )}
        <small>No invitations, approvals or extra onboarding.</small>
        <div className="divider" />
        <Link className="text-link" href="/sample">
          Explore a sample assessment →
        </Link>
      </main>
    </>
  );
}
