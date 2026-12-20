import pytest
from pydantic import ValidationError

from backend.evaluation import audit_errors, rating_checks
from backend.models import (
    Assessment,
    AuditCheck,
    ConditionEvidence,
    Evaluation,
    Evidence,
    EvidenceAudit,
    NumericAssessment,
    NumericEvaluation,
    Plan,
    Qualification,
)
from backend.seed import example_plan

QUOTE_DB = "I insert the order with a durable unique key"
QUOTE_IDEMPOTENCY = "pass an idempotency key to the payment provider"
QUOTE_QUAL = "five years of backend Python experience"
UNRELIABLE_QUOTE = "We also use an outbox and reconciliation job."
INTERVIEWER_QUOTE = "How would you prevent a retry from charging the customer twice?"
ANCHOR_ATTRS = {0: "below", 1: "limited", 2: "partial", 3: "meets", 4: "exceeds"}
MEETS_COND_1 = "Uses a durable unique key or atomic write"
MEETS_COND_2 = "and provider idempotency to make retries safe."


def make_turns() -> list[dict]:
    return [
        {
            "id": "turn-i1",
            "speaker": "interviewer",
            "text": f"A checkout request times out. {INTERVIEWER_QUOTE}",
            "heard_text": f"A checkout request times out. {INTERVIEWER_QUOTE}",
            "elapsed_ms": 500,
            "delivery": "final",
            "metadata": {},
        },
        {
            "id": "turn-c1",
            "speaker": "candidate",
            "text": (f"{QUOTE_DB} and {QUOTE_IDEMPOTENCY} so retries are safe. I also have {QUOTE_QUAL}."),
            "elapsed_ms": 2000,
            "delivery": "final",
            "metadata": {},
        },
        {
            "id": "turn-c2",
            "speaker": "candidate",
            "text": UNRELIABLE_QUOTE,
            "elapsed_ms": 3000,
            "delivery": "final",
            "metadata": {"uncertain": True},
        },
        {
            "id": "turn-c3",
            "speaker": "candidate",
            "text": UNRELIABLE_QUOTE,
            "elapsed_ms": 3500,
            "delivery": "final",
            "metadata": {"completion_state": "incomplete"},
        },
    ]


def make_v2_plan(*, qualifications: list[str] | None = None) -> Plan:
    base = example_plan()
    comp = base.competencies[0].model_copy(
        update={
            "limited": "Mentions retries or unique keys without explaining race safety.",
            "partial": "Uses a durable unique key locally without provider idempotency.",
        }
    )
    return Plan(
        **{
            **base.model_dump(),
            "rubric_version": 2,
            "competencies": [comp.model_dump()],
            "qualifications": list(qualifications or ()),
        }
    )


def make_v2_report(
    *,
    rating: int | None = 3,
    status: str = "assessed",
    qualifications: list[Qualification] | None = None,
) -> NumericEvaluation:
    evidence = (
        [Evidence(turn_id="turn-c1", quote=QUOTE_DB, supports="durable unique write")]
        if status == "assessed"
        else []
    )
    next_question = "" if status == "assessed" else "How do you guarantee provider idempotency?"
    return NumericEvaluation(
        summary="Candidate explained retry safety.",
        assessments=[
            NumericAssessment(
                competency_id="reliable-writes",
                status=status,
                rating=rating,
                summary="Uses unique key and provider idempotency." if status == "assessed" else "Untested.",
                evidence=evidence,
                next_question=next_question,
            )
        ],
        qualifications=list(qualifications or ()),
    )


def make_criterion_check(
    plan: Plan,
    *,
    rating: int = 3,
    identity: str = "reliable-writes",
    description: str | None = None,
    basis_pair: tuple[str, str] = ("direct", "equivalent"),
    second_evidence: list[Evidence] | None = None,
    second_counterexample: str | None = None,
) -> AuditCheck:
    comp = plan.competencies[0]
    expected_desc = getattr(comp, ANCHOR_ATTRS[rating]) if description is None else description
    if expected_desc == comp.meets:
        cond1, cond2 = MEETS_COND_1, MEETS_COND_2
    else:
        words = expected_desc.split()
        mid = max(1, len(words) // 2)
        cond1, cond2 = " ".join(words[:mid]), " ".join(words[mid:])
    db_ev = [Evidence(turn_id="turn-c1", quote=QUOTE_DB, supports="durable unique key")]
    idem_ev = (
        [Evidence(turn_id="turn-c1", quote=QUOTE_IDEMPOTENCY, supports="provider idempotency")]
        if second_evidence is None
        else second_evidence
    )
    return AuditCheck(
        target="criterion",
        identity=identity,
        description=expected_desc,
        conditions=[
            ConditionEvidence(
                counterexample=None,
                condition=cond1,
                basis=basis_pair[0],
                evidence=db_ev,
            ),
            ConditionEvidence(
                counterexample=second_counterexample,
                condition=cond2,
                basis=basis_pair[1],
                evidence=idem_ev,
            ),
        ],
    )


@pytest.mark.parametrize(
    ("rating", "attr"),
    [(0, "below"), (1, "limited"), (2, "partial"), (3, "meets"), (4, "exceeds")],
)
def test_rating_checks_selects_published_anchor_description(rating: int, attr: str):
    plan = make_v2_plan()
    report = make_v2_report(rating=rating)
    checks = rating_checks(plan, report)
    assert checks == [
        {
            "criterion_id": "reliable-writes",
            "selected_description": getattr(plan.competencies[0], attr),
            "candidate_evidence": [e.model_dump() for e in report.assessments[0].evidence],
        }
    ]


def test_insufficient_evidence_requires_no_rating_check():
    plan = make_v2_plan()
    report = make_v2_report(rating=None, status="insufficient_evidence")
    assert rating_checks(plan, report) == []
    assert audit_errors(EvidenceAudit(), plan, report, make_turns()) == []


@pytest.mark.parametrize(
    "basis_pair",
    [("direct", "direct"), ("equivalent", "equivalent"), ("direct", "equivalent")],
)
def test_audit_accepts_direct_and_equivalent_condition_support(basis_pair: tuple[str, str]):
    plan = make_v2_plan()
    report = make_v2_report(rating=3)
    audit = EvidenceAudit(checks=[make_criterion_check(plan, rating=3, basis_pair=basis_pair)])
    assert audit_errors(audit, plan, report, make_turns()) == []


@pytest.mark.parametrize("basis", ["direct", "equivalent"])
def test_audit_rejects_concrete_counterexample_even_with_direct_or_equivalent_basis(basis: str):
    plan = make_v2_plan()
    report = make_v2_report(rating=3)
    counterexample = "The client could generate a fresh idempotency key on each retry."
    audit = EvidenceAudit(
        checks=[
            make_criterion_check(
                plan,
                rating=3,
                basis_pair=("direct", basis),
                second_counterexample=counterexample,
            )
        ]
    )
    errors = audit_errors(audit, plan, report, make_turns())
    assert errors == [
        f"reliable-writes: {MEETS_COND_2} is not established: {counterexample} "
        "Choose the supported lower level or leave untested evidence unassessed."
    ]


def test_condition_summaries_need_not_concatenate_to_literal_anchor_text():
    frozen, report = make_v2_plan(), make_v2_report(rating=3)
    check = make_criterion_check(frozen, rating=3)
    check.conditions[0].condition = "Durable operation uniqueness"
    check.conditions[1].condition = "The same provider key protects repeated attempts"
    # The complete published target remains exact; punctuation in an auditor's
    # condition summary must not erase otherwise validated evidence.
    assert check.description == frozen.competencies[0].meets
    assert audit_errors(EvidenceAudit(checks=[check]), frozen, report, make_turns()) == []


@pytest.mark.parametrize("bad_basis", ["inferred", "missing", "contradicted", "interviewer_only"])
def test_audit_rejects_unsupported_condition_basis_even_with_exact_quote(bad_basis: str):
    plan = make_v2_plan()
    report = make_v2_report(rating=3)
    audit = EvidenceAudit(checks=[make_criterion_check(plan, rating=3, basis_pair=("direct", bad_basis))])
    errors = audit_errors(audit, plan, report, make_turns())
    assert errors == [
        f"reliable-writes: {MEETS_COND_2} has only {bad_basis} support; "
        "choose the demonstrated level or leave untested evidence unassessed."
    ]


@pytest.mark.parametrize("case", ["omitted", "duplicate", "unknown"])
def test_audit_rejects_omitted_duplicate_and_unknown_target_checks(case: str):
    plan = make_v2_plan()
    report = make_v2_report(rating=3)
    valid = make_criterion_check(plan, rating=3)
    if case == "omitted":
        checks = []
    elif case == "duplicate":
        checks = [valid, valid]
    else:
        checks = [valid, make_criterion_check(plan, rating=3, identity="unknown-criterion")]
    errors = audit_errors(EvidenceAudit(checks=checks), plan, report, make_turns())
    assert "Audit every assessed criterion and self-reported qualification exactly once." in errors
    if case == "unknown":
        assert "Audit the exact published description for unknown-criterion." in errors


@pytest.mark.parametrize(
    "wrong_description",
    [
        "Uses a durable unique key locally without provider idempotency.",
        "Uses a durable unique key.",
    ],
)
def test_audit_rejects_incorrect_selected_description(wrong_description: str):
    plan = make_v2_plan()
    report = make_v2_report(rating=3)
    audit = EvidenceAudit(checks=[make_criterion_check(plan, rating=3, description=wrong_description)])
    errors = audit_errors(audit, plan, report, make_turns())
    assert errors == ["Audit the exact published description for reliable-writes."]


@pytest.mark.parametrize(
    ("bad_evidence", "expected_error"),
    [
        ([], f"reliable-writes: cite candidate evidence for {MEETS_COND_2}."),
        (
            [Evidence(turn_id="turn-c2", quote=UNRELIABLE_QUOTE, supports="idempotency")],
            "reliable-writes: condition evidence must be an exact reliable candidate quote.",
        ),
        (
            [Evidence(turn_id="turn-c3", quote=UNRELIABLE_QUOTE, supports="idempotency")],
            "reliable-writes: condition evidence must be an exact reliable candidate quote.",
        ),
        (
            [Evidence(turn_id="turn-i1", quote=INTERVIEWER_QUOTE, supports="idempotency")],
            "reliable-writes: condition evidence must be an exact reliable candidate quote.",
        ),
        (
            [
                Evidence(
                    turn_id="turn-c1",
                    quote="I use a Stripe idempotency header.",
                    supports="idempotency",
                )
            ],
            "reliable-writes: condition evidence must be an exact reliable candidate quote.",
        ),
        (
            [Evidence(turn_id="turn-missing", quote=QUOTE_IDEMPOTENCY, supports="idempotency")],
            "reliable-writes: condition evidence must be an exact reliable candidate quote.",
        ),
    ],
)
def test_audit_rejects_missing_and_invalid_condition_evidence(
    bad_evidence: list[Evidence], expected_error: str
):
    plan = make_v2_plan()
    report = make_v2_report(rating=3)
    audit = EvidenceAudit(checks=[make_criterion_check(plan, rating=3, second_evidence=bad_evidence)])
    assert audit_errors(audit, plan, report, make_turns()) == [expected_error]


def test_self_reported_qualification_passes_with_explicit_direct_check():
    req = "5+ years backend Python"
    plan = make_v2_plan(qualifications=[req])
    report = make_v2_report(
        rating=3,
        qualifications=[
            Qualification(requirement=req, status="self_reported", turn_id="turn-c1", quote=QUOTE_QUAL)
        ],
    )
    qual_check = AuditCheck(
        target="qualification",
        identity=req,
        description=req,
        conditions=[
            ConditionEvidence(
                counterexample=None,
                condition=req,
                basis="direct",
                evidence=[Evidence(turn_id="turn-c1", quote=QUOTE_QUAL, supports="tenure")],
            )
        ],
    )
    audit = EvidenceAudit(checks=[make_criterion_check(plan, rating=3), qual_check])
    assert audit_errors(audit, plan, report, make_turns()) == []


def test_self_reported_qualification_rejects_concrete_counterexample():
    req = "5+ years backend Python"
    plan = make_v2_plan(qualifications=[req])
    report = make_v2_report(
        rating=3,
        qualifications=[
            Qualification(requirement=req, status="self_reported", turn_id="turn-c1", quote=QUOTE_QUAL)
        ],
    )
    counterexample = "The five years could be academic or part-time rather than production tenure."
    qual_check = AuditCheck(
        target="qualification",
        identity=req,
        description=req,
        conditions=[
            ConditionEvidence(
                counterexample=counterexample,
                condition=req,
                basis="direct",
                evidence=[Evidence(turn_id="turn-c1", quote=QUOTE_QUAL, supports="tenure")],
            )
        ],
    )
    audit = EvidenceAudit(checks=[make_criterion_check(plan, rating=3), qual_check])
    assert audit_errors(audit, plan, report, make_turns()) == [
        f"{req}: {req} is not established: {counterexample} "
        "Choose the supported lower level or leave untested evidence unassessed."
    ]


@pytest.mark.parametrize("case", ["omitted", "missing", "inferred"])
def test_self_reported_qualification_rejects_omitted_missing_and_inferred(case: str):
    req = "5+ years backend Python"
    plan = make_v2_plan(qualifications=[req])
    report = make_v2_report(
        rating=3,
        qualifications=[
            Qualification(requirement=req, status="self_reported", turn_id="turn-c1", quote=QUOTE_QUAL)
        ],
    )
    checks = [make_criterion_check(plan, rating=3)]
    if case != "omitted":
        checks.append(
            AuditCheck(
                target="qualification",
                identity=req,
                description=req,
                conditions=[
                    ConditionEvidence(
                        counterexample=None,
                        condition=req,
                        basis=case,
                        evidence=[Evidence(turn_id="turn-c1", quote=QUOTE_QUAL, supports="tenure")],
                    )
                ],
            )
        )
    errors = audit_errors(EvidenceAudit(checks=checks), plan, report, make_turns())
    if case == "omitted":
        assert errors == ["Audit every assessed criterion and self-reported qualification exactly once."]
    else:
        assert errors == [
            f"{req}: {req} has only {case} support; "
            "choose the demonstrated level or leave untested evidence unassessed."
        ]


@pytest.mark.parametrize(
    "unsupported",
    [[], ["Meets requires provider idempotency evidence."]],
)
def test_legacy_v1_audit_uses_unsupported_list_authoritatively(unsupported: list[str]):
    plan = example_plan()
    report = Evaluation(
        summary="Legacy assessment.",
        assessments=[
            Assessment(
                competency_id="reliable-writes",
                rating="meets",
                coverage="covered",
                summary="Covered retries.",
                evidence=[Evidence(turn_id="turn-c1", quote=QUOTE_DB, supports="durable write")],
            )
        ],
    )
    audit = EvidenceAudit(unsupported=unsupported)
    assert audit_errors(audit, plan, report, make_turns()) == unsupported


@pytest.mark.parametrize(
    "unsupported",
    [[], ["Meets requires provider idempotency evidence."]],
)
def test_legacy_v1_audit_ignores_v2_checks_and_counterexamples(unsupported: list[str]):
    plan = example_plan()
    report = Evaluation(
        summary="Legacy assessment.",
        assessments=[
            Assessment(
                competency_id="reliable-writes",
                rating="meets",
                coverage="covered",
                summary="Covered retries.",
                evidence=[Evidence(turn_id="turn-c1", quote=QUOTE_DB, supports="durable write")],
            )
        ],
    )
    audit = EvidenceAudit(
        unsupported=unsupported,
        checks=[
            AuditCheck(
                target="criterion",
                identity="reliable-writes",
                description=plan.competencies[0].meets,
                conditions=[
                    ConditionEvidence(
                        counterexample="A retry could use a new idempotency key.",
                        condition="provider idempotency",
                        basis="direct",
                        evidence=[
                            Evidence(turn_id="turn-c1", quote=QUOTE_IDEMPOTENCY, supports="idempotency")
                        ],
                    )
                ],
            )
        ],
    )
    assert audit_errors(audit, plan, report, make_turns()) == unsupported


def test_v2_audit_preserves_unsupported_list_alongside_valid_checks():
    plan = make_v2_plan()
    report = make_v2_report(rating=3)
    audit = EvidenceAudit(
        unsupported=["Summary overstates failover coverage."],
        checks=[make_criterion_check(plan, rating=3)],
    )
    assert audit_errors(audit, plan, report, make_turns()) == ["Summary overstates failover coverage."]


@pytest.mark.parametrize(
    ("factory", "expected_error_type"),
    [
        (lambda: EvidenceAudit(unsupported=[], unexpected=True), "extra_forbidden"),
        (
            lambda: ConditionEvidence(
                counterexample=None, condition="idempotency", basis="direct", unexpected=True
            ),
            "extra_forbidden",
        ),
        (
            lambda: ConditionEvidence(counterexample=None, condition="idempotency", basis="plausible"),
            "literal_error",
        ),
        (
            lambda: ConditionEvidence(condition="idempotency", basis="direct"),
            "missing",
        ),
        (
            lambda: AuditCheck(
                target="criterion",
                identity="reliable-writes",
                description="desc",
                conditions=[],
            ),
            "too_short",
        ),
        (
            lambda: NumericAssessment(
                competency_id="reliable-writes",
                status="assessed",
                rating="3",
                summary="Coerced string rating must fail.",
            ),
            "int_type",
        ),
        (
            lambda: NumericAssessment(
                competency_id="reliable-writes",
                status="assessed",
                rating=True,
                summary="Boolean rating must fail.",
            ),
            "int_type",
        ),
        (
            lambda: NumericAssessment(
                competency_id="reliable-writes",
                status="assessed",
                rating=None,
                summary="Missing rating for assessed status.",
            ),
            "value_error",
        ),
    ],
)
def test_pydantic_audit_and_numeric_schemas_remain_strict(factory, expected_error_type: str):
    with pytest.raises(ValidationError) as exc_info:
        factory()
    assert expected_error_type in {err["type"] for err in exc_info.value.errors()}


@pytest.mark.parametrize("reference", ["e0", "unknown-reference"])
def test_audit_reference_resolves_only_an_existing_exact_candidate_citation(reference):
    frozen, report = make_v2_plan(), make_v2_report(rating=3)
    check = make_criterion_check(frozen, rating=3)
    check.conditions[0].evidence = [reference]
    errors = audit_errors(EvidenceAudit(checks=[check]), frozen, report, make_turns())
    if reference == "e0":
        assert errors == []
    else:
        assert errors == ["reliable-writes: unknown audit citation reference."]


def test_audit_reference_cannot_make_an_invalid_report_quote_reliable():
    frozen, report = make_v2_plan(), make_v2_report(rating=3)
    report.assessments[0].evidence[0].quote = "An invented guarantee."
    check = make_criterion_check(frozen, rating=3)
    check.conditions[0].evidence = ["e0"]
    assert audit_errors(EvidenceAudit(checks=[check]), frozen, report, make_turns()) == [
        "reliable-writes: condition evidence must be an exact reliable candidate quote."
    ]
