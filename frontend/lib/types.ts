export type Competency = {
  id: string;
  name: string;
  expectation: string;
  below: string;
  meets: string;
  exceeds: string;
  weight: number;
  limited?: string;
  partial?: string;
  critical?: boolean;
  rationale?: string;
};
export type Question = {
  id: string;
  text: string;
  verbatim: boolean;
  expected_seconds: number;
  competency_ids?: string[];
};
export type Plan = {
  rubric_version?: 1 | 2;
  role: string;
  level: string;
  context: string;
  duration_seconds: number;
  language: "en";
  competencies: Competency[];
  qualifications: string[];
  questions: Question[];
  difficulty: string;
  tone: string;
  follow_up_depth: number;
  guidance: string;
};
export type Interview = {
  id: string;
  draft: Plan;
  share_token: string | null;
  is_open: boolean;
  attempt_count: number;
  published_version: number | null;
  completed_count: number;
  created_at: string;
  updated_at: string;
  draft_revision?: number;
  published_plan?: Plan;
  attempts?: Attempt[];
  versions?: { id: string; number: number }[];
};
export type Turn = {
  id: string;
  speaker: string;
  text: string;
  heard_text: string;
  elapsed_ms: number;
  delivery: string;
  metadata: Record<string, unknown>;
};
export type Evidence = {
  turn_id: string;
  quote: string;
  supports: string;
  kind: "supporting" | "conflicting";
};
export type Assessment = {
  competency_id: string;
  rating: string | number | null;
  coverage?: string;
  status?: "assessed" | "insufficient_evidence";
  summary: string;
  evidence: Evidence[];
  next_question: string;
};
export type Report = {
  rubric_version?: 2;
  scoring?: ScoreSummary;
  summary: string;
  strengths: string[];
  gaps: string[];
  assessments: Assessment[];
  qualifications: Record<string, string>[];
  needs_review: string[];
};
export type ScoreSummary = {
  complete: boolean;
  coverage: number;
  earned: number;
  final_score: number | null;
  possible_min: number;
  possible_max: number;
  critical_flags: string[];
  unresolved: string[];
  weights: Record<string, number>;
};
export type Metric = {
  name: string;
  value: number;
  kind: string;
  turn_id?: string;
};
export type Attempt = {
  id: string;
  status: string;
  assessment_label?: string;
  plan_version_id: string;
  plan_number?: number;
  plan: Plan;
  created_at: string;
  expires_at: string;
  finish_reason: string | null;
  turns: Turn[];
  report: Report | null;
  diagnostics: Metric[];
  reviewer_decision: { outcome: string; note: string } | null;
  candidate_name?: string | null;
};

export type ResultRow = {
  scoring?: ScoreSummary | null;
  key_finding?: string | null;
  legacy_rating?: string | null;
  assessment_label?: string;
  id: string;
  interview_id: string;
  candidate_name: string | null;
  role: string;
  level: string;
  plan_number: number;
  created_at: string;
  started_at: string | null;
  ended_at: string | null;
  status:
    | "ready"
    | "in_progress"
    | "incomplete"
    | "processing"
    | "failed"
    | "not_started";
  report_ready: boolean;
  decision: "advance" | "reject" | "needs_review" | null;
};
