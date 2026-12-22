"use client";
import { useEffect, useRef, useState } from "react";
import { api, csrfToken } from "@/lib/api";
import type { Competency, Plan } from "@/lib/types";

type Preview = {
  plan: Plan;
  revision: number;
  assumptions: string[];
  changes: string[];
  refinement?: boolean;
};

type UndoSnapshot = {
  previous: Plan;
  appliedSignature: string;
};

const DEFAULT_DIFFICULTY = "Match the stated level";
const DEFAULT_TONE = "Calm, direct and attentive";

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

function isBlankDraft(plan: Plan): boolean {
  const role = plan.role.trim();
  return (
    (role === "" || role === "Untitled interview") &&
    plan.level === "Junior" &&
    plan.duration_seconds === 300 &&
    plan.language === "en" &&
    plan.follow_up_depth === 3 &&
    plan.difficulty === DEFAULT_DIFFICULTY &&
    plan.tone === DEFAULT_TONE &&
    plan.competencies.length === 0 &&
    plan.questions.length === 0 &&
    plan.qualifications.length === 0 &&
    plan.context.trim() === "" &&
    plan.guidance.trim() === ""
  );
}

const stripPriority = (c: Competency) => ({
  id: c.id,
  name: c.name,
  expectation: c.expectation,
  below: c.below,
  limited: c.limited ?? "",
  partial: c.partial ?? "",
  meets: c.meets,
  exceeds: c.exceeds,
});

const pickPriority = (c: Competency) => ({
  id: c.id,
  weight: c.weight,
  critical: Boolean(c.critical),
  rationale: c.rationale ?? "",
});

function groupChanged(group: Group, current: Plan, proposed: Plan): boolean {
  if (group === "criteria") {
    return (
      JSON.stringify(current.competencies.map(stripPriority)) !==
      JSON.stringify(proposed.competencies.map(stripPriority))
    );
  }
  if (group === "priorities") {
    return (
      JSON.stringify(current.competencies.map(pickPriority)) !==
      JSON.stringify(proposed.competencies.map(pickPriority))
    );
  }
  return groups[group].keys.some(
    (key) => JSON.stringify(current[key]) !== JSON.stringify(proposed[key]),
  );
}

function groupSummary(group: Group, proposed: Plan): string {
  switch (group) {
    case "scene":
      return `${proposed.role} · ${proposed.level}`;
    case "criteria":
      return `${proposed.competencies.length} ${proposed.competencies.length === 1 ? "criterion" : "criteria"}`;
    case "priorities":
      return `${proposed.competencies.length} ${proposed.competencies.length === 1 ? "weight" : "weights"}`;
    case "questions":
      return `${proposed.questions.length} ${proposed.questions.length === 1 ? "item" : "items"}`;
    case "qualifications":
      return `${proposed.qualifications.length} ${proposed.qualifications.length === 1 ? "item" : "items"}`;
    case "time":
      return `${Number((proposed.duration_seconds / 60).toFixed(2))} min (${proposed.duration_seconds}s)`;
    case "style":
      return `Depth ${proposed.follow_up_depth}${proposed.guidance ? " · guidance" : ""}`;
  }
}

function refinementDetails(group: Group, current: Plan, proposed: Plan) {
  const changes: { label: string; before: string; after: string }[] = [];
  const labels: Record<string, string> = {
    role: "Role",
    level: "Level",
    context: "Job context",
    duration_seconds: "Time cap (seconds)",
    difficulty: "Difficulty",
    tone: "Tone",
    follow_up_depth: "Follow-up depth",
    guidance: "Guidance",
    name: "Name",
    expectation: "Expectation",
    below: "Below",
    limited: "Limited",
    partial: "Partial",
    meets: "Meets",
    exceeds: "Exceeds",
    weight: "Weight",
    critical: "Critical requirement",
    rationale: "Rationale",
    text: "Question",
    expected_seconds: "Estimated seconds",
    verbatim: "Ask verbatim",
    competency_ids: "Mapped criteria",
  };
  const names = new Map(
    [...current.competencies, ...proposed.competencies].map((c) => [
      c.id,
      c.name,
    ]),
  );
  function show(value: unknown, key: string): string {
    if (Array.isArray(value))
      return (
        value
          .map((v) =>
            key === "competency_ids"
              ? names.get(String(v)) || String(v)
              : String(v),
          )
          .join(", ") || "None"
      );
    if (typeof value === "boolean") return value ? "Yes" : "No";
    return value === undefined || value === null || value === ""
      ? "Not set"
      : String(value);
  }
  function compare(
    label: string,
    key: string,
    before: unknown,
    after: unknown,
  ) {
    if (show(before, key) !== show(after, key))
      changes.push({
        label,
        before: show(before, key),
        after: show(after, key),
      });
  }
  if (group === "questions" || group === "criteria" || group === "priorities") {
    const before =
      group === "questions" ? current.questions : current.competencies;
    const after =
      group === "questions" ? proposed.questions : proposed.competencies;
    const keys =
      group === "questions"
        ? ["text", "expected_seconds", "verbatim", "competency_ids"]
        : group === "priorities"
          ? ["weight", "critical", "rationale"]
          : [
              "name",
              "expectation",
              "below",
              "limited",
              "partial",
              "meets",
              "exceeds",
            ];
    for (const id of new Set([...before, ...after].map((item) => item.id))) {
      const old = before.find((item) => item.id === id);
      const next = after.find((item) => item.id === id);
      const title =
        group === "questions"
          ? `Question ${
              Math.max(
                before.findIndex((item) => item.id === id),
                after.findIndex((item) => item.id === id),
              ) + 1
            }`
          : names.get(id) || "Criterion";
      if (!next) {
        changes.push({
          label: title,
          before:
            group === "questions"
              ? (old as Plan["questions"][number]).text
              : title,
          after: "Removed",
        });
        continue;
      }
      for (const key of keys)
        compare(
          `${title} · ${labels[key]}`,
          key,
          old && (old as unknown as Record<string, unknown>)[key],
          (next as unknown as Record<string, unknown>)[key],
        );
    }
  } else {
    for (const key of groups[group].keys)
      compare(
        labels[key] || groups[group].label,
        key,
        current[key],
        proposed[key],
      );
  }
  return changes;
}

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
  const [busy, setBusy] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [applying, setApplying] = useState(false);
  const [activeAction, setActiveAction] = useState<
    "generate" | "refine" | null
  >(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [preview, setPreview] = useState<Preview | null>(null);
  const [base, setBase] = useState("");
  const [selected, setSelected] = useState<Group[]>([]);
  const [undo, setUndo] = useState<UndoSnapshot | null>(null);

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

  const isBlank = isBlankDraft(plan);
  const stale = !!preview && signature(plan) !== base;
  const undoEdited = !!undo && signature(plan) !== undo.appliedSignature;

  function clear() {
    sequence.current++;
    controller.current?.abort();
    controller.current = null;
    upload.current?.abort();
    upload.current = null;
    setDescription("");
    setJob("");
    setFileName("");
    setPreview(null);
    setBase("");
    setSelected([]);
    setUndo(null);
    setError("");
    setNotice("");
    setBusy(false);
    setUploading(false);
    setApplying(false);
    setActiveAction(null);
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
      if (
        !alive.current ||
        upload.current !== request ||
        request.signal.aborted
      )
        return;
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
    const snapshot = structuredClone(current.current);
    const blank = isBlankDraft(snapshot);
    if (refine && blank) return;
    if (!blank) {
      const issue = validateDraft();
      if (issue) {
        setError(issue);
        return;
      }
    }

    controller.current?.abort();
    const request = new AbortController();
    controller.current = request;
    const id = ++sequence.current;
    const captured = signature(snapshot);
    const priorPreview = latestPreview.current;
    const requestCurrent =
      blank && !snapshot.role.trim()
        ? { ...snapshot, role: "Untitled interview" }
        : snapshot;
    const source =
      refine && priorPreview && !stale ? priorPreview.plan : requestCurrent;

    setBusy(true);
    setActiveAction(refine ? "refine" : "generate");
    setError("");
    setNotice("");
    try {
      const result = await api<
        Preview | (Partial<Plan> & { assumptions: string[] })
      >(
        "/setup/suggest",
        "POST",
        {
          description,
          job_description: refine ? "" : job,
          current: source,
          refine,
          revision: id,
        },
        undefined,
        request.signal,
      );
      if (
        !alive.current ||
        sequence.current !== id ||
        request.signal.aborted ||
        controller.current !== request
      )
        return;
      if (
        signature(current.current) !== captured ||
        latestPreview.current !== priorPreview
      )
        throw new Error(
          "The draft or preview changed during generation. Your edits were kept; try again from the current plan.",
        );

      let next: Preview;
      if ("plan" in result) {
        next = result as Preview;
      } else {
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
      next = { ...next, refinement: refine };

      if (blank && !refine) {
        setApplying(true);
        const validated = await api<Plan>(
          "/setup/validate",
          "POST",
          next.plan,
          undefined,
          request.signal,
        );
        if (
          !alive.current ||
          sequence.current !== id ||
          request.signal.aborted ||
          controller.current !== request
        )
          return;
        if (
          signature(current.current) !== captured ||
          latestPreview.current !== priorPreview
        )
          throw new Error(
            "The draft changed while validating. Your edits were kept; try again from the current plan.",
          );
        const appliedSignature = signature({ ...snapshot, ...validated });
        setUndo({ previous: snapshot, appliedSignature });
        onApply(validated);
        setPreview(null);
        setBase("");
        setSelected([]);
      } else {
        setPreview(next);
        setBase(captured);
        setSelected(
          refine
            ? (Object.keys(groups) as Group[]).filter((group) =>
                groupChanged(group, snapshot, next.plan),
              )
            : [],
        );
      }
    } catch (e) {
      if (
        alive.current &&
        sequence.current === id &&
        !request.signal.aborted &&
        controller.current === request
      ) {
        if (signature(current.current) === captured) onValidationError(e);
        setError((e as Error).message);
      }
    } finally {
      if (alive.current && sequence.current === id) {
        setBusy(false);
        setApplying(false);
        setActiveAction(null);
      }
    }
  }

  async function apply() {
    if (!preview || stale || !selected.length) return;
    const snapshot = structuredClone(current.current);
    const candidate = structuredClone(snapshot);
    const expected = signature(snapshot);
    const expectedPreview = preview;

    for (const group of selected) {
      if (group === "criteria" || group === "priorities") continue;
      for (const key of groups[group].keys)
        Object.assign(candidate, { [key]: preview.plan[key] });
    }
    if (selected.includes("criteria")) {
      candidate.competencies = preview.plan.competencies.map((c) => {
        const old = snapshot.competencies.find((p) => p.id === c.id);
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

    if (signature(candidate) === expected) {
      setNotice(
        "The selected settings already match your draft. No changes were applied.",
      );
      return;
    }

    controller.current?.abort();
    const request = new AbortController();
    controller.current = request;
    const id = ++sequence.current;
    setApplying(true);
    setError("");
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
        sequence.current !== id ||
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
      setNotice(
        `Applied ${selected.map((group) => groups[group].label.toLowerCase()).join(", ")} to the form below. Save draft to keep these changes.`,
      );
      setUndo(null);
      setPreview(null);
      setBase("");
      setSelected([]);
    } catch (e) {
      if (
        alive.current &&
        sequence.current === id &&
        !request.signal.aborted &&
        controller.current === request
      ) {
        if (signature(current.current) === expected) onValidationError(e);
        setError((e as Error).message);
      }
    } finally {
      if (
        alive.current &&
        sequence.current === id &&
        controller.current === request
      )
        setApplying(false);
    }
  }

  function undoLastApply() {
    if (!undo || signature(current.current) !== undo.appliedSignature) return;
    onApply(structuredClone(undo.previous));
    setUndo(null);
    setError("");
  }

  function renderGroupDetails(
    group: Group,
    proposed: Plan,
    competencyNames: Map<string, string>,
  ) {
    switch (group) {
      case "scene":
        return (
          <>
            <p>
              <strong>{proposed.role}</strong> · {proposed.level}
            </p>
            <p>{proposed.context || "No context provided."}</p>
          </>
        );
      case "criteria":
        return proposed.competencies.length ? (
          proposed.competencies.map((c) => (
            <details className="competency-editor" key={c.id}>
              <summary>{c.name}</summary>
              <p>{c.expectation}</p>
              <dl>
                {(proposed.rubric_version === 2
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
          ))
        ) : (
          <p className="subtle">No criteria proposed.</p>
        );
      case "priorities":
        return proposed.competencies.length ? (
          <dl>
            {proposed.competencies.map((c) => (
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
        ) : (
          <p className="subtle">No priorities proposed.</p>
        );
      case "questions":
        return proposed.questions.length ? (
          proposed.questions.map((q) => {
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
        );
      case "qualifications":
        return proposed.qualifications.length ? (
          <ul>
            {proposed.qualifications.map((item, i) => (
              <li key={i}>{item}</li>
            ))}
          </ul>
        ) : (
          <p className="subtle">No qualifications proposed.</p>
        );
      case "time":
        return (
          <p>
            Time cap: {Number((proposed.duration_seconds / 60).toFixed(2))}{" "}
            minutes ({proposed.duration_seconds}s)
          </p>
        );
      case "style":
        return (
          <dl>
            <div>
              <dt>Difficulty</dt>
              <dd>{proposed.difficulty || "None"}</dd>
            </div>
            <div>
              <dt>Tone</dt>
              <dd>{proposed.tone || "None"}</dd>
            </div>
            <div>
              <dt>Follow-up depth</dt>
              <dd>{proposed.follow_up_depth}</dd>
            </div>
            <div>
              <dt>Guidance</dt>
              <dd>{proposed.guidance || "None"}</dd>
            </div>
          </dl>
        );
    }
  }

  return (
    <details className="panel advanced">
      <summary>
        Auto Configure{" "}
        <span className="subtle">
          {isBlank
            ? "Generate an editable draft from your instructions or JD"
            : "Review selective changes or refine your draft"}
        </span>
      </summary>
      <div className="advanced-body">
        <label>
          Recruiter instructions
          <textarea
            aria-label="Recruiter instructions"
            rows={3}
            maxLength={6000}
            value={description}
            disabled={busy || applying}
            onChange={(e) => setDescription(e.target.value)}
            placeholder={
              isBlank
                ? "Describe the role, level, time cap and priorities, or paste plain job description text. Your instructions take priority over an attached JD."
                : "Describe a new suggestion or a refinement (e.g., keep the five-minute cap and first question; replace theory with a practical debugging scenario)."
            }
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
            disabled={busy || uploading || applying}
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
                upload.current = null;
                setUploading(false);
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
            onClick={() => void generate(false)}
          >
            {activeAction === "generate" && (busy || applying)
              ? isBlank
                ? "Generating draft…"
                : "Preparing suggestion…"
              : isBlank
                ? "Generate draft"
                : "Suggest a plan"}
          </button>
          <button
            type="button"
            className="button secondary small"
            disabled={
              isBlank ||
              busy ||
              uploading ||
              applying ||
              description.trim().length < 3
            }
            onClick={() => void generate(true)}
          >
            {activeAction === "refine" && busy ? "Refining…" : "Refine plan"}
          </button>
          <button type="button" className="text-button" onClick={clear}>
            Discard temporary context
          </button>
        </div>
        {!isBlank && (
          <p className="subtle">
            Refine plan makes targeted changes to your draft
            {preview && !stale ? " or pending suggestion" : ""}. Review and
            apply them below, then Save draft.
          </p>
        )}
        {notice && (
          <p className="subtle" aria-live="polite">
            {notice}
          </p>
        )}
        {undo && (
          <div className="actions">
            <button
              type="button"
              className="button secondary small"
              disabled={busy || uploading || applying || undoEdited}
              onClick={undoLastApply}
            >
              Undo auto-configure
            </button>
            <span className="subtle">
              {undoEdited
                ? "Undo is disabled because manual edits were made after auto-configure."
                : "Editable draft populated. Review below or undo to restore the previous blank draft."}
            </span>
          </div>
        )}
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
            const changedGroups = (Object.keys(groups) as Group[]).filter(
              (group) => groupChanged(group, plan, preview.plan),
            );
            const visibleGroups = preview.refinement
              ? changedGroups
              : (Object.keys(groups) as Group[]);
            if (!changedGroups.length)
              return (
                <section
                  className="suggestion-review"
                  aria-label="Plan preview"
                >
                  <h3>No changes to apply</h3>
                  <p>
                    The response matches your current settings. Your draft and
                    instructions are unchanged; describe a specific adjustment
                    to refine further.
                  </p>
                  {preview.assumptions.map((text, i) => (
                    <p key={i} className="subtle">
                      {text}
                    </p>
                  ))}
                </section>
              );
            return (
              <section className="suggestion-review" aria-label="Plan preview">
                <h3>Review the proposed changes</h3>
                {stale && (
                  <p className="notice">
                    Your draft changed. Apply is disabled; refinement will use
                    your current edited draft.
                  </p>
                )}
                <p className="subtle">
                  {preview.refinement
                    ? "Only changed groups are shown and selected. Compare the current and proposed values before applying."
                    : "Choose which changed groups to apply. Unchanged settings cannot be selected."}
                </p>
                <fieldset>
                  <legend>Choose changes to apply</legend>
                  {visibleGroups.map((group) => {
                    const changed = groupChanged(group, plan, preview.plan);
                    return (
                      <div key={group}>
                        <div className="inline spread">
                          <label className="check">
                            <input
                              type="checkbox"
                              disabled={!changed}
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
                          <span className="inline">
                            <span className="subtle">
                              {groupSummary(group, preview.plan)}
                            </span>
                            <span
                              className={changed ? "badge outline" : "badge"}
                            >
                              {changed ? "Changed" : "Unchanged"}
                            </span>
                          </span>
                        </div>
                        {group === "questions" &&
                          !preview.plan.questions.length &&
                          !!plan.questions.length && (
                            <p className="notice">
                              Your current draft has {plan.questions.length}{" "}
                              required{" "}
                              {plan.questions.length === 1
                                ? "question"
                                : "questions"}
                              . Applying &ldquo;{groups.questions.label}&rdquo;
                              will clear them.
                            </p>
                          )}
                        {group === "qualifications" &&
                          !preview.plan.qualifications.length &&
                          !!plan.qualifications.length && (
                            <p className="notice">
                              Your current draft has{" "}
                              {plan.qualifications.length}{" "}
                              {plan.qualifications.length === 1
                                ? "qualification"
                                : "qualifications"}
                              . Applying &ldquo;{groups.qualifications.label}
                              &rdquo; will clear them.
                            </p>
                          )}
                        <details
                          className="competency-editor"
                          open={preview.refinement}
                        >
                          <summary>
                            Inspect proposed {groups[group].label.toLowerCase()}
                          </summary>
                          {preview.refinement ? (
                            <dl>
                              {refinementDetails(group, plan, preview.plan).map(
                                (change, i) => (
                                  <div key={i}>
                                    <dt>{change.label}</dt>
                                    <dd>
                                      <strong>Current:</strong> {change.before}
                                    </dd>
                                    <dd>
                                      <strong>Proposed:</strong> {change.after}
                                    </dd>
                                  </div>
                                ),
                              )}
                            </dl>
                          ) : (
                            renderGroupDetails(
                              group,
                              preview.plan,
                              competencyNames,
                            )
                          )}
                        </details>
                      </div>
                    );
                  })}
                </fieldset>
                {!!preview.changes.length && (
                  <p className="subtle">
                    Changed: {preview.changes.join(", ")}
                  </p>
                )}
                {!!preview.assumptions.length && (
                  <ul>
                    {preview.assumptions.map((text, i) => (
                      <li key={i}>{text}</li>
                    ))}
                  </ul>
                )}
                <button
                  type="button"
                  className="button secondary small"
                  disabled={busy || applying || stale || !selected.length}
                  onClick={() => void apply()}
                >
                  {applying ? "Validating changes…" : "Apply selected changes"}
                </button>
              </section>
            );
          })()}
      </div>
    </details>
  );
}
