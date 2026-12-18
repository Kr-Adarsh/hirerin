"use client";
import { useEffect, useState } from "react";
import type { Plan } from "@/lib/types";
import { AutoConfigure } from "@/components/AutoConfigure";

export function PlanEditor({
  initial,
  onSave,
  onDirtyChange,
}: {
  initial: Plan;
  onSave: (plan: Plan) => Promise<void>;
  onDirtyChange: (dirty: boolean) => void;
}) {
  const [plan, setPlan] = useState(initial);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    onDirtyChange(JSON.stringify(plan) !== JSON.stringify(initial));
  }, [plan, initial, onDirtyChange]);
  const update = <K extends keyof Plan>(key: K, value: Plan[K]) =>
    setPlan((p) => ({ ...p, [key]: value }));
  async function save(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      await onSave(plan);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <form
      onSubmit={save}
      onInvalidCapture={(event) => {
        const details = (event.target as HTMLElement).closest("details");
        if (details) details.open = true;
      }}
      className="editor"
    >
      <AutoConfigure
        plan={plan}
        onApply={(patch) => setPlan((p) => ({ ...p, ...patch }))}
      />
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
              required
              maxLength={120}
              value={plan.role}
              onChange={(e) => update("role", e.target.value)}
            />
          </label>
          <label>
            Level
            <input
              required
              maxLength={80}
              value={plan.level}
              onChange={(e) => update("level", e.target.value)}
            />
          </label>
          <label>
            Time cap <span className="subtle">(minutes, up to 30)</span>
            <input
              type="number"
              required
              min={1 / 60}
              max={30}
              step="any"
              value={plan.duration_seconds / 60}
              onChange={(e) =>
                update(
                  "duration_seconds",
                  Math.round(Number(e.target.value) * 60),
                )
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
            <h2>What good looks like</h2>
            <p>
              Clear expectations make the conversation and assessment useful.
            </p>
          </div>
        </div>
        {plan.competencies.map((c, i) => (
          <details
            className="competency-editor"
            key={c.id}
            open={i === 0 || !initial.competencies.some((x) => x.id === c.id)}
          >
            <summary>
              {c.name || `Competency ${i + 1}`}
              <span className="subtle">
                Weight {c.weight} · Three scoring anchors
              </span>
            </summary>
            <fieldset aria-label={`Competency ${i + 1}`}>
              <div className="competency-identity">
                <label>
                  Name
                  <input
                    required
                    maxLength={120}
                    value={c.name}
                    onChange={(e) =>
                      update(
                        "competencies",
                        plan.competencies.map((x, j) =>
                          j === i ? { ...x, name: e.target.value } : x,
                        ),
                      )
                    }
                  />
                </label>
                <label>
                  Weight
                  <input
                    type="number"
                    required
                    min={Number.MIN_VALUE}
                    max={100}
                    step="any"
                    value={c.weight}
                    onChange={(e) =>
                      update(
                        "competencies",
                        plan.competencies.map((x, j) =>
                          j === i
                            ? { ...x, weight: Number(e.target.value) }
                            : x,
                        ),
                      )
                    }
                  />
                </label>
              </div>
              <div className="scoring-fields">
                {(["expectation", "below", "meets", "exceeds"] as const).map(
                  (key) => (
                    <label key={key}>
                      {
                        {
                          expectation: "What should a good answer demonstrate?",
                          below: "Below the bar",
                          meets: "Meets the bar",
                          exceeds: "Exceeds the bar",
                        }[key]
                      }
                      <textarea
                        rows={2}
                        required
                        maxLength={key === "expectation" ? 2000 : 1000}
                        value={c[key]}
                        onChange={(e) =>
                          update(
                            "competencies",
                            plan.competencies.map((x, j) =>
                              j === i ? { ...x, [key]: e.target.value } : x,
                            ),
                          )
                        }
                      />
                    </label>
                  ),
                )}
              </div>
              <p className="subtle">
                Insufficient evidence is always available. Missing evidence is
                never scored as zero.
              </p>
              {plan.competencies.length > 1 && (
                <button
                  type="button"
                  className="text-button danger"
                  onClick={() =>
                    update(
                      "competencies",
                      plan.competencies.filter((_, j) => j !== i),
                    )
                  }
                >
                  Remove competency
                </button>
              )}
            </fieldset>
          </details>
        ))}
        <button
          type="button"
          className="button secondary small"
          disabled={plan.competencies.length >= 12}
          onClick={() =>
            update("competencies", [
              ...plan.competencies,
              {
                id: crypto.randomUUID(),
                name: "",
                expectation: "",
                below: "",
                meets: "",
                exceeds: "",
                weight: 1,
              },
            ])
          }
        >
          + Add competency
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
          {plan.questions.map((q, i) => (
            <fieldset key={q.id}>
              <legend>Required item {i + 1}</legend>
              <label>
                Question or topic
                <textarea
                  required
                  rows={2}
                  value={q.text}
                  onChange={(e) =>
                    update(
                      "questions",
                      plan.questions.map((x, j) =>
                        j === i ? { ...x, text: e.target.value } : x,
                      ),
                    )
                  }
                />
              </label>
              <div className="inline">
                <label className="check">
                  <input
                    type="checkbox"
                    checked={q.verbatim}
                    onChange={(e) =>
                      update(
                        "questions",
                        plan.questions.map((x, j) =>
                          j === i ? { ...x, verbatim: e.target.checked } : x,
                        ),
                      )
                    }
                  />{" "}
                  Ask verbatim
                </label>
                <label>
                  Estimated seconds
                  <input
                    type="number"
                    min={10}
                    max={1800}
                    value={q.expected_seconds}
                    onChange={(e) =>
                      update(
                        "questions",
                        plan.questions.map((x, j) =>
                          j === i
                            ? { ...x, expected_seconds: Number(e.target.value) }
                            : x,
                        ),
                      )
                    }
                  />
                </label>
              </div>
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
          ))}
          <button
            type="button"
            className="button secondary small"
            onClick={() =>
              update("questions", [
                ...plan.questions,
                {
                  id: crypto.randomUUID(),
                  text: "",
                  verbatim: false,
                  expected_seconds: 90,
                },
              ])
            }
          >
            + Add required item
          </button>
          {plan.questions.reduce((n, q) => n + q.expected_seconds, 0) >
            plan.duration_seconds && (
            <p className="notice">
              The required items exceed the time cap. Adjust the plan before
              publishing, or explicitly acknowledge the risk.
            </p>
          )}
          <label>
            Required qualifications{" "}
            <span className="subtle">
              (one per line; self-reported separately)
            </span>
            <textarea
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
                maxLength={200}
                value={plan.difficulty}
                onChange={(e) => update("difficulty", e.target.value)}
              />
            </label>
            <label>
              Interviewer tone
              <input
                maxLength={200}
                value={plan.tone}
                onChange={(e) => update("tone", e.target.value)}
              />
            </label>
            <label>
              Follow-up depth
              <input
                type="number"
                min={0}
                max={8}
                value={plan.follow_up_depth}
                onChange={(e) =>
                  update("follow_up_depth", Number(e.target.value))
                }
              />
            </label>
          </div>
          <label>
            Additional guidance
            <textarea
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
        <button className="button" disabled={busy}>
          {busy ? "Saving…" : "Save draft"}
        </button>
      </div>
    </form>
  );
}
