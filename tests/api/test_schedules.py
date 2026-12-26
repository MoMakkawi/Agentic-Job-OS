"""Tests for schedule CRUD, cron validation, overlap prevention, and leader election."""

from __future__ import annotations

from datetime import datetime, timezone

from api.services.execution_service import ExecutionService
from api.services.registry import ServiceRegistry
from api.worker.cron import compute_next_cron_run, validate_cron_expression
from api.worker.runner import ExecutionWorker
from tests.api.helpers import (  # noqa: F401
    OPERATOR_TOKEN,
    READ_TOKEN,
    api_settings_factory,
    auth_headers,
    make_client,
)


def test_cron_validation_and_next_run():
    validate_cron_expression("0 9 * * 1-5")
    nxt = compute_next_cron_run("30 9 * * *", datetime(2026, 12, 26, 10, 0, tzinfo=timezone.utc))
    assert nxt == datetime(2026, 12, 27, 9, 30, tzinfo=timezone.utc)


def test_schedule_crud_and_validation(make_client):
    client, _cfg, _ = make_client(start_worker=False)
    with client:
        # Create valid cron schedule
        created = client.post(
            "/api/v1/schedules",
            headers=auth_headers(OPERATOR_TOKEN),
            json={
                "name": "Weekday Score",
                "workflow_id": "score",
                "params": {"force": False},
                "schedule_type": "cron",
                "cron_expression": "0 8 * * 1-5",
                "enabled": True,
            },
        )
        assert created.status_code == 201
        sch = created.json()
        sch_id = sch["schedule_id"]
        assert sch["next_run_at"] is not None

        # Invalid cron expression returns 422
        bad_cron = client.post(
            "/api/v1/schedules",
            headers=auth_headers(OPERATOR_TOKEN),
            json={
                "name": "Bad Cron",
                "workflow_id": "score",
                "schedule_type": "cron",
                "cron_expression": "99 25 * * *",
            },
        )
        assert bad_cron.status_code == 422

        # Non-schedulable workflow returns 422
        non_sched = client.post(
            "/api/v1/schedules",
            headers=auth_headers(OPERATOR_TOKEN),
            json={
                "name": "Bad WF",
                "workflow_id": "clean_restore",
                "schedule_type": "interval",
                "interval_seconds": 3600,
            },
        )
        assert non_sched.status_code == 422

        # Overlap forced off for scrape
        scrape_sch = client.post(
            "/api/v1/schedules",
            headers=auth_headers(OPERATOR_TOKEN),
            json={
                "name": "Scrape Daily",
                "workflow_id": "scrape",
                "schedule_type": "interval",
                "interval_seconds": 86400,
                "allow_overlap": True,
            },
        )
        assert scrape_sch.status_code == 201
        assert scrape_sch.json()["allow_overlap"] is False

        # List, get, patch, delete
        assert client.get("/api/v1/schedules", headers=auth_headers(READ_TOKEN)).json()["pagination"]["total"] == 2
        assert client.get(f"/api/v1/schedules/{sch_id}", headers=auth_headers(READ_TOKEN)).status_code == 200

        patched = client.patch(
            f"/api/v1/schedules/{sch_id}",
            headers=auth_headers(OPERATOR_TOKEN),
            json={"enabled": False, "name": "Paused Score"},
        )
        assert patched.status_code == 200
        assert patched.json()["enabled"] is False
        assert patched.json()["next_run_at"] is None

        deleted = client.delete(f"/api/v1/schedules/{sch_id}", headers=auth_headers(OPERATOR_TOKEN))
        assert deleted.status_code == 200
        assert deleted.json()["deleted"] is True
        assert client.get(f"/api/v1/schedules/{sch_id}", headers=auth_headers(READ_TOKEN)).status_code == 404


def test_scheduler_overlap_prevention_and_multi_worker_dedup(make_client):
    client, _cfg, _ = make_client(start_worker=False)
    with client:
        container = client.app.state.container
        store = container.store
        sch = container.schedule_service.create_schedule(
            name="Due Score",
            workflow_id="score",
            params={},
            schedule_type="interval",
            interval_seconds=3600,
            cron_expression=None,
            enabled=True,
            allow_overlap=False,
            actor="admin",
        )
        # Force schedule due now
        store.update_schedule(sch["schedule_id"], {"next_run_at": "2020-01-01T00:00:00Z"})

        # Two workers compete for the same due tick; only the leader fires once
        w1 = ExecutionWorker(
            store=store,
            storage=container.storage,
            execution_service=container.execution_service,
            registry=container.registry,
            worker_id="worker_a",
        )
        w2 = ExecutionWorker(
            store=store,
            storage=container.storage,
            execution_service=ExecutionService(
                config=container.app_config,
                store=store,
                registry=ServiceRegistry(),
            ),
            registry=container.registry,
            worker_id="worker_b",
        )

        fired_1 = w1.run_scheduler_tick()
        fired_2 = w2.run_scheduler_tick()
        assert fired_1 == 1
        assert fired_2 == 0

        # Force due again while the first execution is still queued -> skipped due to overlap
        store.update_schedule(sch["schedule_id"], {"next_run_at": "2020-01-01T00:00:00Z"})
        fired_overlap = w1.run_scheduler_tick()
        assert fired_overlap == 0

        audits = client.get("/api/v1/logs?source=audit&severity=WARNING", headers=auth_headers(READ_TOKEN)).json()
        assert any(e["data"].get("action") == "schedule.skipped_overlap" for e in audits["items"])
