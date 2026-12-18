"use client";
import { useState } from "react";
import { api } from "@/lib/api";
import type { Plan } from "@/lib/types";

type Suggestion = Pick<
  Plan,
  | "role"
  | "level"
  | "context"
  | "duration_seconds"
  | "competencies"
  | "difficulty"
  | "tone"
  | "follow_up_depth"
  | "guidance"
> & { assumptions: string[] };
const groups = {
  scene: {
    label: "Role, level and context",
    keys: ["role", "level", "context"],
  },
  bar: { label: "Competencies and scoring anchors", keys: ["competencies"] },
  time: { label: "Time cap", keys: ["duration_seconds"] },
  style: {
    label: "Interview style and guidance",
    keys: ["difficulty", "tone", "follow_up_depth", "guidance"],
  },
} as const;
type Group = keyof typeof groups;

export function AutoConfigure({
  plan,
  onApply,
}: {
  plan: Plan;
  onApply: (patch: Partial<Plan>) => void;
}) {
  const [description, setDescription] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [suggestion, setSuggestion] = useState<Suggestion | null>(null);
  const [base, setBase] = useState<Plan | null>(null);
  const [selected, setSelected] = useState<Group[]>([]);
  async function generate() {
    setBusy(true);
    setError("");
    setSuggestion(null);
    setSelected([]);
    const snapshot = structuredClone(plan);
    try {
      const result = await api<Suggestion>("/setup/suggest", "POST", {
        description,
        current: snapshot,
      });
      setBase(snapshot);
      setSuggestion(result);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  const changed = (group: Group) =>
    base &&
    groups[group].keys.some(
      (key) => JSON.stringify(plan[key]) !== JSON.stringify(base[key]),
    );
  function apply() {
    if (!suggestion) return;
    const patch: Record<string, unknown> = {};
    for (const group of selected) {
      if (changed(group)) continue;
      for (const key of groups[group].keys) patch[key] = suggestion[key];
    }
    onApply(patch as Partial<Plan>);
    setSuggestion(null);
  }
  return (
    <details className="panel advanced">
      <summary>
        Auto Configure{" "}
        <span className="subtle">
          Describe the role, then review a suggestion
        </span>
      </summary>
      <div className="advanced-body">
        <label>
          What should this interview establish?
          <textarea
            rows={3}
            maxLength={6000}
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            placeholder="Describe the work, level and what a strong answer would demonstrate."
          />
        </label>
        <p className="subtle">
          Select which suggestions to use. Required questions, qualifications
          and published versions stay under your control.
        </p>
        <button
          type="button"
          className="button secondary small"
          disabled={busy || description.trim().length < 10}
          onClick={generate}
        >
          {busy ? "Preparing suggestion…" : "Suggest a plan"}
        </button>
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        {suggestion && (
          <div className="suggestion-review">
            <h3>Review the proposed changes</h3>
            <p>
              <strong>{suggestion.role}</strong> · {suggestion.level} ·{" "}
              {suggestion.duration_seconds / 60} minutes
            </p>
            <p>{suggestion.context}</p>
            {suggestion.competencies.map((c) => (
              <details key={c.id} className="competency-editor">
                <summary>{c.name}</summary>
                <p>{c.expectation}</p>
                <dl>
                  <dt>Below</dt>
                  <dd>{c.below}</dd>
                  <dt>Meets</dt>
                  <dd>{c.meets}</dd>
                  <dt>Exceeds</dt>
                  <dd>{c.exceeds}</dd>
                </dl>
              </details>
            ))}
            <p>
              <strong>Style:</strong> {suggestion.tone}. {suggestion.difficulty}
              . Follow-up depth: {suggestion.follow_up_depth}.
            </p>
            {suggestion.guidance && <p>{suggestion.guidance}</p>}
            <h4>Assumptions to check</h4>
            {suggestion.assumptions.length ? (
              <ul>
                {suggestion.assumptions.map((a, i) => (
                  <li key={i}>{a}</li>
                ))}
              </ul>
            ) : (
              <p>
                No assumptions reported. Review every field before publishing.
              </p>
            )}
            {(Object.keys(groups) as Group[]).map((group) => (
              <label className="check" key={group}>
                <input
                  type="checkbox"
                  checked={selected.includes(group) && !changed(group)}
                  disabled={!!changed(group)}
                  onChange={(e) =>
                    setSelected((s) =>
                      e.target.checked
                        ? [...s, group]
                        : s.filter((x) => x !== group),
                    )
                  }
                />
                {groups[group].label}
                {changed(group) && (
                  <small> — kept your edits made while generating</small>
                )}
              </label>
            ))}
            <div className="actions">
              <button
                type="button"
                className="button secondary small"
                disabled={!selected.some((g) => !changed(g))}
                onClick={apply}
              >
                Apply selected to draft
              </button>
              <button
                type="button"
                className="text-button"
                onClick={() => setSuggestion(null)}
              >
                Discard suggestion
              </button>
            </div>
            <p className="subtle">
              Review the editable fields below, then save. Nothing is published
              automatically.
            </p>
          </div>
        )}
      </div>
    </details>
  );
}
