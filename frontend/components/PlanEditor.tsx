"use client";
import { useEffect, useRef, useState } from "react";
import { FormValidationError } from "@/lib/api";
import type { Competency, Plan, Question } from "@/lib/types";
import { AutoConfigure } from "@/components/AutoConfigure";
import { timePlan } from "@/lib/time-plan";

const V2_ANCHORS = [
  {
    key: "expectation",
    label: "What should a good answer demonstrate?",
    maxLength: 2000,
  },
  { key: "below", label: "0 · Demonstrably incorrect", maxLength: 1000 },
  { key: "limited", label: "1 · Limited", maxLength: 1000 },
  { key: "partial", label: "2 · Partial", maxLength: 1000 },
  { key: "meets", label: "3 · Meets the bar", maxLength: 1000 },
  { key: "exceeds", label: "4 · Exceeds the bar", maxLength: 1000 },
] as const;

const LEGACY_ANCHORS = [
  {
    key: "expectation",
    label: "What should a good answer demonstrate?",
    maxLength: 2000,
  },
  { key: "below", label: "Below the bar", maxLength: 1000 },
  { key: "meets", label: "Meets the bar", maxLength: 1000 },
  { key: "exceeds", label: "Exceeds the bar", maxLength: 1000 },
] as const;

const parseNum = (raw: string, scale = 1, round = false): number => {
  if (raw.trim() === "") return NaN;
  const n = Number(raw) * scale;
  if (!Number.isFinite(n)) return NaN;
  return round ? Math.round(n) : n;
};

const validWeight = (w: number) => Number.isFinite(w) && w > 0 && w <= 100;
const validQuestionSec = (s: number) =>
  Number.isFinite(s) && s >= 10 && s <= 1800;

function normalizePlan(plan: Plan) {
  return {
    rubric_version: plan.rubric_version === 2 ? 2 : 1,
    role: plan.role,
    level: plan.level,
    context: plan.context,
    duration_seconds: plan.duration_seconds,
    language: plan.language,
    competencies: plan.competencies.map((c) => ({
      id: c.id,
      name: c.name,
      expectation: c.expectation,
      below: c.below,
      limited: c.limited ?? "",
      partial: c.partial ?? "",
      meets: c.meets,
      exceeds: c.exceeds,
      weight: c.weight,
      critical: Boolean(c.critical),
      rationale: c.rationale ?? "",
    })),
    qualifications: plan.qualifications,
    questions: plan.questions.map((q) => ({
      id: q.id,
      text: q.text,
      verbatim: q.verbatim,
      expected_seconds: q.expected_seconds,
      competency_ids: q.competency_ids ?? [],
    })),
    difficulty: plan.difficulty,
    tone: plan.tone,
    follow_up_depth: plan.follow_up_depth,
    guidance: plan.guidance,
  };
}

function createCompetency(isV2: boolean): Competency {
  return {
    id: crypto.randomUUID(),
    name: "",
    expectation: "",
    below: "",
    meets: "",
    exceeds: "",
    weight: 1,
    ...(isV2
      ? { limited: "", partial: "", critical: false, rationale: "" }
      : {}),
  };
}

function createQuestion(): Question {
  return {
    id: crypto.randomUUID(),
    text: "",
    verbatim: false,
    expected_seconds: 90,
    competency_ids: [],
  };
}

export function PlanEditor({
  initial,
  onSave,
  onDirtyChange,
  onPlanChange,
}: {
  initial: Plan;
  onSave: (plan: Plan) => Promise<void>;
  onDirtyChange: (dirty: boolean) => void;
  onPlanChange?: (plan: Plan) => void;
}) {
  const [plan, setPlan] = useState(initial);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [contextRevision, setContextRevision] = useState(0);
  const form = useRef<HTMLFormElement>(null);
  const [showValidation, setShowValidation] = useState(false);
  const [removalError, setRemovalError] = useState<{
    id: string;
    message: string;
  } | null>(null);

  const isV2 = plan.rubric_version === 2;
  const anchors = isV2 ? V2_ANCHORS : LEGACY_ANCHORS;
  const knownIds = new Set(plan.competencies.map((c) => c.id));

  const validDuration =
    Number.isFinite(plan.duration_seconds) &&
    plan.duration_seconds >= 1 &&
    plan.duration_seconds <= 1800;
  const validFollowUp =
    Number.isFinite(plan.follow_up_depth) &&
    Number.isInteger(plan.follow_up_depth) &&
    plan.follow_up_depth >= 0 &&
    plan.follow_up_depth <= 8;

  const allWeightsValid =
    plan.competencies.length > 0 &&
    plan.competencies.every((c) => validWeight(c.weight));
  const totalWeight = allWeightsValid
    ? plan.competencies.reduce((n, c) => n + c.weight, 0)
    : 0;

  const allQuestionSecsValid = plan.questions.every((q) =>
    validQuestionSec(q.expected_seconds),
  );
  const totalRequiredSeconds = allQuestionSecsValid
    ? plan.questions.reduce((n, q) => n + q.expected_seconds, 0)
    : NaN;
  const exceedsCap =
    validDuration &&
    allQuestionSecsValid &&
    totalRequiredSeconds > plan.duration_seconds;
  const budget = timePlan(plan);

  const validAnchors = (c: Competency) =>
    c.name.trim() !== "" &&
    c.expectation.trim() !== "" &&
    c.below.trim() !== "" &&
    c.meets.trim() !== "" &&
    c.exceeds.trim() !== "" &&
    (!isV2 ||
      ((c.limited ?? "").trim() !== "" && (c.partial ?? "").trim() !== ""));

  const unknownMappings = (q: Question) =>
    (q.competency_ids ?? []).filter((id) => !knownIds.has(id));

  const canSave =
    plan.role.trim() !== "" &&
    plan.level.trim() !== "" &&
    validDuration &&
    validFollowUp &&
    plan.competencies.length > 0 &&
    plan.competencies.length <= 12 &&
    plan.competencies.every((c) => validWeight(c.weight) && validAnchors(c)) &&
    plan.questions.every(
      (q) =>
        q.text.trim() !== "" &&
        validQuestionSec(q.expected_seconds) &&
        unknownMappings(q).length === 0,
    );

  const isDirty =
    JSON.stringify(normalizePlan(plan)) !==
    JSON.stringify(normalizePlan(initial));

  useEffect(() => {
    onDirtyChange(isDirty);
  }, [isDirty, onDirtyChange]);

  useEffect(() => {
    onPlanChange?.(plan);
  }, [plan, onPlanChange]);

  const update = <K extends keyof Plan>(key: K, value: Plan[K]) =>
    setPlan((p) => ({ ...p, [key]: value }));

  const updateCompetency = (index: number, patch: Partial<Competency>) =>
    setPlan((p) => ({
      ...p,
      competencies: p.competencies.map((x, j) =>
        j === index ? { ...x, ...patch } : x,
      ),
    }));

  const updateQuestion = (index: number, patch: Partial<Question>) =>
    setPlan((p) => ({
      ...p,
      questions: p.questions.map((x, j) =>
        j === index ? { ...x, ...patch } : x,
      ),
    }));

  function resetToSaved() {
    setShowValidation(false);
    form.current
      ?.querySelectorAll("input, textarea, select")
      .forEach((field) => (field as HTMLInputElement).setCustomValidity(""));
    setContextRevision((value) => value + 1);
    setPlan(structuredClone(initial));
    setRemovalError(null);
    setError("");
  }

  function removeCompetency(index: number) {
    const target = plan.competencies[index];
    if (!target) return;
    const mappedItems = plan.questions
      .map((q, idx) =>
        (q.competency_ids ?? []).includes(target.id) ? idx + 1 : null,
      )
      .filter((n): n is number => n !== null);
    if (mappedItems.length > 0) {
      const label = target.name.trim() || `Competency ${index + 1}`;
      setRemovalError({
        id: target.id,
        message: `Cannot remove "${label}" while it is mapped to required ${mappedItems.length === 1 ? "item" : "items"} ${mappedItems.join(", ")}. Uncheck those mappings first.`,
      });
      return;
    }
    setRemovalError(null);
    update(
      "competencies",
      plan.competencies.filter((_, j) => j !== index),
    );
  }

  function toggleQuestionCompetency(
    questionIndex: number,
    competencyId: string,
    checked: boolean,
  ) {
    const q = plan.questions[questionIndex];
    if (!q) return;
    const current = q.competency_ids ?? [];
    const next = checked
      ? current.includes(competencyId)
        ? current
        : [...current, competencyId]
      : current.filter((id) => id !== competencyId);
    updateQuestion(questionIndex, { competency_ids: next });
    if (removalError?.id === competencyId && !checked) setRemovalError(null);
  }

  function revealInvalidFields() {
    setShowValidation(true);
    if (!form.current || form.current.checkValidity()) return null;
    const field = form.current.querySelector<HTMLInputElement>(
      "input:invalid, textarea:invalid, select:invalid",
    );
    if (!field) return "Please check the highlighted interview settings.";
    const labelNode = field.labels?.[0]?.cloneNode(true) as
      HTMLElement | undefined;
    labelNode
      ?.querySelectorAll("input, textarea, select")
      .forEach((control) => control.remove());
    const label = labelNode?.textContent?.trim() || "Interview setting";
    const group =
      field.closest("fieldset")?.getAttribute("aria-label") ||
      field.closest("fieldset")?.querySelector("legend")?.textContent;
    field.reportValidity();
    return `${group ? group + " — " : ""}${label}: ${field.validationMessage}`;
  }

  function validateDraft() {
    form.current
      ?.querySelectorAll<HTMLInputElement>(
        "input[required], textarea[required]",
      )
      .forEach((field) => {
        field.setCustomValidity(
          field.type !== "number" && !field.value.trim()
            ? "Please fill in this field."
            : "",
        );
      });
    return revealInvalidFields();
  }

  function showServerErrors(error: unknown) {
    if (!(error instanceof FormValidationError)) return;
    for (const issue of error.issues) {
      const path = issue.loc
        .filter((part) => part !== "body" && part !== "current")
        .join(".");
      const field = form.current?.elements.namedItem(path);
      if (
        field instanceof HTMLInputElement ||
        field instanceof HTMLTextAreaElement ||
        field instanceof HTMLSelectElement
      )
        field.setCustomValidity(issue.msg.replace(/^Value error, /, ""));
    }
    revealInvalidFields();
  }

  async function save(event: React.FormEvent) {
    event.preventDefault();
    const issue = validateDraft();
    if (issue) {
      setError(issue);
      return;
    }
    if (!canSave) return;
    const snapshot = structuredClone(plan);
    setBusy(true);
    setError("");
    try {
      await onSave(snapshot);
      window.scrollTo({ top: 0, behavior: "instant" });
    } catch (e) {
      showServerErrors(e);
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const feasibilityBadge =
    !validDuration || !allQuestionSecsValid
      ? { className: "badge warning", text: "Timing —" }
      : exceedsCap
        ? { className: "badge negative", text: "Exceeds time cap" }
        : budget.tight
          ? { className: "badge warning", text: "Allow more breathing room" }
          : { className: "badge positive", text: "Room for conversation" };

  return (
    <form
      ref={form}
      onSubmit={save}
      onInvalidCapture={(event) => {
        const details = (event.target as HTMLElement).closest("details");
        if (details) details.open = true;
      }}
      onInputCapture={(event) => {
        const field = event.target;
        if (
          field instanceof HTMLInputElement ||
          field instanceof HTMLTextAreaElement ||
          field instanceof HTMLSelectElement
        )
          field.setCustomValidity("");
      }}
      className={`editor${showValidation ? " validation-visible" : ""}`}
    >
      <AutoConfigure
        key={contextRevision}
        plan={plan}
        validateDraft={validateDraft}
        onValidationError={showServerErrors}
        onApply={(patch) => {
          setPlan((p) => ({ ...p, ...patch }));
          setRemovalError(null);
        }}
      />
      <section
        className="panel"
        aria-label="Live plan summary"
        aria-live="polite"
      >
        <div className="inline spread">
          <div className="inline">
            <span className="badge outline">
              {plan.level.trim() || "Level unset"}
            </span>
            <span className="badge">
              {validDuration
                ? `${Number((plan.duration_seconds / 60).toFixed(2))} min cap`
                : "Time cap —"}
            </span>
            <span className="badge">
              {plan.questions.length} required{" "}
              {plan.questions.length === 1 ? "question" : "questions"}
            </span>
          </div>
          <span className={feasibilityBadge.className}>
            {feasibilityBadge.text}
          </span>
        </div>
        {exceedsCap && (
          <p className="notice">
            Required items ({totalRequiredSeconds}s) exceed the time cap (
            {plan.duration_seconds}s). Adjust items or cap so the required plan
            fits before publishing.
          </p>
        )}
        {!exceedsCap && budget.tight && (
          <p className="notice">
            Required questions use {budget.required}s of the{" "}
            {plan.duration_seconds}s cap. Allow {budget.reserve}s for thinking
            and transitions before publishing. Shorten the required plan or
            adjust the cap.
          </p>
        )}
      </section>
      <section className="panel">
        <div className="section-heading">
          <div>
            <h2>Role and context</h2>
            <p>The role and the work this person will do.</p>
          </div>
        </div>
        <div className="form-grid">
          <label>
            Role
            <input
              name="role"
              required
              maxLength={120}
              value={plan.role}
              onChange={(e) => update("role", e.target.value)}
            />
          </label>
          <label>
            Level
            <select
              name="level"
              required
              value={plan.level === "Mid-level" ? "Mid" : plan.level}
              onChange={(e) => update("level", e.target.value)}
            >
              {!["Junior", "Mid", "Mid-level", "Senior"].includes(
                plan.level,
              ) && <option value={plan.level}>{plan.level}</option>}
              <option value="Junior">Junior</option>
              <option value="Mid">Mid</option>
              <option value="Senior">Senior</option>
            </select>
          </label>
          <label>
            Time cap <span className="subtle">(minutes, up to 30)</span>
            <input
              name="duration_seconds"
              type="number"
              required
              min={1 / 60}
              max={30}
              step="any"
              value={
                Number.isFinite(plan.duration_seconds)
                  ? Number((plan.duration_seconds / 60).toFixed(4))
                  : ""
              }
              onChange={(e) =>
                update("duration_seconds", parseNum(e.target.value, 60, true))
              }
            />
          </label>
          <label>
            Interview language
            <select value="en" onChange={() => {}}>
              <option value="en">English</option>
            </select>
          </label>
        </div>
        <label>
          Job context
          <textarea
            name="context"
            rows={3}
            maxLength={6000}
            value={plan.context}
            onChange={(e) => update("context", e.target.value)}
            placeholder="What will they build, own or improve?"
          />
        </label>
      </section>
      <section className="panel">
        <div className="section-heading">
          <div>
            <h2>Evaluation criteria</h2>
            <p>
              Clear expectations make the conversation and assessment useful.
            </p>
            {isV2 && (
              <p className="subtle">
                Scoring scale: 0 Below · 1 Limited · 2 Partial · 3 Meets · 4
                Exceeds
              </p>
            )}
          </div>
        </div>
        {plan.competencies.length === 0 && (
          <p className="notice">
            This draft has no criteria yet. Add at least one criterion with
            valid anchors and weight before saving.
          </p>
        )}
        {plan.competencies.map((c, i) => {
          const weightOk = validWeight(c.weight);
          const share =
            allWeightsValid && weightOk && totalWeight > 0
              ? `${Number(((c.weight / totalWeight) * 100).toFixed(1))}%`
              : "—";
          return (
            <details
              className="competency-editor"
              key={c.id}
              open={i === 0 || !initial.competencies.some((x) => x.id === c.id)}
            >
              <summary>
                {c.name || `Competency ${i + 1}`}
                <span className="subtle">
                  {weightOk ? `Weight ${c.weight} (${share})` : "Weight —"} ·{" "}
                  {isV2
                    ? "Five scoring anchors (0–4)"
                    : "Three scoring anchors"}
                  {isV2 && c.critical ? " · Critical" : ""}
                </span>
              </summary>
              <fieldset aria-label={`Competency ${i + 1}`}>
                <div className="competency-identity">
                  <label>
                    Name
                    <input
                      name={`competencies.${i}.name`}
                      required
                      maxLength={120}
                      value={c.name}
                      onChange={(e) =>
                        updateCompetency(i, { name: e.target.value })
                      }
                    />
                  </label>
                  <label>
                    Weight <span className="subtle">({share})</span>
                    <input
                      name={`competencies.${i}.weight`}
                      type="number"
                      required
                      min={Number.MIN_VALUE}
                      max={100}
                      step="any"
                      value={Number.isFinite(c.weight) ? c.weight : ""}
                      onChange={(e) =>
                        updateCompetency(i, {
                          weight: parseNum(e.target.value),
                        })
                      }
                    />
                  </label>
                </div>
                {isV2 && (
                  <>
                    <label className="check">
                      <input
                        type="checkbox"
                        checked={Boolean(c.critical)}
                        onChange={(e) =>
                          updateCompetency(i, { critical: e.target.checked })
                        }
                      />
                      Critical requirement (review if below meets or unassessed)
                    </label>
                    <label>
                      Rationale <span className="subtle">(optional)</span>
                      <textarea
                        name={`competencies.${i}.rationale`}
                        rows={2}
                        maxLength={1000}
                        value={c.rationale ?? ""}
                        onChange={(e) =>
                          updateCompetency(i, { rationale: e.target.value })
                        }
                        placeholder="Why this criterion or its critical status matters"
                      />
                    </label>
                  </>
                )}
                <div className="scoring-fields">
                  {anchors.map(({ key, label, maxLength }) => (
                    <label key={key}>
                      {label}
                      <textarea
                        name={`competencies.${i}.${key}`}
                        rows={2}
                        required
                        maxLength={maxLength}
                        value={c[key] ?? ""}
                        onChange={(e) =>
                          updateCompetency(i, {
                            [key]: e.target.value,
                          } as Partial<Competency>)
                        }
                      />
                    </label>
                  ))}
                </div>
                <p className="subtle">
                  Insufficient evidence is always available. Missing evidence is
                  never scored as zero.
                </p>
                {removalError?.id === c.id && (
                  <p className="error" role="alert">
                    {removalError.message}
                  </p>
                )}
                <button
                  type="button"
                  className="text-button danger"
                  onClick={() => removeCompetency(i)}
                >
                  Remove criterion
                </button>
              </fieldset>
            </details>
          );
        })}
        <button
          type="button"
          className="button secondary small"
          disabled={plan.competencies.length >= 12}
          onClick={() =>
            update("competencies", [
              ...plan.competencies,
              createCompetency(isV2),
            ])
          }
        >
          + Add criterion
        </button>
      </section>
      <details className="panel advanced">
        <summary>
          Advanced settings{" "}
          <span className="subtle">
            Questions, qualifications and interview style
          </span>
        </summary>
        <div className="advanced-body">
          <h3>Required questions & topics</h3>
          <p className="subtle">
            Verbatim questions must be heard exactly. Other topics can be
            covered naturally. Requirements are never silently removed.
          </p>
          {plan.questions.map((q, i) => {
            const unknownIds = unknownMappings(q);
            const mappedIds = q.competency_ids ?? [];
            return (
              <fieldset key={q.id}>
                <legend>Required item {i + 1}</legend>
                <label>
                  Question or topic
                  <textarea
                    name={`questions.${i}.text`}
                    maxLength={1000}
                    required
                    rows={2}
                    value={q.text}
                    onChange={(e) =>
                      updateQuestion(i, { text: e.target.value })
                    }
                  />
                </label>
                <div className="inline">
                  <label className="check">
                    <input
                      type="checkbox"
                      checked={q.verbatim}
                      onChange={(e) =>
                        updateQuestion(i, { verbatim: e.target.checked })
                      }
                    />{" "}
                    Ask verbatim
                  </label>
                  <label>
                    Estimated seconds
                    <input
                      type="number"
                      name={`questions.${i}.expected_seconds`}
                      required
                      min={10}
                      max={1800}
                      value={
                        Number.isFinite(q.expected_seconds)
                          ? q.expected_seconds
                          : ""
                      }
                      onChange={(e) =>
                        updateQuestion(i, {
                          expected_seconds: parseNum(e.target.value),
                        })
                      }
                    />
                  </label>
                </div>
                <fieldset>
                  <legend>Mapped criteria (optional)</legend>
                  {plan.competencies.length === 0 ? (
                    <p className="subtle">
                      Add criteria above to map this item.
                    </p>
                  ) : (
                    <div className="inline">
                      {plan.competencies.map((c, cIndex) => (
                        <label key={c.id} className="check">
                          <input
                            type="checkbox"
                            checked={mappedIds.includes(c.id)}
                            onChange={(e) =>
                              toggleQuestionCompetency(
                                i,
                                c.id,
                                e.target.checked,
                              )
                            }
                          />
                          {c.name.trim() || `Competency ${cIndex + 1}`}
                        </label>
                      ))}
                    </div>
                  )}
                  {unknownIds.length > 0 && (
                    <div className="error" role="alert">
                      <p>
                        Unknown criterion mapping(s): {unknownIds.join(", ")}.
                        Remove unknown mappings before saving.
                      </p>
                      <div className="actions">
                        <button
                          type="button"
                          className="button secondary small"
                          onClick={() =>
                            updateQuestion(i, {
                              competency_ids: mappedIds.filter(
                                (id) => !unknownIds.includes(id),
                              ),
                            })
                          }
                        >
                          Remove unknown mappings
                        </button>
                      </div>
                    </div>
                  )}
                </fieldset>
                <button
                  type="button"
                  className="text-button danger"
                  onClick={() =>
                    update(
                      "questions",
                      plan.questions.filter((_, j) => j !== i),
                    )
                  }
                >
                  Remove item
                </button>
              </fieldset>
            );
          })}
          <button
            type="button"
            className="button secondary small"
            onClick={() =>
              update("questions", [...plan.questions, createQuestion()])
            }
          >
            + Add required item
          </button>
          {exceedsCap && (
            <p className="notice">
              The required items exceed the time cap. Adjust the plan before
              publishing.
            </p>
          )}
          <label>
            Required qualifications{" "}
            <span className="subtle">
              (one per line; self-reported separately)
            </span>
            <textarea
              name="qualifications"
              rows={2}
              value={plan.qualifications.join("\n")}
              onChange={(e) =>
                update(
                  "qualifications",
                  e.target.value.split("\n").filter(Boolean),
                )
              }
            />
          </label>
          <div className="form-grid">
            <label>
              Difficulty
              <input
                name="difficulty"
                maxLength={200}
                value={plan.difficulty}
                onChange={(e) => update("difficulty", e.target.value)}
              />
            </label>
            <label>
              Interviewer tone
              <input
                name="tone"
                maxLength={200}
                value={plan.tone}
                onChange={(e) => update("tone", e.target.value)}
              />
            </label>
            <label>
              Follow-up depth
              <input
                name="follow_up_depth"
                type="number"
                required
                min={0}
                max={8}
                value={
                  Number.isFinite(plan.follow_up_depth)
                    ? plan.follow_up_depth
                    : ""
                }
                onChange={(e) =>
                  update("follow_up_depth", parseNum(e.target.value))
                }
              />
            </label>
          </div>
          <label>
            Additional guidance
            <textarea
              name="guidance"
              maxLength={4000}
              rows={3}
              value={plan.guidance}
              onChange={(e) => update("guidance", e.target.value)}
            />
          </label>
        </div>
      </details>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <div className="editor-footer">
        <span className="subtle">
          Saving a draft never changes a published version.
        </span>
        <div className="actions">
          <button
            type="button"
            className="button secondary"
            disabled={busy || !isDirty}
            onClick={resetToSaved}
          >
            Reset to saved
          </button>
          <button className="button" disabled={busy || !canSave}>
            {busy ? "Saving…" : "Save draft"}
          </button>
        </div>
      </div>
    </form>
  );
}
