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


def test_jobs_multi_column_sort_and_filter_ids(make_client):
    client, _cfg, _seeded = make_client(seed=True)
    with client:
        # Multi-column sort by status ASC, then score DESC (with alias 'score')
        multi = client.get("/api/v1/jobs?sort=status:asc,score:desc", headers=auth_headers(READ_TOKEN))
        assert multi.status_code == 200
        items = multi.json()["items"]
        assert len(items) == 3
        # Ensure statuses are non-decreasing
        statuses = [i["status"] for i in items]
        assert statuses == sorted(statuses)

        # Invalid sort tokens gracefully fall back without 422/500
        fallback = client.get("/api/v1/jobs?sort=nonexistent:asc", headers=auth_headers(READ_TOKEN))
        assert fallback.status_code == 200
        assert len(fallback.json()["items"]) == 3

        # tier:asc,posted_date:desc puts Tier A before Tier B and newest first
        tier_sort = client.get(
            "/api/v1/jobs?sort=tier:asc,posted_date:desc",
            headers=auth_headers(READ_TOKEN),
        ).json()["items"]
        tiers = [i["tier"] for i in tier_sort if i["tier"]]
        assert tiers == sorted(tiers)

        # posted_date DESC = newest first; ASC = oldest first
        date_desc = client.get("/api/v1/jobs?sort=posted_date:desc", headers=auth_headers(READ_TOKEN)).json()["items"]
        assert [i["posted_date"] for i in date_desc] == sorted([i["posted_date"] for i in date_desc], reverse=True)
        date_asc = client.get("/api/v1/jobs?sort=posted_date:asc", headers=auth_headers(READ_TOKEN)).json()["items"]
        assert [i["posted_date"] for i in date_asc] == sorted([i["posted_date"] for i in date_asc])

        # match_score ASC orders numeric scores ascending and keeps NULL scores last
        score_asc = client.get("/api/v1/jobs?sort=match_score:asc", headers=auth_headers(READ_TOKEN)).json()["items"]
        real_scores = [i["match_score"] for i in score_asc if i["match_score"] is not None]
        assert real_scores == sorted(real_scores)
        seen_null = False
        for i in score_asc:
            if i["match_score"] is None:
                seen_null = True
            else:
                assert not seen_null

        # Filtered IDs summary endpoint
        ids_resp = client.get("/api/v1/jobs/ids", headers=auth_headers(READ_TOKEN))
        assert ids_resp.status_code == 200
        data = ids_resp.json()
        assert data["total"] == 3
        assert data["with_letter_count"] == 2
        assert data["without_letter_count"] == 1
        assert len(data["ids"]) == 3

        # Skip existing letter + limit
        pending = client.get(
            "/api/v1/jobs/ids?skip_existing_letter=true&limit=1&sort=match_score:desc",
            headers=auth_headers(READ_TOKEN),
        )
        assert pending.status_code == 200
        pdata = pending.json()
        assert pdata["total"] == 3
        assert pdata["without_letter_count"] == 1
        assert len(pdata["ids"]) == 1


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
