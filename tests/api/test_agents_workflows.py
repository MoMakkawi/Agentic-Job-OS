"""Tests for agents, workflows, validation, path safety, and idempotency."""

from __future__ import annotations

from tests.api.helpers import (  # noqa: F401
    OPERATOR_TOKEN,
    READ_TOKEN,
    api_settings_factory,
    auth_headers,
    make_client,
)


def test_list_and_get_agents_including_unavailable_stub(make_client):
    client, _cfg, _ = make_client()
    with client:
        resp = client.get("/api/v1/agents", headers=auth_headers(READ_TOKEN))
        assert resp.status_code == 200
        ids = {item["agent_id"]: item for item in resp.json()["items"]}
        assert "motivation_letter" in ids
        assert "outreach_swarm" in ids
        assert "cv_tailor" in ids
        assert ids["cv_tailor"]["available"] is False
        assert ids["cv_tailor"]["status"] == "unavailable"

        status_resp = client.get("/api/v1/agents/cv_tailor/status", headers=auth_headers(READ_TOKEN))
        assert status_resp.status_code == 200
        assert status_resp.json()["available"] is False

        run_stub = client.post(
            "/api/v1/agents/cv_tailor/run",
            headers=auth_headers(OPERATOR_TOKEN),
            json={"params": {}},
        )
        assert run_stub.status_code == 501
        assert run_stub.json()["error"]["code"] == "AGENT_NOT_IMPLEMENTED"


def test_workflows_list_get_and_unknown_404(make_client):
    client, _cfg, _ = make_client()
    with client:
        resp = client.get("/api/v1/workflows", headers=auth_headers(READ_TOKEN))
        assert resp.status_code == 200
        wf_ids = {item["workflow_id"] for item in resp.json()["items"]}
        assert {"scrape", "clean", "score", "motivation_letters", "swarm_outreach", "track_export"}.issubset(wf_ids)

        detail = client.get("/api/v1/workflows/score", headers=auth_headers(READ_TOKEN))
        assert detail.status_code == 200
        assert "parameters_schema" in detail.json()

        missing = client.get("/api/v1/workflows/does_not_exist", headers=auth_headers(READ_TOKEN))
        assert missing.status_code == 404
        assert missing.json()["error"]["code"] == "WORKFLOW_NOT_FOUND"


def test_parameter_validation_and_path_traversal_rejection(make_client):
    client, _cfg, _ = make_client()
    with client:
        # Unknown extra field rejected
        bad_param = client.post(
            "/api/v1/workflows/score/run",
            headers=auth_headers(OPERATOR_TOKEN),
            json={"params": {"unknown_flag": True}},
        )
        assert bad_param.status_code == 422
        assert bad_param.json()["error"]["code"] == "INVALID_PARAMETERS"

        # Path traversal rejected for profile_init cv_path and track_export filename
        trav_cv = client.post(
            "/api/v1/workflows/profile_init/run",
            headers=auth_headers(OPERATOR_TOKEN),
            json={"params": {"cv_path": "../../Windows/win.ini"}},
        )
        assert trav_cv.status_code == 400
        assert trav_cv.json()["error"]["code"] == "PATH_TRAVERSAL_REJECTED"

        trav_export = client.post(
            "/api/v1/workflows/track_export/run",
            headers=auth_headers(OPERATOR_TOKEN),
            json={"params": {"filename": "../secret.xlsx"}},
        )
        assert trav_export.status_code == 400
        assert trav_export.json()["error"]["code"] == "PATH_TRAVERSAL_REJECTED"


def test_idempotency_replay_and_payload_mismatch_conflict(make_client):
    client, _cfg, _ = make_client(
        start_worker=False,
        workflow_overrides={"clean": lambda _c, _s, _p, _e: {"kept": 1}},
    )
    with client:
        hdrs = auth_headers(OPERATOR_TOKEN, extra={"Idempotency-Key": "clean-idem-001"})
        r1 = client.post("/api/v1/workflows/clean/run", headers=hdrs, json={"params": {"dry_run": True}})
        r2 = client.post("/api/v1/workflows/clean/run", headers=hdrs, json={"params": {"dry_run": True}})
        assert r1.status_code == 202
        assert r2.status_code == 202
        assert r1.json()["execution_id"] == r2.json()["execution_id"]
        assert r1.json()["replayed"] is False
        assert r2.json()["replayed"] is True

        # Reusing same key with different params raises 409 Conflict
        r3 = client.post("/api/v1/workflows/clean/run", headers=hdrs, json={"params": {"dry_run": False}})
        assert r3.status_code == 409
        assert r3.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"
