"use client";
import { use, useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { Nav } from "@/components/Nav";
import { AssessmentView } from "@/components/AssessmentView";
import { api } from "@/lib/api";
import type { Attempt } from "@/lib/types";

export default function AttemptPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = use(params);
  const [attempt, setAttempt] = useState<Attempt | null>(null);
  const [error, setError] = useState("");
  const load = useCallback(() => {
    api<Attempt>(`/attempts/${id}`)
      .then(setAttempt)
      .catch((e) => setError(e.message));
  }, [id]);
  useEffect(() => {
    load();
    const timer = setInterval(load, 5000);
    return () => clearInterval(timer);
  }, [load]);
  return (
    <>
      <Nav recruiter />
      <main id="main" className="wrap workspace">
        <Link className="back" href="/dashboard">
          ← Your workspace
        </Link>
        {error && (
          <p role="alert" className="error">
            {error}
          </p>
        )}
        {attempt ? (
          <AssessmentView attempt={attempt} reload={load} />
        ) : (
          !error && <div className="panel skeleton" />
        )}
      </main>
    </>
  );
}
