"""Smoke tests for the new 5-layer CLI subcommands."""

from __future__ import annotations

from pathlib import Path

import yaml

import main as main_mod
from shared.db import JobStorage
from tests.conftest import make_job


def _write_temp_config(tmp_path: Path, db_path: Path) -> Path:
    cfg = tmp_path / "app.yaml"
    cfg.write_text(
        yaml.safe_dump(
            {
                "sources": ["hellowork"],
                "keywords": ["Product Manager"],
                "contract_types": ["CDI"],
                "filters_path": str(Path(__file__).resolve().parent.parent / "config" / "filters.yaml"),
                "scoring_path": str(Path(__file__).resolve().parent.parent / "config" / "scoring.yaml"),
                "profile_path": str(Path(__file__).resolve().parent.parent / "config" / "cv_profile.yaml"),
                "cv_path": str(tmp_path / "missing_cv.pdf"),
                "storage": {
                    "db_path": str(db_path),
                    "excel_path": str(tmp_path / "tracker.xlsx"),
                    "csv_path": str(tmp_path / "tracker.csv"),
                    "letters_dir": str(tmp_path / "letters"),
                    "export_tracker": False,
                },
                "llm": {"provider": "ollama", "models": {"ollama": "qwen3.8:27b"}},
            }
        ),
        encoding="utf-8",
    )
    return cfg


def test_subcommands_end_to_end(tmp_path: Path, capsys):
    db_path = tmp_path / "jobs.db"
    cfg = _write_temp_config(tmp_path, db_path)

    job = make_job(
        url="https://www.hellowork.com/fr-fr/emplois/sub-1.html",
        job_id="sub-1",
        title="Junior Product Manager",
        company="SubCo",
        location="Viroflay",
        description=(
            "Join our product team in hybrid mode (2 days remote). "
            "You will own the product roadmap, write user stories in Jira, track KPIs with SQL, "
            "and coordinate agile Scrum sprints across engineering and business teams in France. "
            "You will also partner closely with stakeholders to run discovery workshops, prioritize the backlog, "
            "and deliver measurable business impact every quarter."
        ),
    )
    job.source = "hellowork"
    with JobStorage(db_path).session() as st:
        st.insert_job(job)

    # scrape --list-companies discovers all 37 direct company scrapers
    assert main_mod.main(["scrape", "--config", str(cfg), "--list-companies"]) == 0
    out_list = capsys.readouterr().out
    assert "DIRECT COMPANY SCRAPERS" in out_list
    assert "valeo" in out_list

    # clean --dry-run -> does not mutate DB
    assert main_mod.main(["clean", "--config", str(cfg), "--dry-run"]) == 0
    assert JobStorage(db_path).get_status_counts() == {"NEW": 1}

    # clean -> moves offer to CLEANED
    assert main_mod.main(["clean", "--config", str(cfg)]) == 0
    assert JobStorage(db_path).get_status_counts() == {"CLEANED": 1}

    # score (default = fast local multi-signal scoring, zero LLM calls) + --show-top + --explain
    capsys.readouterr()
    assert main_mod.main(["score", "--config", str(cfg)]) == 0
    out_score = capsys.readouterr().out
    assert "=== SCORING SUMMARY ===" in out_score
    assert "Pending LLM judge" not in out_score
    ev = JobStorage(db_path).get_evaluation(job.url)
    assert ev is not None
    assert ev["stage"] == "scored"
    assert ev["model"] == "local-scoring"
    assert ev["recommendation"] != "Pending LLM judge"

    assert main_mod.main(["score", "--config", str(cfg), "--show-top", "5"]) == 0
    assert "SubCo" in capsys.readouterr().out
    assert main_mod.main(["score", "--config", str(cfg), "--explain", "sub-1"]) == 0
    out_explain = capsys.readouterr().out
    assert "OFFER EXPLANATION" in out_explain
    assert "[Score " in out_explain

    # track status & track export
    assert main_mod.main(["track", "status", "--config", str(cfg)]) == 0
    out_status = capsys.readouterr().out
    assert "scored=1" in out_status

    out_xlsx = tmp_path / "exported.xlsx"
    assert main_mod.main(["track", "export", "--config", str(cfg), str(out_xlsx)]) == 0
    assert out_xlsx.exists()
