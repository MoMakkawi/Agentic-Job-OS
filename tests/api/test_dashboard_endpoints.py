"""Tests for the new Dashboard REST API endpoints."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from api.services.config_service import ConfigManagementService
from tests.api.helpers import (  # noqa: F401
    ADMIN_TOKEN,
    api_settings_factory,
    auth_headers,
    make_client,
)


def test_jobs_summary_filters_status_and_letter(make_client, tmp_path: Path):
    client, _cfg, _seeded = make_client(seed=True)
    with client:
        # Summary KPIs
        s = client.get("/api/v1/jobs/summary", headers=auth_headers(ADMIN_TOKEN))
        assert s.status_code == 200
        body = s.json()
        assert body["total_active"] == 3
        assert body["high_match_count"] == 3
        assert body["easy_apply_count"] == 1
        assert body["drafted_count"] == 1
        assert body["shortlisted_count"] == 1

        # Easy-apply filter
        easy = client.get("/api/v1/jobs?easy_apply=true", headers=auth_headers(ADMIN_TOKEN))
        assert easy.status_code == 200
        assert easy.json()["pagination"]["total"] == 1

        # PATCH status
        patch_r = client.patch(
            "/api/v1/jobs/job-alpha-1/status",
            headers=auth_headers(ADMIN_TOKEN),
            json={"status": "APPLIED"},
        )
        assert patch_r.status_code == 200
        assert patch_r.json()["status"] == "APPLIED"

        # Save & fetch edited Word (.docx) motivation letter
        with patch("api.services.job_service.JobQueryService._resolve_letter_path", return_value=None):
            empty_l = client.get("/api/v1/jobs/job-alpha-1/letter", headers=auth_headers(ADMIN_TOKEN))
            assert empty_l.status_code == 200
            assert empty_l.json()["exists"] is False

        out_dir = tmp_path / "letters"
        from layers.agentic.config import AgenticConfig

        fake_acfg = AgenticConfig()
        fake_acfg.motivation_letter.output_dir = str(out_dir)
        with patch("layers.agentic.config.load_agentic_config", return_value=fake_acfg):
            save_r = client.put(
                "/api/v1/jobs/job-alpha-1/letter",
                headers=auth_headers(ADMIN_TOKEN),
                json={
                    "recipient_company": "AlphaTech",
                    "recipient_team": "Hiring Team",
                    "recipient_location": "Paris",
                    "date_line": "France, December 26, 2026",
                    "subject": "Junior Product Manager Application",
                    "paragraphs": ["Dear Hiring Team,", "I am thrilled to apply for this role.", "Best regards,"],
                    "language": "en",
                },
            )
            assert save_r.status_code == 200, save_r.text
            saved_body = save_r.json()
            assert saved_body["exists"] is True
            assert saved_body["filename"].endswith(".docx")
            assert Path(saved_body["file_path"]).is_file()
            assert saved_body["subject"] == "Junior Product Manager Application"
            assert any("thrilled to apply" in p for p in saved_body["paragraphs"])

            get_r = client.get("/api/v1/jobs/job-alpha-1/letter", headers=auth_headers(ADMIN_TOKEN))
            assert get_r.status_code == 200
            assert get_r.json()["exists"] is True
            assert get_r.json()["filename"] == saved_body["filename"]

            dl = client.get("/api/v1/jobs/job-alpha-1/letter/download", headers=auth_headers(ADMIN_TOKEN))
            assert dl.status_code == 200
            assert "spreadsheetml" not in dl.headers.get("content-type", "")

            # Second save overwrites the exact same .docx file in place (no duplicates)
            save_r2 = client.put(
                "/api/v1/jobs/job-alpha-1/letter",
                headers=auth_headers(ADMIN_TOKEN),
                json={
                    "recipient_company": "AlphaTech",
                    "recipient_team": "Hiring Team",
                    "recipient_location": "Paris",
                    "date_line": "France, December 26, 2026",
                    "subject": "Updated Subject",
                    "paragraphs": ["Dear Hiring Team,", "Updated body paragraph text.", "Best regards,"],
                    "language": "en",
                },
            )
            assert save_r2.status_code == 200, save_r2.text
            assert save_r2.json()["filename"] == saved_body["filename"]
            assert save_r2.json()["subject"] == "Updated Subject"
            assert any("Updated body paragraph" in p for p in save_r2.json()["paragraphs"])
            assert len(list(out_dir.glob("*.docx"))) == 1

            # Locked file in Word returns 409 and never creates a .pending.docx copy
            with patch(
                "layers.agentic.renderers.word_letter.os.replace",
                side_effect=PermissionError("File is open in Word"),
            ):
                locked_r = client.put(
                    "/api/v1/jobs/job-alpha-1/letter",
                    headers=auth_headers(ADMIN_TOKEN),
                    json={
                        "recipient_company": "AlphaTech",
                        "recipient_team": "Hiring Team",
                        "recipient_location": "Paris",
                        "date_line": "France, December 26, 2026",
                        "subject": "Locked Subject",
                        "paragraphs": ["Dear Hiring Team,", "Blocked edit.", "Best regards,"],
                        "language": "en",
                    },
                )
            assert locked_r.status_code == 409
            assert "open in Word" in locked_r.text
            assert list(out_dir.glob("*.pending.docx")) == []


def test_system_tech_health_stop_and_export(make_client):
    client, _cfg, _ = make_client(seed=True)
    with client:
        th = client.get("/api/v1/system/tech-health", headers=auth_headers(ADMIN_TOKEN))
        assert th.status_code == 200
        th_body = th.json()
        assert th_body["total_count"] == 4
        assert "database" in th_body and th_body["database"]["journal_mode"] == "WAL"
        assert "sources" in th_body and len(th_body["sources"]) >= 1

        stop = client.post("/api/v1/system/stop", headers=auth_headers(ADMIN_TOKEN))
        assert stop.status_code == 200
        assert "cancelled_executions" in stop.json()

        exp = client.get("/api/v1/system/export/download", headers=auth_headers(ADMIN_TOKEN))
        assert exp.status_code == 200
        assert len(exp.content) > 100


def test_outreach_overview_send_and_discard(make_client):
    client, _cfg, _ = make_client(seed=True)
    with client:
        ov = client.get("/api/v1/outreach", headers=auth_headers(ADMIN_TOKEN))
        assert ov.status_code == 200
        body = ov.json()
        assert "swarm" in body
        assert "targets" in body
        assert "cooldown_ledger" in body

        with patch(
            "api.services.outreach_service.GraphMailSender.send_mail",
            return_value=("graph", "graph-sent:abc123"),
        ):
            sent = client.post(
                "/api/v1/outreach/send",
                headers=auth_headers(ADMIN_TOKEN),
                json={
                    "company": "TestCorp",
                    "target_role": "Junior PM",
                    "recipient_email": "hr@testcorp.fr",
                    "subject": "Application",
                    "body": "Hello team, please find my application attached.",
                    "language": "en",
                },
            )
            assert sent.status_code == 200
            assert sent.json()["status"] == "sent"
            assert sent.json()["provider"] == "graph"

        disc = client.post(
            "/api/v1/outreach/discard",
            headers=auth_headers(ADMIN_TOKEN),
            json={"company": "TestCorp", "recipient_email": "hr@testcorp.fr"},
        )
        assert disc.status_code == 200
        assert disc.json()["status"] == "discarded"


def test_logs_stats_and_search(make_client):
    client, _cfg, _ = make_client(seed=True)
    with client:
        st = client.get("/api/v1/logs/stats", headers=auth_headers(ADMIN_TOKEN))
        assert st.status_code == 200
        assert "total_24h" in st.json()
        assert "success_rate" in st.json()

        q = client.get("/api/v1/logs?q=nonexistent_token_xyz", headers=auth_headers(ADMIN_TOKEN))
        assert q.status_code == 200
        assert q.json()["pagination"]["total"] == 0

        # Multi-select severity & sort_order
        multi = client.get("/api/v1/logs?severity=WARN,ERROR&sort_order=asc", headers=auth_headers(ADMIN_TOKEN))
        assert multi.status_code == 200
        for item in multi.json()["items"]:
            assert item["level"].upper() in ("WARN", "WARNING", "ERROR")

        # Multi-select layer
        multi_layer = client.get(
            "/api/v1/logs?layer=api.access,audit&sort_order=desc",
            headers=auth_headers(ADMIN_TOKEN),
        )
        assert multi_layer.status_code == 200

        # Invalid severity token -> 422
        bad = client.get("/api/v1/logs?severity=INFO,BOGUS", headers=auth_headers(ADMIN_TOKEN))
        assert bad.status_code == 422


def test_jobs_excel_column_filters_and_sorting(make_client):
    client, _cfg, _ = make_client(seed=True)
    with client:
        # Per-column text filters + max_age_days
        r_title = client.get("/api/v1/jobs?title=Product", headers=auth_headers(ADMIN_TOKEN))
        assert r_title.status_code == 200

        r_id = client.get("/api/v1/jobs?id_filter=%231", headers=auth_headers(ADMIN_TOKEN))
        assert r_id.status_code == 200
        for item in r_id.json()["items"]:
            assert "1" in str(item["id"])

        r_age = client.get("/api/v1/jobs?max_age_days=30", headers=auth_headers(ADMIN_TOKEN))
        assert r_age.status_code == 200

        # Multi-select filters
        r_multi = client.get(
            "/api/v1/jobs?source=hellowork,welcometothejungle&language=fr,en&contract_type=CDI,CDD&work_mode=hybrid,onsite",
            headers=auth_headers(ADMIN_TOKEN),
        )
        assert r_multi.status_code == 200

        # New sort_by columns
        for col in ("contract_type", "language", "source", "easy_apply", "has_letter"):
            rs = client.get(
                f"/api/v1/jobs?sort_by={col}&sort_order=desc",
                headers=auth_headers(ADMIN_TOKEN),
            )
            assert rs.status_code == 200

        # Motivation letter filter (artifact-aware)
        r_has_yes = client.get("/api/v1/jobs?has_letter=true", headers=auth_headers(ADMIN_TOKEN))
        assert r_has_yes.status_code == 200
        for item in r_has_yes.json()["items"]:
            assert item["has_letter"] is True

        r_has_no = client.get("/api/v1/jobs?has_letter=false", headers=auth_headers(ADMIN_TOKEN))
        assert r_has_no.status_code == 200
        for item in r_has_no.json()["items"]:
            assert item["has_letter"] is False


def test_config_and_secrets_crud_isolated(make_client, tmp_path: Path):
    filters_file = tmp_path / "filters.yaml"
    filters_file.write_text("max_years_required: 3\ncontract_types:\n  - CDI\n", encoding="utf-8")
    env_file = tmp_path / ".env"
    env_file.write_text("DEMO_KEY=abc123\n", encoding="utf-8")

    client, _cfg, _ = make_client()
    client.app.state.container.config_service = ConfigManagementService(
        config_paths={"filters": filters_file},
        env_path=env_file,
    )
    with client:
        got = client.get("/api/v1/config/filters", headers=auth_headers(ADMIN_TOKEN))
        assert got.status_code == 200
        assert got.json()["parsed"]["max_years_required"] == 3

        upd = client.put(
            "/api/v1/config/filters",
            headers=auth_headers(ADMIN_TOKEN),
            json={"raw_yaml": "max_years_required: 2\ncontract_types:\n  - CDI\n  - CDD\n"},
        )
        assert upd.status_code == 200
        assert upd.json()["parsed"]["max_years_required"] == 2

        bad_yaml = client.put(
            "/api/v1/config/filters",
            headers=auth_headers(ADMIN_TOKEN),
            json={"raw_yaml": "just a string"},
        )
        assert bad_yaml.status_code == 422

        sec = client.get("/api/v1/config/secrets", headers=auth_headers(ADMIN_TOKEN))
        assert sec.status_code == 200
        assert sec.json()["items"] == [{"key": "DEMO_KEY", "value": "abc123"}]

        sec_upd = client.put(
            "/api/v1/config/secrets",
            headers=auth_headers(ADMIN_TOKEN),
            json={"items": [{"key": "DEMO_KEY", "value": "xyz789"}, {"key": "NEW_KEY", "value": "hello"}]},
        )
        assert sec_upd.status_code == 200
        assert sec_upd.json()["count"] == 2
