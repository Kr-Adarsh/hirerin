"use client";
import { useEffect, useRef, useState } from "react";
import { api, csrfToken } from "@/lib/api";
import type { Plan } from "@/lib/types";

type Preview = {
  plan: Plan;
  revision: number;
  assumptions: string[];
  changes: string[];
};
const groups = {
  scene: {
    label: "Role, level and context",
    keys: ["role", "level", "context"],
  },
  criteria: {
    label: "Criteria and rating descriptions",
    keys: ["competencies"],
  },
  priorities: {
    label: "Weights, critical requirements and rationale",
    keys: [],
  },
  questions: { label: "Required questions and mappings", keys: ["questions"] },
  qualifications: { label: "Qualifications", keys: ["qualifications"] },
  time: { label: "Time cap", keys: ["duration_seconds"] },
  style: {
    label: "Interview style and guidance",
    keys: ["difficulty", "tone", "follow_up_depth", "guidance"],
  },
} as const;
type Group = keyof typeof groups;
const signature = (plan: Plan) => JSON.stringify(plan);

export function AutoConfigure({
  plan,
  onApply,
  validateDraft,
  onValidationError,
}: {
  plan: Plan;
  onApply: (patch: Partial<Plan>) => void;
  validateDraft: () => string | null;
  onValidationError: (error: unknown) => void;
}) {
  const [description, setDescription] = useState("");
  const [job, setJob] = useState("");
  const [fileName, setFileName] = useState("");
  const [instruction, setInstruction] = useState("");
  const [busy, setBusy] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [applying, setApplying] = useState(false);
  const [error, setError] = useState("");
  const [preview, setPreview] = useState<Preview | null>(null);
  const [base, setBase] = useState("");
  const [selected, setSelected] = useState<Group[]>([]);
  const current = useRef(plan);
  const latestPreview = useRef(preview);
  current.current = plan;
  latestPreview.current = preview;
  const sequence = useRef(0);
  const controller = useRef<AbortController | null>(null);
  const upload = useRef<AbortController | null>(null);
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
      sequence.current++;
      controller.current?.abort();
      upload.current?.abort();
    };
  }, []);
  const stale = !!preview && signature(plan) !== base;

  function clear() {
    sequence.current++;
    controller.current?.abort();
    upload.current?.abort();
    setDescription("");
    setJob("");
    setFileName("");
    setInstruction("");
    setPreview(null);
    setBase("");
    setSelected([]);
    setError("");
    setBusy(false);
    setUploading(false);
    setApplying(false);
  }
  async function attach(file: File, input: HTMLInputElement) {
    upload.current?.abort();
    const request = new AbortController();
    upload.current = request;
    setUploading(true);
    setError("");
    try {
      if (file.size > 2 * 1024 * 1024)
        throw new Error(
          "The file exceeds 2 MiB. Paste shorter job text in Recruiter instructions instead.",
        );
      const response = await fetch(
        `/api/setup/jd?filename=${encodeURIComponent(file.name)}`,
        {
          method: "POST",
          credentials: "same-origin",
          body: file,
          signal: request.signal,
          headers: {
            "Content-Type": "application/octet-stream",
            "X-CSRF-Token": csrfToken(),
          },
        },
      );
      const data = await response.json();
      if (!response.ok)
        throw new Error(
          typeof data.detail === "string"
            ? data.detail
            : "This file could not be read. Paste its text in Recruiter instructions instead.",
        );
      if (!alive.current || upload.current !== request) return;
      setJob(typeof data.text === "string" ? data.text : "");
      setFileName(file.name);
    } catch (e) {
      if (
        alive.current &&
        upload.current === request &&
        !request.signal.aborted
      )
        setError((e as Error).message);
    } finally {
      input.value = "";
      if (alive.current && upload.current === request) setUploading(false);
    }
  }
  async function generate(refine = false) {
    const issue = validateDraft();
    if (issue) {
      setError(issue);
      return;
    }
    controller.current?.abort();
    const request = new AbortController();
    controller.current = request;
    const id = ++sequence.current;
    const snapshot = structuredClone(current.current);
    const captured = signature(snapshot);
    const source = refine && preview && !stale ? preview.plan : snapshot;
    const priorPreview = latestPreview.current;
    setBusy(true);
    setError("");
    try {
      const result = await api<
        Preview | (Partial<Plan> & { assumptions: string[] })
      >(
        "/setup/suggest",
        "POST",
        {
          description: refine ? instruction : description,
          job_description: refine ? "" : job,
          current: source,
          refine,
          revision: id,
        },
        undefined,
        request.signal,
      );
      if (!alive.current || sequence.current !== id) return;
      if (
        signature(current.current) !== captured ||
        latestPreview.current !== priorPreview
      )
        throw new Error(
          "The draft or preview changed during generation. Your edits were kept; try again from the current plan.",
        );
      let next: Preview;
      if ("plan" in result) next = result as Preview;
      else {
        const { assumptions, ...fields } = result;
        next = {
          plan: { ...snapshot, ...fields },
          revision: id,
          assumptions,
          changes: [],
        };
      }
      if (next.revision !== id)
        throw new Error(
          "This suggestion is stale. Generate again from the current plan.",
        );
      setPreview(next);
      setBase(captured);
      setSelected([]);
      setInstruction("");
    } catch (e) {
      if (alive.current && sequence.current === id && !request.signal.aborted) {
        if (signature(current.current) === captured) onValidationError(e);
        setError((e as Error).message);
      }
    } finally {
      if (alive.current && sequence.current === id) setBusy(false);
    }
  }
  async function apply() {
    if (!preview || stale || !selected.length) return;
    const candidate = structuredClone(plan);
    const expected = signature(plan);
    const expectedPreview = preview;
    for (const group of selected) {
      if (group === "criteria" || group === "priorities") continue;
      for (const key of groups[group].keys)
        Object.assign(candidate, { [key]: preview.plan[key] });
    }
    if (selected.includes("criteria")) {
      candidate.competencies = preview.plan.competencies.map((c) => {
        const old = plan.competencies.find((p) => p.id === c.id);
        return {
          ...c,
          weight: old?.weight ?? 1,
          critical: old?.critical ?? false,
          rationale: old?.rationale ?? c.rationale,
        };
      });
    }
    if (selected.includes("priorities")) {
      candidate.competencies = candidate.competencies.map((c) => {
        const proposed = preview.plan.competencies.find((p) => p.id === c.id);
        return proposed
          ? {
              ...c,
              weight: proposed.weight,
              critical: proposed.critical,
              rationale: proposed.rationale,
            }
          : c;
      });
    }
    setApplying(true);
    setError("");
    const request = new AbortController();
    controller.current = request;
    try {
      const validated = await api<Plan>(
        "/setup/validate",
        "POST",
        candidate,
        undefined,
        request.signal,
      );
      if (
        !alive.current ||
        request.signal.aborted ||
        controller.current !== request
      )
        return;
      if (
        signature(current.current) !== expected ||
        latestPreview.current !== expectedPreview
      )
        throw new Error(
          "The draft changed while validating. Your edits and preview were kept.",
        );
      onApply(validated);
      setPreview(null);
      setBase("");
      setSelected([]);
    } catch (e) {
      if (alive.current && !request.signal.aborted) {
        setError((e as Error).message);
      }
    } finally {
      if (alive.current && controller.current === request) setApplying(false);
    }
  }
  return (
    <details className="panel advanced">
      <summary>
        Auto Configure{" "}
        <span className="subtle">
          Review a proposal before changing your draft
        </span>
      </summary>
      <div className="advanced-body">
        <label>
          Recruiter instructions
          <textarea
            rows={3}
            maxLength={6000}
            value={description}
            disabled={busy}
            onChange={(e) => setDescription(e.target.value)}
            placeholder="Describe the work, level, time and priorities, or paste plain job description text. Your instructions take priority over an attached JD."
          />
        </label>
        <label>
          Attach JD (optional){" "}
          <span className="subtle">
            PDF, DOCX or TXT · text only · up to 2 MiB
          </span>
          <input
            type="file"
            accept=".pdf,.docx,.txt"
            disabled={busy || uploading}
            onChange={(e) => {
              const file = e.currentTarget.files?.[0];
              if (file) void attach(file, e.currentTarget);
            }}
          />
        </label>
        {uploading && <p role="status">Reading document…</p>}
        {fileName && (
          <p>
            {fileName}{" "}
            <button
              type="button"
              className="text-button"
              onClick={() => {
                upload.current?.abort();
                setFileName("");
                setJob("");
                setError("");
              }}
            >
              Remove JD
            </button>
          </p>
        )}
        <p className="subtle">
          Raw files are processed transiently. AI requests include your
          instructions, plan and relevant job text; provider retention policies
          apply. Temporary suggestions may expire. Only applied fields are saved
          with Save draft.
        </p>
        <div className="actions">
          <button
            type="button"
            className="button secondary small"
            disabled={
              busy ||
              uploading ||
              applying ||
              (description + job).trim().length < 10
            }
            onClick={() => generate()}
          >
            {busy ? "Preparing suggestion…" : "Suggest a plan"}
          </button>
          <button type="button" className="text-button" onClick={clear}>
            Discard temporary context
          </button>
        </div>
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        {preview &&
          (() => {
            const competencyNames = new Map<string, string>();
            for (const c of plan.competencies)
              competencyNames.set(c.id, c.name);
            for (const c of preview.plan.competencies)
              competencyNames.set(c.id, c.name);
            return (
              <section className="suggestion-review" aria-label="Plan preview">
                <h3>Review the proposed changes</h3>
                {stale && (
                  <p className="notice">
                    Your draft changed. Apply is disabled; refinement will use
                    your current edited draft.
                  </p>
                )}
                <h4>Role, level, context and time cap</h4>
                <p>
                  <strong>{preview.plan.role}</strong> · {preview.plan.level} ·{" "}
                  Time cap: {preview.plan.duration_seconds / 60} minutes
                </p>
                <p>{preview.plan.context || "No context provided."}</p>
                <h4>Criteria and rating descriptions</h4>
                <p className="subtle">
                  Criteria define what is assessed and the rating descriptions
                  for each competency. Priorities below define score
                  contribution and human-review requirements.
                </p>
                {preview.plan.competencies.map((c) => (
                  <details className="competency-editor" key={c.id}>
                    <summary>{c.name}</summary>
                    <p>{c.expectation}</p>
                    <dl>
                      {(preview.plan.rubric_version === 2
                        ? ([
                            "below",
                            "limited",
                            "partial",
                            "meets",
                            "exceeds",
                          ] as const)
                        : (["below", "meets", "exceeds"] as const)
                      ).map((key) => (
                        <div key={key}>
                          <dt>{key}</dt>
                          <dd>{c[key] ?? ""}</dd>
                        </div>
                      ))}
                    </dl>
                  </details>
                ))}
                <h4>Weights, critical requirements and rationale</h4>
                <p className="subtle">
                  Priorities control each criterion&apos;s weight (score
                  contribution), whether a below-meets or unassessed result
                  needs human review (critical), and its rationale.
                </p>
                {preview.plan.competencies.length ? (
                  <details className="competency-editor" open>
                    <summary>
                      Proposed priorities ({preview.plan.competencies.length})
                    </summary>
                    <dl>
                      {preview.plan.competencies.map((c) => (
                        <div key={c.id}>
                          <dt>
                            {c.name} · Weight {c.weight} ·{" "}
                            {c.critical
                              ? "Critical (review if below meets or unassessed)"
                              : "Not critical"}
                          </dt>
                          <dd>{c.rationale || "No rationale provided."}</dd>
                        </div>
                      ))}
                    </dl>
                  </details>
                ) : (
                  <p className="subtle">No priorities proposed.</p>
                )}
                <h4>Required questions and mappings</h4>
                {preview.plan.questions.length ? (
                  preview.plan.questions.map((q) => {
                    const mappedNames = (q.competency_ids ?? []).map(
                      (id) => competencyNames.get(id) ?? id,
                    );
                    return (
                      <p key={q.id}>
                        {q.text} · {q.expected_seconds}s
                        {q.verbatim ? " · Verbatim" : ""}
                        <br />
                        <span className="subtle">
                          Mapped criteria:{" "}
                          {mappedNames.length ? mappedNames.join(", ") : "None"}
                        </span>
                      </p>
                    );
                  })
                ) : (
                  <p className="subtle">No required questions proposed.</p>
                )}
                {!preview.plan.questions.length && !!plan.questions.length && (
                  <p className="notice">
                    Your current draft has {plan.questions.length} required{" "}
                    {plan.questions.length === 1 ? "question" : "questions"}.
                    Applying &ldquo;{groups.questions.label}&rdquo; will clear
                    them.
                  </p>
                )}
                <h4>Qualifications</h4>
                {preview.plan.qualifications.length ? (
                  <ul>
                    {preview.plan.qualifications.map((item, i) => (
                      <li key={i}>{item}</li>
                    ))}
                  </ul>
                ) : (
                  <p className="subtle">No qualifications proposed.</p>
                )}
                {!preview.plan.qualifications.length &&
                  !!plan.qualifications.length && (
                    <p className="notice">
                      Your current draft has {plan.qualifications.length}{" "}
                      {plan.qualifications.length === 1
                        ? "qualification"
                        : "qualifications"}
                      . Applying &ldquo;{groups.qualifications.label}&rdquo;
                      will clear them.
                    </p>
                  )}
                <h4>Interview style and guidance</h4>
                <dl>
                  <div>
                    <dt>Difficulty</dt>
                    <dd>{preview.plan.difficulty || "None"}</dd>
                  </div>
                  <div>
                    <dt>Tone</dt>
                    <dd>{preview.plan.tone || "None"}</dd>
                  </div>
                  <div>
                    <dt>Follow-up depth</dt>
                    <dd>{preview.plan.follow_up_depth}</dd>
                  </div>
                  <div>
                    <dt>Guidance</dt>
                    <dd>{preview.plan.guidance || "None"}</dd>
                  </div>
                </dl>
                {!!preview.changes.length && (
                  <p>Changed: {preview.changes.join(", ")}</p>
                )}
                {!!preview.assumptions.length && (
                  <ul>
                    {preview.assumptions.map((text, i) => (
                      <li key={i}>{text}</li>
                    ))}
                  </ul>
                )}
                <fieldset>
                  <legend>Choose changes to apply</legend>
                  <p className="subtle">
                    Your current manual weights, questions and qualifications
                    stay unchanged unless you check their group below.
                  </p>
                  {(Object.keys(groups) as Group[]).map((group) => (
                    <label className="check" key={group}>
                      <input
                        type="checkbox"
                        checked={selected.includes(group)}
                        onChange={(e) =>
                          setSelected((s) =>
                            e.target.checked
                              ? [...s, group]
                              : s.filter((g) => g !== group),
                          )
                        }
                      />
                      {groups[group].label}
                    </label>
                  ))}
                </fieldset>
                <button
                  type="button"
                  className="button secondary small"
                  disabled={busy || applying || stale || !selected.length}
                  onClick={apply}
                >
                  {applying ? "Validating changes…" : "Apply selected changes"}
                </button>
              </section>
            );
          })()}
        <label>
          Refine plan
          <textarea
            rows={2}
            maxLength={6000}
            value={instruction}
            disabled={busy}
            onChange={(e) => setInstruction(e.target.value)}
            placeholder="Keep the five-minute cap and first question. Replace theory with a practical debugging scenario."
          />
        </label>
        <button
          type="button"
          className="button secondary small"
          disabled={
            busy || uploading || applying || instruction.trim().length < 3
          }
          onClick={() => generate(true)}
        >
          Refine plan
        </button>
      </div>
    </details>
  );
}
