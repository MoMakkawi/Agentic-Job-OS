"""Tests for redacted execution logs and unified `/api/v1/logs` filtering."""

from __future__ import annotations

from tests.api.helpers import (  # noqa: F401
    READ_TOKEN,
    api_settings_factory,
    auth_headers,
    make_client,
)


def test_logs_filtering_pagination_and_secret_redaction(make_client):
    client, _cfg, _ = make_client(start_worker=False)
    with client:
        store = client.app.state.container.store
        exec_rec, _ = store.create_execution(
            kind="workflow", target_id="clean", params={"api_key": "sk-live-secret9999999999"}, requested_by="admin"
        )
        exec_id = exec_rec["execution_id"]

        store.append_execution_log(
            exec_id,
            level="INFO",
            layer="cleaning",
            message="Using Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjMifQ.signature_part",
            data={"password": "my-real-password", "kept": 12},
            ts="2026-12-26T10:00:00Z",
        )
        store.append_execution_log(
            exec_id,
            level="ERROR",
            layer="cleaning",
            message="Failed auth with api_key=sk-proj-1234567890abcdef",
            ts="2026-12-26T10:05:00Z",
        )

        # Execution-specific logs
        exec_logs = client.get(f"/api/v1/executions/{exec_id}/logs", headers=auth_headers(READ_TOKEN))
        assert exec_logs.status_code == 200
        body_text = exec_logs.text
        assert "my-real-password" not in body_text
        assert "signature_part" not in body_text
        assert "sk-proj-1234567890abcdef" not in body_text
        assert "[REDACTED]" in body_text

        # Params stored on execution were also redacted
        stored_exec = client.get(f"/api/v1/executions/{exec_id}", headers=auth_headers(READ_TOKEN)).json()
        assert stored_exec["params"]["api_key"] == "[REDACTED]"

        # Filter by severity and timestamp range
        err_only = client.get(
            f"/api/v1/logs?source=execution&execution_id={exec_id}&severity=ERROR&since=2026-12-26T10:02:00Z",
            headers=auth_headers(READ_TOKEN),
        ).json()
        assert err_only["pagination"]["total"] == 1
        assert err_only["items"][0]["level"] == "ERROR"

        # Missing execution returns 404
        assert client.get("/api/v1/executions/exec_missing/logs", headers=auth_headers(READ_TOKEN)).status_code == 404
