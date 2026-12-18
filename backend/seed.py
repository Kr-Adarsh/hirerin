from backend.models import Competency, Plan, Question


def example_plan():
    return Plan(
        role="Backend Engineer",
        level="Mid-level",
        duration_seconds=360,
        context="Build and operate reliable checkout services. Explore concrete failure cases and trade-offs.",
        competencies=[
            Competency(
                id="reliable-writes",
                name="Reliable writes and retries",
                expectation="Explain concurrency-safe database writes, external-provider idempotency and reconciliation.",
                below="Relies on a check before a write without addressing races or partial failure.",
                meets="Uses a durable unique key or atomic write and provider idempotency to make retries safe.",
                exceeds="Also explains recovery after uncertain external outcomes, reconciliation and relevant trade-offs.",
            )
        ],
        questions=[
            Question(
                id="checkout-retry",
                verbatim=True,
                expected_seconds=120,
                text="A checkout request times out. How would you prevent a retry from charging the customer twice?",
            )
        ],
    )
