"""Shared fixtures and helpers for REST API tests.

Note: Kept in `helpers.py` (without `tests/api/__init__.py` or `tests/api/conftest.py`)
so neither the root `api/` package nor `tests/conftest.py` is shadowed under pytest.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Callable, Optional

import pytest
from fastapi.testclient import TestClient

from api.config import APISettings
from api.main import create_app
from api.services.registry import ExecutorFn
from shared.db import JobStorage
from shared.models import JobOffer, JobStatus

ADMIN_TOKEN = "test-admin-token-1234567890"
OPERATOR_TOKEN = "test-operator-token-1234567890"
READ_TOKEN = "test-read-token-1234567890"


def auth_headers(token: str, *, extra: Optional[dict[str, str]] = None) -> dict[str, str]:
    hdrs = {"Authorization": f"Bearer {token}"}
    if extra:
        hdrs.update(extra)
    return hdrs


def wait_for_execution_status(
    client: TestClient,
    execution_id: str,
    target_statuses: set[str],
    *,
    headers: dict[str, str],
    timeout_sec: float = 5.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_sec
    last_body: dict[str, Any] = {}
    while time.monotonic() < deadline:
        resp = client.get(f"/api/v1/executions/{execution_id}", headers=headers)
        assert resp.status_code == 200, resp.text
        last_body = resp.json()
        if last_body["status"] in target_statuses:
            return last_body
        time.sleep(0.05)
    raise AssertionError(
        f"Execution {execution_id} did not reach {target_statuses} within {timeout_sec}s; last={last_body}"
    )


def seed_sample_jobs(db_path: Path) -> dict[str, Any]:
    storage = JobStorage(db_path)
    with storage.session():
        j1 = JobOffer(
            job_id="job-alpha-1",
            source="jobteaser",
            title="Junior Product Manager",
            company="AlphaTech",
            location="Paris, France",
            contract_type="CDI",
            posted_date="2026-12-20",
            url="https://example.invalid/jobs/alpha-1",
            description="Own the product roadmap, SQL analytics, and AI transformation initiatives in Paris.",
            language="en",
            fetched_at="2026-12-21T10:00:00+00:00",
            content_hash="hash-alpha-1",
            status=JobStatus.SHORTLISTED.value,
            match_score=74,
            match_reason="[Score A | Apply] Strong product + SQL match.",
            letter_path="data/letters/alpha_1.docx",
            easy_apply="yes",
            years_required="1-2 years",
        )
        j2 = JobOffer(
            job_id="job-beta-2",
            source="hellowork",
            title="Chef de projet digital",
            company="BetaIndustrie",
            location="Lyon, France",
            contract_type="CDI",
            posted_date="2026-12-19",
            url="https://example.invalid/jobs/beta-2",
            description="Pilotage de projets de transformation digitale et coordination des equipes metier.",
            language="fr",
            fetched_at="2026-12-20T09:00:00+00:00",
            content_hash="hash-beta-2",
            status=JobStatus.SCORED.value,
            match_score=60,
            match_reason="[Score B | Apply (tailor CV)] Good project fit.",
        )
        j3 = JobOffer(
            job_id="job-gamma-3",
            source="ats_boards",
            title="Business Operations Analyst",
            company="GammaAI",
            location="Remote, France",
            contract_type="CDI",
            posted_date="2026-12-18",
            url="https://example.invalid/jobs/gamma-3",
            description="Operations analytics and KPI automation for AI startup.",
            language="en",
            fetched_at="2026-12-19T08:00:00+00:00",
            content_hash="hash-gamma-3",
            status=JobStatus.DRAFTED.value,
            match_score=68,
            match_reason="[Score A | Apply] High ops alignment.",
            letter_path="data/letters/gamma_3.docx",
        )
        for job in (j1, j2, j3):
            storage.insert_job(job)

        storage.save_cleaning_result(
            url=j1.url, status=JobStatus.CLEANED.value, gate_version="gv1",
            work_mode="hybrid", language_summary="EN=B2", min_years=1, max_years=2,
        )
        storage.save_evaluation(
            url=j1.url,
            eval_dict={
                "profile_version": "pv1",
                "scoring_version": "sv1",
                "stage": "scored",
                "pre_score": 74,
                "final_score": 74,
                "tier": "A",
                "recommendation": "Apply",
                "confidence": 0.85,
                "subscores": {"skills": 80, "semantic": 72},
                "strengths": ["SQL", "Product roadmap"],
                "gaps": ["Missing Kafka"],
                "missing_keywords": ["kafka"],
                "model": "local-scoring",
            },
            new_status=JobStatus.SHORTLISTED.value,
            match_score=74,
            match_reason=j1.match_reason,
        )

        storage.save_cleaning_result(
            url=j2.url, status=JobStatus.CLEANED.value, gate_version="gv1",
            work_mode="onsite", language_summary="FR=C1", min_years=0, max_years=2,
        )
        storage.save_evaluation(
            url=j2.url,
            eval_dict={
                "profile_version": "pv1",
                "scoring_version": "sv1",
                "stage": "scored",
                "pre_score": 60,
                "final_score": 60,
                "tier": "B",
                "recommendation": "Apply (tailor CV)",
                "confidence": 0.72,
            },
            new_status=JobStatus.SCORED.value,
            match_score=60,
            match_reason=j2.match_reason,
        )

        storage.save_cleaning_result(
            url=j3.url, status=JobStatus.CLEANED.value, gate_version="gv1",
            work_mode="hybrid", language_summary="EN=C1", min_years=1, max_years=3,
        )
        storage.save_evaluation(
            url=j3.url,
            eval_dict={
                "profile_version": "pv1",
                "scoring_version": "sv1",
                "stage": "scored",
                "pre_score": 68,
                "final_score": 68,
                "tier": "A",
                "recommendation": "Apply",
                "confidence": 0.80,
            },
            new_status=JobStatus.DRAFTED.value,
            match_score=68,
            match_reason=j3.match_reason,
        )

        art_id = storage.save_agent_artifact(
            job_url=j1.url,
            artifact_type="motivation_letter",
            file_path="data/letters/alpha_1.docx",
            language="en",
            provider="ragarenn",
            model="mistral-small",
            word_count=265,
            estimated_pages=1,
            revisions=1,
        )
        outreach_id = storage.record_outreach_draft(
            company="DeltaLabs",
            recipient_email="careers@deltalabs.fr",
            target_role="AI Product Analyst",
            source_url="https://example.invalid/deltalabs",
            hook="Recent Series A launch",
            subject="Candidature spontanee - AI Product Analyst",
            language="fr",
            provider="eml",
            account_alias="hotmail",
            draft_ref="data/drafts/deltalabs.eml",
            word_count=105,
        )

    return {"jobs": [j1, j2, j3], "artifact_id": art_id, "outreach_id": outreach_id}


@pytest.fixture()
def api_settings_factory(tmp_path: Path) -> Callable[..., APISettings]:
    def _make(**overrides: Any) -> APISettings:
        defaults: dict[str, Any] = {
            "env": "development",
            "db_path": str(tmp_path / "test_jobs.db"),
            "log_file": "",
            "runtime_dir": str(tmp_path / "runtime"),
            "admin_token": ADMIN_TOKEN,
            "operator_token": OPERATOR_TOKEN,
            "read_token": READ_TOKEN,
            "embedded_worker": True,
            "scheduler_enabled": True,
            "worker_poll_interval_sec": 0.05,
            "scheduler_poll_interval_sec": 0.2,
            "rate_limit_default_per_min": 500,
            "rate_limit_sensitive_per_min": 200,
            "max_request_bytes": 1_048_576,
            "max_execution_retries": 2,
        }
        defaults.update(overrides)
        return APISettings(**defaults)

    return _make


@pytest.fixture()
def make_client(api_settings_factory: Callable[..., APISettings]):
    def _create(
        *,
        settings_overrides: Optional[dict[str, Any]] = None,
        agent_overrides: Optional[dict[str, ExecutorFn]] = None,
        workflow_overrides: Optional[dict[str, ExecutorFn]] = None,
        seed: bool = False,
        start_worker: Optional[bool] = None,
    ) -> tuple[TestClient, APISettings, dict[str, Any]]:
        cfg = api_settings_factory(**(settings_overrides or {}))
        seeded: dict[str, Any] = {}
        if seed:
            seeded = seed_sample_jobs(Path(cfg.db_path or ""))
        app = create_app(
            cfg,
            agent_overrides=agent_overrides,
            workflow_overrides=workflow_overrides,
            start_worker=start_worker,
            configure_app_logging=False,
        )
        return TestClient(app), cfg, seeded

    return _create
