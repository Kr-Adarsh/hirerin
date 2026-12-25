from typing import Literal, get_args, get_origin
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


def identifier():
    return uuid4().hex


def conversation_reserve_seconds(duration_seconds):
    """Planning headroom for transitions and thinking, never a per-answer timer."""
    return min(120, duration_seconds // 5)


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Competency(Model):
    id: str = Field(default_factory=identifier, min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=120)
    expectation: str = Field(min_length=1, max_length=2000)
    below: str = Field(min_length=1, max_length=1000)
    meets: str = Field(min_length=1, max_length=1000)
    exceeds: str = Field(min_length=1, max_length=1000)
    weight: float = Field(default=1, gt=0, le=100, allow_inf_nan=False)
    limited: str = Field(default="", max_length=1000)
    partial: str = Field(default="", max_length=1000)
    critical: bool = False
    rationale: str = Field(default="", max_length=1000)


class Question(Model):
    id: str = Field(default_factory=identifier, min_length=1, max_length=64)
    text: str = Field(min_length=1, max_length=1000)
    verbatim: bool = False
    expected_seconds: int = Field(
        default=90,
        ge=10,
        le=1800,
        description="Estimate the time to ask and answer this question from its scope and difficulty; do not divide the interview cap between questions. Exclude adaptive follow-ups and shared conversational reserve.",
    )
    competency_ids: list[str] = Field(default_factory=list, max_length=12)


class Plan(Model):
    rubric_version: Literal[1, 2] = 1
    role: str = Field(min_length=1, max_length=120)
    level: str = Field(default="Mid-level", min_length=1, max_length=80)
    context: str = Field(default="", max_length=6000)
    duration_seconds: int = Field(default=600, ge=1, le=1800)
    language: Literal["en"] = "en"
    competencies: list[Competency] = Field(min_length=1, max_length=12)
    qualifications: list[str] = Field(default_factory=list, max_length=20)
    questions: list[Question] = Field(default_factory=list, max_length=20)
    difficulty: str = Field(default="Match the stated level", max_length=200)
    tone: str = Field(default="Calm, direct and attentive", max_length=200)
    follow_up_depth: int = Field(default=3, ge=0, le=8)
    guidance: str = Field(default="", max_length=4000)

    @model_validator(mode="after")
    def unique_ids(self):
        for items in (self.questions, self.competencies):
            if len({item.id for item in items}) != len(items):
                raise ValueError("Question and competency IDs must be unique within their lists.")
        if any(len(q) > 1000 for q in self.qualifications):
            raise ValueError("Qualifications must be under 1,000 characters.")
        if not self.role.strip() or any(not c.name.strip() for c in self.competencies):
            raise ValueError("Role and competency names cannot be blank.")
        ids = {c.id for c in self.competencies}
        for question in self.questions:
            if (
                len(set(question.competency_ids)) != len(question.competency_ids)
                or not set(question.competency_ids) <= ids
            ):
                raise ValueError("Question mappings must refer to distinct rubric criteria.")
        if self.rubric_version == 2 and any(
            not all(v.strip() for v in (c.below, c.limited, c.partial, c.meets, c.exceeds))
            for c in self.competencies
        ):
            raise ValueError("Every numeric criterion needs five observable rating descriptions.")
        return self

    def publish_warnings(self):
        required = sum(q.expected_seconds for q in self.questions)
        if required > self.duration_seconds:
            return ["Required questions exceed the time budget. Shorten the plan or increase its duration."]
        if (
            self.questions
            and required + conversation_reserve_seconds(self.duration_seconds) > self.duration_seconds
        ):
            return [
                "Required questions leave too little time for thinking and transitions. Shorten the required plan or increase the time cap."
            ]
        return []


class CompletionReview(Model):
    competency_id: str
    disposition: Literal["sufficient", "exhausted", "declined", "open"]
    answer_ids: list[str] = Field(default_factory=list, max_length=4)
    reason: str = Field(min_length=12, max_length=240)


class LiveAction(Model):
    action: Literal["ask", "clarify", "probe", "move_on", "wait", "listen", "repeat", "finish"]
    objective_id: str | None = None
    required_question_id: str | None = None
    covered_question_ids: list[str] = Field(default_factory=list)
    input_relation: Literal["answer", "continuation", "repeat", "recovery", "other"] = "answer"
    wait_seconds: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    completion_review: list[CompletionReview] = Field(default_factory=list, max_length=12)
    continuation_question: str = Field(default="", max_length=500)
    assessment_anchor: Literal["expectation", "meets", "exceeds"] | None = None
    answer_decision: Literal["clarify", "probe", "advance"] | None = None
    unresolved_aspect: str = Field(default="", max_length=180)
    decision_reason: str = Field(default="", max_length=240)


def _literal_values(annotation):
    """Extract literal string values from Literal[...] or Literal[...] | None annotations."""
    origin = get_origin(annotation)
    if origin is Literal:
        return list(get_args(annotation))
    values = []
    for arg in get_args(annotation):
        if get_origin(arg) is Literal:
            values.extend(get_args(arg))
    return values


def _nullable_enum(values):
    if values:
        return {"anyOf": [{"type": "string", "enum": list(dict.fromkeys(values))}, {"type": "null"}]}
    return {"anyOf": [{"type": "string"}, {"type": "null"}]}


def build_live_turn_schema(plan, state):
    """Derive a minimal per-turn JSON schema from LiveAction, plan, and active state.

    Excludes backend-owned fields (covered_question_ids, completion_review) and
    irrelevant optional fields so providers cannot emit out-of-phase or unknown keys.
    Keeps spoken_text last so providers that preserve declaration order stream speech cleanly.
    """
    all_actions = _literal_values(LiveAction.model_fields["action"].annotation)
    permitted = [a for a in state.get("permitted_actions", all_actions) if a in all_actions] or all_actions
    competency_ids = [c.id for c in plan.competencies]
    question_ids = [q.id for q in plan.questions]
    relations = _literal_values(LiveAction.model_fields["input_relation"].annotation)
    anchors = _literal_values(LiveAction.model_fields["assessment_anchor"].annotation)
    decisions = _literal_values(LiveAction.model_fields["answer_decision"].annotation)

    properties = {
        "action": {"type": "string", "enum": permitted},
        "objective_id": _nullable_enum(competency_ids),
        "required_question_id": _nullable_enum(question_ids) if question_ids else {"type": "null"},
        "input_relation": {"type": "string", "enum": relations},
    }
    if "wait" in permitted:
        properties["wait_seconds"] = {
            "anyOf": [{"type": "number", "exclusiveMinimum": 0}, {"type": "null"}],
            "description": "Positive seconds ONLY when action='wait'; otherwise null.",
        }
    if {"ask", "probe", "move_on"} & set(permitted):
        properties["assessment_anchor"] = _nullable_enum(anchors)
    if "finish" in permitted and state.get("finish_review_required"):
        properties["continuation_question"] = {
            "type": "string",
            "description": "Optional untested spoken question if early finish is declined; otherwise empty string.",
        }
    if state.get("answer_context"):
        properties["answer_decision"] = _nullable_enum(decisions)
        properties["unresolved_aspect"] = {
            "type": "string",
            "description": "Concrete unresolved rubric aspect ONLY when answer_decision='probe'; otherwise empty string.",
        }
        properties["decision_reason"] = {
            "type": "string",
            "description": "Concise internal reason (<=240 chars) for the decision on the saved answer.",
        }
    properties["spoken_text"] = {
        "type": "string",
        "description": (
            "ONLY the words spoken aloud to the candidate. Empty string ONLY when action='listen'. "
            "For ask, probe, or move_on, speak a continuing question (no farewell or closing); "
            "farewell/closing language is ONLY allowed when action='finish'."
        ),
    }
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": properties,
        "required": list(properties),
    }


class DraftPlan(Plan):
    competencies: list[Competency] = Field(default_factory=list, max_length=12)


class SetupRequest(Model):
    description: str = Field(default="", max_length=6000)
    job_description: str = Field(default="", max_length=12000)
    current: DraftPlan
    revision: int = Field(default=0, ge=0)
    refine: bool = False

    @model_validator(mode="after")
    def useful_input(self):
        if len((self.description + self.job_description).strip()) < (3 if self.refine else 10):
            raise ValueError("Describe the interview or attach a readable job description.")
        return self


class PlanProposal(Model):
    plan: Plan
    assumptions: list[str] = Field(default_factory=list, max_length=12)


class PlanEdit(Model):
    target: Literal["plan", "competencies", "questions"]
    operation: Literal["set", "add", "remove"] = "set"
    id: str | None = None
    field: str | None = None
    value: str | int | float | bool | list[str] | Competency | Question | None = None


class PlanRefinement(Model):
    edits: list[PlanEdit] = Field(max_length=40)
    assumptions: list[str] = Field(default_factory=list, max_length=12)


class SetupSuggestion(Model):
    role: str = Field(min_length=1, max_length=120)
    level: str = Field(min_length=1, max_length=80)
    context: str = Field(max_length=6000)
    duration_seconds: int = Field(ge=1, le=1800)
    competencies: list[Competency] = Field(min_length=1, max_length=12)
    difficulty: str = Field(max_length=200)
    tone: str = Field(max_length=200)
    follow_up_depth: int = Field(ge=0, le=8)
    guidance: str = Field(max_length=4000)
    assumptions: list[str] = Field(max_length=12)

    @model_validator(mode="after")
    def unique_competencies(self):
        if len({c.id for c in self.competencies}) != len(self.competencies):
            raise ValueError("Competency IDs must be unique.")
        return self


class Evidence(Model):
    turn_id: str
    quote: str = Field(min_length=1, max_length=2000)
    supports: str = Field(min_length=1, max_length=1500)
    kind: Literal["supporting", "conflicting"] = "supporting"


class Assessment(Model):
    competency_id: str
    rating: Literal["below", "meets", "exceeds", "insufficient_evidence"]
    coverage: Literal["untested", "partial", "covered"]
    summary: str = Field(min_length=1, max_length=2000)
    evidence: list[Evidence] = Field(default_factory=list, max_length=12)
    next_question: str = Field(default="", max_length=1000)


class Qualification(Model):
    requirement: str
    status: Literal["self_reported", "missing", "uncertain"]
    turn_id: str | None = None
    quote: str | None = None


class Evaluation(Model):
    summary: str = Field(min_length=1, max_length=3000)
    strengths: list[str] = Field(default_factory=list, max_length=10)
    gaps: list[str] = Field(default_factory=list, max_length=10)
    assessments: list[Assessment]
    qualifications: list[Qualification] = Field(default_factory=list)
    needs_review: list[str] = Field(default_factory=list)


class ConditionEvidence(Model):
    condition: str = Field(
        min_length=1,
        max_length=2000,
        description="A mandatory condition of the published description; preserve the meaning and scope.",
    )
    basis: Literal["direct", "equivalent", "inferred", "missing", "contradicted", "interviewer_only"]
    evidence: list[Evidence] = Field(default_factory=list, max_length=12)
    gap_independent: bool = Field(
        default=False,
        description="True only after verifying the quoted claim does not depend on missing speech, cut boundaries, or an unfinished correction.",
    )


class CompletionTargetCheck(Model):
    competency_id: str
    anchor: Literal["expectation", "meets", "exceeds"]
    disposition: Literal["supported", "ceiling", "declined", "unavailable"]
    conditions: list[ConditionEvidence] = Field(min_length=1, max_length=12)
    question_ids: list[str] = Field(default_factory=list, max_length=6)


class CompletionAudit(Model):
    decision: Literal["continue", "finish"]
    competency_id: str | None = None
    anchor: Literal["expectation", "meets", "exceeds"] | None = None
    question: str = Field(default="", max_length=500)
    reason: str = Field(min_length=12, max_length=600)
    checks: list[CompletionTargetCheck] = Field(default_factory=list, max_length=36)


class AuditCheck(Model):
    target: Literal["criterion", "qualification"]
    identity: str
    description: str
    conditions: list[ConditionEvidence] = Field(min_length=1, max_length=20)
    reviewed_turn_ids: list[str] = Field(
        default_factory=list,
        max_length=200,
        description="For insufficient evidence: IDs of ALL supplied reliable candidate answers reviewed.",
    )
    lower_levels_considered: list[int] = Field(default_factory=list, max_length=5)
    missing_conditions: list[str] = Field(
        default_factory=list,
        max_length=20,
        description="For insufficient evidence: explain the specific unsupported rubric conditions after considering all published levels and the available descriptive reasoning.",
    )


class AuditRejection(Model):
    target: Literal["criterion", "qualification", "report"]
    identity: str
    reason: str = Field(min_length=1, max_length=2000)


class EvidenceAudit(Model):
    unsupported: list[str | AuditRejection] = Field(default_factory=list)
    checks: list[AuditCheck] = Field(default_factory=list, max_length=32)


class NumericAssessment(Model):
    competency_id: str
    status: Literal["assessed", "insufficient_evidence"]
    rating: int | None = Field(default=None, ge=0, le=4, strict=True)
    summary: str = Field(min_length=1, max_length=2000)
    evidence: list[Evidence] = Field(default_factory=list, max_length=12)
    next_question: str = Field(default="", max_length=1000)

    @model_validator(mode="after")
    def consistent_status(self):
        if (self.status == "assessed") != (self.rating is not None):
            raise ValueError("Only assessed criteria have a numeric rating.")
        return self


class NumericEvaluation(Evaluation):
    rubric_version: Literal[2] = 2
    assessments: list[NumericAssessment]


class SpanEvidence(Model):
    span_ids: list[str] = Field(min_length=1, max_length=12)
    supports: str = Field(min_length=1, max_length=1500)
    kind: Literal["supporting", "conflicting"] = "supporting"


class SpanQualification(Model):
    requirement: str
    status: Literal["self_reported", "missing", "uncertain"]
    span_ids: list[str] = Field(default_factory=list, max_length=6)


class SpanAssessment(Model):
    competency_id: str
    status: Literal["assessed", "insufficient_evidence"]
    rating: int | None = Field(default=None, ge=0, le=4, strict=True)
    summary: str = Field(min_length=1, max_length=2000)
    evidence: list[SpanEvidence] = Field(default_factory=list, max_length=12)
    next_question: str = Field(default="", max_length=1000)

    @model_validator(mode="after")
    def consistent_status(self):
        if (self.status == "assessed") != (self.rating is not None):
            raise ValueError("Only assessed criteria have a numeric rating.")
        return self


class SpanEvaluation(Model):
    rubric_version: Literal[2] = 2
    summary: str = Field(min_length=1, max_length=3000)
    strengths: list[str] = Field(default_factory=list, max_length=10)
    gaps: list[str] = Field(default_factory=list, max_length=10)
    assessments: list[SpanAssessment]
    qualifications: list[SpanQualification] = Field(default_factory=list)
    needs_review: list[str] = Field(default_factory=list)


class SpanConditionEvidence(Model):
    condition: str = Field(
        min_length=1,
        max_length=2000,
        description="A mandatory condition of the published description; preserve the meaning and scope.",
    )
    basis: Literal["direct", "equivalent", "inferred", "missing", "contradicted", "interviewer_only"]
    span_ids: list[str] = Field(default_factory=list, max_length=12)
    supports: str = Field(default="", max_length=1500)
    gap_independent: bool = Field(
        default=False,
        description="True only after verifying the cited spans do not depend on missing speech, cut boundaries, or an unfinished correction.",
    )


class SpanAuditCheck(Model):
    target: Literal["criterion", "qualification"]
    identity: str
    description: str
    conditions: list[SpanConditionEvidence] = Field(min_length=1, max_length=20)
    reviewed_turn_ids: list[str] = Field(default_factory=list, max_length=200)
    lower_levels_considered: list[int] = Field(default_factory=list, max_length=5)
    missing_conditions: list[str] = Field(default_factory=list, max_length=20)


class SpanAudit(Model):
    unsupported: list[str | AuditRejection] = Field(default_factory=list)
    checks: list[SpanAuditCheck] = Field(default_factory=list, max_length=32)


class ScoreSummary(Model):
    complete: bool
    coverage: float
    earned: float
    final_score: float | None
    possible_min: float
    possible_max: float
    critical_flags: list[str]
    unresolved: list[str]
    weights: dict[str, float]


class NumericReport(NumericEvaluation):
    scoring: ScoreSummary


class AnalysisInput(Model):
    schema_version: Literal[1] = 1
    attempt_id: str
    plan_version_id: str
    source_turn_id: str
    revision: int
    transcript: list[dict]


class AnalysisResult(Model):
    schema_version: Literal[1] = 1
    attempt_id: str
    plan_version_id: str
    source_turn_id: str
    revision: int
    evidence: list[Evidence] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)
    suggested_probe: str | None = None


class Consent(Model):
    accepted: Literal[True]
    disclosure_version: Literal["2026-12-v1", "2026-12-v2"]
    display_name: str | None = Field(default=None, max_length=120)

    @field_validator("display_name")
    @classmethod
    def clean_display_name(cls, value):
        if value is None:
            return None
        return " ".join(value.split()) or None

    @model_validator(mode="after")
    def name_disclosure(self):
        if self.display_name and self.disclosure_version != "2026-12-v2":
            raise ValueError("Display names require the updated disclosure.")
        return self


class Decision(Model):
    outcome: Literal["advance", "reject", "needs_review"]
    note: str = Field(default="", max_length=4000)
