from fractions import Fraction

from backend.models import NumericEvaluation, Plan, ScoreSummary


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
