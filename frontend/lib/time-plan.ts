import type { Plan } from "./types";

// Shared planning rule with backend.models.conversation_reserve_seconds.
// This is headroom within the cap, not a timer that cuts candidates off.
export function timePlan(plan: Pick<Plan, "duration_seconds" | "questions">) {
  const cap = plan.duration_seconds;
  const required = plan.questions.reduce(
    (sum, q) => sum + q.expected_seconds,
    0,
  );
  const reserve = Math.min(120, Math.floor(cap / 5));
  const valid = Number.isFinite(cap) && cap > 0 && Number.isFinite(required);
  return {
    required,
    reserve,
    flexible: Math.max(0, cap - required - reserve),
    valid,
    tight: valid && required <= cap && required + reserve > cap,
  };
}
