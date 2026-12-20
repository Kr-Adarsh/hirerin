import json

import pytest
from conftest import consent, csrf, published, query
from test_scoring import _assessment, _plan, _report

from backend.app import cookie_name
from backend.scoring import assessment_label, summarize


def report_for(ratings, critical=()):
    plan = _plan((1, 1), critical_ids=critical)
    report = _report([_assessment(f"c{i}", rating) for i, rating in enumerate(ratings, 1)])
    return {**report.model_dump(), "scoring": summarize(plan, report).model_dump()}


@pytest.mark.parametrize(
    "ratings,critical,label",
    [
        ((3, 3), (), "Prepared"),
        ((4, 2), (), "Mixed evidence"),
        ((4, 2), ("c2",), "Needs review"),
        ((4, 3), (), "Strong"),
        ((4, None), ("c2",), "Incomplete"),
        ((2, 2), (), "Developing"),
        ((1, 0), (), "Significant gaps"),
    ],
)
def test_primary_label_precedence_preserves_score_and_critical_flags(ratings, critical, label):
    report = report_for(ratings, critical)
    before = json.dumps(report, sort_keys=True)
    assert assessment_label(report, "completed") == label
    assert json.dumps(report, sort_keys=True) == before
    if None in ratings:
        assert report["scoring"]["final_score"] is None
        assert report["scoring"]["critical_flags"] == ["c2"]


def test_label_uses_unrounded_value_and_preserves_processing_failure_and_legacy():
    report = report_for((3, 3))
    report["scoring"]["final_score"] = 74.9999
    assert assessment_label(report, "completed") == "Developing"
    report["scoring"]["final_score"] = 87.4999
    assert assessment_label(report, "completed") == "Prepared"
    assert assessment_label(report, "processing") == "Processing"
    assert assessment_label(report, "report_failed") == "Failed"
    assert assessment_label({"assessments": [{"rating": "exceeds"}]}, "completed") == "exceeds"


def test_results_labels_match_report_and_filter_before_pagination(client):
    interview, share = published(client)
    identities = []
    for ratings in [(3, 3), (4, 2), (4, 3), (3, 3)]:
        client.cookies.delete(cookie_name(share))
        attempt = consent(client, share)
        query(
            client,
            "UPDATE attempts SET status='completed',ended_at=now(),report=%s::jsonb WHERE id=%s RETURNING id",
            (json.dumps(report_for(ratings)), attempt["id"]),
        )
        identities.append(attempt["id"])
    rows = client.get("/api/results?assessment=Prepared&limit=1").json()
    assert rows["has_more"] and rows["items"][0]["id"] == identities[-1]
    second = client.get("/api/results?assessment=Prepared&limit=1&offset=1").json()
    assert not second["has_more"] and second["items"][0]["id"] == identities[0]
    for row in rows["items"] + second["items"]:
        detail = client.get(f"/api/attempts/{row['id']}").json()
        assert detail["assessment_label"] == row["assessment_label"] == "Prepared"
        assert "assessments" not in row and "report" not in row
    assert client.get("/api/results?assessment=Unknown").status_code == 422
    assert client.get(f"/api/results?interview={interview['id']}&version=2").json()["items"] == []
    assert len(client.get(f"/api/results?interview={interview['id']}&version=1").json()["items"]) == 4
    assert client.get("/api/results?version=0").status_code == 422
    client.post(f"/api/interviews/{interview['id']}/close", headers=csrf(client))


def test_label_filter_crosses_metadata_scan_pages_without_losing_matches(client):
    interview, _ = published(client)
    query(
        client,
        """INSERT INTO attempts(id,interview_id,plan_version_id,resume_hash,ip_hash,consent,status,report,ended_at)
        SELECT 'label-page-'||n,%s,v.id,'fixture-'||n,'synthetic','{}'::jsonb,'completed',
            CASE WHEN n>100 THEN %s::jsonb ELSE %s::jsonb END,now()-make_interval(secs=>n)
        FROM plan_versions v CROSS JOIN generate_series(1,102) n WHERE v.interview_id=%s RETURNING id""",
        (interview["id"], json.dumps(report_for((3, 3))), json.dumps(report_for((4, 3))), interview["id"]),
    )
    first = client.get("/api/results?assessment=Prepared&limit=1").json()
    second = client.get("/api/results?assessment=Prepared&limit=1&offset=1").json()
    assert first["has_more"] and first["items"][0]["id"] == "label-page-101"
    assert not second["has_more"] and second["items"][0]["id"] == "label-page-102"
