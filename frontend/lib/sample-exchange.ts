import type { Turn } from "./types";

export const SAMPLE_EXCHANGE_TURNS: [Turn, Turn, Turn, Turn, Turn] = [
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
];

export function formatElapsedTimestamp(elapsedMs: number): string {
  const totalSeconds = Math.max(0, Math.floor(elapsedMs / 1000));
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  return `${minutes}:${String(seconds).padStart(2, "0")}`;
}
