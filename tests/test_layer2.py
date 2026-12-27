"""Unit and integration tests for Layer 2 (cleaning gate, languages, work mode, pre-score, judge, CLI)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from layers.cleaning.filters import JobFilters
from layers.scoring.aggregate import (
    assign_tier,
    compute_final_score,
    recommend_action,
    validate_evidence_quotes,
)
from layers.scoring.config import GateConfig, load_scoring_config
from layers.cleaning.gate import (
    evaluate_offer_gate,
    experience_exceeds_policy,
    extract_years_bounds,
)
from layers.cleaning.languages import assess_languages, detect_language_requirements
from layers.cleaning.service import run_clean
from layers.scoring.service import format_explain_job, run_score
from layers.scoring.prescore import prescore_batch
from layers.scoring.profile import CandidateProfile, load_cv_text, load_profile, save_profile
from layers.scoring.skills import extract_profile_from_cv_text, extract_skills
from layers.cleaning.workmode import detect_work_mode
from shared.models import JobStatus, SearchConfig
from shared.db import JobStorage
from tests.conftest import make_job


def _default_profile(**overrides) -> CandidateProfile:
    base = CandidateProfile(
        headline="Junior Product & Digital Transformation Manager",
        total_years_experience=1.0,
        target_roles=[
            "Product Manager",
            "Product Owner",
            "Chef de projet digital",
            "Digital Transformation",
        ],
        languages={"fr": "B1", "en": "C1", "ar": "Native"},
        work_modes_accepted=["onsite", "hybrid"],
        open_to_relocation=True,
        needs_visa_sponsorship=False,
        skills=["Product Roadmap", "SQL", "Python", "Jira", "Agile", "Scrum", "KPIs / OKRs", "Power BI"],
        tools=["Jira", "Confluence", "Figma", "Power BI"],
        domains=["Automotive", "Digital Transformation", "B2B SaaS"],
    )
    for k, v in overrides.items():
        setattr(base, k, v)
    return base


def _long_desc(body: str) -> str:
    pad = (
        " You will collaborate with cross-functional engineering, design, and business stakeholders "
        "to deliver measurable product outcomes, track KPIs, run structured discovery workshops, "
        "and document specifications clearly for the delivery team in France."
    )
    return (body + pad * 2).strip()


# --------------------------------------------------------------------------- languages


def test_language_required_unknown_is_blocked():
    reqs = detect_language_requirements("Fluent German is required. Good English is needed.", "en")
    ass = assess_languages(reqs, _default_profile())
    assert ass.blocked is True
    assert any("German" in b for b in ass.blockers)


def test_language_nice_to_have_unknown_is_not_blocked():
    reqs = detect_language_requirements(
        "English C1 required. Speaking German is a plus for European projects.", "en"
    )
    ass = assess_languages(reqs, _default_profile())
    assert ass.blocked is False
    assert any("German" in n for n in ass.notes)


def test_language_alternative_satisfied_by_known_language():
    reqs = detect_language_requirements("Fluent English or German required to work with clients.", "en")
    ass = assess_languages(reqs, _default_profile())
    assert ass.blocked is False


def test_language_non_language_context_ignored():
    reqs = detect_language_requirements(
        "We are a German automotive supplier expanding our Spanish market operations in Paris.", "en"
    )
    ass = assess_languages(reqs, _default_profile())
    assert ass.blocked is False
    codes = {r.code for r in reqs if not r.implicit}
    assert "de" not in codes
    assert "es" not in codes


def test_language_french_level_gap_handling():
    profile = _default_profile(languages={"fr": "B1", "en": "C1", "ar": "Native"})

    # B1 vs B2 -> gap 1 (kept, penalized)
    reqs_b2 = detect_language_requirements("Français niveau B2 requis, anglais courant.", "fr")
    ass_b2 = assess_languages(reqs_b2, profile, hard_reject_gap=3)
    assert ass_b2.blocked is False
    assert ass_b2.max_gap == 1
    assert ass_b2.fit < 1.0

    # B1 vs Native (7) -> gap 4 (blocked)
    reqs_native = detect_language_requirements("Français langue maternelle exigé.", "fr")
    ass_native = assess_languages(reqs_native, profile, hard_reject_gap=3)
    assert ass_native.blocked is True


# --------------------------------------------------------------------------- work mode


@pytest.mark.parametrize(
    "title,location,desc,expected",
    [
        ("Product Manager", "Paris", "Poste en 100% télétravail partout en France.", "full_remote"),
        ("Project Manager", "France", "This is a full remote role with async culture.", "full_remote"),
        ("Chef de projet", "Paris", "Poste hybride avec 2 jours de télétravail par semaine.", "hybrid"),
        ("Product Owner", "Lyon", "Pas de full remote sur ce poste, présence 3 jours/semaine sur site et 2 jours en télétravail.", "hybrid"),
        ("Business Analyst", "Paris", "Benefits include meal vouchers, excluding full-remote contracts.", "unspecified"),
        ("Product Manager", "Paris", "4 semaines de full remote en France par an, le reste hybride.", "hybrid"),
        ("Product Manager", "Lyon", "Pas de full remote, poste sur site uniquement.", "onsite"),
        ("Business Analyst", "Nantes", "Travail sur site avec les équipes industrielles.", "onsite"),
        ("Product Manager", "Paris", "Rejoignez notre équipe produit en plein cœur de Paris.", "unspecified"),
    ],
)
def test_work_mode_detection(title, location, desc, expected):
    assert detect_work_mode(title, location, desc).mode == expected


# --------------------------------------------------------------------------- gate


def test_gate_source_aware_geo_and_foreign_rejection():
    profile = _default_profile()
    filters = JobFilters(keywords=["Product Manager", "Chef de projet"], max_years_required=3)
    gcfg = GateConfig(min_description_chars=150)

    # Small French town from hellowork should NOT be rejected as "outside France"
    fr_town = make_job(
        url="https://www.hellowork.com/fr-fr/emplois/1.html",
        title="Chef de projet digital",
        location="Viroflay",
        description=_long_desc("Mission de pilotage produit en mode agile hybride."),
    )
    fr_town.source = "hellowork"
    dec = evaluate_offer_gate(fr_town, filters, profile, gcfg)
    assert dec.keep is True
    assert dec.status == JobStatus.CLEANED.value

    # Explicit foreign city must STILL be rejected even on hellowork
    foreign = make_job(
        url="https://www.hellowork.com/fr-fr/emplois/2.html",
        title="Product Manager",
        location="Berlin, Germany",
        description=_long_desc("Manage our roadmap in Berlin."),
    )
    foreign.source = "hellowork"
    dec_f = evaluate_offer_gate(foreign, filters, profile, gcfg)
    assert dec_f.keep is False
    assert dec_f.category == "location"


def test_gate_experience_range_policies():
    lo, hi = extract_years_bounds("3-5 years")
    assert (lo, hi) == (3, 5)
    assert extract_years_bounds("3 à 5 ans d'expérience") == (3, 5)
    assert extract_years_bounds("5+ years") == (5, None)
    assert extract_years_bounds("0-1 year (Entry-level)") == (0, 1)

    assert experience_exceeds_policy(3, 5, 3, policy="min") is False
    assert experience_exceeds_policy(3, 5, 3, policy="mid") is True
    assert experience_exceeds_policy(3, 5, 3, policy="max") is True


def test_gate_rejects_short_desc_full_remote_and_unknown_language():
    profile = _default_profile()
    filters = JobFilters(keywords=["Product Manager"], max_years_required=3)
    gcfg = GateConfig(min_description_chars=300, reject_full_remote=True)

    short_j = make_job(url="https://example.com/s", description="Short desc.")
    short_j.source = "hellowork"
    assert evaluate_offer_gate(short_j, filters, profile, gcfg).category == "short_description"

    remote_j = make_job(
        url="https://example.com/r",
        description=_long_desc("This is a 100% remote position open across France."),
    )
    remote_j.source = "hellowork"
    assert evaluate_offer_gate(remote_j, filters, profile, gcfg).category == "full_remote"

    german_j = make_job(
        url="https://example.com/g",
        description=_long_desc("Fluent German required to coordinate with Munich HQ."),
    )
    german_j.source = "hellowork"
    assert evaluate_offer_gate(german_j, filters, profile, gcfg).category == "language_requirement"


# --------------------------------------------------------------------------- profile & skills


def test_latex_cv_loading_and_profile_roundtrip(tmp_path: Path):
    tex = r"""
    \documentclass{article}
    \begin{document}
    % comment ignored
    \section{Experience}
    \textbf{Product Manager Intern} -- Acme Auto (2025) \\
    Built a \emph{Product Roadmap}, ran SQL analyses, and shipped Power BI dashboards in Agile Scrum sprints.
    \end{document}
    """
    tex_path = tmp_path / "cv.tex"
    tex_path.write_text(tex, encoding="utf-8")
    loaded = load_cv_text(tex_path)
    assert "comment ignored" not in loaded
    assert "Product Roadmap" in loaded
    assert "SQL" in loaded

    existing = _default_profile(skills=[], tools=[])
    updated = extract_profile_from_cv_text(loaded, existing=existing)
    assert "SQL" in updated.skills
    assert "Power BI" in updated.skills
    assert updated.languages == {"fr": "B1", "en": "C1", "ar": "Native"}

    yaml_path = tmp_path / "cv_profile.yaml"
    save_profile(updated, yaml_path)
    reloaded = load_profile(yaml_path, cv_path=tex_path)
    assert reloaded.languages["ar"] == "Native"
    assert reloaded.cv_text
    assert reloaded.version


def test_skill_extraction_must_vs_nice_to_have():
    desc = (
        "Must have experience with SQL, Jira and Agile Scrum.\n"
        "Knowledge of Power BI and Snowflake would be a plus."
    )
    ext = extract_skills(desc)
    assert "SQL" in ext.must_have
    assert "Jira" in ext.must_have
    assert "Snowflake" in ext.nice_to_have
    assert "Power BI" in ext.nice_to_have


# --------------------------------------------------------------------------- prescore, aggregate, judge


def test_prescore_ranks_matching_offer_above_poor_match():
    profile = _default_profile()
    cfg = SearchConfig(keywords=["Product Manager", "Chef de projet"])
    scfg = load_scoring_config("config/scoring.yaml")

    good = make_job(
        url="https://example.com/good",
        title="Junior Product Manager",
        company="Valeo",
        location="Paris",
        description=_long_desc(
            "Automotive digital transformation role. Own the product roadmap, user stories, backlog in Jira, "
            "track KPIs with SQL and Power BI in Agile Scrum sprints. Hybrid 2 days remote. English C1."
        ),
    )
    bad = make_job(
        url="https://example.com/bad",
        title="Accountant",
        company="OtherCo",
        location="Marseille",
        description=_long_desc(
            "Manage statutory tax filings, payroll closing, French GAAP ledger reconciliation, and VAT audits. "
            "Requires 5+ years of accounting experience and Spanish required."
        ),
    )
    results = prescore_batch([good, bad], profile, cfg, scfg)
    by_url = {r.url: r for r in results}
    assert by_url[good.url].pre_score > by_url[bad.url].pre_score + 25


def test_title_fit_merges_filters_keywords_with_target_roles():
    from layers.scoring.prescore import _title_fit

    # 1. Non-empty profile.target_roles merges with config.keywords (does not mask them)
    profile_with_roles = _default_profile(target_roles=["Product Manager"])
    cfg_merged = SearchConfig(keywords=["Supply Chain", "Consultant", "Chef de projet"])
    assert _title_fit("Ingénieur Supply Chain", profile_with_roles, cfg_merged) == 100.0
    assert _title_fit("Consultante Stratégie Junior", profile_with_roles, cfg_merged) == 100.0
    assert _title_fit("Chef de projets IT", profile_with_roles, cfg_merged) == 100.0

    # 2. Empty profile.target_roles inherits directly from config.keywords
    profile_empty_roles = _default_profile(target_roles=[])
    cfg_kw = SearchConfig(keywords=["Supply Chain", "Transformation"])
    assert _title_fit("Chargé de Transformation Data", profile_empty_roles, cfg_kw) == 100.0
    assert _title_fit("Boulanger", profile_empty_roles, cfg_kw) < 50.0


def test_aggregate_weights_caps_and_quote_validation():
    weights = {
        "role_fit": 20, "must_have_skills": 25, "experience_fit": 15,
        "responsibilities": 10, "domain_fit": 10, "language_fit": 10,
        "logistics": 5, "preferences": 5,
    }
    rubric = {k: 4.0 for k in weights}
    score, caps = compute_final_score(rubric, weights, [])
    assert score == 80
    assert caps == []
    assert assign_tier(score, {"A": 80, "B": 65, "C": 50}) == "A"
    assert recommend_action("A", []) == "Apply"

    capped, applied = compute_final_score(rubric, weights, [("blocked language", 35)])
    assert capped == 35
    assert applied and "capped at 35" in applied[0]
    assert assign_tier(capped, {"A": 80, "B": 65, "C": 50}) == "D"
    assert recommend_action("D", applied) == "Skip"

    cv_text = "Built SQL dashboards in Power BI improving reporting speed by 40%."
    job_text = "You will manage the product roadmap and coordinate engineering squads."
    verified, ratio = validate_evidence_quotes(
        [
            {"source": "cv", "quote": "Built SQL dashboards in Power BI", "claim": "SQL/BI"},
            {"source": "job", "quote": "manage the product roadmap", "claim": "Roadmap"},
            {"source": "cv", "quote": "Led a 50-person Kubernetes migration", "claim": "fake"},
        ],
        cv_text,
        job_text,
    )
    assert len(verified) == 2
    assert ratio == pytest.approx(2 / 3, abs=0.01)


def test_missing_title_tool_cap_ranks_agentic_above_salesforce():
    profile = _default_profile(
        skills=["Product Management", "Agentic AI", "LLMs", "RAG", "Python", "SQL", "Agile", "Scrum"],
        tools=["Palantir", "SAP", "Azure", "Jira", "Power BI"],
        domains=["Automotive", "AI Transformation", "Industrial"],
    )
    cfg = SearchConfig(keywords=["Product Manager", "Business Analyst"])
    scfg = load_scoring_config("config/scoring.yaml")

    salesforce_ba = make_job(
        url="https://example.com/sf",
        title="Salesforce Business Analyst H/F",
        company="VO2 Group",
        location="Paris",
        description=_long_desc(
            "Salesforce Business Analyst role focusing on CRM requirements, Agile Scrum sprints, "
            "SQL reporting, stakeholder communication, and Salesforce Sales Cloud customization."
        ),
    )
    agentic_pm = make_job(
        url="https://example.com/ai",
        title="Technical Product Manager - Agentic AI Platform",
        company="Mirakl",
        location="Paris",
        description=_long_desc(
            "Own the Agentic AI platform roadmap using LLMs, RAG, Python, SQL, and Palantir/Azure integrations. "
            "Lead Agile Scrum squads and drive industrial AI transformation."
        ),
    )
    results = {r.url: r for r in prescore_batch([salesforce_ba, agentic_pm], profile, cfg, scfg)}
    assert results[salesforce_ba.url].pre_score <= 58
    assert any("Salesforce" in c for c in results[salesforce_ba.url].caps_applied)
    assert results[agentic_pm.url].pre_score > results[salesforce_ba.url].pre_score + 15


# --------------------------------------------------------------------------- end-to-end storage & pipeline


def test_clean_restore_score_and_explain_pipeline(tmp_path: Path):
    db_path = tmp_path / "jobs.db"
    storage = JobStorage(db_path)
    cfg = SearchConfig(
        keywords=["Product Manager", "Chef de projet"],
        max_years_required=3,
        storage={"db_path": str(db_path)} if False else SearchConfig().storage,
    )
    scfg = load_scoring_config("config/scoring.yaml")
    profile = _default_profile()

    j_ok = make_job(
        url="https://www.hellowork.com/fr-fr/emplois/ok.html",
        job_id="ok-1",
        title="Junior Product Manager",
        location="Hauts-de-Seine",
        description=_long_desc("Manage product roadmap with SQL, Jira, Agile. Hybrid 2 days remote."),
    )
    j_ok.source = "hellowork"

    j_de = make_job(
        url="https://www.hellowork.com/fr-fr/emplois/de.html",
        job_id="de-1",
        title="Product Manager",
        location="Paris",
        description=_long_desc("German required to manage EMEA stakeholders. Hybrid role."),
    )
    j_de.source = "hellowork"

    with storage.session():
        storage.insert_job(j_ok)
        storage.insert_job(j_de)

    # Dry run does not mutate DB
    dry = run_clean(cfg, storage, scfg, profile, dry_run=True)
    assert dry.kept == 1 and dry.filtered_out == 1
    assert storage.get_status_counts() == {"NEW": 2}

    # Real clean updates statuses and records cleaning decisions
    rep = run_clean(cfg, storage, scfg, profile, dry_run=False)
    assert rep.kept == 1 and rep.filtered_out == 1
    counts = storage.get_status_counts()
    assert counts["CLEANED"] == 1 and counts["FILTERED_OUT"] == 1

    # Second run skips unchanged rows via gate_version hash
    rep2 = run_clean(cfg, storage, scfg, profile, dry_run=False)
    assert rep2.evaluated == 0 and rep2.skipped_cached == 2

    # Local scoring (default, zero LLM calls)
    srep = run_score(cfg, storage, scfg, profile)
    assert srep.scored == 1
    explained = format_explain_job(storage, "ok-1")
    assert "ok-1" in explained
    assert "[Score " in explained
    assert "Pending LLM judge" not in explained

    # Restore filtered job back to NEW
    restored = storage.restore_filtered_jobs("language_requirement")
    assert restored == 1
    assert storage.get_status_counts().get("FILTERED_OUT", 0) == 0

    # Excel export includes Layer 2 columns
    xlsx, _ = storage.export_tracker(excel_path=tmp_path / "out.xlsx", csv_path=None)
    assert xlsx.exists()
    from openpyxl import load_workbook

    wb = load_workbook(xlsx)
    headers = [wb.active.cell(row=1, column=c).value for c in range(1, wb.active.max_column + 1)]
    for col in ("tier", "recommendation", "pre_score", "work_mode", "missing_keywords", "filter_reason"):
        assert col in headers
    wb.close()


def test_latex_resume_macros_and_bilingual_cv_loading(tmp_path: Path):
    en_tex = r"""
    \documentclass{article}
    \begin{document}
    \begin{minipage}[c]{0.76\textwidth}
      \href{mailto:me@example.com}{me@example.com}
      \includegraphics[width=2.5cm]{photo.jpeg}
    \end{minipage}
    \color{blue}
    \resumeSubheading{Forvia Faurecia}{France}{Product Excellence Leader}{09/2026 -- Present}
    \resumeItemNoTitle{Led Azure-to-Palantir migration and R\&D alignment.}
    \resumeSubItem{Tech}{Python, C\#, SQL, Palantir, SAP.}
    \end{document}
    """
    fr_tex = r"""
    \documentclass{article}
    \begin{document}
    \resumeSubheading{Forvia Faurecia}{France}{Chef de Projet Excellence Produit}{09/2026 -- Présent}
    \resumeItemSingle{Pilotage de la transformation digitale, exigences fonctionnelles et gouvernance des données.}
    \resumeSubItem{Outils}{Jira, Power BI, SAP, Palantir, Azure.}
    \end{document}
    """
    en_path = tmp_path / "cv_en.tex"
    fr_path = tmp_path / "cv_fr.tex"
    en_path.write_text(en_tex, encoding="utf-8")
    fr_path.write_text(fr_tex, encoding="utf-8")

    en_txt = load_cv_text(en_path)
    assert "includegraphics" not in en_txt
    assert "0.76" not in en_txt
    assert "photo.jpeg" not in en_txt
    assert "me@example.com" in en_txt
    assert "R&D" in en_txt
    assert "C#" in en_txt
    assert "Forvia Faurecia | France" in en_txt

    yaml_path = tmp_path / "cv_profile.yaml"
    save_profile(_default_profile(), yaml_path)
    prof = load_profile(yaml_path, cv_path=en_path, cv_paths={"en": en_path, "fr": fr_path})
    assert "Product Excellence Leader" in prof.cv_for_language("en")
    assert "exigences fonctionnelles" in prof.cv_for_language("fr")

    cfg = SearchConfig(keywords=["Product Manager", "Chef de projet"])
    scfg = load_scoring_config("config/scoring.yaml")
    j_fr = make_job(
        url="https://example.com/fr",
        title="Chef de projet transformation digitale",
        language="fr",
        description=_long_desc("Pilotage des exigences fonctionnelles et gouvernance des données avec SAP et Palantir."),
    )
    j_en = make_job(
        url="https://example.com/en",
        title="Junior Product Manager",
        language="en",
        description=_long_desc("Lead Azure-to-Palantir migration, Python, SQL, and stakeholder alignment."),
    )
    res = prescore_batch([j_fr, j_en], prof, cfg, scfg)
    assert len(res) == 2
    assert all(r.pre_score >= 50 for r in res)
