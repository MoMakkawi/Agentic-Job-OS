"""Tests for shared filters.yaml engine, geography, metadata extractors, and matcher."""

from __future__ import annotations

from pathlib import Path

from conftest import make_job as _make_job
from layers.scraping.utils.extractor import (
    extract_easy_apply,
    extract_languages_and_levels,
    extract_years_required,
)
from layers.scraping.utils.geo import is_entry_level_title, is_in_france
from layers.application.letters import build_letter_prompt
from layers.scoring.heuristic import heuristic_score_job
from shared.models import SearchConfig
from layers.scraping.boards.ats_boards import parse_greenhouse_jobs
from layers.scraping.boards.jobteaser import filter_jobteaser_sitemap_entries
from layers.scraping.boards.welcometothejungle import filter_sitemap_entries


def test_heuristic_scoring_and_letter_prompt():
    config = SearchConfig(min_match_score=70)
    cv_text = (
        "MSc Industrial Engineering. Product Owner intern managing backlog, Agile Scrum, SQL, Python, "
        "user stories, stakeholder communication, Supply Chain forecasting project with Excel."
    )
    strong_job = _make_job(
        title="Junior Product Owner",
        contract_type="CDI",
        location="Paris, France",
        description=(
            "Junior Product Owner role in Paris (CDI). Manage backlog, write user stories, Agile Scrum, "
            "SQL analyses, stakeholder communication, Python bonus."
        ),
    )
    weak_job = _make_job(
        url="https://www.jobteaser.com/fr/job-offers/9999-chef",
        title="Senior Pastry Chef",
        company="Boulangerie X",
        contract_type="Stage",
        location="Bordeaux",
        description="Lead a team of 8 bakers with 10+ years of experience crafting croissants.",
    )
    strong_score, strong_reason = heuristic_score_job(strong_job, cv_text, config)
    weak_score, _ = heuristic_score_job(weak_job, cv_text, config)
    assert strong_score >= 70
    assert weak_score < 40
    assert strong_reason.startswith("[Heuristic]")

    sys_fr, user_fr = build_letter_prompt(strong_job, cv_text, "fr")
    assert "French" in sys_fr
    assert "Do NOT invent" in sys_fr
    assert "250 to 350 words" in user_fr
    assert "2 to 3 concrete achievements" in user_fr



def test_geo_is_in_france_strict():
    assert is_in_france("Paris")[0] is True
    assert is_in_france("Lyon")[0] is True
    assert is_in_france("Villeurbanne")[0] is True
    assert is_in_france("Sophia-Antipolis")[0] is True
    assert is_in_france("Nantes, France")[0] is True
    assert is_in_france("", extra_text="theodo-product-manager-cdi-paris")[0] is True

    # Foreign locations / German markers must be rejected
    assert is_in_france("Düsseldorf, Germany")[0] is False
    assert is_in_france("Munich, Germany")[0] is False
    assert is_in_france("Japan")[0] is False
    assert is_in_france("London")[0] is False
    assert is_in_france("Bruxelles")[0] is False
    assert is_in_france("Geneve")[0] is False
    assert is_in_france("Montreal")[0] is False
    assert is_in_france("", extra_text="cma-cgm-vie-equipment-project-engineer-algeciras")[0] is False
    assert is_in_france("Paris", extra_text="product-manager-m-w-d")[0] is False
    # Missing location with no France evidence must be rejected
    assert is_in_france("", extra_text="product-manager-saas")[0] is False



def test_geo_is_entry_level_title():
    assert is_entry_level_title("Junior Product Manager") is True
    assert is_entry_level_title("Product Owner") is True
    assert is_entry_level_title("Associate Project Manager") is True
    assert is_entry_level_title("Chargé de projet Digital Transformation") is True

    assert is_entry_level_title("Senior Product Manager") is False
    assert is_entry_level_title("Director AI Transformation") is False
    assert is_entry_level_title("Product Manager Confirmé (H/F)") is False
    assert is_entry_level_title("Lead Product Owner") is False
    assert is_entry_level_title("Chef de projet 5+ ans") is False



def test_extract_easy_apply():
    jt_ext = '<a href="/fr/job-offers/123/apply_to_extern_url">Postuler</a>'
    assert extract_easy_apply(html=jt_ext, source="jobteaser") == "No"

    wttj_ext = '<a data-testid="job_header-button-apply" href="https://acme.myworkdayjobs.com/en-US/jobs/123">Apply on company website</a>'
    assert extract_easy_apply(html=wttj_ext, source="welcometothejungle") == "No"

    native_btn = '<button data-testid="job_header-button-apply">Postuler</button>'
    assert extract_easy_apply(html=native_btn, source="welcometothejungle") == "Yes"

    easy_txt = "Candidature simplifiée en 1 clic disponible sur la plateforme."
    assert extract_easy_apply(description=easy_txt) == "Yes"

    assert extract_easy_apply(description="Just a plain description with no apply details.") == ""



def test_extract_years_required():
    assert extract_years_required("Nous recherchons un profil avec 0 à 2 ans d'expérience en produit.") == "0-2 years"
    assert extract_years_required("At least 3 years of experience in project management.") == "3+ years"
    assert extract_years_required("Jeune diplômé / première expérience en transformation digitale.") == "0-1 year (Entry-level)"
    assert extract_years_required("Description", jsonld={"experienceRequirements": {"monthsOfExperience": 24}}) == "2 years"
    assert extract_years_required("Description", jsonld={"experienceRequirements": {"monthsOfExperience": 0}}) == "0 years (Entry-level)"
    assert extract_years_required("A role involving roadmap management, SQL analyses, and stakeholder alignment.") == "Not specified"
    assert extract_years_required("") == ""
    # Company longevity / history must NOT trigger experience years false positives
    assert (
        extract_years_required(
            "Depuis plus de 20 ans, Abylsen s'impose comme un acteur majeur du conseil en ingénierie."
        )
        == "Not specified"
    )
    assert (
        extract_years_required(
            "For more than 15 years, Acme has built enterprise software for global clients."
        )
        == "Not specified"
    )
    # Genuine experience requirements must still be extracted even after company history
    assert (
        extract_years_required(
            "Depuis plus de 20 ans, Notre groupe innove. Vous justifiez d'au moins 5 ans d'expérience en gestion de projet."
        )
        == "5+ years"
    )
    assert (
        extract_years_required(
            "Plus de 5 ans d'expérience en gestion de projet sont requis pour ce poste."
        )
        == "5+ years"
    )


def test_keyword_matching_plurals_and_inclusive_french():
    from layers.cleaning.filters import JobFilters
    from layers.scraping.utils.geo import keyword_matches_text

    filters = JobFilters(
        keywords=[
            "Chef de projet",
            "Chargé de projet",
            "Chargé de mission",
            "Produit",
            "Consultant Digital",
        ]
    )
    cases = [
        ("Chef de projet", "apave-chef-de-projets-qualification-essais-h-f"),
        ("Chef de projet", "cheffe-de-projet-digital-paris"),
        ("Chargé de projet", "chargee-de-projets-immobiliers-h-f"),
        ("Chargé de mission", "charge-e-de-missions-rh-h-f"),
        ("Produit", "galec-category-manager-charge-e-de-produits"),
        ("Consultant Digital", "consultant-e-strategie-digitale-paris"),
    ]
    for kw, text in cases:
        assert keyword_matches_text(kw, text) is True, f"keyword_matches_text({kw!r}, {text!r})"
        assert filters.matches_keywords(text) is True, f"filters.matches_keywords({text!r})"



def test_extract_languages_and_levels():
    desc = "Français courant (C1) et anglais professionnel (B2 / TOEIC 850) exigés. L'allemand est un plus."
    req_langs, lang_levels = extract_languages_and_levels(desc)
    assert req_langs == "French, English, German"
    assert "French (C1 / Fluent)" in lang_levels
    assert "English (B2 / TOEIC 850 / Professional)" in lang_levels
    assert "German (Unspecified)" in lang_levels

    # "France" must not trigger a false positive for "French"
    no_lang_desc = "Poste basé à Paris, France, au sein d'une équipe internationale."
    assert extract_languages_and_levels(no_lang_desc) == ("", "")



def test_load_config_loads_shared_filters_yaml_and_cli_override(tmp_path):
    import yaml
    from shared.models import load_config

    filters_a = tmp_path / "filters_a.yaml"
    filters_a.write_text(
        yaml.safe_dump(
            {
                "keywords": ["Product Manager", "PMO"],
                "contract_types": ["CDI"],
                "france_only": True,
                "required_locations": ["Paris"],
                "entry_level_only": True,
                "max_years_required": 3,
                "exclude_companies": ["BlockedCo"],
                "exclude_description_terms": ["clearance required"],
                "languages_accepted": ["fr"],
                "max_age_days": 14,
                "easy_apply_only": True,
            }
        ),
        encoding="utf-8",
    )
    filters_b = tmp_path / "filters_b.yaml"
    filters_b.write_text(
        yaml.safe_dump(
            {
                "keywords": ["AI Transformation"],
                "contract_types": ["CDI", "CDD"],
                "max_years_required": None,
                "easy_apply_only": False,
            }
        ),
        encoding="utf-8",
    )
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(
        yaml.safe_dump(
            {
                "sources": ["hellowork", "jobteaser"],
                "filters_path": "filters_a.yaml",
            }
        ),
        encoding="utf-8",
    )

    cfg_a = load_config(cfg_path)
    assert cfg_a.keywords == ["Product Manager", "PMO"]
    assert cfg_a.contract_types == ["CDI"]
    assert cfg_a.required_locations == ["Paris"]
    assert cfg_a.max_years_required == 3
    assert cfg_a.exclude_companies == ["BlockedCo"]
    assert cfg_a.exclude_description_terms == ["clearance required"]
    assert cfg_a.languages_accepted == ["fr"]
    assert cfg_a.max_age_days == 14
    assert cfg_a.easy_apply_only is True

    cfg_b = load_config(cfg_path, filters_path_override=filters_b)
    assert cfg_b.keywords == ["AI Transformation"]
    assert cfg_b.contract_types == ["CDI", "CDD"]
    assert cfg_b.max_years_required is None
    assert cfg_b.easy_apply_only is False

    # Verify the actual repository config.yaml + filters.yaml pair loads cleanly
    repo_cfg = load_config(Path(__file__).resolve().parent.parent / "config" / "app.yaml")
    assert Path(repo_cfg.filters_path).name == "filters.yaml"
    assert len(repo_cfg.keywords) > 0
    assert len(repo_cfg.contract_types) > 0
    assert isinstance(repo_cfg.france_only, bool)
    assert isinstance(repo_cfg.entry_level_only, bool)
    assert repo_cfg.max_years_required is None or repo_cfg.max_years_required >= 0



def test_shared_filters_apply_consistently_across_all_scrapers():
    from datetime import datetime, timezone
    from layers.cleaning.filters import filter_detailed_offer, filters_from_config

    cfg = SearchConfig(
        keywords=["Product Manager"],
        contract_types=["CDI"],
        france_only=True,
        required_locations=["Paris"],
        entry_level_only=True,
        max_years_required=3,
        exclude_companies=["BlockedCorp"],
        exclude_description_terms=["ph.d required"],
        languages_accepted=["en", "fr"],
        max_age_days=30,
        easy_apply_only=True,
    )
    filters = filters_from_config(cfg)
    now = datetime(2026, 12, 22, tzinfo=timezone.utc)

    # ATS (Greenhouse): keeps valid offer, drops wrong city, blocked company, 5+ yrs, excluded desc phrase
    gh_payload = {
        "jobs": [
            {
                "id": 1,
                "title": "Junior Product Manager",
                "location": {"name": "Paris, France"},
                "absolute_url": "https://boards.greenhouse.io/goodco/jobs/1",
                "updated_at": "2026-12-20T10:00:00Z",
                "content": "<p>Great role in Paris with 1-2 years experience. English and French.</p>",
            },
            {
                "id": 2,
                "title": "Junior Product Manager",
                "location": {"name": "Lyon, France"},
                "absolute_url": "https://boards.greenhouse.io/goodco/jobs/2",
                "updated_at": "2026-12-20T10:00:00Z",
                "content": "<p>Lyon role fails required_locations=[Paris].</p>",
            },
            {
                "id": 3,
                "title": "Product Manager",
                "location": {"name": "Paris, France"},
                "absolute_url": "https://boards.greenhouse.io/goodco/jobs/3",
                "updated_at": "2026-12-20T10:00:00Z",
                "content": "<p>Requires 5+ years of product experience.</p>",
            },
            {
                "id": 4,
                "title": "Product Manager",
                "location": {"name": "Paris, France"},
                "absolute_url": "https://boards.greenhouse.io/goodco/jobs/4",
                "updated_at": "2026-12-20T10:00:00Z",
                "content": "<p>Ph.D required for this research PM role.</p>",
            },
        ]
    }
    assert len(parse_greenhouse_jobs(gh_payload, "GoodCo", cfg)) == 1
    assert len(parse_greenhouse_jobs(gh_payload, "BlockedCorp", cfg)) == 0

    # JobTeaser sitemap: respects required_locations=[Paris]
    jt_entries = [
        ("https://www.jobteaser.com/fr/job-offers/11111111-1111-1111-1111-111111111111-acme-product-manager-cdi-paris", "2026-12-20T10:00:00+01:00"),
        ("https://www.jobteaser.com/fr/job-offers/22222222-2222-2222-2222-222222222222-acme-product-manager-cdi-lyon", "2026-12-20T10:00:00+01:00"),
    ]
    jt_offers = filter_jobteaser_sitemap_entries(jt_entries, cfg)
    assert [o.location for o in jt_offers] == ["Paris"]

    # WTTJ sitemap: respects required_locations=[Paris] and exclude_companies=[BlockedCorp]
    wttj_entries = [
        ("https://www.welcometothejungle.com/fr/companies/good-co/jobs/product-manager-cdi_paris_ABC123", "2026-12-20T10:00:00Z"),
        ("https://www.welcometothejungle.com/fr/companies/blockedcorp/jobs/product-manager-cdi_paris_DEF456", "2026-12-20T10:00:00Z"),
        ("https://www.welcometothejungle.com/fr/companies/good-co/jobs/product-manager-cdi_lyon_GHI789", "2026-12-20T10:00:00Z"),
    ]
    wttj_offers = filter_sitemap_entries(wttj_entries, cfg)
    assert len(wttj_offers) == 1
    assert wttj_offers[0].location == "Paris"

    # Detail filter (used by HelloWork & JobTeaser): enforces easy_apply_only and max_age_days
    assert filter_detailed_offer(
        title="Product Manager",
        location="Paris",
        address_country="France",
        contract_type="CDI",
        company="GoodCo",
        posted_date="2026-12-20",
        description="Good role with 1-2 years experience.",
        language="en",
        easy_apply="Yes",
        years_required="1-2 years",
        filters=filters,
        now=now,
    ).keep is True
    assert filter_detailed_offer(
        title="Product Manager",
        location="Paris",
        address_country="France",
        contract_type="CDI",
        company="GoodCo",
        posted_date="2026-12-20",
        description="Good role with 1-2 years experience.",
        language="en",
        easy_apply="No",
        years_required="1-2 years",
        filters=filters,
        now=now,
    ).keep is False
    assert filter_detailed_offer(
        title="Product Manager",
        location="Paris",
        address_country="France",
        contract_type="CDI",
        company="GoodCo",
        posted_date="2026-10-01",
        description="Too old role.",
        language="en",
        easy_apply="Yes",
        years_required="1-2 years",
        filters=filters,
        now=now,
    ).keep is False

