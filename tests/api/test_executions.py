"""Tests for async execution lifecycle, failure handling, cancel, retry, and recovery."""

from __future__ import annotations

import threading
import time

from api.worker.state_machine import ExecutionStatus
from shared.control import RunCancelledError
from shared.logging import get_logger
from tests.api.helpers import (  # noqa: F401
    ADMIN_TOKEN,
    OPERATOR_TOKEN,
    READ_TOKEN,
    api_settings_factory,
    auth_headers,
    make_client,
    wait_for_execution_status,
)


def test_async_execution_completes_without_blocking(make_client):
    started = threading.Event()
    release = threading.Event()

    def _slow_wf(_cfg, _storage, params, _stop):
        started.set()
        release.wait(timeout=3.0)
        get_logger("scoring").info("Finished slow scoring step")
        return {"scored": 5, "force": params.get("force", False)}

    client, _cfg, _ = make_client(workflow_overrides={"score": _slow_wf})
    with client:
        t0 = time.monotonic()
        resp = client.post(
            "/api/v1/workflows/score/run",
            headers=auth_headers(OPERATOR_TOKEN),
            json={"params": {"force": True}},
        )
        elapsed = time.monotonic() - t0
        assert resp.status_code == 202
        assert elapsed < 1.0
        exec_id = resp.json()["execution_id"]

        assert started.wait(timeout=2.0)
        cur = client.get(f"/api/v1/executions/{exec_id}", headers=auth_headers(READ_TOKEN)).json()
        assert cur["status"] == "running"

        # Cancelling/retrying while running is handled properly (retry must 409)
        retry_active = client.post(
            f"/api/v1/executions/{exec_id}/retry",
            headers=auth_headers(OPERATOR_TOKEN),
            json={},
        )
        assert retry_active.status_code == 409

        release.set()
        done = wait_for_execution_status(
            client, exec_id, {"completed"}, headers=auth_headers(READ_TOKEN)
        )
        assert done["result"]["scored"] == 5

        # Cannot cancel terminal execution
        cancel_done = client.post(
            f"/api/v1/executions/{exec_id}/cancel",
            headers=auth_headers(OPERATOR_TOKEN),
        )
        assert cancel_done.status_code == 409
        assert cancel_done.json()["error"]["code"] == "INVALID_STATE_TRANSITION"


def test_worker_failure_hides_traceback_and_allows_retry(make_client):
    attempts = {"count": 0}

    def _flaky_wf(_cfg, _storage, _params, _stop):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise ValueError("Transient failure with token=supersecret123")
        return {"ok": True, "attempt": attempts["count"]}

    client, _cfg, _ = make_client(workflow_overrides={"clean": _flaky_wf})
    with client:
        r1 = client.post("/api/v1/workflows/clean/run", headers=auth_headers(OPERATOR_TOKEN), json={})
        exec_id = r1.json()["execution_id"]
        failed = wait_for_execution_status(client, exec_id, {"failed"}, headers=auth_headers(READ_TOKEN))
        assert failed["error_code"] == "EXECUTION_ERROR"
        assert "Traceback" not in (failed["error_message"] or "")
        assert "supersecret123" not in (failed["error_message"] or "")

        r_retry = client.post(
            f"/api/v1/executions/{exec_id}/retry",
            headers=auth_headers(OPERATOR_TOKEN),
            json={},
        )
        assert r_retry.status_code == 202
        retry_id = r_retry.json()["execution_id"]
        done = wait_for_execution_status(client, retry_id, {"completed"}, headers=auth_headers(READ_TOKEN))
        assert done["retry_of"] == exec_id
        assert done["retry_count"] == 1
        assert done["result"]["ok"] is True


def test_cooperative_cancellation_queued_and_running(make_client):
    # Case 1: queued execution cancelled immediately (200)
    c1, _cfg1, _ = make_client(start_worker=False)
    with c1:
        r_q = c1.post("/api/v1/workflows/clean/run", headers=auth_headers(OPERATOR_TOKEN), json={})
        q_id = r_q.json()["execution_id"]
        cancel_q = c1.post(f"/api/v1/executions/{q_id}/cancel", headers=auth_headers(OPERATOR_TOKEN))
        assert cancel_q.status_code == 200
        assert cancel_q.json()["status"] == "cancelled"
        assert cancel_q.json()["stopped"] is True

    # Case 2: running execution transitions cancel_requested (202) -> cancelled after worker stops
    entered = threading.Event()

    def _cancellable_wf(_cfg, _storage, _params, stop_event):
        entered.set()
        while not stop_event.is_set():
            time.sleep(0.05)
        raise RunCancelledError("Stopped cooperatively")

    c2, _cfg2, _ = make_client(workflow_overrides={"scrape": _cancellable_wf})
    with c2:
        r_run = c2.post("/api/v1/workflows/scrape/run", headers=auth_headers(OPERATOR_TOKEN), json={})
        run_id = r_run.json()["execution_id"]
        assert entered.wait(timeout=2.0)

        cancel_r = c2.post(f"/api/v1/executions/{run_id}/cancel", headers=auth_headers(OPERATOR_TOKEN))
        assert cancel_r.status_code == 202
        assert cancel_r.json()["status"] == "cancel_requested"
        assert cancel_r.json()["stopped"] is False

        final = wait_for_execution_status(c2, run_id, {"cancelled"}, headers=auth_headers(READ_TOKEN))
        assert final["status"] == "cancelled"


def test_irreversible_execution_retry_requires_approval(make_client):
    def _fail_side_effect(_cfg, _storage, _params, _stop):
        raise RuntimeError("Simulated draft failure")

    client, _cfg, _ = make_client(workflow_overrides={"swarm_outreach": _fail_side_effect})
    with client:
        # dry_run=False triggers approval
        req = client.post(
            "/api/v1/workflows/swarm_outreach/run",
            headers=auth_headers(OPERATOR_TOKEN),
            json={"params": {"dry_run": False, "limit": 1}},
        )
        assert req.status_code == 202
        apr_id = req.json()["approval_id"]

        # Admin approves -> runs -> fails
        apr = client.post(
            f"/api/v1/approvals/{apr_id}/approve",
            headers=auth_headers(ADMIN_TOKEN),
            json={"note": "go"},
        )
        exec_id = apr.json()["execution_id"]
        wait_for_execution_status(client, exec_id, {"failed"}, headers=auth_headers(READ_TOKEN))

        # Direct retry must be blocked with 409
        blocked = client.post(
            f"/api/v1/executions/{exec_id}/retry",
            headers=auth_headers(OPERATOR_TOKEN),
            json={},
        )
        assert blocked.status_code == 409
        assert blocked.json()["error"]["code"] == "IRREVERSIBLE_ACTION_RETRY_BLOCKED"

        # Retry with request_approval=True creates a new pending approval
        retry_apr = client.post(
            f"/api/v1/executions/{exec_id}/retry",
            headers=auth_headers(OPERATOR_TOKEN),
            json={"request_approval": True},
        )
        assert retry_apr.status_code == 202
        assert retry_apr.json()["status"] == "pending_approval"
        assert retry_apr.json()["approval_id"] is not None


def test_worker_startup_recovers_stale_executions(make_client):
    client, _cfg, _ = make_client(start_worker=False)
    with client:
        store = client.app.state.container.store
        rec_run, _ = store.create_execution(
            kind="workflow", target_id="clean", params={}, requested_by="admin"
        )
        store.transition_execution(rec_run["execution_id"], ExecutionStatus.RUNNING)

        rec_cancel, _ = store.create_execution(
            kind="workflow", target_id="score", params={}, requested_by="admin"
        )
        store.transition_execution(rec_cancel["execution_id"], ExecutionStatus.RUNNING)
        store.transition_execution(rec_cancel["execution_id"], ExecutionStatus.CANCEL_REQUESTED)

        recovered = store.recover_stale_executions()
        assert recovered == {"failed": 1, "cancelled": 1}

        assert store.get_execution(rec_run["execution_id"])["status"] == "failed"  # type: ignore[index]
        assert store.get_execution(rec_cancel["execution_id"])["status"] == "cancelled"  # type: ignore[index]
