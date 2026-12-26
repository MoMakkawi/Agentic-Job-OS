"""Tests for auth, RBAC scopes, CORS, body limit, rate limiting, and prod fail-closed checks."""

from __future__ import annotations

import pytest

from api.config import APISettings
from api.main import create_app
from tests.api.helpers import (  # noqa: F401
    ADMIN_TOKEN,
    OPERATOR_TOKEN,
    READ_TOKEN,
    api_settings_factory,
    auth_headers,
    make_client,
)


def test_auth_missing_and_invalid_tokens(make_client):
    client, _cfg, _ = make_client()
    with client:
        r_missing = client.get("/api/v1/jobs")
        assert r_missing.status_code == 401
        assert r_missing.json()["error"]["code"] == "INVALID_CREDENTIALS"
        assert "request_id" in r_missing.json()["error"]

        r_bad = client.get("/api/v1/jobs", headers=auth_headers("totally-wrong-token"))
        assert r_bad.status_code == 401

        # X-API-Key header works identically
        r_key = client.get("/api/v1/jobs", headers={"X-API-Key": READ_TOKEN})
        assert r_key.status_code == 200


def test_scope_authorization_matrix(make_client):
    def _fake_score(_cfg, _storage, _params, _stop):
        return {"scored": 0, "stopped": False}

    client, _cfg, _ = make_client(workflow_overrides={"score": _fake_score})
    with client:
        # Reader cannot trigger workflows, agents, or schedules
        assert client.post(
            "/api/v1/workflows/score/run",
            headers=auth_headers(READ_TOKEN),
            json={"params": {}},
        ).status_code == 403
        assert client.post(
            "/api/v1/schedules",
            headers=auth_headers(READ_TOKEN),
            json={
                "name": "daily",
                "workflow_id": "score",
                "schedule_type": "interval",
                "interval_seconds": 3600,
            },
        ).status_code == 403

        # Operator can trigger workflows and create schedules
        op_run = client.post(
            "/api/v1/workflows/score/run",
            headers=auth_headers(OPERATOR_TOKEN),
            json={"params": {}},
        )
        assert op_run.status_code == 202

        # Operator cannot approve/reject approvals
        apr_req = client.post(
            "/api/v1/workflows/clean_restore/run",
            headers=auth_headers(OPERATOR_TOKEN),
            json={"params": {}},
        )
        assert apr_req.status_code == 202
        apr_id = apr_req.json()["approval_id"]
        assert client.post(
            f"/api/v1/approvals/{apr_id}/approve",
            headers=auth_headers(OPERATOR_TOKEN),
            json={"note": "trying to self-approve"},
        ).status_code == 403

        # Admin can approve
        adm_ok = client.post(
            f"/api/v1/approvals/{apr_id}/approve",
            headers=auth_headers(ADMIN_TOKEN),
            json={"note": "approved"},
        )
        assert adm_ok.status_code == 200


def test_body_size_limit_returns_413(make_client):
    client, _cfg, _ = make_client(settings_overrides={"max_request_bytes": 1024})
    with client:
        oversized = {"params": {"keyword": "x" * 2048}}
        resp = client.post(
            "/api/v1/workflows/scrape/run",
            headers=auth_headers(OPERATOR_TOKEN),
            json=oversized,
        )
        assert resp.status_code == 413
        assert resp.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"


def test_rate_limiting_returns_429_with_retry_after(make_client):
    client, _cfg, _ = make_client(
        settings_overrides={"rate_limit_sensitive_per_min": 2},
        workflow_overrides={"score": lambda _c, _s, _p, _e: {"scored": 0}},
    )
    with client:
        r1 = client.post("/api/v1/workflows/score/run", headers=auth_headers(OPERATOR_TOKEN), json={})
        r2 = client.post("/api/v1/workflows/score/run", headers=auth_headers(OPERATOR_TOKEN), json={})
        r3 = client.post("/api/v1/workflows/score/run", headers=auth_headers(OPERATOR_TOKEN), json={})
        assert r1.status_code == 202
        assert r2.status_code == 202
        assert r3.status_code == 429
        assert int(r3.headers["Retry-After"]) >= 1
        assert r3.json()["error"]["code"] == "RATE_LIMIT_EXCEEDED"


def test_cors_blocks_unlisted_origin(make_client):
    client, _cfg, _ = make_client(
        settings_overrides={"cors_origins": "https://dashboard.tailnet.ts.net"}
    )
    with client:
        ok = client.options(
            "/api/v1/jobs",
            headers={
                "Origin": "https://dashboard.tailnet.ts.net",
                "Access-Control-Request-Method": "GET",
            },
        )
        assert ok.headers.get("access-control-allow-origin") == "https://dashboard.tailnet.ts.net"

        blocked = client.options(
            "/api/v1/jobs",
            headers={
                "Origin": "https://evil.example.com",
                "Access-Control-Request-Method": "GET",
            },
        )
        assert blocked.headers.get("access-control-allow-origin") is None


def test_production_mode_fails_closed_and_hides_docs(api_settings_factory):
    # Missing all tokens in production must refuse startup
    with pytest.raises(RuntimeError, match="Production startup blocked"):
        create_app(
            api_settings_factory(
                env="production",
                admin_token="",
                operator_token="",
                read_token="",
            ),
            configure_app_logging=False,
        )

    # Wildcard CORS in production must refuse startup
    with pytest.raises(RuntimeError, match="wildcard"):
        create_app(
            api_settings_factory(env="production", cors_origins="*"),
            configure_app_logging=False,
        )

    # Valid production config disables Swagger UI / OpenAPI JSON by default
    prod_app = create_app(
        api_settings_factory(env="production", cors_origins=""),
        start_worker=False,
        configure_app_logging=False,
    )
    assert prod_app.docs_url is None
    assert prod_app.openapi_url is None
    assert prod_app.redoc_url is None


def test_secrets_not_exposed_in_responses(make_client):
    client, _cfg, _ = make_client()
    with client:
        r = client.get("/api/v1/system/status", headers=auth_headers(ADMIN_TOKEN))
        text = r.text
        assert ADMIN_TOKEN not in text
        assert OPERATOR_TOKEN not in text
        assert READ_TOKEN not in text
