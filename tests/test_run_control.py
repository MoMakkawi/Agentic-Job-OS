"""Tests for universal cooperative stop/cancellation across all layers and CLI."""

from __future__ import annotations

import json
import os
import signal
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional

import yaml

import main as main_mod
from conftest import make_job
from layers.agentic.agents.motivation_letter import MotivationLetterAgent
from layers.agentic.config import AgenticConfig, MotivationLetterConfig
from layers.agentic.models import AgentContext, CandidateContact
from layers.agentic.providers.base import BaseLLMProvider, LLMMessage, LLMResponse
from layers.agentic.providers.failover import FailoverProvider
from layers.agentic.service import AgenticService
from layers.application.service import ApplicationService
from layers.cleaning.service import CleaningService
from layers.scoring.profile import CandidateProfile
from layers.scoring.service import ScoringService
from shared.control import (
    RunCancelledError,
    RunController,
    list_active_runs,
    poll_stop_keypress,
)
from shared.db import JobStorage
from shared.models import JobStatus, SearchConfig


def _make_config(tmp_path: Path, db_path: Path) -> SearchConfig:
    repo_root = Path(__file__).resolve().parent.parent
    cfg_path = tmp_path / "app.yaml"
    cfg_path.write_text(
        yaml.safe_dump(
            {
                "sources": ["hellowork"],
                "keywords": ["Product Manager"],
                "contract_types": ["CDI"],
                "filters_path": str(repo_root / "config" / "filters.yaml"),
                "scoring_path": str(repo_root / "config" / "scoring.yaml"),
                "profile_path": str(repo_root / "config" / "cv_profile.yaml"),
                "cv_path": str(tmp_path / "cv.md"),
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
    (tmp_path / "cv.md").write_text(
        "Mohamad Faraj Makkawi. Product Manager, SQL, Python, Agile, Scrum, Jira, Power BI.",
        encoding="utf-8",
    )
    from shared.models import load_config

    return load_config(cfg_path)


def _good_en_letter_json(company: str = "Valeo") -> str:
    return json.dumps(
        {
            "subject": f"Application for Junior Product Manager — {company}",
            "salutation": "Dear Hiring Team,",
            "opening": (
                f"Your Junior Product Manager role at {company} brings together structured data "
                "standardization and cross-functional delivery. With an MSc in IT and hands-on product "
                "execution experience, I am eager to support your roadmap."
            ),
            "body_paragraphs": [
                (
                    "In my recent role, I led product strategy and requirements engineering across "
                    "multiple teams, aligning technical execution with clear operational metrics. "
                    "I partnered with engineering and business stakeholders to prioritize the backlog, "
                    "maintain documentation, and validate iterative releases."
                ),
                (
                    "With hands-on skills in SQL, Python, Jira, Agile, Scrum, and Power BI, "
                    "I bring a disciplined, collaborative approach to discovery, delivery, and "
                    "end-to-end stakeholder communication across complex environments."
                ),
            ],
            "closing": (
                f"I would welcome the opportunity to discuss how my background can contribute to {company}. "
                "Thank you for your time and consideration."
            ),
            "sign_off": "Best regards,",
        }
    )


def _plan_json(company: str = "Valeo") -> str:
    return json.dumps(
        {
            "role_priorities": ["Requirements engineering", "SQL analytics", "Agile delivery"],
            "selected_evidence": [
                {"cv_fact": "Led product strategy", "relevance": "Direct PM match"},
            ],
            "positioning_angle": f"Strong product execution fit for {company}.",
            "subject_suggestion": f"Application for Junior Product Manager — {company}",
        }
    )


class _ScriptedProvider(BaseLLMProvider):
    name = "scripted"

    def __init__(self, on_call=None, model: str = "scripted-1") -> None:
        super().__init__(model=model, temperature=0.1, max_retries=0)
        self._on_call = on_call
        self.calls = 0
        self._lock = threading.Lock()

    def _complete(
        self,
        messages: list[LLMMessage],
        *,
        temperature: float,
        json_mode: bool,
        max_tokens: Optional[int],
    ) -> LLMResponse:
        with self._lock:
            self.calls += 1
            idx = self.calls
        prompt = messages[-1].content if messages else ""
        if self._on_call is not None:
            content = self._on_call(idx, prompt)
        else:
            content = _plan_json() if "role_priorities" in prompt else _good_en_letter_json()
        return LLMResponse(content=content, provider=self.name, model=self.model)


# --------------------------------------------------------------------------- Signal & Hotkeys


def test_run_controller_registers_and_restores_sigint():
    prev_sigint = signal.getsignal(signal.SIGINT)
    with RunController.activate("test-cmd", enable_keyboard=False, enable_file_watch=False) as ctrl:
        current = signal.getsignal(signal.SIGINT)
        assert current is not prev_sigint
        ctrl.request_stop("Ctrl+S")
        assert ctrl.stop_event.is_set()
        assert ctrl.stop_reason == "Ctrl+S"
    assert signal.getsignal(signal.SIGINT) is prev_sigint


def test_poll_stop_keypress_handles_ctrl_s_q_and_extended_keys(monkeypatch):
    def _run_with_keys(keys: list[str]) -> Optional[str]:
        seq = list(keys)

        class _FakeMsvcrt:
            @staticmethod
            def kbhit() -> bool:
                return bool(seq)

            @staticmethod
            def getwch() -> str:
                return seq.pop(0)

        monkeypatch.setattr("shared.control.is_windows_tty", lambda: True)
        monkeypatch.setitem(sys.modules, "msvcrt", _FakeMsvcrt)
        return poll_stop_keypress()

    assert _run_with_keys(["\x13"]) == "Ctrl+S"
    assert _run_with_keys(["q"]) == "key 'q'"
    assert _run_with_keys(["Q"]) == "key 'q'"
    # Extended arrow key sequence (\xe0 + H) must be consumed and ignored
    assert _run_with_keys(["\xe0", "H"]) is None
    assert _run_with_keys(["a", "b", "c"]) is None
    # Extended key followed by Ctrl+S still triggers stop
    assert _run_with_keys(["\xe0", "P", "\x13"]) == "Ctrl+S"


# --------------------------------------------------------------------------- External `stop` IPC


def test_stop_command_lists_prunes_stale_and_signals_active_run(tmp_path: Path, monkeypatch, capsys):
    rt_dir = tmp_path / "runtime"
    runs_dir = rt_dir / "runs"
    runs_dir.mkdir(parents=True)

    # Plant a stale dead PID file
    stale_run = runs_dir / "run_999999_deadbeef.json"
    stale_stop = runs_dir / "stop_999999_deadbeef.flag"
    stale_run.write_text(
        json.dumps({"run_id": "999999_deadbeef", "pid": 999999, "command": "scrape"}),
        encoding="utf-8",
    )
    stale_stop.write_text("{}", encoding="utf-8")

    # No live runs yet -> stale pruned, exit 0
    assert main_mod.main(["stop", "--runtime-dir", str(rt_dir)]) == 0
    out_empty = capsys.readouterr().out
    assert "No active" in out_empty
    assert not stale_run.exists()
    assert not stale_stop.exists()

    # Now simulate an active run belonging to a *different* live PID so send_stop_command does not skip self
    real_getpid = os.getpid()
    fake_pid = real_getpid + 123456
    monkeypatch.setattr("shared.control.is_pid_alive", lambda pid: pid in (real_getpid, fake_pid))

    with RunController.activate(
        "agent letter",
        runtime_dir=rt_dir,
        enable_keyboard=False,
        enable_file_watch=True,
    ) as ctrl:
        assert ctrl.run_file.exists()

        # `stop --list` reports active run without stopping it
        assert main_mod.main(["stop", "--list", "--runtime-dir", str(rt_dir)]) == 0
        out_list = capsys.readouterr().out
        assert "agent letter" in out_list
        assert not ctrl.stop_event.is_set()

        # Point `send_stop_command`'s self-exclusion check to fake_pid so it signals our in-process RunController
        real_os_getpid = os.getpid
        monkeypatch.setattr("shared.control.os.getpid", lambda: fake_pid)
        try:
            t0 = time.monotonic()
            # Trigger stop with --no-wait (returns immediately; watcher picks up flag within ~0.12s)
            assert main_mod.main(["stop", "--no-wait", "--runtime-dir", str(rt_dir)]) == 0
            assert ctrl.stop_event.wait(timeout=1.5), "RunController did not react to stop flag"
            assert (time.monotonic() - t0) < 1.5
            assert "stop" in ctrl.stop_reason.lower()
        finally:
            monkeypatch.setattr("shared.control.os.getpid", real_os_getpid)

    # Exiting controller removes its runtime files cleanly
    assert not ctrl.run_file.exists()
    assert not ctrl.stop_file.exists()
    assert list_active_runs(rt_dir) == []


# --------------------------------------------------------------------------- Agentic Layer


def test_motivation_letter_agent_stops_between_plan_and_draft(tmp_path: Path):
    stop_ev = threading.Event()
    stages: list[str] = []

    def _on_call(idx: int, prompt: str) -> str:
        if "role_priorities" in prompt:
            stages.append("plan")
            stop_ev.set()
            return _plan_json("Valeo")
        stages.append("draft")
        return _good_en_letter_json("Valeo")

    agent = MotivationLetterAgent(_ScriptedProvider(on_call=_on_call), cfg=MotivationLetterConfig(critic_enabled=False))
    job = make_job(url="https://example.com/j1", job_id="j1", company="Valeo", title="Junior Product Manager")
    ctx = AgentContext(
        job=job,
        profile=CandidateProfile(name="Mohamad", skills=["SQL", "Python"]),
        contact=CandidateContact(full_name="Mohamad", email="m@example.com"),
        target_language="en",
        cv_text="Mohamad. Product Manager, SQL, Python, Agile, Scrum, Jira, Power BI.",
        evidence_text="Mohamad. Product Manager, SQL, Python, Agile, Scrum, Jira, Power BI.",
    )

    try:
        agent.run(ctx, output_dir=tmp_path / "letters", render=True, stop_event=stop_ev)
        raise AssertionError("Expected RunCancelledError")
    except RunCancelledError:
        pass

    assert stages == ["plan"]
    assert not (tmp_path / "letters").exists()


def test_failover_provider_does_not_alert_or_switch_on_cancel(capsys):
    fallback_called = False

    class _CancelPrimary(BaseLLMProvider):
        name = "primary"

        def __init__(self):
            super().__init__(model="p1", max_retries=0)

        def _complete(self, messages, *, temperature, json_mode, max_tokens):
            raise RunCancelledError("Stopped by user")

    class _MockFallback(BaseLLMProvider):
        name = "ollama"

        def __init__(self):
            super().__init__(model="qwen3.8:27b", max_retries=0)

        def _complete(self, messages, *, temperature, json_mode, max_tokens):
            nonlocal fallback_called
            fallback_called = True
            return LLMResponse(content="{}", provider="ollama", model="qwen3.8:27b")

    fp = FailoverProvider(_CancelPrimary(), _MockFallback(), mode="auto")
    try:
        fp.generate("hello")
        raise AssertionError("Expected RunCancelledError")
    except RunCancelledError:
        pass

    out = capsys.readouterr().out
    assert "PROVIDER ALERT" not in out
    assert not fallback_called
    assert not fp.switched


def test_agentic_service_sequential_and_parallel_stop_gracefully(tmp_path: Path):
    def _seed_db(db_path: Path, count: int) -> JobStorage:
        st = JobStorage(db_path)
        with st.session():
            for i in range(count):
                j = make_job(
                    url=f"https://example.com/agent-stop-{i}",
                    job_id=f"as-{i}",
                    company=f"StopCo{i}",
                    title=f"Junior Product Manager {i}",
                )
                j.language = "en"
                j.status = JobStatus.SHORTLISTED.value
                j.match_score = 90 - i
                st.insert_job(j)
        return st

    # 1. Sequential stop after 1st letter completes
    db_seq = tmp_path / "seq.db"
    cfg_seq = _make_config(tmp_path, db_seq)
    st_seq = _seed_db(db_seq, 4)
    stop_seq = threading.Event()
    draft_done = {"count": 0}

    def _on_seq(idx: int, prompt: str) -> str:
        if "role_priorities" in prompt:
            return _plan_json("StopCo")
        draft_done["count"] += 1
        if draft_done["count"] == 1:
            # Stop right after the first draft is produced (wait: agent checks before render!
            # Instead, stop on the 2nd plan call so 1st letter is fully saved.)
            return _good_en_letter_json("StopCo0")
        return _good_en_letter_json("StopCo")

    plan_count = {"n": 0}

    def _on_seq_plan_stop(idx: int, prompt: str) -> str:
        if "role_priorities" in prompt:
            plan_count["n"] += 1
            if plan_count["n"] == 2:
                stop_seq.set()
            return _plan_json(f"StopCo{plan_count['n'] - 1}")
        return _good_en_letter_json(f"StopCo{plan_count['n'] - 1}")

    svc_seq = AgenticService(
        cfg_seq,
        st_seq,
        agentic_config=AgenticConfig(
            motivation_letter=MotivationLetterConfig(
                output_dir=str(tmp_path / "letters_seq"),
                critic_enabled=False,
                max_revisions=0,
                max_workers=1,
            )
        ),
        provider=_ScriptedProvider(on_call=_on_seq_plan_stop),
    )
    rep_seq = svc_seq.generate_motivation_letters(workers=1, stop_event=stop_seq)
    assert rep_seq.stopped is True
    assert rep_seq.generated == 1
    assert rep_seq.failed == 0
    assert len(list((tmp_path / "letters_seq").glob("*.docx"))) == 1

    # 2. Parallel stop (workers=3) cancels queued futures without marking them failed
    db_par = tmp_path / "par.db"
    cfg_par = _make_config(tmp_path, db_par)
    st_par = _seed_db(db_par, 6)
    stop_par = threading.Event()
    par_plans = {"n": 0}
    par_lock = threading.Lock()

    def _on_par(idx: int, prompt: str) -> str:
        if "role_priorities" in prompt:
            with par_lock:
                par_plans["n"] += 1
                cur = par_plans["n"]
            if cur >= 2:
                stop_par.set()
            return _plan_json(f"StopCo{cur}")
        time.sleep(0.05)
        return _good_en_letter_json("StopCo")

    svc_par = AgenticService(
        cfg_par,
        st_par,
        agentic_config=AgenticConfig(
            motivation_letter=MotivationLetterConfig(
                output_dir=str(tmp_path / "letters_par"),
                critic_enabled=False,
                max_revisions=0,
                max_workers=3,
            )
        ),
        provider=_ScriptedProvider(on_call=_on_par),
    )
    rep_par = svc_par.generate_motivation_letters(workers=3, stop_event=stop_par)
    assert rep_par.stopped is True
    assert rep_par.failed == 0
    assert rep_par.generated < rep_par.selected


# --------------------------------------------------------------------------- Cleaning, Scoring & Draft


def test_cleaning_and_scoring_stop_cleanly(tmp_path: Path):
    db_path = tmp_path / "l2.db"
    cfg = _make_config(tmp_path, db_path)
    st = JobStorage(db_path)
    with st.session():
        for i in range(5):
            j = make_job(
                url=f"https://example.com/l2-{i}",
                job_id=f"l2-{i}",
                company=f"Co{i}",
                title=f"Junior Product Manager {i}",
                description=(
                    "Join our product team in hybrid mode (2 days remote) based in Paris, France. "
                    "You will own the product roadmap, write user stories in Jira, track KPIs with SQL and Python, "
                    "and coordinate agile Scrum sprints across engineering and business teams. "
                    "You will also partner closely with stakeholders to run discovery workshops, prioritize the backlog, "
                    "analyze data in Power BI, and deliver measurable business impact every quarter."
                ),
            )
            st.insert_job(j)

    pre_stopped = threading.Event()
    pre_stopped.set()

    clean_rep = CleaningService(cfg, st).run(stop_event=pre_stopped)
    assert clean_rep.stopped is True
    assert clean_rep.evaluated == 0

    # Now clean normally so we can test ScoringService stop
    clean_ok = CleaningService(cfg, st).run()
    assert clean_ok.stopped is False
    assert clean_ok.kept == 5

    score_rep = ScoringService(cfg, st).run(stop_event=pre_stopped)
    assert score_rep.stopped is True
    assert score_rep.scored == 0


def test_application_service_draft_letters_stops_cleanly(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "app.db"
    cfg = _make_config(tmp_path, db_path)
    cfg.llm.provider = "ollama"
    cfg.scraper.concurrency = 1
    st = JobStorage(db_path)
    with st.session():
        for i in range(4):
            j = make_job(
                url=f"https://example.com/draft-{i}",
                job_id=f"dr-{i}",
                company=f"DraftCo{i}",
                title=f"Junior Product Manager {i}",
            )
            j.status = JobStatus.SHORTLISTED.value
            st.insert_job(j)

    stop_ev = threading.Event()
    called = {"n": 0}

    def _fake_generate(job, cv_text, config):
        called["n"] += 1
        out = tmp_path / f"letter_{called['n']}.md"
        out.write_text("letter", encoding="utf-8")
        if called["n"] == 1:
            stop_ev.set()
        return "letter", out

    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    monkeypatch.setattr("layers.application.service.generate_motivation_letter", _fake_generate)
    stats = ApplicationService(cfg, st).draft_letters(stop_event=stop_ev)
    assert stats.drafted == 1
    assert called["n"] == 1
