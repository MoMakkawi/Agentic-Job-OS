"""Tests for `/api/v1/jobs` and read-only `/api/v1/applications` endpoints."""

from __future__ import annotations

from tests.api.helpers import (  # noqa: F401
    ADMIN_TOKEN,
    READ_TOKEN,
    api_settings_factory,
    auth_headers,
    make_client,
)


def test_jobs_pagination_filtering_search_sorting_and_detail(make_client):
    client, _cfg, _seeded = make_client(seed=True)
    with client:
        # All jobs sorted by match_score DESC
        all_resp = client.get("/api/v1/jobs?sort_by=match_score&sort_order=desc", headers=auth_headers(READ_TOKEN))
        assert all_resp.status_code == 200
        items = all_resp.json()["items"]
        assert len(items) == 3
        assert [i["match_score"] for i in items] == [74, 68, 60]

        # Pagination
        page = client.get("/api/v1/jobs?limit=2&offset=0", headers=auth_headers(READ_TOKEN)).json()
        assert page["pagination"] == {"total": 3, "limit": 2, "offset": 0, "has_more": True}

        # Filter by tier + min_score + has_letter
        filtered = client.get(
            "/api/v1/jobs?tier=A&min_score=70&has_letter=true",
            headers=auth_headers(READ_TOKEN),
        ).json()
        assert filtered["pagination"]["total"] == 1
        assert filtered["items"][0]["company"] == "AlphaTech"

        # Filter by work_mode
        onsite = client.get("/api/v1/jobs?work_mode=onsite", headers=auth_headers(READ_TOKEN)).json()
        assert onsite["pagination"]["total"] == 1
        assert onsite["items"][0]["company"] == "BetaIndustrie"

        # Search q
        searched = client.get("/api/v1/jobs?q=transformation", headers=auth_headers(READ_TOKEN)).json()
        assert searched["pagination"]["total"] == 2

        # Detail by string job_id includes cleaning, evaluation, and artifacts
        detail = client.get("/api/v1/jobs/job-alpha-1", headers=auth_headers(READ_TOKEN))
        assert detail.status_code == 200
        d = detail.json()
        assert d["cleaning"]["work_mode"] == "hybrid"
        assert d["evaluation"]["tier"] == "A"
        assert len(d["artifacts"]) == 1

        # Unknown job returns 404
        assert client.get("/api/v1/jobs/missing-id", headers=auth_headers(READ_TOKEN)).status_code == 404


def test_applications_read_only_pipeline(make_client):
    client, _cfg, seeded = make_client(seed=True)
    with client:
        resp = client.get("/api/v1/applications", headers=auth_headers(READ_TOKEN))
        assert resp.status_code == 200
        items = resp.json()["items"]
        # 2 pipeline jobs (SHORTLISTED + DRAFTED; SCORED excluded) + 1 outreach draft
        assert len(items) == 3
        kinds = {i["kind"] for i in items}
        assert kinds == {"job", "outreach_draft"}

        # Detail for outreach draft
        out_id = seeded["outreach_id"]
        out_detail = client.get(f"/api/v1/applications/outreach:{out_id}", headers=auth_headers(READ_TOKEN))
        assert out_detail.status_code == 200
        assert out_detail.json()["company"] == "DeltaLabs"

        # No auto-submission POST endpoints exist on /applications
        post_attempt = client.post("/api/v1/applications/submit", headers=auth_headers(ADMIN_TOKEN), json={})
        assert post_attempt.status_code in (404, 405)
