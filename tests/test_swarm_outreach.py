"""Unit and integration tests for proactive French-market outreach (`python main.py swarm`)."""

from __future__ import annotations

import email
import email.policy
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import yaml

import main as main_mod
from layers.agentic.config import OutreachAccountConfig, OutreachAttachmentsConfig, load_agentic_config
from layers.agentic.providers.base import BaseLLMProvider, LLMMessage, LLMResponse
from layers.application.draft_providers import (
    AUTHORITY,
    BaseDraftProvider,
    DraftProviderError,
    EmailDraft,
    EmlDraftProvider,
    GraphDraftProvider,
    ImapDraftProvider,
    create_draft_provider,
)
from layers.application.outreach import (
    OutreachService,
    _ensure_contact_signature,
    _format_stream_event,
    build_swarm_prompt,
    run_agy_swarm,
    validate_outreach_payload,
)
from shared.control import RunAlreadyActiveError, single_run_lock
from shared.db import JobStorage
from shared.models import load_config
from tests.conftest import make_job

_SAMPLE_BODY_FR = (
    "Bonjour l'équipe, suite à votre récente annonce sur la standardisation de vos flux "
    "industriels en France, je vous contacte au sujet d'un rôle orienté produit et "
    "transformation numérique. Lors de mon expérience chez Forvia Faurecia, j'ai piloté "
    "la standardisation d'un modèle de données sur 5 Business Groups et la migration "
    "Azure vers Palantir couvrant 1,25 Md EUR d'achats. Je serais ravi d'échanger une "
    "quinzaine de minutes cette semaine pour voir comment mon profil hybride tech et "
    "métier pourrait accompagner vos priorités en cours. Bien cordialement, Mohamad."
)

_SAMPLE_BODY_EN = (
    "Hello team, following your recent launch expanding industrial data workflows across "
    "France, I am reaching out regarding a product and digital transformation role. During "
    "my internship at Forvia Faurecia, I led data model standardization across five "
    "business groups and an Azure to Palantir migration covering 1.25B EUR in spend and "
    "17.9k parts. I also supported AI adoption on TVO Web across more than 75 plants. "
    "Would you be open to a brief 15-minute intro chat next week to explore how I could "
    "support your roadmap? Best regards, Mohamad."
)


def _write_temp_configs(
    tmp_path: Path,
    *,
    db_path: Path,
    output_json: Path,
    eml_dir: Path,
    token_cache: Path,
) -> tuple[Path, Path]:
    repo_root = Path(__file__).resolve().parent.parent
    agentic_cfg = tmp_path / "agentic.yaml"
    agentic_cfg.write_text(
        yaml.safe_dump(
            {
                "version": "1.0",
                "outreach": {
                    "enabled": True,
                    "daily_limit": 5,
                    "lookback_days": 30,
                    "word_count_range": [80, 120],
                    "languages": ["fr", "en"],
                    "default_provider": "graph",
                    "default_account": "hotmail",
                    "output_json": str(output_json),
                    "eml_output_dir": str(eml_dir),
                    "agy_command": "agy",
                    "agy_timeout_sec": 60,
                    "accounts": {
                        "hotmail": {
                            "address": "momakkawi@hotmail.com",
                            "provider": "graph",
                            "client_id_env": "MS_CLIENT_ID",
                            "token_cache": str(token_cache),
                        },
                        "gmail": {
                            "address": "momakkawi@gmail.com",
                            "provider": "imap",
                            "imap_host": "imap.gmail.com",
                            "imap_port": 993,
                            "username_env": "GMAIL_USERNAME",
                            "password_env": "GMAIL_APP_PASSWORD",
                            "drafts_folder": "[Gmail]/Drafts",
                        },
                    },
                },
            }
        ),
        encoding="utf-8",
    )

    app_cfg = tmp_path / "app.yaml"
    app_cfg.write_text(
        yaml.safe_dump(
            {
                "sources": ["hellowork"],
                "filters_path": str(repo_root / "config" / "filters.yaml"),
                "scoring_path": str(repo_root / "config" / "scoring.yaml"),
                "profile_path": str(repo_root / "config" / "cv_profile.yaml"),
                "agentic_path": str(agentic_cfg),
                "cv_path": str(tmp_path / "missing_cv.pdf"),
                "storage": {
                    "db_path": str(db_path),
                    "excel_path": str(tmp_path / "tracker.xlsx"),
                    "csv_path": str(tmp_path / "tracker.csv"),
                    "letters_dir": str(tmp_path / "letters"),
                    "export_tracker": False,
                },
            }
        ),
        encoding="utf-8",
    )
    return app_cfg, agentic_cfg


def test_outreach_config_loading_and_account_resolution():
    repo_root = Path(__file__).resolve().parent.parent
    cfg = load_agentic_config(repo_root / "config" / "agentic.yaml")
    out = cfg.outreach

    assert out.enabled is True
    assert out.weekly_limit == 10
    assert out.limit_window_days == 7
    assert out.daily_limit == 10
    assert out.lookback_days == 30
    assert out.word_count_range == (80, 120)
    assert out.languages == ["fr", "en"]
    assert out.default_provider == "graph"
    assert out.default_account == "hotmail"

    hotmail = out.resolve_account()
    assert hotmail.address == "momakkawi@hotmail.com"
    assert hotmail.provider == "graph"
    assert hotmail.client_id_env == "MS_CLIENT_ID"
    assert hotmail.token_cache == "data/runtime/ms_token_cache.bin"
    assert hotmail.authority == "https://login.microsoftonline.com/consumers"

    with pytest.raises(ValueError, match="Unknown outreach account alias"):
        out.resolve_account("nonexistent")


def test_outreach_config_supports_future_gmail_imap_alias(tmp_path: Path):
    app_cfg_path, agentic_cfg_path = _write_temp_configs(
        tmp_path,
        db_path=tmp_path / "jobs.db",
        output_json=tmp_path / "out.json",
        eml_dir=tmp_path / "drafts",
        token_cache=tmp_path / "cache.bin",
    )
    cfg = load_agentic_config(agentic_cfg_path)
    gmail = cfg.outreach.resolve_account("GMAIL")
    assert gmail.provider == "imap"
    assert gmail.imap_host == "imap.gmail.com"
    assert gmail.drafts_folder == "[Gmail]/Drafts"
    provider = create_draft_provider("imap", gmail)
    assert isinstance(provider, ImapDraftProvider)
    assert isinstance(provider, BaseDraftProvider)
    assert app_cfg_path.exists()


def test_graph_draft_provider_silent_refresh_and_draft_only_post(tmp_path: Path, monkeypatch):
    cache_path = tmp_path / "runtime" / "ms_token_cache.bin"
    cache_path.parent.mkdir(parents=True)
    cache_path.write_text('{"AccessToken": {}}', encoding="utf-8")

    monkeypatch.setenv("MS_CLIENT_ID", "fake-client-id-123")

    captured: dict[str, object] = {}

    class _FakeCache:
        def __init__(self) -> None:
            self.has_state_changed = False
            self._data = ""

        def deserialize(self, raw: str) -> None:
            self._data = raw

        def serialize(self) -> str:
            return '{"refreshed": true}'

    class _FakePCA:
        def __init__(self, client_id, authority=None, token_cache=None) -> None:
            captured["client_id"] = client_id
            captured["authority"] = authority
            self._cache = token_cache

        def get_accounts(self, username=None):
            captured["username"] = username
            return [{"username": "momakkawi@hotmail.com"}]

        def acquire_token_silent(self, scopes, account=None):
            captured["scopes"] = list(scopes)
            self._cache.has_state_changed = True
            return {"access_token": "tok-abc-123"}

    fake_msal = SimpleNamespace(
        SerializableTokenCache=_FakeCache,
        PublicClientApplication=_FakePCA,
    )
    monkeypatch.setitem(sys.modules, "msal", fake_msal)

    def _fake_post(url, headers=None, json=None, timeout=None):
        captured["post_url"] = url
        captured["post_headers"] = headers
        captured["post_json"] = json
        captured["post_timeout"] = timeout
        return SimpleNamespace(status_code=201, json=lambda: {"id": "AAMkDraftId123"}, text="")

    fake_requests = SimpleNamespace(post=_fake_post)
    monkeypatch.setitem(sys.modules, "requests", fake_requests)

    provider = GraphDraftProvider(
        token_cache_path=cache_path,
        account_address="momakkawi@hotmail.com",
        scopes=["Mail.ReadWrite", "Mail.Send"],  # Mail.Send must be stripped!
        allow_device_flow=False,
    )
    draft_id = provider.save_draft(
        EmailDraft(
            to="talent@example-fr.io",
            subject="Candidature spontanée — Produit & IA",
            body=_SAMPLE_BODY_FR,
            from_address="momakkawi@hotmail.com",
            company="Mistral Test SAS",
        )
    )

    assert draft_id == "AAMkDraftId123"
    assert captured["authority"] == AUTHORITY == "https://login.microsoftonline.com/consumers"
    assert captured["client_id"] == "fake-client-id-123"
    assert captured["scopes"] == ["Mail.ReadWrite"]
    assert captured["post_url"] == "https://graph.microsoft.com/v1.0/me/messages"
    assert captured["post_headers"]["Authorization"] == "Bearer tok-abc-123"
    assert captured["post_json"]["isDraft"] is True
    assert captured["post_json"]["toRecipients"] == [{"emailAddress": {"address": "talent@example-fr.io"}}]
    assert json.loads(cache_path.read_text(encoding="utf-8")) == {"refreshed": True}


def test_graph_draft_provider_errors_cleanly_without_client_id_or_cache(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("MS_CLIENT_ID", raising=False)
    provider = GraphDraftProvider(token_cache_path=tmp_path / "missing.bin", allow_device_flow=False)
    with pytest.raises(DraftProviderError, match="MS_CLIENT_ID"):
        provider.save_draft(EmailDraft(to="hr@acme.fr", subject="Test", body=_SAMPLE_BODY_FR))

    monkeypatch.setenv("MS_CLIENT_ID", "cid-123")

    class _EmptyCache:
        has_state_changed = False

        def deserialize(self, raw: str) -> None:
            pass

    class _EmptyPCA:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def get_accounts(self, username=None):
            return []

    monkeypatch.setitem(
        sys.modules,
        "msal",
        SimpleNamespace(SerializableTokenCache=_EmptyCache, PublicClientApplication=_EmptyPCA),
    )
    with pytest.raises(DraftProviderError, match="No cached Microsoft Graph token"):
        provider.save_draft(EmailDraft(to="hr@acme.fr", subject="Test", body=_SAMPLE_BODY_FR))


def test_eml_draft_provider_writes_rfc822_unsent_file(tmp_path: Path):
    drafts_dir = tmp_path / "drafts"
    provider = EmlDraftProvider(output_dir=drafts_dir, from_address="momakkawi@hotmail.com")
    out_path = Path(
        provider.save_draft(
            EmailDraft(
                to="recrutement@societe-fr.io",
                subject="Échange produit & IA — Rennes",
                body=_SAMPLE_BODY_FR,
                company="Société Française SAS",
                source_url="https://societe-fr.io/carrieres",
            )
        )
    )

    assert out_path.exists()
    assert out_path.suffix == ".eml"
    assert out_path.parent == drafts_dir

    parsed = email.message_from_bytes(out_path.read_bytes())
    assert parsed["X-Unsent"] == "1"
    assert parsed["From"] == "momakkawi@hotmail.com"
    assert parsed["To"] == "recrutement@societe-fr.io"
    assert "Rennes" in str(parsed["Subject"])
    body = parsed.get_payload(decode=True).decode("utf-8")
    assert "Forvia Faurecia" in body


def test_imap_draft_provider_appends_draft_using_env_credentials(monkeypatch):
    monkeypatch.setenv("GMAIL_USERNAME", "momakkawi@gmail.com")
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "super-secret-app-pw")

    mock_conn = MagicMock()
    mock_conn.append.return_value = ("OK", [b"APPEND completed"])
    mock_ctor = MagicMock(return_value=mock_conn)
    monkeypatch.setattr("layers.application.draft_providers.imap.imaplib.IMAP4_SSL", mock_ctor)

    provider = ImapDraftProvider(
        host="imap.gmail.com",
        port=993,
        username_env="GMAIL_USERNAME",
        password_env="GMAIL_APP_PASSWORD",
        drafts_folder="[Gmail]/Drafts",
        from_address="momakkawi@gmail.com",
    )
    ref = provider.save_draft(
        EmailDraft(
            to="talent@france-tech.fr",
            subject="Product & AI transformation",
            body=_SAMPLE_BODY_EN,
            company="France Tech",
        )
    )

    assert ref.startswith("imap:[Gmail]/Drafts:<")
    mock_ctor.assert_called_once_with("imap.gmail.com", 993)
    mock_conn.login.assert_called_once_with("momakkawi@gmail.com", "super-secret-app-pw")
    args = mock_conn.append.call_args.args
    assert args[0] == "[Gmail]/Drafts"
    assert args[1] == r"(\Draft)"
    assert b"X-Unsent: 1" in args[3]
    mock_conn.logout.assert_called_once()


def test_imap_draft_provider_rejects_missing_env_credentials(monkeypatch):
    monkeypatch.delenv("IMAP_USERNAME", raising=False)
    monkeypatch.delenv("IMAP_PASSWORD", raising=False)
    provider = ImapDraftProvider(host="imap.example.io")
    with pytest.raises(DraftProviderError, match="IMAP_USERNAME"):
        provider.save_draft(EmailDraft(to="a@france-tech.fr", subject="S", body=_SAMPLE_BODY_EN))


def test_validate_outreach_payload_drops_unverified_and_deduplicates():
    payload = {
        "drafts": [
            {
                "company": "Alpha France SAS",
                "target_role": "Junior Product Manager",
                "source_url": "https://alpha-france.fr/careers",
                "hook": "Launched AI supply-chain analytics suite in Lyon.",
                "recipient_email": "careers@alpha-france.fr",
                "language": "en",
                "subject": "Product & AI at Alpha France",
                "body": _SAMPLE_BODY_EN,
            },
            {
                "company": "No URL Corp",
                "target_role": "PM",
                "source_url": "",
                "hook": "Hires in Paris",
                "recipient_email": "jobs@nourl.fr",
                "language": "fr",
                "subject": "S",
                "body": _SAMPLE_BODY_FR,
            },
            {
                "company": "Placeholder Host Corp",
                "target_role": "PM",
                "source_url": "https://example.com/jobs",
                "hook": "Hires in Paris",
                "recipient_email": "jobs@realcorp.fr",
                "language": "fr",
                "subject": "S",
                "body": _SAMPLE_BODY_FR,
            },
            {
                "company": "NoReply Corp",
                "target_role": "PM",
                "source_url": "https://noreply-corp.fr/about",
                "hook": "Expanding",
                "recipient_email": "no-reply@noreply-corp.fr",
                "language": "fr",
                "subject": "S",
                "body": _SAMPLE_BODY_FR,
            },
            {
                "company": "Fake Email Corp",
                "target_role": "PM",
                "source_url": "https://fakemail.fr/team",
                "hook": "Expanding",
                "recipient_email": "alice@example.com",
                "language": "fr",
                "subject": "S",
                "body": _SAMPLE_BODY_FR,
            },
            {
                "company": "Bad Lang Corp",
                "target_role": "PM",
                "source_url": "https://badlang.fr/jobs",
                "hook": "Expanding",
                "recipient_email": "hr@badlang.fr",
                "language": "de",
                "subject": "S",
                "body": _SAMPLE_BODY_EN,
            },
            {
                # Duplicate of Alpha France SAS (accent/case variation)
                "company": "alpha france sas",
                "target_role": "Product Owner",
                "source_url": "https://alpha-france.fr/team",
                "hook": "Another page",
                "recipient_email": "other@alpha-france.fr",
                "language": "fr",
                "subject": "S",
                "body": _SAMPLE_BODY_FR,
            },
        ]
    }

    valid, drops = validate_outreach_payload(payload, word_count_range=(80, 120), allowed_languages=("fr", "en"))
    assert len(valid) == 1
    assert valid[0].company == "Alpha France SAS"
    assert len(drops) == 6
    assert any("missing source_url" in d for d in drops)
    assert any("placeholder source_url host" in d for d in drops)
    assert any("non-contact email prefix" in d for d in drops)
    assert any("placeholder email domain" in d for d in drops)
    assert any("unsupported language" in d for d in drops)
    assert any("duplicate company" in d for d in drops)


def test_outreach_ledger_dedup_only_and_lookback_expiration(tmp_path: Path):
    db_path = tmp_path / "jobs.db"
    now = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)
    recent = (now - timedelta(days=5)).isoformat()
    old = (now - timedelta(days=45)).isoformat()

    with JobStorage(db_path).session() as st:
        st.insert_job(make_job(url="https://jobs.example/1", job_id="1", title="PM", company="ExistingJobCo"))
        st.record_outreach_draft(
            company="Société Alpha",
            recipient_email="Talent@Alpha.fr",
            target_role="Product Manager",
            source_url="https://alpha.fr/careers",
            draft_ref="draft-1",
            drafted_at=recent,
        )
        st.record_outreach_draft(
            company="OldBeta SAS",
            recipient_email="hr@oldbeta.fr",
            draft_ref="draft-old",
            drafted_at=old,
        )

        # Accent/case-insensitive company cooldown match
        hit_comp = st.is_outreach_on_cooldown(
            company="societe alpha",
            recipient_email="other@alpha.fr",
            lookback_days=30,
            now=now,
        )
        assert hit_comp is not None and hit_comp["match_on"] == "company"

        # Case-insensitive email cooldown match
        hit_email = st.is_outreach_on_cooldown(
            company="Different Name",
            recipient_email="talent@alpha.fr",
            lookback_days=30,
            now=now,
        )
        assert hit_email is not None and hit_email["match_on"] == "email"

        # Expired outside lookback_days window
        assert st.is_outreach_on_cooldown(company="OldBeta SAS", lookback_days=30, now=now) is None
        # Still inside if lookback_days is wider
        assert st.is_outreach_on_cooldown(company="OldBeta SAS", lookback_days=60, now=now) is not None
        # Existing `jobs` table rows untouched and never treated as outreach cooldown
        assert st.is_outreach_on_cooldown(company="ExistingJobCo", lookback_days=30, now=now) is None
        assert len(st.get_all_jobs()) == 1


def test_single_run_lock_blocks_overlap_and_cleans_stale_lock(tmp_path: Path):
    rt_dir = tmp_path / "runtime"
    with single_run_lock("swarm", runtime_dir=rt_dir, command="swarm") as lock_path:
        assert lock_path.exists()
        with pytest.raises(RunAlreadyActiveError):
            with single_run_lock("swarm", runtime_dir=rt_dir, command="swarm"):
                pass
    assert not lock_path.exists()

    # Simulate stale lock with dead PID
    rt_dir.mkdir(parents=True, exist_ok=True)
    stale_lock = rt_dir / "swarm.lock"
    stale_lock.write_text(json.dumps({"pid": 999999, "run_id": "stale", "started_at": "2020-01-01T00:00:00+00:00"}), encoding="utf-8")
    with single_run_lock("swarm", runtime_dir=rt_dir, command="swarm"):
        assert stale_lock.exists()
    assert not stale_lock.exists()


def test_cli_swarm_dry_run_skips_provider_and_db_write(tmp_path: Path, monkeypatch, capsys):
    db_path = tmp_path / "jobs.db"
    output_json = tmp_path / "runtime" / "swarm_outreach.json"
    eml_dir = tmp_path / "drafts"
    rt_dir = tmp_path / "runtime"
    log_file = tmp_path / "logs" / "pipeline.jsonl"
    app_cfg, _ = _write_temp_configs(
        tmp_path,
        db_path=db_path,
        output_json=output_json,
        eml_dir=eml_dir,
        token_cache=rt_dir / "ms_token_cache.bin",
    )
    monkeypatch.setenv("JOBOS_LOG_FILE", str(log_file))

    seen_prompts: list[str] = []

    def _fake_agy(prompt: str, agy_command: str = "agy", timeout_sec: float = 60.0):
        seen_prompts.append(prompt)
        output_json.parent.mkdir(parents=True, exist_ok=True)
        output_json.write_text(
            json.dumps(
                {
                    "generated_at": "2026-12-25T10:00:00Z",
                    "drafts": [
                        {
                            "company": "Rennes Data Lab",
                            "target_role": "Junior Product Manager",
                            "source_url": "https://rennes-datalab.fr/carrieres",
                            "hook": "Raised Series A to expand industrial AI tooling in Brittany.",
                            "recipient_email": "talent@rennes-datalab.fr",
                            "language": "fr",
                            "subject": "Produit & transformation IA — Rennes Data Lab",
                            "body": _SAMPLE_BODY_FR,
                        },
                        {
                            "company": "Ghost Corp",
                            "target_role": "PM",
                            "source_url": "",
                            "hook": "No source url",
                            "recipient_email": "hr@ghost.fr",
                            "language": "fr",
                            "subject": "Drop me",
                            "body": _SAMPLE_BODY_FR,
                        },
                    ],
                }
            ),
            encoding="utf-8",
        )
        return 0, "ok", ""

    monkeypatch.setattr("layers.application.outreach.run_agy_swarm", _fake_agy)
    monkeypatch.setattr(
        "layers.application.outreach.create_draft_provider",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("provider must NOT be called in --dry-run")),
    )

    rc = main_mod.main(
        [
            "swarm",
            "--config", str(app_cfg),
            "--dry-run",
            "--limit", "2",
            "--runtime-dir", str(rt_dir),
        ]
    )
    assert rc == 0
    assert len(seen_prompts) == 1
    assert seen_prompts[0].startswith("/swarm ")
    assert "data/jobs.db" in seen_prompts[0]
    assert "read, open, or query" in seen_prompts[0]
    assert "Forvia Faurecia" in seen_prompts[0]

    # DB must NOT be created in dry-run, and no .eml written
    assert not db_path.exists()
    assert not eml_dir.exists()

    out = capsys.readouterr().out
    assert "Dropped outreach candidate: draft[2] (Ghost Corp): missing source_url" in out
    assert "=== SWARM OUTREACH DRY RUN (1 validated draft(s)) ===" in out
    dry_run_block = out.split("=== SWARM OUTREACH DRY RUN", 1)[1]
    assert "Rennes Data Lab" in dry_run_block
    assert "WOULD SAVE DRAFT" in dry_run_block
    assert "Ghost Corp" not in dry_run_block


class _ScriptedLLMProvider(BaseLLMProvider):
    name = "scripted"

    def __init__(self, model: str = "scripted-1") -> None:
        super().__init__(model=model, temperature=0.1, max_retries=0)
        self.calls = 0

    def _complete(
        self,
        messages: list[LLMMessage],
        *,
        temperature: float,
        json_mode: bool,
        max_tokens=None,
    ) -> LLMResponse:
        self.calls += 1
        prompt = messages[-1].content if messages else ""
        if "role_priorities" in prompt:
            content = json.dumps(
                {
                    "role_priorities": ["Product strategy", "Data standardization", "Agile delivery"],
                    "selected_evidence": [
                        {"cv_fact": "Steel DB at Forvia Faurecia", "relevance": "Direct data standardization match"},
                    ],
                    "positioning_angle": "Hybrid tech and business profile grounded in industrial projects.",
                    "subject_suggestion": "Candidature — Consultant AMOA",
                }
            )
        elif '"approved"' in prompt:
            content = json.dumps({"approved": True, "issues": []})
        else:
            is_fr = "strictly in **French**" in prompt or "in **French**" in prompt
            if is_fr:
                content = json.dumps(
                    {
                        "subject": "Candidature — Consultant AMOA",
                        "salutation": "Madame, Monsieur,",
                        "opening": (
                            "Votre recrutement à Paris en conseil Supply Chain et IT a retenu toute mon attention. "
                            "Mon parcours hybride tech et métier correspond directement à vos enjeux."
                        ),
                        "body_paragraphs": [
                            (
                                "Lors de mon expérience chez Forvia Faurecia, j'ai piloté la standardisation de Steel DB "
                                "sur 5 Business Groups et accompagné la migration Azure vers Palantir. "
                                "J'ai également contribué à l'alignement produit sur la plateforme IA TVO Web."
                            ),
                            (
                                "Actuellement en MSc IT à IMT Atlantique, je maîtrise les méthodes Agile et Scrum, "
                                "la rédaction de spécifications fonctionnelles et l'analyse de données avec SQL et Power BI "
                                "pour accompagner efficacement les équipes métiers et techniques."
                            ),
                        ],
                        "closing": (
                            "Je serais ravi d'échanger avec vous lors d'un entretien afin de présenter plus en détail "
                            "mon parcours. Je vous remercie pour votre attention."
                        ),
                        "sign_off": "Cordialement,",
                    }
                )
            else:
                content = json.dumps(
                    {
                        "subject": "Application — Junior Product Manager",
                        "salutation": "Dear Hiring Team,",
                        "opening": (
                            "Your role combining product strategy and industrial data workflows caught my attention. "
                            "My hybrid tech-and-business background aligns closely with your team's goals."
                        ),
                        "body_paragraphs": [
                            (
                                "At Forvia Faurecia, I led product strategy and data model standardization for Steel DB "
                                "across 5 Business Groups, supporting the Azure-to-Palantir migration and cross-functional alignment. "
                                "I also contributed to product consulting on the TVO Web AI platform."
                            ),
                            (
                                "Currently completing an MSc in IT at IMT Atlantique, I bring hands-on skills in Agile, "
                                "Scrum, requirements engineering, SQL, Python, Jira, and Power BI to deliver structured "
                                "outcomes across business and engineering stakeholders."
                            ),
                        ],
                        "closing": (
                            "I would welcome the opportunity to discuss how my background can contribute to your team. "
                            "Thank you for your time and consideration."
                        ),
                        "sign_off": "Best regards,",
                    }
                )
        return LLMResponse(content=content, provider=self.name, model=self.model)


def test_cli_swarm_live_eml_saves_respects_limit_and_cooldown(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "jobs.db"
    output_json = tmp_path / "runtime" / "swarm_outreach.json"
    eml_dir = tmp_path / "drafts"
    rt_dir = tmp_path / "runtime"
    log_file = tmp_path / "logs" / "pipeline.jsonl"
    app_cfg, _ = _write_temp_configs(
        tmp_path,
        db_path=db_path,
        output_json=output_json,
        eml_dir=eml_dir,
        token_cache=rt_dir / "ms_token_cache.bin",
    )
    monkeypatch.setenv("JOBOS_LOG_FILE", str(log_file))

    sample_payload = {
        "generated_at": "2026-12-25T10:00:00Z",
        "drafts": [
            {
                "company": "Bretagne Mobility SAS",
                "target_role": "Product Owner",
                "source_url": "https://bretagne-mobility.fr/jobs",
                "hook": "Expanding electric fleet analytics platform in Nantes and Rennes.",
                "recipient_email": "jobs@bretagne-mobility.fr",
                "language": "fr",
                "subject": "Produit & données — Bretagne Mobility",
                "body": _SAMPLE_BODY_FR,
            },
            {
                "company": "Paris FinOps SAS",
                "target_role": "Business Analyst",
                "source_url": "https://paris-finops.fr/careers",
                "hook": "Launched automated spend visibility product for European industrials.",
                "recipient_email": "talent@paris-finops.fr",
                "language": "en",
                "subject": "Product & Spend Visibility — Paris FinOps",
                "body": _SAMPLE_BODY_EN,
            },
            {
                "company": "Lyon Industry Tech",
                "target_role": "Digital Transformation Analyst",
                "source_url": "https://lyon-industry.fr/about",
                "hook": "New smart-factory rollout announced across Auvergne-Rhône-Alpes.",
                "recipient_email": "contact@lyon-industry.fr",
                "language": "en",
                "subject": "Digital Transformation — Lyon Industry Tech",
                "body": _SAMPLE_BODY_EN,
            },
        ],
    }

    def _fake_agy(prompt: str, agy_command: str = "agy", timeout_sec: float = 60.0):
        output_json.parent.mkdir(parents=True, exist_ok=True)
        output_json.write_text(json.dumps(sample_payload), encoding="utf-8")
        return 0, "ok", ""

    monkeypatch.setattr("layers.application.outreach.run_agy_swarm", _fake_agy)
    fake_llm = _ScriptedLLMProvider()
    monkeypatch.setattr("layers.application.outreach.create_provider_with_fallback", lambda *a, **kw: fake_llm)

    # First run with --limit 2 saves exactly 2 EML drafts (with --no-cv to isolate cooldown test)
    rc1 = main_mod.main(
        [
            "swarm",
            "--config", str(app_cfg),
            "--provider", "eml",
            "--limit", "2",
            "--lookback-days", "30",
            "--no-cv",
            "--runtime-dir", str(rt_dir),
        ]
    )
    assert rc1 == 0
    eml_files_1 = list(eml_dir.glob("*.eml"))
    assert len(eml_files_1) == 2
    history_1 = JobStorage(db_path).get_outreach_history()
    assert len(history_1) == 2

    # Second run skips the 2 previously drafted companies via cooldown and saves the 3rd
    rc2 = main_mod.main(
        [
            "swarm",
            "--config", str(app_cfg),
            "--provider", "eml",
            "--limit", "2",
            "--lookback-days", "30",
            "--no-cv",
            "--runtime-dir", str(rt_dir),
        ]
    )
    assert rc2 == 0
    eml_files_2 = list(eml_dir.glob("*.eml"))
    assert len(eml_files_2) == 3
    history_2 = JobStorage(db_path).get_outreach_history()
    assert {row["company"] for row in history_2} == {
        "Bretagne Mobility SAS",
        "Paris FinOps SAS",
        "Lyon Industry Tech",
    }

    # Structured run events logged to pipeline.jsonl
    assert log_file.exists()
    events = [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    event_names = {e.get("data", {}).get("event") for e in events}
    assert "swarm_start" in event_names
    assert "swarm_validation" in event_names
    assert "outreach_letter_generated" in event_names
    assert "swarm_draft_saved" in event_names
    assert "swarm_draft_dropped_seen" in event_names
    assert "swarm_complete" in event_names


def test_build_swarm_prompt_uses_profile_and_filters_without_jobs_db():
    repo_root = Path(__file__).resolve().parent.parent
    prompt = build_swarm_prompt(
        profile_path=repo_root / "config" / "cv_profile.yaml",
        filters_path=repo_root / "config" / "filters.yaml",
        output_json_path="data/runtime/swarm_outreach.json",
        limit=5,
        word_count_range=(80, 120),
        languages=("fr", "en"),
    )
    assert prompt.startswith("/swarm ")
    assert "LIVE internet in France" in prompt
    assert "NEVER guess" in prompt
    assert "80-120 words" in prompt
    assert "DO NOT read, open, or query `data/jobs.db`" in prompt
    assert "Steel DB (Forvia Faurecia)" in prompt


def test_graph_preflight_fails_fast_before_running_agy(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "jobs.db"
    output_json = tmp_path / "runtime" / "swarm_outreach.json"
    eml_dir = tmp_path / "drafts"
    rt_dir = tmp_path / "runtime"
    app_cfg_path, agentic_cfg_path = _write_temp_configs(
        tmp_path,
        db_path=db_path,
        output_json=output_json,
        eml_dir=eml_dir,
        token_cache=rt_dir / "ms_token_cache.bin",
    )
    monkeypatch.delenv("MS_CLIENT_ID", raising=False)

    agy_called = {"count": 0}

    def _should_not_run(*args, **kwargs):
        agy_called["count"] += 1
        return 0, "", ""

    svc = OutreachService(
        load_config(app_cfg_path),
        load_agentic_config(agentic_cfg_path),
        runtime_dir=rt_dir,
        agy_runner=_should_not_run,
    )
    with pytest.raises(DraftProviderError, match="MS_CLIENT_ID"):
        svc.run(dry_run=False, provider_override="graph", limit=1)

    assert agy_called["count"] == 0
    assert not db_path.exists()


def test_format_stream_event_and_live_agy_streaming(tmp_path: Path, monkeypatch, capsys):
    import io
    from shared.logging import configure_logging

    configure_logging(log_file=None)

    state: dict[str, object] = {}
    assert "Launching agy /swarm (session cid-1234, model=gemini)" == _format_stream_event(
        json.dumps({"event": "init", "conversation_id": "cid-12345678", "init": {"model": "gemini"}}),
        state,
    )
    # Noise events suppressed
    assert _format_stream_event(json.dumps({"event": "step_update", "step_update": {"step_index": 0, "state": "DONE", "step_type": "user_input"}}), state) is None
    assert _format_stream_event(json.dumps({"event": "step_update", "step_update": {"step_index": 1, "state": "DONE", "step_type": "agent_response"}}), state) is None
    assert _format_stream_event(json.dumps({"event": "step_update", "step_update": {"step_index": 2, "state": "DONE", "step_type": "system_message"}}), state) is None
    assert _format_stream_event(json.dumps({"event": "step_update", "step_update": {"step_index": 3, "state": "DONE", "step_type": "tool", "tool_name": "read_file", "tool_info": {"name": "read_file", "parameters": {"Path": "C:\\skills\\swarm_pane\\SKILL.md"}}}}), state) is None
    assert _format_stream_event(json.dumps({"event": "step_update", "step_update": {"step_index": 4, "state": "DONE", "step_type": "tool", "tool_name": "write_file", "tool_info": {"name": "write_file", "parameters": {"Path": "C:\\brain\\.system_generated\\swarm\\plan.json"}}}}), state) is None

    stream_lines = [
        json.dumps({"event": "init", "conversation_id": "7c70628e-8686-4da2", "init": {"model": "gemini-neon"}}) + "\n",
        json.dumps({"event": "step_update", "step_update": {"step_index": 1, "state": "DONE", "step_type": "tool", "tool_name": "swarm", "tool_info": {"name": "swarm", "parameters": {"action": "title", "title": "French-market outreach"}}}}) + "\n",
        json.dumps({"event": "step_update", "step_update": {"step_index": 2, "state": "DONE", "step_type": "tool", "tool_name": "swarm", "tool_info": {"name": "swarm", "parameters": {"action": "add", "name": "researcher"}, "output": json.dumps({"status": "added", "name": "researcher", "model_display_name": "Gemini Neon (High)"})}}}) + "\n",
        json.dumps({"event": "step_update", "step_update": {"step_index": 3, "state": "ACTIVE", "step_type": "tool", "tool_name": "search_web", "tool_info": {"name": "search_web", "parameters": {"query": "Lokad Paris careers"}}}}) + "\n",
        json.dumps({"event": "step_update", "step_update": {"step_index": 3, "state": "DONE", "step_type": "tool", "tool_name": "search_web", "tool_info": {"name": "search_web", "parameters": {"query": "Lokad Paris careers"}}}}) + "\n",
        json.dumps({"event": "step_update", "step_update": {"step_index": 4, "state": "DONE", "step_type": "tool", "tool_name": "read_board", "tool_info": {"name": "read_board", "parameters": {"since": 4}, "output": json.dumps({"messages": [{"seq": 5, "agent": "researcher", "text": "@drafter [done] Verified **Lokad** in Paris\nmore details"}, {"seq": 6, "agent": "drafter", "text": "@verifier [done] Drafted [swarm_outreach.json](file:///tmp/swarm_outreach.json)"}]})}}}) + "\n",
        json.dumps({"event": "step_update", "step_update": {"step_index": 5, "state": "DONE", "step_type": "tool", "tool_name": "swarm", "tool_info": {"name": "swarm", "parameters": {"action": "kill", "name": "researcher"}}}}) + "\n",
        json.dumps({"event": "step_update", "step_update": {"step_index": 6, "state": "DONE", "step_type": "tool", "tool_name": "swarm", "tool_info": {"name": "swarm", "parameters": {"action": "kill", "name": "drafter"}}}}) + "\n",
        json.dumps({"event": "result", "result": {"status": "SUCCESS", "num_turns": 1, "duration_seconds": 332.9, "usage": {"total_tokens": 50210}}}) + "\n",
    ]

    class _FakeProc:
        def __init__(self, cmd, **kwargs) -> None:
            assert "--output-format" in cmd
            assert "stream-json" in cmd
            self.stdout = io.StringIO("".join(stream_lines))
            self.stderr = io.StringIO("")
            self.returncode = 0

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

        def terminate(self):
            pass

        def kill(self):
            pass

    monkeypatch.setattr("layers.application.outreach.subprocess.Popen", _FakeProc)
    log_path = tmp_path / "runtime" / "swarm_agy_last.log"

    rc, stdout, stderr = run_agy_swarm("test prompt", stream_output=True, log_path=log_path)
    assert rc == 0
    assert stderr == ""
    assert "Lokad" in stdout
    assert log_path.exists()
    assert "search_web" in log_path.read_text(encoding="utf-8")

    out = capsys.readouterr().out
    assert "Launching agy /swarm (session 7c70628e, model=gemini-neon)" in out
    assert "[swarm] Title: French-market outreach" in out
    assert "[swarm] + worker @researcher (Gemini Neon (High))" in out
    assert '[agy] search_web: "Lokad Paris careers"' in out
    assert out.count("search_web") == 1  # ACTIVE+DONE not duplicated
    assert "[board #5] @researcher: @drafter [done] Verified Lokad in Paris" in out
    assert "[board #6] @drafter: @verifier [done] Drafted swarm_outreach.json" in out
    assert "file:///" not in out
    assert "[swarm] Stopped workers: @researcher, @drafter" in out
    assert "[swarm] Finished in 5m 33s (status=SUCCESS, turns=1, tokens=50,210)" in out


def test_cli_swarm_from_json_reuses_existing_file_without_calling_agy(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "jobs.db"
    output_json = tmp_path / "runtime" / "swarm_outreach.json"
    eml_dir = tmp_path / "drafts"
    rt_dir = tmp_path / "runtime"
    log_file = tmp_path / "logs" / "pipeline.jsonl"
    app_cfg, _ = _write_temp_configs(
        tmp_path,
        db_path=db_path,
        output_json=output_json,
        eml_dir=eml_dir,
        token_cache=rt_dir / "ms_token_cache.bin",
    )
    monkeypatch.setenv("JOBOS_LOG_FILE", str(log_file))

    output_json.parent.mkdir(parents=True, exist_ok=True)
    output_json.write_text(
        json.dumps(
            {
                "generated_at": "2026-12-25T22:05:00Z",
                "drafts": [
                    {
                        "company": "Citwell",
                        "target_role": "Consultant AMOA & Supply Chain IT",
                        "source_url": "https://www.citwell.com/jobs/consultant-supply-chain-et-it-h-f/",
                        "hook": "Classé Champions de la croissance 2026 par Les Echos.",
                        "recipient_email": "recrutement@citwell.com",
                        "language": "fr",
                        "subject": "Candidature Consultant AMOA — Citwell Paris",
                        "body": _SAMPLE_BODY_FR,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(
        "layers.application.outreach.subprocess.Popen",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("agy must NOT be launched with --from-json")),
    )
    monkeypatch.setattr(
        "layers.application.outreach.create_provider_with_fallback",
        lambda *a, **kw: _ScriptedLLMProvider(),
    )

    rc = main_mod.main(
        [
            "swarm",
            "--config", str(app_cfg),
            "--from-json",
            "--provider", "eml",
            "--no-cv",
            "--runtime-dir", str(rt_dir),
        ]
    )
    assert rc == 0
    saved_emls = list(eml_dir.glob("*.eml"))
    assert len(saved_emls) == 1
    assert JobStorage(db_path).get_outreach_history()[0]["company"] == "Citwell"


def test_outreach_prompt_template_rendering_and_extra_instructions(tmp_path: Path):
    repo_root = Path(__file__).resolve().parent.parent
    tpl_path = repo_root / "config" / "outreach_prompt.md"

    rendered = build_swarm_prompt(
        profile_path=repo_root / "config" / "cv_profile.yaml",
        filters_path=repo_root / "config" / "filters.yaml",
        output_json_path=tmp_path / "out.json",
        limit=3,
        word_count_range=(85, 115),
        languages=("fr", "en"),
        prompt_template_path=tpl_path,
        extra_instructions="Prioritize Brittany and Pays de la Loire industrial AI firms.",
        candidate_email="test.user@example.fr",
        candidate_phone="+33 6 12 34 56 78",
    )
    assert rendered.startswith("/swarm ")
    assert "<!--" not in rendered
    assert "{{limit}}" not in rendered
    assert "{{output_json_path}}" not in rendered
    assert "{{extra_instructions}}" not in rendered
    assert "{{signature_block}}" not in rendered
    assert "{{excluded_companies}}" not in rendered
    assert "{{" not in rendered and "}}" not in rendered
    assert "for **3**" in rendered
    assert "85" in rendered and "115" in rendered
    assert str((tmp_path / "out.json").resolve()) in rendered
    assert '"drafts": [' in rendered
    assert "CDI/CDD opportunity" in rendered
    assert "unsolicited application" in rendered
    assert "candidature spontanée" in rendered
    assert "Anywhere in France (no preferred city" in rendered
    assert "never write awkward phrases like \"I have no preferred city\"" in rendered
    assert "mobile across France" in rendered
    assert "prefer English-speaking / international companies" in rendered
    assert "recipient_emails" in rendered
    assert "Forvia Faurecia** first" in rendered
    assert "test.user@example.fr" in rendered
    assert "+33 6 12 34 56 78" in rendered
    assert "brief 15-minute intro chat" in rendered
    assert "EXTRA INSTRUCTIONS:\nPrioritize Brittany and Pays de la Loire industrial AI firms." in rendered

    # Signature helper appends missing email/phone without duplicating formatted variants
    base = "Hello team,\n\nBest regards,\nMohamad"
    with_sig = _ensure_contact_signature(base, email="test@example.fr", phone="+33 6 12 34 56 78")
    assert with_sig.endswith("test@example.fr\n+33 6 12 34 56 78")
    # Calling again or with 06... format must NOT duplicate
    already = "Hello team,\n\nBest regards,\nMohamad\ntest@example.fr\n06 12 34 56 78"
    assert _ensure_contact_signature(already, email="TEST@example.fr", phone="+33 6 12 34 56 78") == already

    # Custom template omitting `/swarm` prefix gets it prepended automatically
    custom_tpl = tmp_path / "custom.md"
    custom_tpl.write_text(
        "<!-- hidden note -->\nFind {{limit}} startups in Lyon. JSON: {\"ok\": true}\n{{extra_instructions}}\n",
        encoding="utf-8",
    )
    custom_rendered = build_swarm_prompt(
        profile_path=repo_root / "config" / "cv_profile.yaml",
        filters_path=repo_root / "config" / "filters.yaml",
        output_json_path=tmp_path / "out.json",
        limit=2,
        prompt_template_path=custom_tpl,
    )
    assert custom_rendered.startswith("/swarm Find 2 startups in Lyon.")
    assert "hidden note" not in custom_rendered
    assert '{"ok": true}' in custom_rendered


def test_cli_swarm_show_prompt_and_prompt_file_override(tmp_path: Path, monkeypatch, capsys):
    db_path = tmp_path / "jobs.db"
    output_json = tmp_path / "runtime" / "swarm_outreach.json"
    eml_dir = tmp_path / "drafts"
    rt_dir = tmp_path / "runtime"
    app_cfg, _ = _write_temp_configs(
        tmp_path,
        db_path=db_path,
        output_json=output_json,
        eml_dir=eml_dir,
        token_cache=rt_dir / "ms_token_cache.bin",
    )
    custom_tpl = tmp_path / "my_prompt.md"
    custom_tpl.write_text(
        "/swarm Custom prompt for {{candidate_name}} — target {{limit}} companies.\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(
        "layers.application.outreach.subprocess.Popen",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("agy must NOT run with --show-prompt")),
    )

    rc = main_mod.main(
        [
            "swarm",
            "--config", str(app_cfg),
            "--show-prompt",
            "--prompt-file", str(custom_tpl),
            "--limit", "4",
        ]
    )
    assert rc == 0
    assert not db_path.exists()
    out = capsys.readouterr().out
    assert "/swarm Custom prompt for Mohamad Faraj Makkawi — target 4 companies." in out

    # Explicit missing --prompt-file must fail cleanly
    rc_missing = main_mod.main(
        [
            "swarm",
            "--config", str(app_cfg),
            "--show-prompt",
            "--prompt-file", str(tmp_path / "does_not_exist.md"),
        ]
    )
    assert rc_missing == 1


def test_outreach_attachments_config_from_repo_yaml():
    expected_fr = "data/latex CVs/fr/MAKKAWI_Mohamad_CV.pdf"
    expected_en = "data/latex CVs/en/MAKKAWI_Mohamad_CV.pdf"

    defaults = OutreachAttachmentsConfig()
    assert defaults.attach_cv is True
    assert defaults.attach_motivation_letter is True
    assert defaults.cv_files["fr"] == expected_fr
    assert defaults.cv_files["en"] == expected_en

    repo_root = Path(__file__).resolve().parent.parent
    cfg = load_agentic_config(repo_root / "config" / "agentic.yaml")
    att = cfg.outreach.attachments
    assert att.attach_cv is True
    assert att.attach_motivation_letter is True
    assert att.cv_files["fr"] == expected_fr
    assert att.cv_files["en"] == expected_en
    assert att.cv_files["default"] == expected_en
    assert att.letter_output_dir == "data/letters/outreach"
    assert att.resolve_cv_path("fr") == Path(expected_fr)
    assert att.resolve_cv_path("en") == Path(expected_en)


def test_graph_draft_provider_uploads_cv_and_docx_attachments(tmp_path: Path, monkeypatch):
    import base64

    cv_pdf = tmp_path / "MAKKAWI_Mohamad_CV_fr.pdf"
    cv_pdf.write_bytes(b"%PDF-1.4 fake cv content")
    letter_docx = tmp_path / "letter.docx"
    letter_docx.write_bytes(b"PK\x03\x04 fake docx bytes")
    cache_path = tmp_path / "ms_token_cache.bin"
    cache_path.write_text("{}", encoding="utf-8")

    monkeypatch.setenv("MS_CLIENT_ID", "fake-client-id-123")

    class _FakeCache:
        has_state_changed = False

        def deserialize(self, raw: str) -> None:
            pass

    class _FakePCA:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def get_accounts(self, username=None):
            return [{"username": "mo.makkawi@hotmail.com"}]

        def acquire_token_silent(self, scopes, account=None):
            return {"access_token": "tok-att-123"}

    monkeypatch.setitem(
        sys.modules,
        "msal",
        SimpleNamespace(SerializableTokenCache=_FakeCache, PublicClientApplication=_FakePCA),
    )

    posts: list[tuple[str, dict]] = []

    def _fake_post(url, headers=None, json=None, timeout=None):
        assert headers["Authorization"] == "Bearer tok-att-123"
        posts.append((url, json))
        if url.endswith("/me/messages"):
            return SimpleNamespace(status_code=201, json=lambda: {"id": "DRAFT_99"}, text="")
        return SimpleNamespace(status_code=201, json=lambda: {"id": f"ATT_{len(posts)}"}, text="")

    monkeypatch.setitem(sys.modules, "requests", SimpleNamespace(post=_fake_post))

    provider = GraphDraftProvider(token_cache_path=cache_path, allow_device_flow=False)
    draft_id = provider.save_draft(
        EmailDraft(
            to="recrutement@citwell.com",
            subject="Candidature Citwell",
            body=_SAMPLE_BODY_FR,
            attachments=[cv_pdf, letter_docx],
        )
    )
    assert draft_id == "DRAFT_99"
    assert len(posts) == 3
    assert posts[0][0] == "https://graph.microsoft.com/v1.0/me/messages"
    assert posts[0][1]["isDraft"] is True

    assert posts[1][0] == "https://graph.microsoft.com/v1.0/me/messages/DRAFT_99/attachments"
    assert posts[1][1]["@odata.type"] == "#microsoft.graph.fileAttachment"
    assert posts[1][1]["name"] == "MAKKAWI_Mohamad_CV_fr.pdf"
    assert posts[1][1]["contentType"] == "application/pdf"
    assert base64.b64decode(posts[1][1]["contentBytes"]) == b"%PDF-1.4 fake cv content"

    assert posts[2][0] == "https://graph.microsoft.com/v1.0/me/messages/DRAFT_99/attachments"
    assert posts[2][1]["name"] == "letter.docx"
    assert posts[2][1]["contentType"] == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    assert base64.b64decode(posts[2][1]["contentBytes"]) == b"PK\x03\x04 fake docx bytes"


def test_eml_and_imap_providers_embed_multipart_attachments(tmp_path: Path, monkeypatch):
    cv_pdf = tmp_path / "cv_en.pdf"
    cv_pdf.write_bytes(b"%PDF-1.4 test-cv")
    letter_docx = tmp_path / "motivation.docx"
    letter_docx.write_bytes(b"PK\x03\x04 test-docx")

    draft = EmailDraft(
        to="contact@lokad.com",
        subject="Product & AI — Lokad",
        body=_SAMPLE_BODY_EN,
        from_address="mo.makkawi@hotmail.com",
        company="Lokad",
        attachments=[cv_pdf, letter_docx],
    )

    eml_path = Path(EmlDraftProvider(output_dir=tmp_path / "drafts").save_draft(draft))
    parsed = email.message_from_bytes(eml_path.read_bytes(), policy=email.policy.default)
    assert parsed["X-Unsent"] == "1"
    atts = {part.get_filename(): part.get_payload(decode=True) for part in parsed.iter_attachments()}
    assert atts == {
        "cv_en.pdf": b"%PDF-1.4 test-cv",
        "motivation.docx": b"PK\x03\x04 test-docx",
    }

    monkeypatch.setenv("IMAP_USERNAME", "me@gmail.com")
    monkeypatch.setenv("IMAP_PASSWORD", "app-pw")
    mock_conn = MagicMock()
    mock_conn.append.return_value = ("OK", [b"ok"])
    monkeypatch.setattr("layers.application.draft_providers.imap.imaplib.IMAP4_SSL", MagicMock(return_value=mock_conn))
    ImapDraftProvider(host="imap.gmail.com").save_draft(draft)
    raw_imap = mock_conn.append.call_args.args[3]
    parsed_imap = email.message_from_bytes(raw_imap, policy=email.policy.default)
    assert parsed_imap["X-Unsent"] == "1"
    imap_atts = {part.get_filename(): part.get_payload(decode=True) for part in parsed_imap.iter_attachments()}
    assert imap_atts == atts


def test_cli_swarm_attaches_language_matched_cv_and_renders_docx_letter(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "jobs.db"
    output_json = tmp_path / "runtime" / "swarm_outreach.json"
    eml_dir = tmp_path / "drafts"
    letter_dir = tmp_path / "letters_outreach"
    rt_dir = tmp_path / "runtime"
    cv_fr = tmp_path / "cv_fr.pdf"
    cv_en = tmp_path / "cv_en.pdf"
    cv_fr.write_bytes(b"%PDF-1.4 FRENCH CV")
    cv_en.write_bytes(b"%PDF-1.4 ENGLISH CV")

    app_cfg, agentic_cfg = _write_temp_configs(
        tmp_path,
        db_path=db_path,
        output_json=output_json,
        eml_dir=eml_dir,
        token_cache=rt_dir / "ms_token_cache.bin",
    )
    raw_agentic = yaml.safe_load(agentic_cfg.read_text(encoding="utf-8"))
    # Omit attach_cv / attach_motivation_letter flags to prove BOTH default to True!
    raw_agentic["outreach"]["attachments"] = {
        "cv_files": {
            "fr": str(cv_fr),
            "en": str(cv_en),
            "default": str(cv_en),
        },
        "letter_output_dir": str(letter_dir),
    }
    agentic_cfg.write_text(yaml.safe_dump(raw_agentic), encoding="utf-8")

    output_json.parent.mkdir(parents=True, exist_ok=True)
    output_json.write_text(
        json.dumps(
            {
                "generated_at": "2026-12-25T23:00:00Z",
                "drafts": [
                    {
                        "company": "Citwell",
                        "target_role": "Consultant AMOA",
                        "source_url": "https://www.citwell.com/jobs/consultant-supply-chain-et-it-h-f/",
                        "hook": "Classé Champions de la croissance 2026.",
                        "recipient_email": "recrutement@citwell.com",
                        "language": "fr",
                        "subject": "Candidature Consultant AMOA — Citwell",
                        "body": _SAMPLE_BODY_FR,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    fake_llm = _ScriptedLLMProvider()
    monkeypatch.setattr("layers.application.outreach.create_provider_with_fallback", lambda *a, **kw: fake_llm)

    rc = main_mod.main(
        [
            "swarm",
            "--config", str(app_cfg),
            "--from-json",
            "--provider", "eml",
            "--runtime-dir", str(rt_dir),
        ]
    )
    assert rc == 0
    # Real MotivationLetterAgent invoked (Plan + Draft + Critic >= 3 calls)
    assert fake_llm.calls >= 2

    rendered_letters = list(letter_dir.glob("*.docx"))
    assert len(rendered_letters) == 1
    assert rendered_letters[0].name.endswith("_fr.docx")

    eml_files = list(eml_dir.glob("*.eml"))
    assert len(eml_files) == 1
    parsed = email.message_from_bytes(eml_files[0].read_bytes(), policy=email.policy.default)
    atts = {part.get_filename(): part.get_payload(decode=True) for part in parsed.iter_attachments()}
    assert "cv_fr.pdf" in atts
    assert atts["cv_fr.pdf"] == b"%PDF-1.4 FRENCH CV"
    assert rendered_letters[0].name in atts

    # Preflight must fail fast when explicit --cv-file is missing
    rc_missing = main_mod.main(
        [
            "swarm",
            "--config", str(app_cfg),
            "--from-json",
            "--provider", "eml",
            "--cv-file", str(tmp_path / "missing_cv.pdf"),
            "--runtime-dir", str(rt_dir),
        ]
    )
    assert rc_missing == 1


def test_multi_recipient_validation_providers_and_cooldown(tmp_path: Path, monkeypatch):
    payload = {
        "drafts": [
            {
                "company": "Acme AI France",
                "target_role": "Junior Product Manager",
                "source_url": "https://acme-ai.fr/careers",
                "hook": "Expanding international product team in France.",
                "recipient_emails": [
                    "careers@acme-ai.fr",
                    "no-reply@acme-ai.fr",
                    "talent@acme-ai.fr",
                    "CAREERS@acme-ai.fr",
                    "bad-email",
                ],
                "language": "en",
                "subject": "Unsolicited Application – Junior Product Manager (CDI)",
                "body": _SAMPLE_BODY_EN,
            }
        ]
    }
    valid, drops = validate_outreach_payload(payload, word_count_range=(80, 120), allowed_languages=("fr", "en"))
    assert len(drops) == 0
    assert len(valid) == 1
    assert valid[0].recipient_email == "careers@acme-ai.fr"
    assert valid[0].recipient_emails == ["careers@acme-ai.fr", "talent@acme-ai.fr"]

    # EML multi-recipient To header
    draft = EmailDraft(
        to="careers@acme-ai.fr",
        to_addresses=["talent@acme-ai.fr", "CAREERS@acme-ai.fr"],
        subject="Unsolicited Application – Junior PM",
        body=_SAMPLE_BODY_EN,
        from_address="mo.makkawi@hotmail.com",
        company="Acme AI France",
    )
    assert draft.all_recipients == ["careers@acme-ai.fr", "talent@acme-ai.fr"]
    eml_path = Path(EmlDraftProvider(output_dir=tmp_path / "drafts").save_draft(draft))
    parsed = email.message_from_bytes(eml_path.read_bytes(), policy=email.policy.default)
    assert "careers@acme-ai.fr" in str(parsed["To"])
    assert "talent@acme-ai.fr" in str(parsed["To"])

    # Graph multi-recipient toRecipients
    cache_path = tmp_path / "ms_token_cache.bin"
    cache_path.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("MS_CLIENT_ID", "cid-multi")

    class _FakeCache:
        has_state_changed = False

        def deserialize(self, raw: str) -> None:
            pass

    class _FakePCA:
        def __init__(self, *a, **kw) -> None:
            pass

        def get_accounts(self, username=None):
            return [{"username": "mo.makkawi@hotmail.com"}]

        def acquire_token_silent(self, scopes, account=None):
            return {"access_token": "tok-multi"}

    captured_json: dict = {}

    def _fake_post(url, headers=None, json=None, timeout=None):
        captured_json["body"] = json
        return SimpleNamespace(status_code=201, json=lambda: {"id": "MULTI_1"}, text="")

    monkeypatch.setitem(sys.modules, "msal", SimpleNamespace(SerializableTokenCache=_FakeCache, PublicClientApplication=_FakePCA))
    monkeypatch.setitem(sys.modules, "requests", SimpleNamespace(post=_fake_post))
    assert GraphDraftProvider(token_cache_path=cache_path).save_draft(draft) == "MULTI_1"
    assert captured_json["body"]["toRecipients"] == [
        {"emailAddress": {"address": "careers@acme-ai.fr"}},
        {"emailAddress": {"address": "talent@acme-ai.fr"}},
    ]

    # End-to-end swarm records EVERY recipient address in outreach_ledger
    db_path = tmp_path / "jobs.db"
    output_json = tmp_path / "runtime" / "swarm_outreach.json"
    rt_dir = tmp_path / "runtime"
    app_cfg, _ = _write_temp_configs(
        tmp_path,
        db_path=db_path,
        output_json=output_json,
        eml_dir=tmp_path / "eml_out",
        token_cache=cache_path,
    )
    output_json.parent.mkdir(parents=True, exist_ok=True)
    output_json.write_text(json.dumps(payload), encoding="utf-8")
    rc = main_mod.main(
        [
            "swarm",
            "--config", str(app_cfg),
            "--from-json",
            "--provider", "eml",
            "--no-cv",
            "--no-letter",
            "--runtime-dir", str(rt_dir),
        ]
    )
    assert rc == 0
    history = JobStorage(db_path).get_outreach_history()
    assert {r["recipient_email"] for r in history} == {"careers@acme-ai.fr", "talent@acme-ai.fr"}


def test_company_canonicalization_and_root_domain_extraction():
    from shared.text import canonicalize_company_name, extract_candidate_domains, extract_root_domain

    assert canonicalize_company_name("Acme France S.A.S.") == "acme"
    assert canonicalize_company_name("Groupe Alpha-Beta SARL") == "alpha beta"
    assert canonicalize_company_name("Shift Technology, Inc.") == "shift technology"
    assert canonicalize_company_name("VeloTech GmbH") == "velotech"
    assert canonicalize_company_name("Société Éclair SASU") == "societe eclair"
    assert canonicalize_company_name("Group") == "group"

    assert extract_root_domain("careers@jobs.acme.fr") == "acme.fr"
    assert extract_root_domain("https://www.careers.acme.co.uk/open-roles") == "acme.co.uk"
    assert extract_root_domain("mailto:CEO@Sub.Acme.IO") == "acme.io"
    assert extract_root_domain("founder@gmail.com", ignore_shared=True) == ""
    assert extract_root_domain("https://www.welcometothejungle.com/en/companies/acme", ignore_shared=True) == ""
    assert extract_root_domain("https://www.acme-robotics.fr/news", ignore_shared=True) == "acme-robotics.fr"

    domains = extract_candidate_domains(
        source_url="https://www.welcometothejungle.com/en/companies/acme",
        recipient_emails=["ceo@acme-robotics.fr", "ops@gmail.com", "talent@sub.acme-robotics.fr"],
    )
    assert domains == ["acme-robotics.fr"]


def test_seen_companies_ledger_prompt_injection_and_post_filter(tmp_path: Path, monkeypatch, caplog):
    from layers.application.outreach import filter_seen_companies, format_excluded_companies

    db_path = tmp_path / "jobs.db"
    output_json = tmp_path / "runtime" / "swarm_outreach.json"
    eml_dir = tmp_path / "drafts"
    rt_dir = tmp_path / "runtime"
    app_cfg, _ = _write_temp_configs(
        tmp_path,
        db_path=db_path,
        output_json=output_json,
        eml_dir=eml_dir,
        token_cache=rt_dir / "ms_token_cache.bin",
    )

    # Preview prompt when DB does not exist must NOT create jobs.db
    rc_show = main_mod.main(
        [
            "swarm",
            "--config", str(app_cfg),
            "--show-prompt",
        ]
    )
    assert rc_show == 0
    assert not db_path.exists()

    # Seed an existing outreach_ledger row before creating seen_companies -> backfill protects it
    with JobStorage(db_path).session() as st:
        st.record_outreach_draft(
            company="Alpha Robotics SAS",
            recipient_email="talent@alpha-robotics.fr",
            target_role="Product Manager",
            source_url="https://www.alpha-robotics.fr/careers",
            draft_ref="draft-alpha",
        )
        # Re-open JobStorage to verify idempotent backfill on init
    with JobStorage(db_path).session() as st:
        seen = st.get_seen_companies()
        assert len(seen) == 1
        assert seen[0]["canonical_name"] == "alpha robotics"
        assert "alpha-robotics.fr" in seen[0]["domains"]
        assert st.is_company_seen(company="Alpha Robotics France Inc.")["match_on"] == "canonical_name"
        assert st.is_company_seen(company="Totally New Brand", recipient_emails=["ceo@alpha-robotics.fr"])["match_on"] == "root_domain"
        formatted = format_excluded_companies(seen)
        assert "Alpha Robotics SAS" in formatted
        assert "alpha-robotics.fr" in formatted

    # Post-filter drops both canonical_name match and root_domain match
    payload = {
        "drafts": [
            {
                "company": "Alpha Robotics France S.A.S.",
                "target_role": "Junior PM",
                "source_url": "https://other-domain.fr/careers",
                "hook": "Expanding in Lyon.",
                "recipient_emails": ["jobs@other-domain.fr"],
                "language": "en",
                "subject": "Unsolicited Application – Junior PM",
                "body": _SAMPLE_BODY_EN,
            },
            {
                "company": "Renamed Brand Corp",
                "target_role": "Junior PM",
                "source_url": "https://alpha-robotics.fr/news",
                "hook": "Expanding in Paris.",
                "recipient_emails": ["founder@alpha-robotics.fr"],
                "language": "en",
                "subject": "Unsolicited Application – Junior PM",
                "body": _SAMPLE_BODY_EN,
            },
            {
                "company": "Brand New Scaleup",
                "location": "Toulouse, France",
                "target_role": "Product Analyst",
                "source_url": "https://brandnew-scaleup.fr/careers",
                "company_overview": "Builds industrial IoT telemetry SaaS for European factories.",
                "alignment_rationale": "Matches Forvia Faurecia industrial data standardization work.",
                "hook": "Opened new Toulouse engineering hub.",
                "recipient_emails": ["ceo@brandnew-scaleup.fr"],
                "language": "en",
                "subject": "Unsolicited Application – Product Analyst",
                "body": _SAMPLE_BODY_EN,
            },
        ]
    }
    valid, drops = validate_outreach_payload(payload, word_count_range=(80, 120), allowed_languages=("fr", "en"))
    assert drops == []

    with JobStorage(db_path).session() as st:
        kept, seen_drops = filter_seen_companies(valid, st.get_seen_companies())
    assert [c.company for c in kept] == ["Brand New Scaleup"]
    assert len(seen_drops) == 2
    assert any("canonical_name='alpha robotics'" in reason for _, reason in seen_drops)
    assert any("root_domain='alpha-robotics.fr'" in reason for _, reason in seen_drops)

    # End-to-end swarm injects excluded_companies into prompt, drops duplicate with warning, and saves new company to seen_companies
    seen_prompts: list[str] = []

    def _fake_agy(prompt: str, agy_command: str = "agy", timeout_sec: float = 60.0):
        seen_prompts.append(prompt)
        output_json.parent.mkdir(parents=True, exist_ok=True)
        output_json.write_text(json.dumps(payload), encoding="utf-8")
        return 0, "ok", ""

    monkeypatch.setattr("layers.application.outreach.run_agy_swarm", _fake_agy)
    caplog.clear()
    rc = main_mod.main(
        [
            "swarm",
            "--config", str(app_cfg),
            "--provider", "eml",
            "--no-cv",
            "--no-letter",
            "--runtime-dir", str(rt_dir),
        ]
    )
    assert rc == 0
    assert seen_prompts and "alpha-robotics.fr" in seen_prompts[0]
    assert "Alpha Robotics SAS" in seen_prompts[0]
    with JobStorage(db_path).session() as st:
        canon_names = {r["canonical_name"] for r in st.get_seen_companies()}
        assert canon_names == {"alpha robotics", "brand new scaleup"}


def test_uncapped_recipient_emails_contacts_and_greeting_personalization():
    from layers.application.outreach import OutreachContact, _personalize_greeting

    emails = [
        "ceo@deep-ind.fr",
        "cto@deep-ind.fr",
        "vp-product@deep-ind.fr",
        "head-ai@deep-ind.fr",
        "talent@deep-ind.fr",
        "careers@deep-ind.fr",
        "jobs@deep-ind.fr",
    ]
    payload = {
        "drafts": [
            {
                "company": "Deep Industry SAS",
                "location": "Grenoble, France",
                "target_role": "Junior Product Manager",
                "source_url": "https://deep-ind.fr/news",
                "company_overview": "Deep Industry builds predictive quality software for semiconductor fabs.",
                "alignment_rationale": "Strong match with industrial data standardization at Forvia Faurecia.",
                "hook": "Raised Series B in Grenoble.",
                "recipient_emails": [*emails, "CEO@deep-ind.fr"],
                "recipient_contacts": [
                    {"email": "ceo@deep-ind.fr", "name": "Claire Martin", "title": "CEO", "source_url": "https://deep-ind.fr/team"},
                    {"email": "talent@deep-ind.fr", "name": None, "title": "Talent Team", "source_url": "https://deep-ind.fr/careers"},
                ],
                "language": "en",
                "subject": "Unsolicited Application – Junior Product Manager",
                "body": "Hello Hiring Team,\n\n" + _SAMPLE_BODY_EN.split(", ", 1)[1],
            },
            {
                # Legacy payload without recipient_contacts, location, overview, or alignment
                "company": "Legacy Co",
                "target_role": "Product Analyst",
                "source_url": "https://legacy-co.fr/careers",
                "hook": "Growing product team in Lille.",
                "recipient_email": "hr@legacy-co.fr",
                "language": "fr",
                "subject": "Candidature spontanée – Product Analyst",
                "body": _SAMPLE_BODY_FR,
            },
        ]
    }
    valid, drops = validate_outreach_payload(payload, word_count_range=(80, 120), allowed_languages=("fr", "en"))
    assert drops == []
    assert len(valid) == 2

    deep = valid[0]
    assert deep.recipient_emails == emails  # all 7 preserved, no artificial cap
    assert len(deep.recipient_contacts) == 2
    assert deep.recipient_contacts[0].name == "Claire Martin"
    assert deep.recipient_contacts[1].name == ""
    assert deep.location == "Grenoble, France"
    assert "semiconductor fabs" in deep.company_overview
    assert "Forvia Faurecia" in deep.alignment_rationale

    personalized = _personalize_greeting(deep.body, deep.recipient_contacts, "en")
    assert personalized.startswith("Hello Claire Martin,")
    # Already-personalized greeting is left untouched
    assert _personalize_greeting(personalized, deep.recipient_contacts, "en") == personalized
    # French generic greeting replaced
    fr_body = "Bonjour l'équipe,\n\nJe vous écris pour une candidature spontanée."
    fr_named = [OutreachContact(email="dg@ex.fr", name="Jean Dupont", title="DG")]
    assert _personalize_greeting(fr_body, fr_named, "fr").startswith("Bonjour Jean Dupont,")

    legacy = valid[1]
    assert legacy.recipient_contacts == []
    assert legacy.location == ""
    assert legacy.company_overview == ""
    assert legacy.alignment_rationale == ""


def test_motivation_letter_uses_company_overview_and_alignment_rationale(tmp_path: Path):
    from layers.application.outreach import OutreachCandidate, OutreachContact, generate_outreach_motivation_letter
    from layers.agentic.config import load_agentic_config
    from shared.models import load_config

    repo_root = Path(__file__).resolve().parent.parent
    app_cfg = load_config(repo_root / "config" / "app.yaml")
    agentic_cfg = load_agentic_config(repo_root / "config" / "agentic.yaml")

    captured_prompts: list[str] = []

    class _CapturingLLM(_ScriptedLLMProvider):
        def _complete(self, messages, *, temperature, json_mode, max_tokens=None):
            captured_prompts.append(messages[-1].content if messages else "")
            return super()._complete(messages, temperature=temperature, json_mode=json_mode, max_tokens=max_tokens)

    cand = OutreachCandidate(
        company="IndustrieAI",
        location="Lyon, France",
        target_role="Junior Product Manager",
        source_url="https://industrie-ai.fr/about",
        company_overview="IndustrieAI develops real-time factory scheduling SaaS for automotive Tier-1 suppliers.",
        alignment_rationale="Directly matches candidate experience unifying BOM data and scaling AI agents at Forvia Faurecia.",
        hook="Expanded to 12 new European plants.",
        recipient_email="ceo@industrie-ai.fr",
        recipient_emails=["ceo@industrie-ai.fr"],
        recipient_contacts=[OutreachContact(email="ceo@industrie-ai.fr", name="Marie Curie", title="CEO")],
        language="en",
        subject="Unsolicited Application – Junior Product Manager",
        body=_SAMPLE_BODY_EN,
        word_count=90,
    )
    out_docx = generate_outreach_motivation_letter(
        cand,
        app_config=app_cfg,
        agentic_config=agentic_cfg,
        output_dir=tmp_path / "letters",
        llm_provider=_CapturingLLM(),
    )
    assert out_docx.exists()
    assert len(captured_prompts) >= 2
    assert "real-time factory scheduling SaaS" in captured_prompts[0]
    assert "unifying BOM data and scaling AI agents" in captured_prompts[0]
    assert "real-time factory scheduling SaaS" in captured_prompts[1]
    assert "Marie Curie" in captured_prompts[1]

    # Legacy candidate without company_overview / alignment_rationale still succeeds
    legacy_prompts: list[str] = []

    class _LegacyLLM(_ScriptedLLMProvider):
        def _complete(self, messages, *, temperature, json_mode, max_tokens=None):
            legacy_prompts.append(messages[-1].content if messages else "")
            return super()._complete(messages, temperature=temperature, json_mode=json_mode, max_tokens=max_tokens)

    legacy_cand = OutreachCandidate(
        company="LegacyTech",
        target_role="Project Manager",
        source_url="https://legacytech.fr/jobs",
        hook="Hires PMs in Nantes.",
        recipient_email="jobs@legacytech.fr",
        language="en",
        subject="Unsolicited Application – Project Manager",
        body=_SAMPLE_BODY_EN,
        word_count=90,
    )
    legacy_docx = generate_outreach_motivation_letter(
        legacy_cand,
        app_config=app_cfg,
        agentic_config=agentic_cfg,
        output_dir=tmp_path / "letters",
        llm_provider=_LegacyLLM(),
    )
    assert legacy_docx.exists()
    assert "Company Intelligence & Alignment Context" not in legacy_prompts[0]


def test_signature_post_check_appends_missing_name_and_phone_with_warning(capsys):
    sig_block = "Mohamad Faraj Makkawi\ntest.user@example.fr\n07 11 22 33 44"
    body_missing = "Hello team,\n\nPlease find my CV and motivation letter attached.\n\nBest regards,"
    fixed = _ensure_contact_signature(
        body_missing,
        name="Mohamad Faraj Makkawi",
        email="test.user@example.fr",
        phone="07 11 22 33 44",
        signature_block=sig_block,
        company="Acme SAS",
    )
    assert fixed.endswith(sig_block)
    out = capsys.readouterr().out
    assert "Acme SAS" in out
    assert "candidate_name" in out
    assert "candidate_phone" in out

    # Complete signature triggers no warning and no duplication
    complete = (
        "Hello team,\n\nPlease find my CV attached.\n\nBest regards,\n"
        "Mohamad Faraj Makkawi\ntest.user@example.fr\n+33 7 11 22 33 44"
    )
    unchanged = _ensure_contact_signature(
        complete,
        name="Mohamad Faraj Makkawi",
        email="test.user@example.fr",
        phone="07 11 22 33 44",
        signature_block=sig_block,
        company="Acme SAS",
    )
    assert unchanged == complete
    assert capsys.readouterr().out == ""


def test_compute_effective_agy_timeout_and_zero_config(tmp_path: Path):
    from layers.agentic.config import load_agentic_config
    from layers.application.outreach import compute_effective_agy_timeout

    assert compute_effective_agy_timeout(900.0, limit=12, default_limit=12) == 900.0
    assert compute_effective_agy_timeout(900.0, limit=50, default_limit=12) == 2230.0
    assert compute_effective_agy_timeout(0.0, limit=50, default_limit=12) == 0.0
    assert compute_effective_agy_timeout(900.0, limit=50, default_limit=12, timeout_override=0) == 0.0
    assert compute_effective_agy_timeout(900.0, limit=50, default_limit=12, timeout_override=1200) == 1200.0

    cfg_file = tmp_path / "agentic.yaml"
    cfg_file.write_text(
        "version: '1.0'\noutreach:\n  daily_limit: 12\n  agy_timeout_sec: 0\n",
        encoding="utf-8",
    )
    loaded = load_agentic_config(cfg_file)
    assert loaded.outreach.agy_timeout_sec == 0.0
    assert loaded.outreach.weekly_limit == 12
    assert loaded.outreach.limit_window_days == 7


def test_weekly_outreach_quota_enforcement(tmp_path: Path):
    from datetime import datetime, timedelta, timezone
    from shared.models import load_config

    db_path = tmp_path / "jobs.db"
    output_json = tmp_path / "out.json"
    eml_dir = tmp_path / "drafts"
    token_cache = tmp_path / "ms_cache.bin"
    app_cfg_path, agentic_cfg_path = _write_temp_configs(
        tmp_path,
        db_path=db_path,
        output_json=output_json,
        eml_dir=eml_dir,
        token_cache=token_cache,
    )
    app_cfg = load_config(app_cfg_path)
    agentic_cfg = load_agentic_config(agentic_cfg_path, app_config=app_cfg)
    agentic_cfg.outreach.weekly_limit = 10
    agentic_cfg.outreach.limit_window_days = 7
    agentic_cfg.outreach.default_provider = "eml"
    agentic_cfg.outreach.attachments.attach_cv = False
    agentic_cfg.outreach.attachments.attach_motivation_letter = False

    storage = JobStorage(db_path)
    now = datetime.now(timezone.utc)
    recent_ts = (now - timedelta(days=2)).replace(microsecond=0).isoformat()
    old_ts = (now - timedelta(days=10)).replace(microsecond=0).isoformat()

    # Record 6 distinct recent companies (plus a duplicate email on company 1) and 2 older than 7 days
    for i in range(1, 7):
        storage.record_outreach_draft(
            company=f"Recent Co {i}",
            recipient_email=f"ceo@recent{i}.fr",
            drafted_at=recent_ts,
        )
    storage.record_outreach_draft(
        company="Recent Co 1",
        recipient_email="talent@recent1.fr",
        drafted_at=recent_ts,
    )
    for i in range(1, 3):
        storage.record_outreach_draft(
            company=f"Old Co {i}",
            recipient_email=f"ceo@old{i}.fr",
            drafted_at=old_ts,
        )

    assert storage.count_recent_outreach_companies(7) == 6
    assert storage.count_recent_outreach_companies(0) == 0

    seen_prompts: list[str] = []

    def _fake_agy(prompt: str, agy_command: str = "agy", timeout_sec: float = 60.0):
        seen_prompts.append(prompt)
        out_path = Path(agentic_cfg.outreach.output_json)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps({"drafts": []}), encoding="utf-8")
        return 0, "", ""

    svc = OutreachService(
        app_cfg,
        agentic_cfg,
        runtime_dir=tmp_path / "runtime",
        agy_runner=_fake_agy,
    )
    # 6/10 used -> should target remaining 4
    svc.run(dry_run=False, provider_override="eml")
    assert len(seen_prompts) == 1
    assert "**4**" in seen_prompts[0]

    # Explicit override bypasses remaining calculation
    svc.run(dry_run=False, limit=3, provider_override="eml")
    assert len(seen_prompts) == 2
    assert "**3**" in seen_prompts[1]

    # Fill to 10/10 used -> default run skips agy immediately
    for i in range(7, 11):
        storage.record_outreach_draft(
            company=f"Recent Co {i}",
            recipient_email=f"ceo@recent{i}.fr",
            drafted_at=recent_ts,
        )
    assert storage.count_recent_outreach_companies(7) == 10
    report = svc.run(dry_run=False, provider_override="eml")
    assert len(seen_prompts) == 2  # agy was NOT called again
    assert report.saved == 0


