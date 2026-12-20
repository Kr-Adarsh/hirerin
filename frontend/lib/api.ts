type ValidationIssue = { loc: (string | number)[]; msg: string };

const fieldLabels: Record<string, string> = {
  competencies: "Competency",
  questions: "Required question",
  duration_seconds: "Time cap",
  expected_seconds: "Estimated seconds",
  follow_up_depth: "Follow-up depth",
  below: "0 · Demonstrably incorrect",
  limited: "1 · Limited",
  partial: "2 · Partial",
  meets: "3 · Meets the bar",
  exceeds: "4 · Exceeds the bar",
  description: "Recruiter instructions",
  job_description: "Job description",
  competency_ids: "Mapped criteria",
};

export class FormValidationError extends Error {
  constructor(public issues: ValidationIssue[]) {
    super(
      "Check these fields: " +
        issues
          .map(({ loc, msg }) => {
            const field =
              loc
                .filter((part) => part !== "body" && part !== "current")
                .map((part) =>
                  typeof part === "number"
                    ? String(part + 1)
                    : fieldLabels[part] || part.replaceAll("_", " "),
                )
                .join(" · ") || "Interview settings";
            return `${field}: ${msg.replace(/^Value error, /, "")}`;
          })
          .join("; "),
    );
  }
}

export function csrfToken() {
  const csrf =
    typeof document === "undefined"
      ? ""
      : document.cookie
          .split("; ")
          .find((c) => c.startsWith("hirerin_csrf="))
          ?.split("=")[1] || "";
  return decodeURIComponent(csrf);
}

export async function api<T = unknown>(
  path: string,
  method = "GET",
  body?: unknown,
  revision?: number,
  signal?: AbortSignal,
): Promise<T> {
  const requestInit: RequestInit = {
    method,
    credentials: "same-origin",
    cache: "no-store",
    signal,
    headers: {
      "Content-Type": "application/json",
      ...(revision === undefined ? {} : { "If-Match": String(revision) }),
      ...(method !== "GET" ? { "X-CSRF-Token": csrfToken() } : {}),
    },
    body: body === undefined ? undefined : JSON.stringify(body),
  };
  let response = await fetch("/api" + path, requestInit);
  // Dev/tunnel proxies occasionally drop an idle keep-alive socket (ECONNRESET → 500/502).
  if (
    method === "GET" &&
    !signal?.aborted &&
    [500, 502, 503, 504].includes(response.status)
  ) {
    await new Promise((resolve) => setTimeout(resolve, 250));
    response = await fetch("/api" + path, requestInit);
  }
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    if (response.status === 422 && Array.isArray(data.detail)) {
      const issues = data.detail.filter(
        (issue: ValidationIssue) =>
          Array.isArray(issue?.loc) && typeof issue?.msg === "string",
      );
      if (issues.length) throw new FormValidationError(issues);
    }
    throw new Error(
      typeof data.detail === "string"
        ? data.detail
        : `Request failed (${response.status}). Please try again.`,
    );
  }
  return response.json();
}

export function timeLabel(milliseconds: number) {
  const seconds = Math.max(0, Math.floor(milliseconds / 1000));
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
}
