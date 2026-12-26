"""Tests for the extensible agentic layer (providers, grounding, Word .docx, agent, service, CLI)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional

import pytest
import yaml
from docx import Document

import main as main_mod
from conftest import make_job
from layers.agentic import (
    AgentTaskType,
    AgenticConfig,
    AgenticService,
    load_agentic_config,
)
from layers.agentic.agents.cv_tailor import CVTailorAgent
from layers.agentic.agents.motivation_letter import MotivationLetterAgent
from layers.agentic.config import ContactOverrideConfig, LetterStylingConfig, MotivationLetterConfig
from layers.agentic.grounding import (
    detect_text_language,
    extract_candidate_contact,
    extract_numeric_claims,
    verify_letter_draft,
)
from layers.agentic.models import AgentContext, CandidateContact, LetterDraft
from layers.agentic.providers import (
    BaseLLMProvider,
    FailoverProvider,
    LLMMessage,
    LLMResponse,
    OllamaProvider,
    ProviderError,
    RAGaRennProvider,
    create_provider,
    list_providers,
    register_provider,
)
from layers.agentic.renderers import (
    WordLetterRenderer,
    build_letter_filename,
    select_best_typography_tier,
)
from layers.scoring.profile import CandidateProfile
from shared.db import JobStorage
from shared.models import JobStatus, SearchConfig, load_config


class MockLLMProvider(BaseLLMProvider):
    """Deterministic scripted LLM provider for unit & integration tests."""

    name = "mock"

    def __init__(self, responses: list[str], model: str = "mock-1") -> None:
        super().__init__(model=model, temperature=0.2, max_retries=0)
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def _complete(
        self,
        messages: list[LLMMessage],
        *,
        temperature: float,
        json_mode: bool,
        max_tokens: Optional[int],
    ) -> LLMResponse:
        self.calls.append(
            {
                "messages": messages,
                "temperature": temperature,
                "json_mode": json_mode,
                "max_tokens": max_tokens,
            }
        )
        content = self._responses.pop(0) if self._responses else "{}"
        return LLMResponse(
            content=content,
            provider=self.name,
            model=self.model,
            input_tokens=100,
            output_tokens=80,
        )


def _sample_cv_en() -> str:
    return (
        "Mohamad Faraj Makkawi\n"
        "Product Excellence Leader at Forvia Faurecia (09/2026 - Present).\n"
        "Steel DB: Led product strategy, requirements engineering, and data model standardization across "
        "5 Business Groups; led Azure-to-Palantir migration unifying BOM, supplier, and spend visibility "
        "across €1.25B in spend and 17.9k parts.\n"
        "TVO Web: Product consulting for BG Clean Mobility, accelerating adoption among +2k users and "
        "automating productivity tracking across +75 plants.\n"
        "Agentic Tracking System (IMT Atlantique): Architected a 5-agent AI platform across 4 cohorts (+50 users) "
        "in a 6-month live trial.\n"
        "Skills: Product Management, SQL, Python, Jira, Agile, Scrum, Power BI, Palantir, Microsoft Azure."
    )


def _sample_cv_fr() -> str:
    return (
        "Mohamad Faraj Makkawi\n"
        "Product Excellence Leader chez Forvia Faurecia (09/2026 - Présent).\n"
        "Steel DB : Direction de la stratégie produit et standardisation du modèle de données sur 5 BG ; "
        "migration Azure-Palantir unifiant la visibilité BOM, fournisseurs et dépenses (1,25 Md€ d'achats, 17,9k pièces).\n"
        "TVO Web : Conseil produit pour la BG Clean Mobility, accélérant l'adoption (+2k utilisateurs) et "
        "automatisant le suivi de productivité sur +75 usines.\n"
        "Agentic Tracking System (IMT Atlantique) : Plateforme multi-agents (5 agents IA) déployée auprès de "
        "4 promotions (+50 utilisateurs) lors d'un pilote de 6 mois.\n"
        "Compétences : Gestion de projet, Agile/Scrum, SQL, Python, Jira, Power BI, Palantir, Azure."
    )


def _good_en_draft(company: str = "Valeo") -> dict[str, Any]:
    return {
        "subject": f"Application for Junior Product Manager — {company}",
        "salutation": "Dear Hiring Team,",
        "opening": (
            f"Your Junior Product Manager opening at {company} brings together industrial scale, "
            "structured data standardization, and cross-functional product delivery—the exact intersection "
            "where I have focused my recent work in automotive digital purchasing and operational excellence. "
            "With an MSc in IT from IMT Atlantique and hands-on experience in product discovery and delivery, "
            "I am eager to help align technical execution with measurable business value."
        ),
        "body_paragraphs": [
            (
                "During my internship as Product Excellence Leader at Forvia Faurecia, I led product strategy, "
                "requirements engineering, and data model standardization for Steel DB across 5 Business Groups. "
                "By translating operational needs into clear functional requirements and steering the "
                "Azure-to-Palantir migration, we unified BOM, supplier, and spend visibility covering €1.25B in "
                "spend and 17.9k parts. On the TVO Web AI platform, I supported adoption among +2k users and "
                "helped automate productivity tracking across +75 plants through structured stakeholder alignment "
                "and iterative validation."
            ),
            (
                "Alongside my industrial experience, I architected the Agentic Tracking System at IMT Atlantique, "
                "a 5-agent AI workflow analytics platform deployed across 4 cohorts (+50 users) during a 6-month "
                "live trial to eliminate blind spots in operational tracking. Combined with my Scrum collaboration "
                "and API design work at Moola Pay, as well as hands-on fluency in SQL, Python, Jira, and Power BI, "
                "I bring a disciplined, collaborative approach to roadmap prioritization, documentation, and "
                "end-to-end delivery across engineering and business teams."
            ),
        ],
        "closing": (
            f"I would welcome the opportunity to discuss how this blend of product rigor and industrial AI "
            f"execution can support {company}'s roadmap and operational initiatives. Thank you for your time "
            "and consideration, and I look forward to hearing from you."
        ),
        "sign_off": "Best regards,",
    }


def _good_fr_draft(company: str = "Renault") -> dict[str, Any]:
    return {
        "subject": f"Candidature au poste de Chef de Projet Produit — {company}",
        "salutation": "Madame, Monsieur,",
        "opening": (
            f"Votre offre de Chef de Projet Produit chez {company} réunit les enjeux industriels, la "
            "standardisation de la donnée et la coordination d'équipes transverses qui structurent mon parcours "
            "récent dans l'écosystème automobile et l'excellence opérationnelle. Fort d'un master en IT à "
            "l'IMT Atlantique et d'une expérience concrète en pilotage produit, je souhaite contribuer à "
            "l'alignement entre vos besoins métiers et vos livrables techniques."
        ),
        "body_paragraphs": [
            (
                "En tant que Product Excellence Leader chez Forvia Faurecia, j'ai piloté la stratégie produit, "
                "l'ingénierie des exigences et la standardisation du modèle de données de Steel DB sur 5 BG. "
                "En traduisant les besoins opérationnels en exigences fonctionnelles lors de la migration "
                "Azure-Palantir, nous avons unifié la visibilité sur 1,25 Md€ d'achats et 17,9k pièces. "
                "Sur la plateforme IA TVO Web, j'ai également accompagné l'adoption auprès de +2k utilisateurs "
                "et contribué à automatiser le suivi de productivité sur +75 usines."
            ),
            (
                "Parallèlement, à l'IMT Atlantique, j'ai conçu l'Agentic Tracking System, une plateforme "
                "multi-agents de 5 agents IA déployée auprès de 4 promotions (+50 utilisateurs) pendant un pilote "
                "de 6 mois afin d'améliorer le suivi opérationnel. Complétée par mon expérience Agile/Scrum et "
                "ma pratique de la conception d'API chez Moola Pay, ainsi que ma maîtrise de SQL, Python, Jira "
                "et Power BI, cette approche structurée me permet de dialoguer efficacement avec les équipes "
                "métier, produit et ingénierie."
            ),
        ],
        "closing": (
            f"Je serais ravi d'échanger avec vous afin d'expliquer comment cette double compétence produit, "
            f"données et IA peut soutenir les projets prioritaires de {company}. Je vous remercie pour votre "
            "attention et reste à votre entière disposition."
        ),
        "sign_off": "Cordialement,",
    }


def _make_ctx(
    *,
    company: str = "Valeo",
    title: str = "Junior Product Manager",
    language: str = "en",
    cv_text: Optional[str] = None,
) -> AgentContext:
    job = make_job(
        url=f"https://example.com/jobs/{company.lower()}-pm",
        job_id=f"{company.lower()}-pm",
        company=company,
        title=title,
        location="Paris, France",
        description=(
            f"Join {company} as a {title} in Paris. Coordinate Agile/Scrum sprints, gather functional requirements, "
            "work with SQL and Power BI, standardize data models, and drive stakeholder alignment."
        ),
    )
    job.language = language
    profile = CandidateProfile(
        name="Mohamad Faraj Makkawi",
        headline="Hybrid Tech & Business — Product Excellence & AI Transformation",
        languages={"fr": "B1", "en": "C1", "ar": "Native"},
        skills=["Product Management", "SQL", "Python", "Agile", "Scrum"],
        tools=["Jira", "Power BI", "Palantir", "Microsoft Azure"],
    )
    contact = CandidateContact(
        full_name="Mohamad Faraj Makkawi",
        headline="Product Excellence & AI Transformation",
        email="MoMakkawi@hotmail.com",
        phone="07 45 97 78 33",
        location="France",
        linkedin="linkedin.com/in/MoMakkawi",
        github="github.com/MoMakkawi",
    )
    text = cv_text if cv_text is not None else (_sample_cv_fr() if language == "fr" else _sample_cv_en())
    return AgentContext(
        job=job,
        profile=profile,
        contact=contact,
        target_language=language,
        cv_text=text,
        evidence_text=text + "\n\n" + _sample_cv_en() + "\n\n" + _sample_cv_fr(),
        evaluation={"final_score": 68, "tier": "A", "recommendation": "Apply", "strengths": ["SQL", "Product Management"]},
    )


# --------------------------------------------------------------------------- Config & Providers


def test_load_agentic_config_and_env_overrides(tmp_path: Path, monkeypatch):
    cfg_file = tmp_path / "agentic.yaml"
    cfg_file.write_text(
        yaml.safe_dump(
            {
                "version": "1.0",
                "llm": {
                    "provider": "ollama",
                    "temperature": 0.25,
                    "providers": {
                        "ollama": {"model": "qwen3.8:27b", "think": False},
                        "openai": {"model": "gpt-4o-mini"},
                    },
                },
                "motivation_letter": {
                    "target_min_words": 230,
                    "target_max_words": 310,
                    "hard_max_words": 340,
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)
    monkeypatch.setenv("OLLAMA_HOST", "http://127.0.0.1:11435")

    cfg = load_agentic_config(cfg_file)
    assert cfg.llm.provider == "ollama"
    assert cfg.llm.endpoint_for("ollama").model == "qwen3.8:27b"
    assert cfg.llm.endpoint_for("ollama").host == "http://127.0.0.1:11435"
    assert cfg.motivation_letter.target_min_words == 230

    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("LLM_MODEL", "gpt-4.1-mini")
    cfg2 = load_agentic_config(cfg_file)
    assert cfg2.llm.provider == "openai"
    assert cfg2.llm.endpoint_for("openai").model == "gpt-4.1-mini"

    # Repo config/app.yaml resolves agentic_path cleanly and defaults to ragarenn + notify_only Ollama fallback
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)
    repo_cfg = load_config(Path(__file__).resolve().parent.parent / "config" / "app.yaml")
    assert Path(repo_cfg.agentic_path).name == "agentic.yaml"
    assert Path(repo_cfg.agentic_path).exists()
    repo_agentic = load_agentic_config(repo_cfg.agentic_path)
    assert repo_agentic.llm.provider == "ragarenn"
    assert repo_agentic.llm.fallback_provider == "ollama"
    assert repo_agentic.llm.fallback_mode == "notify_only"


def test_provider_registry_and_ollama_think_fallback():
    assert {"ollama", "openai", "gemini", "anthropic"}.issubset(set(list_providers()))

    class DummyProvider(BaseLLMProvider):
        name = "dummy_test"

        def _complete(self, messages, *, temperature, json_mode, max_tokens):
            return LLMResponse(content="ok", provider=self.name, model=self.model)

    register_provider("dummy_test", DummyProvider)
    cfg = load_agentic_config(Path("nonexistent_agentic.yaml"))
    prov = create_provider(cfg.llm, provider_override="dummy_test", model_override="d-1")
    assert isinstance(prov, DummyProvider)
    assert prov.generate("hi").content == "ok"

    # Mocked Ollama client: first call raises error about unsupported `think`, retries without it.
    calls: list[dict[str, Any]] = []

    class FakeOllamaClient:
        def chat(self, **kwargs):
            calls.append(dict(kwargs))
            if "think" in kwargs:
                raise RuntimeError("model does not support think parameter")
            return SimpleNamespace(
                message=SimpleNamespace(content='<think>hidden reasoning</think>{"hello": "world"}'),
                prompt_eval_count=42,
                eval_count=17,
            )

        def list(self):
            return SimpleNamespace(models=[SimpleNamespace(model="qwen3.8:27b")])

    ollama_prov = OllamaProvider(model="qwen3.8:27b", think=False, client=FakeOllamaClient(), max_retries=0)
    data, resp = ollama_prov.generate_json("give json")
    assert data == {"hello": "world"}
    assert resp.input_tokens == 42 and resp.output_tokens == 17
    assert "think" in calls[0]
    assert "think" not in calls[1]
    assert ollama_prov._supports_think is False
    ok, msg = ollama_prov.health_check()
    assert ok is True and "qwen3.8:27b" in msg

    # JSON repair retry when first response is malformed.
    scripted = MockLLMProvider(["not valid json at all", '{"fixed": true}'])
    repaired, _ = scripted.generate_json("test")
    assert repaired == {"fixed": True}
    assert len(scripted.calls) == 2

    with pytest.raises(ProviderError):
        create_provider(cfg.llm, provider_override="unknown_backend_xyz")


# --------------------------------------------------------------------------- Grounding & Contact


def test_extract_candidate_contact_from_latex_and_overrides(tmp_path: Path):
    tex = tmp_path / "cv.tex"
    tex.write_text(
        r"""
\begin{document}
\begin{minipage}[c]{0.76\textwidth}
    {\LARGE \textbf{JANE DOE}}
    {06 12 34 56 78} \ | \
    \href{mailto:jane.doe@example.com}{jane.doe@example.com} \ | \
    {Paris, France} \\
    \href{https://www.linkedin.com/in/janedoe/}{linkedin.com/in/janedoe} \ | \
    \href{https://github.com/janedoe}{github.com/janedoe}
\end{minipage}
\end{document}
""",
        encoding="utf-8",
    )
    profile = CandidateProfile(name="Jane Doe", headline="Product Manager — Data & AI")
    contact = extract_candidate_contact(profile, [tex])
    assert contact.full_name == "Jane Doe"
    assert contact.email == "jane.doe@example.com"
    assert contact.phone == "06 12 34 56 78"
    assert contact.location == "Paris, France"
    assert "linkedin.com/in/janedoe" in contact.linkedin.lower()
    assert "github.com/janedoe" in contact.github.lower()

    ov = ContactOverrideConfig(email="override@example.com", location="Lyon, France")
    contact2 = extract_candidate_contact(profile, [tex], overrides=ov)
    assert contact2.email == "override@example.com"
    assert contact2.location == "Lyon, France"


def test_verify_letter_draft_en_fr_and_violations():
    cfg = MotivationLetterConfig()
    renderer = WordLetterRenderer(cfg.styling)

    # Valid EN draft passes with zero violations (real CV metrics including €1.25B, 17.9k, +2k, +75)
    ctx_en = _make_ctx(company="Valeo", language="en")
    draft_en = LetterDraft(**_good_en_draft("Valeo"))
    layout_en = renderer.measure(draft_en, ctx_en.contact)
    rep_en = verify_letter_draft(draft_en, ctx_en, cfg, layout_en)
    assert layout_en.fits_one_page is True
    assert rep_en.is_valid is True, rep_en.violations
    assert rep_en.detected_language == "en"

    # Valid FR draft passes with zero violations (1,25 Md€, 17,9k, +2k, +75)
    ctx_fr = _make_ctx(company="Renault", language="fr")
    draft_fr = LetterDraft(**_good_fr_draft("Renault"))
    layout_fr = renderer.measure(draft_fr, ctx_fr.contact)
    rep_fr = verify_letter_draft(draft_fr, ctx_fr, cfg, layout_fr)
    assert layout_fr.fits_one_page is True
    assert rep_fr.is_valid is True, rep_fr.violations
    assert rep_fr.detected_language == "fr"

    # Bad draft catches placeholder, markdown, missing company, wrong language, and ungrounded number
    bad_draft = LetterDraft(
        subject="Application",
        salutation="Dear [Hiring Manager],",
        opening="I am excited to apply for **this role** and boosted revenue by 42%.",
        body_paragraphs=[
            "I managed a budget of €99M and led a team of 48 engineers to deliver enterprise growth across Europe.",
        ],
        closing="Thank you [Your Name] for reading this short note.",
        sign_off="Best regards,",
    )
    bad_layout = renderer.measure(bad_draft, ctx_en.contact)
    bad_rep = verify_letter_draft(bad_draft, ctx_en, cfg, bad_layout)
    joined = " | ".join(bad_rep.violations)
    assert not bad_rep.is_valid
    assert "placeholder" in joined.lower()
    assert "markdown" in joined.lower()
    assert "Valeo" in joined
    assert "42%" in joined or "99M" in joined

    # Wrong language check
    wrong_lang_rep = verify_letter_draft(draft_fr, ctx_en, cfg, layout_fr)
    assert any("Wrong language" in v for v in wrong_lang_rep.violations)
    # Mixed-language salutation/sign-off check (EN letter with FR salutation/sign-off)
    mixed_draft = LetterDraft(**{**_good_en_draft("Valeo"), "salutation": "Madame, Monsieur,", "sign_off": "Cordialement,"})
    mixed_rep = verify_letter_draft(mixed_draft, ctx_en, cfg, layout_en)
    assert any("French phrasing" in v for v in mixed_rep.violations)
    assert detect_text_language("Madame, Monsieur, je vous adresse ma candidature pour ce poste.") == "fr"
    assert "42%" in extract_numeric_claims("Increased revenue by 42% in 2026.")


# --------------------------------------------------------------------------- Word (.docx) Renderer


def test_word_letter_renderer_a4_and_filenames(tmp_path: Path):
    fname = build_letter_filename("Société Générale: Lab/AI*", "Product Manager <Junior>?", language="fr", date_str="2026-12-25")
    assert fname.startswith("2026-12-25_")
    assert fname.endswith("_fr.docx")
    for ch in '<>:"/\\|?*':
        assert ch not in fname

    reserved = build_letter_filename("CON", "NUL", language="en", date_str="2026-12-25")
    assert reserved.startswith("2026-12-25_CON_item_")

    ctx_en = _make_ctx(company="Valeo", language="en")
    draft_en = LetterDraft(**_good_en_draft("Valeo"))
    renderer = WordLetterRenderer(LetterStylingConfig())
    out_path = tmp_path / "valeo_en.docx"
    saved, metrics = renderer.render(draft_en, ctx_en.contact, ctx_en.job, out_path, target_language="en")

    assert saved.exists()
    assert metrics.fits_one_page is True
    assert metrics.estimated_pages == 1

    doc = Document(str(saved))
    # Verify 100% table-free layout (no Word table handles or merged-table border bugs)
    assert len(doc.tables) == 0

    # Verify A4 page dimensions (~210mm x 297mm)
    sec = doc.sections[0]
    assert abs(sec.page_width.mm - 210.0) < 1.0
    assert abs(sec.page_height.mm - 297.0) < 1.0

    # No empty spacer paragraphs
    assert all(p.text.strip() != "" for p in doc.paragraphs)

    all_text = "\n".join(p.text for p in doc.paragraphs)
    assert "Mohamad Faraj Makkawi" in all_text
    assert "MOHAMAD FARAJ MAKKAWI" not in all_text
    assert "Subject:" in all_text
    assert "Valeo" in all_text

    # Verify real clickable OOXML hyperlinks (mailto + LinkedIn + GitHub)
    from docx.opc.constants import RELATIONSHIP_TYPE as RT
    hyperlink_targets = {
        rel.target_ref
        for rel in doc.part.rels.values()
        if rel.reltype == RT.HYPERLINK and rel.is_external
    }
    assert "mailto:MoMakkawi@hotmail.com" in hyperlink_targets
    assert "https://www.linkedin.com/in/MoMakkawi" in hyperlink_targets
    assert "https://github.com/MoMakkawi" in hyperlink_targets
    assert "<w:hyperlink" in doc.element.xml

    # Verify renderer guards against FR salutation/sign-off leaking onto EN letter
    leaked_draft = LetterDraft(**{**_good_en_draft("Valeo"), "salutation": "Madame, Monsieur,", "sign_off": "Cordialement,"})
    leaked_saved, _ = renderer.render(leaked_draft, ctx_en.contact, ctx_en.job, tmp_path / "guarded_en.docx", target_language="en")
    leaked_text = "\n".join(p.text for p in Document(str(leaked_saved)).paragraphs)
    assert "Dear Hiring Team," in leaked_text
    assert "Best regards," in leaked_text
    assert "Madame, Monsieur," not in leaked_text
    assert "Cordialement," not in leaked_text

    # Verify French formal date ("le ")
    fr_out = tmp_path / "renault_fr.docx"
    fr_ctx = _make_ctx(company="Renault", language="fr")
    fr_draft = LetterDraft(**_good_fr_draft("Renault"))
    from datetime import datetime
    fr_saved, _ = renderer.render(
        fr_draft, fr_ctx.contact, fr_ctx.job, fr_out,
        target_language="fr", date_override=datetime(2026, 12, 25),
    )
    fr_doc = Document(str(fr_saved))
    assert len(fr_doc.tables) == 0
    fr_text = "\n".join(p.text for p in fr_doc.paragraphs)
    assert "le 25 décembre 2026" in fr_text
    assert "Objet :" in fr_text

    # Oversized draft fails fits_one_page even at tightest tier
    huge_draft = LetterDraft(
        subject="Too long",
        salutation="Dear Hiring Team,",
        opening=" ".join(["word"] * 220),
        body_paragraphs=[" ".join(["detail"] * 280), " ".join(["impact"] * 280)],
        closing=" ".join(["thanks"] * 120),
        sign_off="Best regards,",
    )
    huge_metrics = select_best_typography_tier(huge_draft, ctx_en.contact, LetterStylingConfig())
    assert huge_metrics.tier_name == "tight"
    assert huge_metrics.fits_one_page is False
    assert huge_metrics.estimated_pages >= 2


# --------------------------------------------------------------------------- Agent & Service & CLI


def test_motivation_letter_agent_revision_loop_and_cv_stub(tmp_path: Path):
    plan_json = json.dumps(
        {
            "role_priorities": ["Data standardization", "Stakeholder alignment", "AI delivery"],
            "selected_evidence": [
                {"cv_fact": "Steel DB (€1.25B, 17.9k parts)", "relevance": "Direct match"},
                {"cv_fact": "Agentic Tracking System (5 AI agents)", "relevance": "AI execution"},
            ],
            "positioning_angle": "Hybrid industrial product + AI execution",
            "subject_suggestion": "Application for Junior Product Manager — Valeo",
        }
    )
    bad_first_draft = _good_en_draft("Valeo")
    bad_first_draft["opening"] = "I boosted sales by 88% in a role with no company mention here."
    bad_first_draft["body_paragraphs"][0] = bad_first_draft["body_paragraphs"][0].replace("Valeo", "company")
    good_revised_draft = _good_en_draft("Valeo")

    provider = MockLLMProvider(
        [
            plan_json,
            json.dumps(bad_first_draft),
            json.dumps(good_revised_draft),
            json.dumps({"approved": True, "issues": []}),
        ]
    )
    agent = MotivationLetterAgent(provider, cfg=MotivationLetterConfig(output_dir=str(tmp_path)))
    ctx = _make_ctx(company="Valeo", language="en")
    result = agent.run(ctx, output_dir=tmp_path, render=True)

    assert result.output_path is not None and result.output_path.exists()
    assert result.output_path.suffix == ".docx"
    assert result.estimated_pages == 1
    assert result.revisions == 1
    assert result.metadata["fits_one_page"] is True
    assert not any(w.startswith("UNRESOLVED:") for w in result.grounding_warnings)

    # CV tailoring stub explicitly documents deferred status
    with pytest.raises(NotImplementedError):
        CVTailorAgent().run(ctx)


def test_agentic_service_and_cli_subcommands(tmp_path: Path, capsys, monkeypatch):
    db_path = tmp_path / "jobs.db"
    letters_dir = tmp_path / "letters"
    cv_en = tmp_path / "cv_en.md"
    cv_fr = tmp_path / "cv_fr.md"
    cv_en.write_text(_sample_cv_en(), encoding="utf-8")
    cv_fr.write_text(_sample_cv_fr(), encoding="utf-8")
    agentic_yaml = tmp_path / "agentic.yaml"
    agentic_yaml.write_text(
        yaml.safe_dump(
            {
                "version": "1.0",
                "llm": {"provider": "ollama", "providers": {"ollama": {"model": "qwen3.8:27b"}}},
                "motivation_letter": {"output_dir": str(letters_dir), "critic_enabled": True},
            }
        ),
        encoding="utf-8",
    )
    app_yaml = tmp_path / "app.yaml"
    app_yaml.write_text(
        yaml.safe_dump(
            {
                "sources": ["hellowork"],
                "filters_path": str(Path(__file__).resolve().parent.parent / "config" / "filters.yaml"),
                "scoring_path": str(Path(__file__).resolve().parent.parent / "config" / "scoring.yaml"),
                "profile_path": str(Path(__file__).resolve().parent.parent / "config" / "cv_profile.yaml"),
                "agentic_path": str(agentic_yaml),
                "cv_path": str(cv_en),
                "cv_paths": {"en": str(cv_en), "fr": str(cv_fr)},
                "storage": {
                    "db_path": str(db_path),
                    "excel_path": str(tmp_path / "tracker.xlsx"),
                    "csv_path": str(tmp_path / "tracker.csv"),
                    "letters_dir": str(letters_dir),
                    "export_tracker": False,
                },
            }
        ),
        encoding="utf-8",
    )

    job_en = make_job(
        url="https://example.com/valeo-en",
        job_id="valeo-en",
        company="Valeo",
        title="Junior Product Manager",
        location="Paris, France",
        description="Agile/Scrum product role with SQL, Power BI, and stakeholder alignment in Paris.",
    )
    job_en.language = "en"
    job_en.status = JobStatus.SHORTLISTED.value
    job_en.match_score = 71

    with JobStorage(db_path).session() as st:
        st.insert_job(job_en)
        st.save_evaluation(
            url=job_en.url,
            eval_dict={"final_score": 71, "tier": "A", "recommendation": "Apply", "stage": "scored"},
            new_status=JobStatus.SHORTLISTED.value,
            match_score=71,
            match_reason="[Score A | Apply]",
        )

    # 1. CLI `agent status`
    assert main_mod.main(["agent", "status", "--config", str(app_yaml)]) == 0
    out_status = capsys.readouterr().out
    assert "AGENTIC LAYER STATUS" in out_status
    assert "qwen3.8:27b" in out_status

    # 2. CLI `agent letter --dry-run` makes zero writes
    assert main_mod.main(["agent", "letter", "--config", str(app_yaml), "--dry-run"]) == 0
    out_dry = capsys.readouterr().out
    assert "AGENT DRY-RUN" in out_dry
    assert "Valeo" in out_dry
    assert JobStorage(db_path).get_agent_artifact_counts() == {}

    # 3. End-to-end service generation persists artifact + updates status to DRAFTED
    mock_prov = MockLLMProvider(
        [
            json.dumps(
                {
                    "role_priorities": ["Product strategy", "SQL analytics"],
                    "selected_evidence": [{"cv_fact": "Steel DB (€1.25B, 17.9k parts)", "relevance": "Data"}],
                    "positioning_angle": "Industrial product & AI",
                    "subject_suggestion": "Application for Junior Product Manager — Valeo",
                }
            ),
            json.dumps(_good_en_draft("Valeo")),
            json.dumps({"approved": True, "issues": []}),
        ]
    )
    config = load_config(app_yaml)
    storage = JobStorage(db_path)
    svc = AgenticService(config, storage, provider=mock_prov)
    report = svc.generate_motivation_letters(job_identifier="valeo-en", limit=1)
    assert report.generated == 1
    assert report.failed == 0
    out_docx = report.artifacts[0].output_path
    assert out_docx is not None and out_docx.exists() and out_docx.suffix == ".docx"

    artifacts = storage.get_agent_artifacts(job_url=job_en.url)
    assert len(artifacts) == 1
    assert artifacts[0]["artifact_type"] == AgentTaskType.MOTIVATION_LETTER.value
    assert artifacts[0]["estimated_pages"] == 1
    updated_job = storage.find_job(url=job_en.url)
    assert updated_job is not None and updated_job.status == JobStatus.DRAFTED.value
    assert updated_job.letter_path == str(out_docx)

    # 4. CLI `track status` displays Artifacts line when populated
    capsys.readouterr()
    assert main_mod.main(["track", "status", "--config", str(app_yaml)]) == 0
    track_out = capsys.readouterr().out
    assert "Artifacts:" in track_out
    assert "motivation_letter=1" in track_out


# --------------------------------------------------------------------------- RAGaRenn, Failover & Parallel


def test_ragarenn_discovery_cascade_json_fallback_and_parallel():
    assert "ragarenn" in list_providers()

    class _FakeModels:
        def __init__(self, ids):
            self._ids = ids

        def list(self):
            return SimpleNamespace(data=[SimpleNamespace(id=i) for i in self._ids])

    class _FakeChatError(RuntimeError):
        def __init__(self, msg: str, status_code: int):
            super().__init__(msg)
            self.status_code = status_code

    class _FakeCompletions:
        def __init__(self):
            self.lock = threading.Lock()
            self.calls: list[tuple[str, bool]] = []
            self.active = 0
            self.max_active = 0

        def create(self, **kwargs):
            model = kwargs["model"]
            has_rf = "response_format" in kwargs
            with self.lock:
                self.calls.append((model, has_rf))
                self.active += 1
                self.max_active = max(self.max_active, self.active)
            try:
                if model == "mistral-small-3.2-24b":
                    raise _FakeChatError("404 model not found", 404)
                if model == "qwen3-32b" and has_rf:
                    raise _FakeChatError("400 response_format json_object unsupported", 400)
                time.sleep(0.06)
                return SimpleNamespace(
                    choices=[SimpleNamespace(message=SimpleNamespace(content='{"ok": true, "m": "' + model + '"}'))],
                    usage=SimpleNamespace(prompt_tokens=20, completion_tokens=10),
                )
            finally:
                with self.lock:
                    self.active -= 1

    fake_client = SimpleNamespace(
        models=_FakeModels([
            "bge-m3-embed",
            "whisper-large-v3",
            "qwen3-32b",
            "mistral-small-3.2-24b",
            "llama-3.3-70b",
        ]),
        chat=SimpleNamespace(completions=_FakeCompletions()),
    )
    prov = RAGaRennProvider(
        model="vanished-model-v1",
        preferred_models=["mistral-small", "qwen3", "llama-3.3"],
        min_delay_sec=0.0,
        max_retries=0,
        client=fake_client,
    )

    # Non-chat models excluded, preference ordering preserved
    live = prov.list_models(force_refresh=True)
    assert "bge-m3-embed" not in live
    assert "whisper-large-v3" not in live
    assert prov.resolve_model_candidates()[0] == "mistral-small-3.2-24b"

    # First call: mistral-small 404s -> cascades to qwen3-32b -> rejects response_format -> succeeds prompt-only
    data, resp = prov.generate_json("hello")
    assert data == {"ok": True, "m": "qwen3-32b"}
    assert resp.provider == "ragarenn"
    assert resp.model == "qwen3-32b"
    assert "mistral-small-3.2-24b" in prov._dead_models
    assert "qwen3-32b" in prov._no_json_format_models

    # Concurrent calls genuinely execute in parallel (max_active >= 2)
    with ThreadPoolExecutor(max_workers=3) as ex:
        futs = [ex.submit(prov.generate_json, f"task {i}") for i in range(3)]
        results = [f.result() for f in futs]
    assert all(r[0]["ok"] is True for r in results)
    assert fake_client.chat.completions.max_active >= 2

    # Health check reports live models & selected backup
    ok, msg = prov.health_check()
    assert ok is True and "RAGaRenn OK" in msg

    # Fatal 401 raises immediately without cycling through all models
    auth_calls = []

    class _AuthFailCompletions:
        def create(self, **kwargs):
            auth_calls.append(kwargs["model"])
            raise _FakeChatError("401 Unauthorized: invalid api key", 401)

    auth_client = SimpleNamespace(
        models=_FakeModels(["model-a", "model-b"]),
        chat=SimpleNamespace(completions=_AuthFailCompletions()),
    )
    auth_prov = RAGaRennProvider(model="auto", min_delay_sec=0.0, max_retries=0, client=auth_client)
    with pytest.raises(ProviderError):
        auth_prov.generate("hi")
    assert len(auth_calls) == 1


def test_failover_provider_auto_and_notify_only(capsys):
    class _FailingPrimary(BaseLLMProvider):
        name = "ragarenn"

        def _complete(self, messages, *, temperature, json_mode, max_tokens):
            raise ProviderError("503 service in maintenance")

    fallback = MockLLMProvider(['{"from": "ollama"}'], model="qwen3.8:27b")
    fallback.name = "ollama"

    # auto mode: emits alert once, switches to Ollama, stamps fallback_from
    auto_fp = FailoverProvider(_FailingPrimary("auto", max_retries=0), fallback, mode="auto")
    with ThreadPoolExecutor(max_workers=2) as ex:
        res_list = [f.result() for f in [ex.submit(auto_fp.generate_json, "a"), ex.submit(auto_fp.generate_json, "b")]]
    out = capsys.readouterr().out
    assert out.count("[PROVIDER ALERT]") == 1
    assert auto_fp.switched is True
    assert all(r[1].provider == "ollama" and r[1].fallback_from == "ragarenn" for r in res_list)

    # notify_only mode: alerts and stops without calling fallback
    untouched = MockLLMProvider(['{"should_not": "run"}'], model="qwen3.8:27b")
    untouched.name = "ollama"
    notify_fp = FailoverProvider(_FailingPrimary("auto", max_retries=0), untouched, mode="notify_only")
    with pytest.raises(ProviderError, match="--provider ollama"):
        notify_fp.generate("hi")
    assert len(untouched.calls) == 0


def test_parallel_agentic_service_and_models_cli(tmp_path: Path, capsys):
    db_path = tmp_path / "jobs.db"
    letters_dir = tmp_path / "letters"
    cv_en = tmp_path / "cv_en.md"
    cv_en.write_text(_sample_cv_en(), encoding="utf-8")
    agentic_yaml = tmp_path / "agentic.yaml"
    agentic_yaml.write_text(
        yaml.safe_dump(
            {
                "version": "1.0",
                "llm": {"provider": "ragarenn", "fallback_provider": "ollama", "fallback_mode": "auto"},
                "motivation_letter": {"output_dir": str(letters_dir), "max_workers": 3, "critic_enabled": False},
            }
        ),
        encoding="utf-8",
    )
    app_yaml = tmp_path / "app.yaml"
    app_yaml.write_text(
        yaml.safe_dump(
            {
                "sources": ["hellowork"],
                "filters_path": str(Path(__file__).resolve().parent.parent / "config" / "filters.yaml"),
                "scoring_path": str(Path(__file__).resolve().parent.parent / "config" / "scoring.yaml"),
                "profile_path": str(Path(__file__).resolve().parent.parent / "config" / "cv_profile.yaml"),
                "agentic_path": str(agentic_yaml),
                "cv_path": str(cv_en),
                "cv_paths": {"en": str(cv_en)},
                "storage": {
                    "db_path": str(db_path),
                    "excel_path": str(tmp_path / "tracker.xlsx"),
                    "csv_path": str(tmp_path / "tracker.csv"),
                    "letters_dir": str(letters_dir),
                    "export_tracker": False,
                },
            }
        ),
        encoding="utf-8",
    )

    companies = ("Valeo", "Renault", "Michelin")
    with JobStorage(db_path).session() as st:
        for i, comp in enumerate(companies):
            j = make_job(
                url=f"https://example.com/{comp.lower()}",
                job_id=comp.lower(),
                company=comp,
                title="Junior Product Manager",
                location="Paris, France",
                description="Agile product role with SQL, Power BI, and stakeholder alignment.",
            )
            j.language = "en"
            j.status = JobStatus.SHORTLISTED.value
            j.match_score = 75 - i
            st.insert_job(j)

    class _ParallelMockProvider(BaseLLMProvider):
        name = "ragarenn"

        def __init__(self):
            super().__init__(model="mistral-small-3.2-24b", max_retries=0)
            self.lock = threading.Lock()
            self.active = 0
            self.max_active = 0

        def _complete(self, messages, *, temperature, json_mode, max_tokens):
            text = "\n".join(m.content for m in messages)
            comp = next((c for c in companies if c in text), "Valeo")
            with self.lock:
                self.active += 1
                self.max_active = max(self.max_active, self.active)
            try:
                time.sleep(0.05)
                if "role_priorities" in text:
                    content = json.dumps(
                        {
                            "role_priorities": ["Product strategy"],
                            "selected_evidence": [{"cv_fact": "Steel DB (€1.25B, 17.9k parts)", "relevance": "Data"}],
                            "positioning_angle": "Hybrid product & AI",
                            "subject_suggestion": f"Application — {comp}",
                        }
                    )
                else:
                    content = json.dumps(_good_en_draft(comp))
                return LLMResponse(
                    content=content,
                    provider="ragarenn",
                    model="mistral-small-3.2-24b",
                    fallback_from="",
                )
            finally:
                with self.lock:
                    self.active -= 1

    # Dry-run shows parallel worker count & fallback config
    assert main_mod.main(["agent", "letter", "--config", str(app_yaml), "--workers", "3", "--dry-run"]) == 0
    dry_out = capsys.readouterr().out
    assert "Workers: 3" in dry_out
    assert "Fallback:   ollama (mode=auto)" in dry_out

    # Real parallel run across 3 workers generates all 3 .docx files and persists provenance
    cfg = load_config(app_yaml)
    storage = JobStorage(db_path)
    p_mock = _ParallelMockProvider()
    svc = AgenticService(cfg, storage, provider=p_mock)
    rep = svc.generate_motivation_letters(workers=3)
    assert rep.generated == 3
    assert rep.failed == 0
    assert p_mock.max_active >= 2
    artifacts = storage.get_agent_artifacts(limit=10)
    assert len(artifacts) == 3
    assert {a["provider"] for a in artifacts} == {"ragarenn"}
    assert {a["model"] for a in artifacts} == {"mistral-small-3.2-24b"}

    # CLI `agent models` handles missing key cleanly without crashing
    assert main_mod.main(["agent", "models", "--config", str(app_yaml)]) == 0
    models_out = capsys.readouterr().out
    assert "LIVE MODELS: ragarenn" in models_out


def test_select_target_jobs_prefers_exact_sqlite_id_over_substring(tmp_path: Path):
    """Regression: numeric SQLite row IDs (e.g. '4181') must not substring-match unrelated URLs (e.g. hw-83194181)."""
    from shared.models import SearchConfig

    db_path = tmp_path / "jobs.db"
    storage = JobStorage(db_path)
    storage.insert_job(
        make_job(
            job_id="hw-86054672",
            company="MIGSO-PCUBED",
            title="Ingénieur Projets PMO",
            url="https://www.hellowork.com/fr-fr/emplois/86054672.html",
        )
    )
    storage.insert_job(
        make_job(
            job_id="hw-83191",
            company="KPMG",
            title="Consultant Manager",
            url="https://www.hellowork.com/fr-fr/emplois/83191.html",
        )
    )
    storage.insert_job(
        make_job(
            job_id="hw-999900",
            company="NoiseCorp",
            title="Other Role",
            url="https://www.hellowork.com/fr-fr/emplois/999900.html",
        )
    )

    svc = AgenticService(SearchConfig(), storage)

    # Row id=1 is MIGSO-PCUBED, even though KPMG's job_id/url contains '1'
    picked = svc.select_target_jobs(job_identifier="1")
    assert len(picked) == 1
    assert picked[0].company == "MIGSO-PCUBED"

    picked_hash = svc.select_target_jobs(job_identifier="#1")
    assert len(picked_hash) == 1
    assert picked_hash[0].company == "MIGSO-PCUBED"

    # Non-existent numeric ID must NOT fall back to URL substring ('9999' in '999900')
    assert svc.select_target_jobs(job_identifier="9999") == []
