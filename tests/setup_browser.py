"""Transient setup/refinement acceptance with controlled synthetic API responses."""

import copy
import os
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import expect, sync_playwright
from pydantic import ValidationError

from backend.models import Plan
from backend.seed import example_plan


def main():
    origin = os.getenv("WORKSPACE_ORIGIN", "http://localhost:3001")
    proposed = example_plan().model_dump()
    proposed.update(rubric_version=2, role="AI Engineer", level="Junior", duration_seconds=300)
    proposed["competencies"][0].update(
        name="Practical debugging",
        limited="Names a tool without explaining its use.",
        partial="Explains a local diagnostic step.",
        weight=2,
    )
    proposed["questions"][0].update(
        text="Describe a practical problem you investigated.",
        competency_ids=["reliable-writes"],
        expected_seconds=60,
    )
    proposed["questions"].append(
        dict(
            id="theory",
            text="Explain a technical concept.",
            verbatim=False,
            expected_seconds=60,
            competency_ids=["reliable-writes"],
        )
    )
    blank = {**copy.deepcopy(proposed), "role": "Untitled interview", "competencies": [], "questions": []}
    row = dict(
        id="setup",
        draft=blank,
        draft_revision=0,
        share_token=None,
        is_open=False,
        published_version=None,
        versions=[],
        attempts=[],
    )
    calls = []
    pending = []
    validations = []
    refinements = []
    errors = []
    control = {"hold": False, "fail": False, "field_error": False, "hold_validation": False, "proposal": None, "no_change": False}

    def proposal(body):
        if body.get("refine"):
            refinements.append(copy.deepcopy(body))
            value = copy.deepcopy(body["current"])
            if control["no_change"]:
                pass
            elif len(refinements) == 1:
                value["questions"][1]["text"] = "Debug a failed integration using concrete observations."
            else:
                value["questions"][1]["expected_seconds"] = 45
        else:
            value = copy.deepcopy(control["proposal"] or proposed)
        return {
            "plan": value,
            "revision": body["revision"],
            "changes": ["questions: theory"],
            "assumptions": ["Review proposed priorities."],
        }

    def route(request):
        path = urlparse(request.request.url).path
        method = request.request.method
        if path == "/api/auth/me":
            return request.fulfill(json={"name": "Synthetic recruiter", "email": "synthetic@example.test"})
        if path == "/api/health":
            return request.fulfill(json={"google_configured": True})
        if path == "/api/setup/jd":
            if request.request.url.endswith("invalid.pdf"):
                return request.fulfill(
                    status=422, json={"detail": "Unreadable or scanned PDF. Paste job text instead."}
                )
            return request.fulfill(
                json={"text": "Synthetic junior AI engineer role. Five-minute practical screen."}
            )
        if path == "/api/setup/suggest":
            body = request.request.post_data_json
            calls.append(copy.deepcopy(body))
            if control["field_error"]:
                return request.fulfill(
                    status=422,
                    json={
                        "detail": [
                            {
                                "loc": ["body", "current", "competencies", 0, "partial"],
                                "msg": "Please clarify this rating description.",
                                "type": "value_error",
                            }
                        ]
                    },
                )
            if control["hold"]:
                pending.append((request, body))
                return
            if control["fail"]:
                return request.fulfill(
                    status=503, json={"detail": "Synthetic provider unavailable. Your draft is unchanged."}
                )
            return request.fulfill(json=proposal(body))
        if path == "/api/setup/validate":
            body = request.request.post_data_json
            if control["hold_validation"]:
                validations.append((request, body))
                return
            try:
                validated = Plan.model_validate(body)
                if validated.publish_warnings():
                    raise ValueError("Time plan does not fit")
            except (ValidationError, ValueError):
                return request.fulfill(
                    status=422,
                    json={"detail": "Invalid merged mappings or time plan. Your draft is unchanged."},
                )
            return request.fulfill(json=validated.model_dump())
        if path == "/api/interviews/setup/publish":
            row.update(
                published_plan=copy.deepcopy(row["draft"]),
                share_token="synthetic",
                published_version=1,
                is_open=True,
                versions=[{"id": "frozen", "number": 1}],
            )
            return request.fulfill(json={"version": 1, "url": origin + "/i/synthetic"})
        if path == "/api/interviews/setup":
            if method == "PUT":
                row["draft"] = request.request.post_data_json
                row["draft_revision"] += 1
            return request.fulfill(json=row)
        return request.fulfill(status=404, json={"detail": "Synthetic route"})

    output = Path("tests/artifacts/batch3")
    output.mkdir(exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(
            executable_path="/usr/bin/google-chrome", headless=True, args=["--no-sandbox"]
        )
        context = browser.new_context(viewport={"width": 1366, "height": 900})
        context.route("**/api/**", route)
        page = context.new_page()
        def record_error(error):
            errors.append(str(error))
            print(f"Browser error: {error}", flush=True)

        page.on("pageerror", record_error)
        page.goto(origin + "/interviews/setup")
        auto = page.locator("details.panel.advanced").first
        auto.locator("summary").first.click()
        page.get_by_label("Attach JD").set_input_files(
            {"name": "synthetic.txt", "mimeType": "text/plain", "buffer": b"Synthetic junior AI role"}
        )
        expect(page.get_by_text("synthetic.txt", exact=False)).to_be_visible()
        page.get_by_label("Recruiter instructions").focus()
        page.keyboard.press("Tab")
        expect(page.get_by_label("Attach JD")).to_be_focused()
        expect(page.get_by_label("Job description (optional)")).to_have_count(0)
        time = page.get_by_label("Time cap (minutes, up to 30)", exact=True)
        time.fill("")
        page.get_by_role("button", name="Suggest a plan", exact=True).click()
        expect(auto.locator("p.error")).to_contain_text("Time cap")
        expect(time).to_be_focused()
        assert time.evaluate(
            "el => !el.validity.valid && el.closest('form').classList.contains('validation-visible')"
        )
        assert calls == [], "Invalid input must not reach the model endpoint"
        time.fill("5")
        page.get_by_role("button", name="Suggest a plan", exact=True).click()
        preview = page.get_by_role("region", name="Plan preview")
        expect(preview.get_by_role("heading", name="Review the proposed changes")).to_be_visible()

        def inspect(group):
            summary = preview.get_by_text("Inspect proposed " + group, exact=True)
            if not summary.evaluate("el => el.parentElement.open"):
                summary.click()

        for group in [
            "interview style and guidance",
            "required questions and mappings",
            "qualifications",
            "role, level and context",
        ]:
            inspect(group)
        expect(preview.get_by_text("Tone", exact=True)).to_be_visible()
        expect(preview.get_by_text("Mapped criteria: Practical debugging", exact=False).first).to_be_visible()
        expect(preview.get_by_text("No qualifications proposed.", exact=True)).to_be_visible()
        expect(page.get_by_role("heading", name="Untitled interview", exact=True)).to_be_visible()
        assert calls[0]["job_description"].startswith("Synthetic junior AI engineer")
        page.get_by_label("Recruiter instructions", exact=True).fill(
            "Keep the five minute cap and first question. Replace theory with practical debugging."
        )
        page.get_by_role("button", name="Refine plan", exact=True).click()
        expect(preview.get_by_text("Debug a failed integration", exact=False)).to_be_visible()
        page.get_by_label("Recruiter instructions", exact=True).fill(
            "Keep the plan but shorten the second question estimate."
        )
        page.get_by_role("button", name="Refine plan", exact=True).click()
        expect(preview.get_by_text("Proposed: 45", exact=True)).to_be_visible()
        expect(page.get_by_label("Recruiter instructions", exact=True)).to_have_value(
            "Keep the plan but shorten the second question estimate."
        )
        assert len(refinements) == 2 and refinements[1]["current"]["questions"][1]["text"].startswith("Debug")
        assert all(not b["job_description"] for b in refinements)
        for label in [
            "Role, level and context",
            "Criteria and rating descriptions",
            "Required questions and mappings",
        ]:
            expect(preview.get_by_label(label, exact=True)).to_be_checked()
            preview.get_by_label(label, exact=True).check()
        expect(preview.get_by_label("Time cap", exact=True)).to_have_count(0)
        # Keep priorities separate: refining criteria must not silently change weights.
        preview.get_by_label("Weights, critical requirements and rationale", exact=True).uncheck()
        page.get_by_role("button", name="Apply selected changes").click()
        expect(page.get_by_role("heading", name="AI Engineer", exact=True)).to_be_visible()
        expect(preview).to_have_count(0)
        expect(auto.get_by_text("Save draft to keep these changes.", exact=False)).to_be_visible()
        expect(page.get_by_label("Recruiter instructions", exact=True)).to_have_value(
            "Keep the plan but shorten the second question estimate."
        )
        control["no_change"] = True
        page.get_by_role("button", name="Refine plan", exact=True).click()
        expect(preview.get_by_role("heading", name="No changes to apply")).to_be_visible()
        expect(preview.get_by_role("button", name="Apply selected changes")).to_have_count(0)
        control["no_change"] = False
        budget = page.get_by_role("heading", name="Time plan", exact=True).locator("..")
        expect(budget).to_contain_text("105 seconds estimated")
        expect(budget).to_contain_text("60s allowed for thinking and transitions")
        expect(budget).to_contain_text("135s available beyond the required plan")
        competency = page.locator("details.competency-editor").filter(
            has=page.get_by_label("2 · Partial", exact=False)
        ).first
        partial = competency.get_by_label("2 · Partial", exact=False)
        original = partial.input_value()
        partial.fill("   ")
        competency.locator("summary").click()
        before = len(calls)
        page.get_by_role("button", name="Suggest a plan", exact=True).click()
        expect(auto.locator("p.error")).to_contain_text("Competency 1")
        expect(partial).to_be_focused()
        assert competency.evaluate("el => el.open") and len(calls) == before
        partial.fill(original)
        control["field_error"] = True
        page.get_by_role("button", name="Suggest a plan", exact=True).click()
        expect(auto.locator("p.error")).to_contain_text("2 · Partial: Please clarify")
        expect(partial).to_be_focused()
        assert partial.evaluate("el => !el.validity.valid")
        control["field_error"] = False
        partial.fill(original + " Use a concrete observation.")
        assert partial.evaluate("el => el.validity.valid")
        page.get_by_label("Weight", exact=False).first.fill("5")
        advanced = page.locator("details.panel.advanced").filter(has_text="Advanced settings")
        advanced.locator("summary").first.click()
        estimate = page.get_by_label("Estimated seconds", exact=True).first
        estimate.fill("196")
        expect(page.get_by_text("Allow more breathing room", exact=True)).to_be_visible()
        expect(budget).to_contain_text("0s available beyond the required plan")
        estimate.fill("60")
        expect(page.get_by_text("Room for conversation", exact=True)).to_be_visible()
        page.get_by_label("Question or topic").first.fill("My manually reviewed first question.")
        page.get_by_role("button", name="Save draft", exact=True).click()
        expect(page.get_by_role("status")).to_contain_text("Draft saved")
        manual = copy.deepcopy(row["draft"])
        assert manual["questions"][1]["text"] == "Debug a failed integration using concrete observations."
        assert manual["questions"][1]["expected_seconds"] == 45
        control["hold"] = True
        page.get_by_role("button", name="Suggest a plan", exact=True).click()
        page.get_by_label("Role", exact=True).fill("Edited while generating")
        request, body = pending.pop()
        request.fulfill(json=proposal(body))
        control["hold"] = False
        expect(auto.locator("p.error")).to_contain_text("changed during generation")
        expect(page.get_by_role("heading", name="Edited while generating", exact=True)).to_be_visible()
        altered = copy.deepcopy(manual)
        altered.update(role="Unaccepted suggestion", duration_seconds=240)
        altered["competencies"][0]["weight"] = 9
        altered["questions"][0]["text"] = "Unaccepted question rewrite"
        control["proposal"] = altered
        page.get_by_role("button", name="Suggest a plan", exact=True).click()
        expect(preview).to_be_visible()
        control["fail"] = True
        page.get_by_role("button", name="Suggest a plan", exact=True).click()
        expect(auto.locator("p.error")).to_contain_text("provider unavailable")
        control["fail"] = False
        inspect("role, level and context")
        expect(preview.get_by_text("Unaccepted suggestion", exact=True)).to_be_visible()
        page.get_by_label("Attach JD").set_input_files(
            {"name": "invalid.pdf", "mimeType": "application/pdf", "buffer": b"bad PDF"}
        )
        expect(auto.locator("p.error")).to_contain_text("Paste job text")
        expect(preview).to_be_visible()
        preview.get_by_label("Time cap", exact=True).check()
        control["hold_validation"] = True
        page.get_by_role("button", name="Apply selected changes").click()
        page.get_by_label("Role", exact=True).fill("Edited while validating")
        request, body = validations.pop()
        request.fulfill(json=Plan.model_validate(body).model_dump())
        control["hold_validation"] = False
        expect(auto.locator("p.error")).to_contain_text("changed while validating")
        expect(page.get_by_role("heading", name="Edited while validating", exact=True)).to_be_visible()
        expect(page.get_by_label("Time cap (minutes, up to 30)", exact=True)).to_have_value("5")
        expect(preview).to_be_visible()
        page.get_by_label("Role", exact=True).fill("Edited while generating")
        page.get_by_role("button", name="Apply selected changes").click()
        expect(page.get_by_label("Time cap", exact=False).first).to_have_value("4")
        expect(page.get_by_label("Weight", exact=False).first).to_have_value("5")
        expect(page.get_by_label("Question or topic").first).to_have_value(
            "My manually reviewed first question."
        )
        expect(page.get_by_role("heading", name="Edited while generating", exact=True)).to_be_visible()
        page.get_by_role("button", name="Suggest a plan", exact=True).click()
        expect(preview).to_be_visible()
        for width, label in [(1366, "desktop"), (390, "mobile")]:
            page.set_viewport_size({"width": width, "height": 900})
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            page.screenshot(path=str(output / f"setup-preview-{label}.png"), full_page=True)
        page.get_by_label("Required qualifications", exact=False).fill("A manually added qualification.")
        empty = copy.deepcopy(altered)
        empty.update(questions=[], qualifications=[])
        control["proposal"] = empty
        page.get_by_role("button", name="Suggest a plan", exact=True).click()
        inspect("required questions and mappings")
        expect(preview.get_by_text("No required questions proposed.", exact=True)).to_be_visible()
        expect(preview.locator("p.notice").filter(has_text="required questions")).to_contain_text(
            "will clear"
        )
        expect(preview.locator("p.notice").filter(has_text="qualification")).to_contain_text("will clear")
        assert preview.locator('input[type="checkbox"]:checked').count() == 0
        preview.get_by_label("Qualifications", exact=True).check()
        page.get_by_role("button", name="Apply selected changes").click()
        expect(page.get_by_label("Required qualifications", exact=False)).to_have_value("")
        expect(page.get_by_label("Question or topic").first).to_have_value(
            "My manually reviewed first question."
        )
        page.get_by_role("button", name="Remove JD", exact=True).click()
        expect(page.get_by_text("synthetic.txt", exact=False)).to_have_count(0)
        expect(page.get_by_label("Recruiter instructions", exact=True)).to_have_value(
            "Keep the plan but shorten the second question estimate."
        )
        page.get_by_label("Recruiter instructions", exact=True).fill("")
        expect(page.get_by_role("button", name="Suggest a plan", exact=True)).to_be_disabled()
        page.get_by_label("Recruiter instructions").fill("A simple junior screening interview.")
        expect(page.get_by_role("button", name="Suggest a plan", exact=True)).to_be_enabled()
        page.get_by_role("button", name="Reset to saved").click()
        auto.locator("summary").first.click()
        expect(preview).to_have_count(0)
        expect(page.get_by_label("Job description (optional)")).to_have_count(0)
        expect(page.get_by_label("Recruiter instructions", exact=True)).to_have_value("")
        expect(page.get_by_text("synthetic.txt", exact=False)).to_have_count(0)
        page.get_by_role("button", name="Publish version").click()
        expect(page.get_by_role("heading", name="Frozen rubric")).to_be_visible()
        expect(page.get_by_label("Attach JD")).to_have_count(0)
        assert row["published_plan"] == manual and not errors, errors

        # A genuinely blank draft is populated without saving or publishing; undo cannot erase later edits.
        blank = dict(
            rubric_version=2,
            role="Untitled interview",
            level="Junior",
            context="",
            duration_seconds=300,
            language="en",
            competencies=[],
            qualifications=[],
            questions=[],
            difficulty="Match the stated level",
            tone="Calm, direct and attentive",
            follow_up_depth=3,
            guidance="",
        )
        row.update(
            draft=copy.deepcopy(blank),
            draft_revision=0,
            published_plan=None,
            published_version=None,
            share_token=None,
            is_open=False,
            versions=[],
        )
        control.update(proposal=proposed, hold=False, fail=False, field_error=False, hold_validation=False)
        page.goto(origin + "/interviews/setup")
        auto.locator("summary").first.click()
        assert auto.locator("textarea").count() == 1
        page.get_by_label("Recruiter instructions").fill("Generate a five-minute junior AI screening plan.")
        page.get_by_role("button", name="Generate draft", exact=True).click()
        expect(page.get_by_role("heading", name="AI Engineer", exact=True)).to_be_visible()
        assert row["draft"] == blank and not row["is_open"]
        page.get_by_role("button", name="Undo auto-configure").click()
        expect(page.get_by_role("heading", name="Untitled interview", exact=True)).to_be_visible()
        page.get_by_role("button", name="Generate draft", exact=True).click()
        expect(page.get_by_role("heading", name="AI Engineer", exact=True)).to_be_visible()
        page.get_by_label("Role", exact=True).fill("Preserved manual edit")
        expect(page.get_by_role("button", name="Undo auto-configure")).to_be_disabled()
        expect(page.get_by_text("Undo is disabled because manual edits", exact=False)).to_be_visible()
        page.goto(origin + "/interviews/setup")
        auto.locator("summary").first.click()
        page.get_by_label("Recruiter instructions").fill("Generate a five-minute junior AI screening plan.")
        control["hold_validation"] = True
        with page.expect_request("**/api/setup/validate"):
            page.get_by_role("button", name="Generate draft", exact=True).click()
        page.get_by_label("Role", exact=True).fill("Changed during blank validation")
        request, body = validations.pop()
        request.fulfill(json=Plan.model_validate(body).model_dump())
        control["hold_validation"] = False
        expect(auto.locator("p.error")).to_contain_text("changed while validating")
        expect(
            page.get_by_role("heading", name="Changed during blank validation", exact=True)
        ).to_be_visible()
        assert page.get_by_label("0 · Demonstrably incorrect", exact=False).count() == 0
        assert row["draft"] == blank and not errors, errors
        browser.close()
    print(
        "Setup browser passed: synthetic JD, two refinements, selective apply/manual preservation, stale and failed responses, upload error, reset/publish context clearing, keyboard and narrow layouts."
    )


if __name__ == "__main__":
    main()
