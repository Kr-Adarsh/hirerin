import Link from "next/link";
import { Nav } from "@/components/Nav";
import { AssessmentView } from "@/components/AssessmentView";
import type { Attempt } from "@/lib/types";

const sample: Attempt = {
  id: "synthetic-example",
  status: "completed",
  plan_version_id: "example-v1",
  plan_number: 1,
  created_at: "2026-12-18T09:00:00Z",
  expires_at: "2027-01-17T09:00:00Z",
  finish_reason: "candidate_end",
  reviewer_decision: null,
  diagnostics: [],
  plan: {
    role: "Backend Engineer",
    level: "Mid-level",
    context: "Reliable checkout services",
    duration_seconds: 360,
    language: "en",
    qualifications: [],
    questions: [],
    difficulty: "Mid-level",
    tone: "Calm and direct",
    follow_up_depth: 3,
    guidance: "",
    competencies: [
      {
        id: "reliable-writes",
        name: "Reliable writes and retries",
        expectation:
          "Concurrency safety, provider idempotency and reconciliation.",
        below: "Relies on a check before writing without handling races.",
        meets:
          "Uses a durable unique key or atomic write and provider idempotency.",
        exceeds:
          "Also explains uncertain external outcomes, reconciliation and trade-offs.",
        weight: 1,
      },
    ],
  },
  turns: [
    {
      id: "q1",
      speaker: "interviewer",
      text: "A checkout request times out. How would you prevent a retry from charging the customer twice?",
      heard_text:
        "A checkout request times out. How would you prevent a retry from charging the customer twice?",
      elapsed_ms: 1000,
      delivery: "delivered",
      metadata: {},
    },
    {
      id: "a1",
      speaker: "candidate",
      text: "I'd check whether the order exists before charging.",
      heard_text: "",
      elapsed_ms: 12000,
      delivery: "committed",
      metadata: {},
    },
    {
      id: "q2",
      speaker: "interviewer",
      text: "Suppose two requests both finish that check before either writes. What happens?",
      heard_text:
        "Suppose two requests both finish that check before either writes. What happens?",
      elapsed_ms: 21000,
      delivery: "delivered",
      metadata: {},
    },
    {
      id: "a2",
      speaker: "candidate",
      text: "Right, that check alone isn't enough. I'd enforce a unique order key in the database.",
      heard_text: "",
      elapsed_ms: 35000,
      delivery: "committed",
      metadata: {},
    },
    {
      id: "q3",
      speaker: "interviewer",
      text: "The provider charged the card, but your server crashed before saving the result. What would you do on retry?",
      heard_text:
        "The provider charged the card, but your server crashed before saving the result. What would you do on retry?",
      elapsed_ms: 47000,
      delivery: "delivered",
      metadata: {},
    },
  ],
  report: {
    summary:
      "The candidate corrected an unsafe check-before-write approach. The database guarantee improved; external payment recovery remains untested.",
    strengths: [
      "Recognised the concurrency flaw after a follow-up and proposed database-enforced uniqueness.",
    ],
    gaps: [
      "No candidate evidence yet establishes provider-side idempotency or recovery after an uncertain charge.",
    ],
    qualifications: [],
    needs_review: [
      "The interview ended before the external-provider follow-up was answered.",
    ],
    assessments: [
      {
        competency_id: "reliable-writes",
        rating: "insufficient_evidence",
        coverage: "partial",
        summary:
          "Credit the correction: a database uniqueness constraint addresses the local race. It does not establish a guarantee about an external payment provider. There is insufficient evidence for the complete competency.",
        evidence: [
          {
            turn_id: "a1",
            quote: "I'd check whether the order exists before charging.",
            supports:
              "The initial proposal leaves a race between the check and the write.",
            kind: "conflicting",
          },
          {
            turn_id: "a2",
            quote: "I'd enforce a unique order key in the database.",
            supports:
              "The corrected answer proposes enforcing uniqueness in the database.",
            kind: "supporting",
          },
        ],
        next_question:
          "How would you safely retry after the payment provider charged the card but your server lost the result?",
      },
    ],
  },
};
export default function Sample() {
  return (
    <>
      <Nav />
      <main id="main" className="wrap workspace">
        <Link href="/" className="back">
          ← Back to HireRin
        </Link>
        <AssessmentView attempt={sample} sample />
      </main>
    </>
  );
}
