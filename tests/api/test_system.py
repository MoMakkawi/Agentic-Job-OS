"""Tests for `/api/v1/system/*` health, readiness, status, and metrics endpoints."""

from __future__ import annotations

from tests.api.helpers import READ_TOKEN, api_settings_factory, auth_headers, make_client  # noqa: F401


def test_liveness_and_readiness_healthy(make_client):
    client, _cfg, _ = make_client(seed=True)
    with client:
        live = client.get("/api/v1/system/health/live")
        assert live.status_code == 200
        assert live.json()["status"] == "ok"
        assert "X-Request-ID" in live.headers

        ready = client.get("/api/v1/system/health/ready")
        assert ready.status_code == 200
        body = ready.json()
        assert body["status"] == "ready"
        assert body["checks"]["database"]["connected"] is True
        assert body["checks"]["worker"]["running"] is True

        health = client.get("/api/v1/system/health")
        assert health.status_code == 200
        assert health.json()["status"] == "healthy"
        assert health.json()["liveness"] == "ok"
        assert health.json()["readiness"] == "ready"


def test_readiness_returns_503_when_database_unavailable(make_client):
    client, _cfg, _ = make_client(start_worker=False)
    with client:
        def _broken_ping():
            raise RuntimeError("sqlite disk I/O error")

        client.app.state.container.store.ping = _broken_ping  # type: ignore[method-assign]
        ready = client.get("/api/v1/system/health/ready")
        assert ready.status_code == 503
        assert ready.json()["status"] == "not_ready"
        assert ready.json()["checks"]["database"]["connected"] is False

        # Liveness remains ok even if database readiness is degraded
        live = client.get("/api/v1/system/health/live")
        assert live.status_code == 200
        assert live.json()["status"] == "ok"


def test_status_and_metrics_require_auth(make_client):
    prod_client, _pcfg, _ = make_client(settings_overrides={"env": "production"}, seed=True)
    with prod_client:
        assert prod_client.get("/api/v1/system/status").status_code == 401
        assert prod_client.get("/api/v1/system/metrics").status_code == 401

        st = prod_client.get("/api/v1/system/status", headers=auth_headers(READ_TOKEN))
        assert st.status_code == 200
        st_body = st.json()
        assert st_body["database"]["connected"] is True
        assert st_body["pipeline"]["status_counts"]["SHORTLISTED"] == 1
        assert "token" not in str(st_body).lower()

        met = prod_client.get("/api/v1/system/metrics", headers=auth_headers(READ_TOKEN))
        assert met.status_code == 200
        met_body = met.json()
        assert met_body["http"]["total_requests"] >= 1
        assert "resources" in met_body
