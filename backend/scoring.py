from fractions import Fraction
from typing import Literal

from backend.models import NumericEvaluation, Plan, ScoreSummary

AssessmentLabel = Literal[
    "Incomplete", "Needs review", "Mixed evidence", "Strong", "Prepared", "Developing", "Significant gaps"
]


def assessment_label(report, status):
    session = {
        "active": "In progress",
        "in_progress": "In progress",
        "ready": "Not started",
        "not_started": "Not started",
        "processing": "Processing",
        "report_failed": "Failed",
        "failed": "Failed",
    }
    if status in session:
        return session[status]
    if not report:
        return "Incomplete"
    score = report.get("scoring")
    if not score:
        ratings = report.get("assessments", [])
        return str(ratings[0]["rating"]).replace("_", " ") if len(ratings) == 1 else "Legacy assessment"
    if not score["complete"] or score["final_score"] is None or score.get("unresolved"):
        return "Incomplete"
    if score["critical_flags"]:
        return "Needs review"
    value = score["final_score"]
    if value >= 75 and any(
        a.get("status") == "assessed" and isinstance(a.get("rating"), int) and a["rating"] < 3
        for a in report.get("assessments", [])
    ):
        return "Mixed evidence"
    if value >= 87.5:
        return "Strong"
    if value >= 75:
        return "Prepared"
    if value >= 50:
        return "Developing"
    return "Significant gaps"


def summarize(plan: Plan, report: NumericEvaluation) -> ScoreSummary:
    if plan.rubric_version != 2:
        raise ValueError("Legacy ratings cannot be converted to numeric scores.")
    ids = [a.competency_id for a in report.assessments]
    if len(ids) != len(set(ids)) or not set(ids) <= {c.id for c in plan.competencies}:
        raise ValueError("Assess only distinct frozen criteria.")
    total = sum(Fraction(str(c.weight)) for c in plan.competencies)
    weights = {c.id: 100 * Fraction(str(c.weight)) / total for c in plan.competencies}
    assessed = {a.competency_id: a.rating for a in report.assessments if a.status == "assessed"}
    coverage = sum((weights[i] for i in assessed), Fraction())
    earned = sum((weights[i] * rating / 4 for i, rating in assessed.items()), Fraction())
    unresolved = [c.id for c in plan.competencies if c.id not in assessed]
    return ScoreSummary(
        complete=not unresolved,
        coverage=float(coverage),
        earned=float(earned),
        final_score=float(earned) if not unresolved else None,
        possible_min=float(earned),
        possible_max=float(earned + 100 - coverage),
        critical_flags=[
            c.id for c in plan.competencies if c.critical and (c.id not in assessed or assessed[c.id] < 3)
        ],
        unresolved=unresolved,
        weights={i: float(w) for i, w in weights.items()},
    )
