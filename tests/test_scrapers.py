"""Tests for ScraplingHttpClient and HelloWork, JobTeaser, WTTJ, and ATS scrapers."""

from __future__ import annotations

from conftest import make_job as _make_job
from layers.scraping.utils.dedup import canonicalize_url, check_duplicate
from layers.scraping.utils.geo import is_in_france
from shared.models import JobOffer, SearchConfig
from layers.scraping.boards.ats_boards import (
    extract_smartrecruiters_description,
    parse_ashby_jobs,
    parse_greenhouse_jobs,
    parse_lever_jobs,
    parse_smartrecruiters_list,
)
from layers.scraping.boards.hellowork import (
    HelloWorkScraper,
    build_search_url,
    extract_hellowork_job_id,
    parse_detail_page,
    parse_relative_fr_date,
    parse_search_page,
)
from layers.scraping.boards.jobteaser import (
    _preserve_city_over_region,
    filter_jobteaser_sitemap_entries,
    parse_jobteaser_sitemap_url,
)
from layers.scraping.boards.welcometothejungle import filter_sitemap_entries, parse_wttj_url


def test_canonicalize_url_wttj():
    dirty = "http://www.welcometothejungle.com/fr/companies/ask-mona/jobs/product-manager-f-h_paris?ref=search&utm_source=digest#apply"
    assert (
        canonicalize_url(dirty)
        == "https://www.welcometothejungle.com/fr/companies/ask-mona/jobs/product-manager-f-h_paris"
    )



def test_parse_wttj_url_extracts_metadata():
    p1 = parse_wttj_url(
        "https://www.welcometothejungle.com/fr/companies/ask-mona/jobs/product-manager-f-h_paris",
        lastmod="2026-12-18T16:48:32+00:00",
    )
    assert p1 is not None
    assert p1["language"] == "fr"
    assert p1["company"] == "Ask Mona"
    assert p1["title"] == "Product Manager (F/H)"
    assert p1["location"] == "Paris"
    assert p1["posted_date"] == "2026-12-18"
    assert p1["job_id"].startswith("wttj-ask-mona-")

    p2 = parse_wttj_url(
        "https://www.welcometothejungle.com/fr/companies/swagelok-lyon/jobs/cdi-responsable-supply-chain-f-h_genas",
        lastmod="2026-11-24T15:50:59+00:00",
    )
    assert p2 is not None
    assert p2["contract_type"] == "CDI"
    assert p2["location"] == "Genas"

    p3 = parse_wttj_url(
        "https://www.welcometothejungle.com/fr/companies/neocity/jobs/product-manager_paris_NEOCI_6pYGOyV",
        lastmod="2026-11-27T18:10:34+00:00",
    )
    assert p3 is not None
    assert p3["job_id"] == "NEOCI_6pYGOyV"
    assert p3["location"] == "Paris"



def test_wttj_filter_sitemap_entries():
    config = SearchConfig(
        keywords=["Product Manager", "AI Transformation", "Supply Chain"],
        contract_types=["CDI", "CDD"],
        locations=["France", "Remote", "Paris", "Lyon"],
        languages_accepted=["en", "fr"],
    )
    entries = [
        # Direct Paris match, newer -> should rank #1
        ("https://www.welcometothejungle.com/fr/companies/ask-mona/jobs/product-manager-f-h_paris", "2026-12-18T10:00:00+00:00"),
        # Stage should be excluded when only CDI/CDD accepted
        ("https://www.welcometothejungle.com/fr/companies/natixis/jobs/stage-product-manager-f-h_paris", "2026-12-19T10:00:00+00:00"),
        # Foreign city should be excluded
        ("https://www.welcometothejungle.com/en/companies/acme/jobs/product-manager_new-york", "2026-12-19T12:00:00+00:00"),
        # France match (other FR city), older -> should rank after direct Paris match
        ("https://www.welcometothejungle.com/fr/companies/betclic/jobs/product-manager_bordeaux", "2026-12-15T10:00:00+00:00"),
        # Paris suburb match + multi-word AI Transformation keyword
        ("https://www.welcometothejungle.com/fr/companies/bnp/jobs/ai-transformation-lead_nanterre", "2026-12-16T10:00:00+00:00"),
        # Unrelated role
        ("https://www.welcometothejungle.com/fr/companies/cafe/jobs/senior-barista_paris", "2026-12-19T10:00:00+00:00"),
    ]
    offers = filter_sitemap_entries(entries, config)
    urls = [o.url for o in offers]
    assert len(offers) == 3
    assert "ask-mona" in urls[0]
    assert "bnp" in urls[1]
    assert "betclic" in urls[2]
    assert all(o.source == "welcometothejungle" for o in offers)



def test_jobteaser_sitemap_parsing_and_filtering():
    config = SearchConfig(
        keywords=["Product Manager", "Product Owner", "Operations", "Project Manager", "Digital Transformation", "AI Transformation"],
        contract_types=["CDI", "CDD"],
        france_only=True,
        entry_level_only=True,
        exclude_title_terms=["senior", "lead", "director", "confirme"],
    )
    parsed = parse_jobteaser_sitemap_url(
        "https://www.jobteaser.com/fr/job-offers/1c62f5a1-d217-4bc2-81f2-80a3f31eb980-theodo-product-manager-cdi-paris-theodo",
        lastmod="2026-11-18T10:21:56+01:00",
    )
    assert parsed is not None
    assert parsed["job_id"] == "1c62f5a1-d217-4bc2-81f2-80a3f31eb980"
    assert parsed["location"] == "Paris"
    assert parsed["contract_type"] == "CDI"
    assert parsed["posted_date"] == "2026-11-18"

    raw = [
        # Keep: France + CDI + entry-level
        ("https://www.jobteaser.com/fr/job-offers/1c62f5a1-d217-4bc2-81f2-80a3f31eb980-theodo-product-manager-cdi-paris-theodo", "2026-11-18T10:21:56+01:00"),
        # Drop: Stage
        ("https://www.jobteaser.com/fr/job-offers/b51d820b-5a14-4264-b58a-e9236e891aaf-ey-consultant-e-stagiaire-en-supply-chain-operations-f-h-paris", "2026-12-18T20:49:37+01:00"),
        # Drop: Senior
        ("https://www.jobteaser.com/fr/job-offers/22222222-d217-4bc2-81f2-80a3f31eb980-acme-senior-product-manager-cdi-paris", "2026-12-19T10:00:00+01:00"),
        # Drop: Foreign (Munich)
        ("https://www.jobteaser.com/fr/job-offers/33333333-d217-4bc2-81f2-80a3f31eb980-siemens-product-manager-munich", "2026-12-19T10:00:00+01:00"),
        # Drop: Foreign /en/ (Berlin)
        ("https://www.jobteaser.com/en/job-offers/55555555-d217-4bc2-81f2-80a3f31eb980-uber-product-manager-berlin", "2026-12-19T10:00:00+01:00"),
        # Keep (deferred to Stage B JSON-LD): unlocated /en/ slug without foreign marker
        ("https://www.jobteaser.com/en/job-offers/44444444-d217-4bc2-81f2-80a3f31eb980-wordappeal-editorial-project-manager", "2026-12-05T02:18:18+01:00"),
    ]
    offers = filter_jobteaser_sitemap_entries(raw, config)
    assert len(offers) == 2
    assert offers[0].job_id == "1c62f5a1-d217-4bc2-81f2-80a3f31eb980"
    assert offers[0].location == "Paris"
    assert offers[1].job_id == "44444444-d217-4bc2-81f2-80a3f31eb980"
    assert offers[1].location == ""


def test_jobteaser_keeps_unlocated_fr_and_en_slugs_and_drops_foreign_markers():
    config = SearchConfig(
        keywords=["Digital Transformation", "Product Manager", "Project Manager"],
        contract_types=["CDI", "CDD"],
        france_only=True,
        entry_level_only=True,
        exclude_title_terms=["senior", "lead", "director", "confirme"],
    )
    raw = [
        # Keep (deferred to Stage B JSON-LD): /fr/ slug with no city and no foreign marker
        ("https://www.jobteaser.com/fr/job-offers/49720f03-35ea-4383-aa7b-b9931511c9e5-ey-consultant-debutant-digital-transformation-f-h", "2026-12-20T10:00:00+01:00"),
        # Drop: /fr/ slug with explicit foreign city (Bruxelles)
        ("https://www.jobteaser.com/fr/job-offers/55555555-35ea-4383-aa7b-b9931511c9e5-acme-product-manager-bruxelles", "2026-12-20T10:00:00+01:00"),
        # Keep (deferred to Stage B JSON-LD): /en/ slug with no city and no foreign marker (sorted after /fr/)
        ("https://www.jobteaser.com/en/job-offers/44444444-d217-4bc2-81f2-80a3f31eb980-wordappeal-editorial-project-manager", "2026-12-21T02:18:18+01:00"),
        # Drop: /en/ slug with foreign marker (m-w-d)
        ("https://www.jobteaser.com/en/job-offers/66666666-d217-4bc2-81f2-80a3f31eb980-bosch-product-manager-m-w-d", "2026-12-21T02:18:18+01:00"),
        # Drop: /en/ slug with foreign city (London)
        ("https://www.jobteaser.com/en/job-offers/77777777-d217-4bc2-81f2-80a3f31eb980-acme-product-manager-london", "2026-12-21T02:18:18+01:00"),
        # Drop: /en/ slug with hyphenated v-i-e contract
        ("https://www.jobteaser.com/en/job-offers/88888888-d217-4bc2-81f2-80a3f31eb980-socgen-v-i-e-project-manager", "2026-12-21T02:18:18+01:00"),
    ]
    offers = filter_jobteaser_sitemap_entries(raw, config)
    assert [o.job_id for o in offers] == [
        "49720f03-35ea-4383-aa7b-b9931511c9e5",
        "44444444-d217-4bc2-81f2-80a3f31eb980",
    ]
    assert all(o.location == "" for o in offers)


def test_jobteaser_en_contract_badges_and_dept_slug_bug():
    from layers.scraping.boards.jobteaser import parse_jobteaser_detail_page

    # Full-time position badge in English -> CDI
    html_ft = """
    <html><head><script type="application/ld+json">{
      "@type":"JobPosting","title":"Editorial project manager",
      "hiringOrganization":{"name":"WordAppeal"},
      "jobLocation":{"address":{"addressCountry":"France","addressLocality":"Paris"}},
      "employmentType":"FULL_TIME",
      "description":"<p>Editorial project manager role in Paris.</p>"
    }</script></head><body>
      <span data-testid="jobad-DetailView__CandidacyDetails__contract">Full time position</span>
    </body></html>
    """
    p_ft = parse_jobteaser_detail_page(
        html_ft,
        "https://www.jobteaser.com/en/job-offers/4eab31c3-ec7b-4052-b104-f3269cbd60e5-wordappeal-editorial-project-manager",
    )
    assert p_ft["contract_type"] == "CDI"

    # Fixed-term contract badge -> CDD
    html_cdd = html_ft.replace("Full time position", "Fixed-term contract")
    p_cdd = parse_jobteaser_detail_page(
        html_cdd,
        "https://www.jobteaser.com/en/job-offers/4eab31c3-ec7b-4052-b104-f3269cbd60e5-wordappeal-editorial-project-manager",
    )
    assert p_cdd["contract_type"] == "CDD"

    # Graduate Program badge -> Graduate Program (rejected when only CDI/CDD accepted)
    html_gp = html_ft.replace("Full time position", "Graduate Program")
    p_gp = parse_jobteaser_detail_page(
        html_gp,
        "https://www.jobteaser.com/fr/job-offers/1681644b-b09b-4030-8151-e142ea6921a9-ey-consultant-debutant",
    )
    assert p_gp["contract_type"] == "Graduate Program"

    # Full hyphenated slug ending in -35 must NOT treat the whole slug as location
    parsed_slug = parse_jobteaser_sitemap_url(
        "https://www.jobteaser.com/fr/job-offers/ad611831-27b9-42a8-9c2d-5c592f87c143-lactalis-chef-de-produit-marketing-junior-b2b-h-f-bourgbarre-35",
        lastmod="2026-12-25T10:00:00+01:00",
    )
    assert parsed_slug is not None
    assert parsed_slug["location"] == ""


def test_jobteaser_preserves_city_over_region():
    assert _preserve_city_over_region("Bordeaux, Nouvelle-Aquitaine", "Nouvelle-Aquitaine") == "Bordeaux"
    assert _preserve_city_over_region("Laval, Pays-de-la-Loire", "Pays-de-la-Loire") == "Laval"
    assert _preserve_city_over_region("Paris, Île-de-France", "Paris") == "Paris"
    assert _preserve_city_over_region("Rouen, Normandie", "France") == "Rouen"



def test_wttj_filter_strict_entry_level_and_france():
    config = SearchConfig(
        keywords=["Product Manager", "AI Transformation"],
        contract_types=["CDI", "CDD"],
        france_only=True,
        entry_level_only=True,
        exclude_title_terms=["senior", "lead", "director", "confirme", "architecte"],
    )
    entries = [
        ("https://www.welcometothejungle.com/fr/companies/ask-mona/jobs/product-manager-f-h_paris", "2026-12-18T10:00:00+00:00"),
        ("https://www.welcometothejungle.com/fr/companies/valiantys/jobs/director-ai-enabled-devops-transformation_paris", "2026-12-19T10:00:00+00:00"),
        ("https://www.welcometothejungle.com/fr/companies/hubvisory/jobs/product-manager-confirme-h-f_paris_HUBVI_Gw5XAo0", "2026-12-19T10:00:00+00:00"),
        ("https://www.welcometothejungle.com/fr/companies/unknown/jobs/product-manager", "2026-12-20T10:00:00+00:00"),
    ]
    offers = filter_sitemap_entries(entries, config)
    assert len(offers) == 1
    assert "ask-mona" in offers[0].url



def test_ats_parsers_all_four_providers():
    cfg = SearchConfig(
        keywords=["Product Manager", "Product Owner", "Operations", "Project Manager", "AI Transformation", "Digital Transformation"],
        contract_types=["CDI", "CDD"],
        france_only=True,
        entry_level_only=True,
        exclude_title_terms=["senior", "lead", "director", "head of"],
        languages_accepted=["en", "fr"],
    )

    gh_payload = {
        "jobs": [
            {
                "id": 101,
                "title": "Junior Product Manager",
                "location": {"name": "Paris, France"},
                "absolute_url": "https://boards.greenhouse.io/dataiku/jobs/101",
                "updated_at": "2026-12-19T12:00:00Z",
                "content": "&lt;p&gt;Join Dataiku in Paris. 1-2 years of experience required. Fluent English and French (C1).&lt;/p&gt;",
            },
            {
                "id": 102,
                "title": "Senior Product Manager",
                "location": {"name": "Paris, France"},
                "absolute_url": "https://boards.greenhouse.io/dataiku/jobs/102",
                "content": "5+ years",
            },
            {
                "id": 103,
                "title": "Product Manager",
                "location": {"name": "New York, USA"},
                "absolute_url": "https://boards.greenhouse.io/dataiku/jobs/103",
                "content": "US role",
            },
        ]
    }
    gh_offers = parse_greenhouse_jobs(gh_payload, "Dataiku", cfg)
    assert len(gh_offers) == 1
    assert gh_offers[0].source == "ats:greenhouse"
    assert gh_offers[0].easy_apply == "Yes"
    assert gh_offers[0].years_required == "1-2 years"
    assert "English" in gh_offers[0].required_languages

    ashby_payload = {
        "jobs": [
            {
                "id": "a1",
                "title": "Operations Specialist",
                "location": "London, UK",
                "secondaryLocations": [{"location": "Paris, France"}],
                "employmentType": "FullTime",
                "publishedAt": "2026-12-18T08:00:00Z",
                "jobUrl": "https://jobs.ashbyhq.com/alan/a1",
                "descriptionPlain": "Manage operations in Paris with 0 to 2 years of experience. Bilingual French and English.",
            }
        ]
    }
    ashby_offers = parse_ashby_jobs(ashby_payload, "Alan", cfg)
    assert len(ashby_offers) == 1
    assert ashby_offers[0].source == "ats:ashby"
    assert ashby_offers[0].location == "Paris"
    assert ashby_offers[0].contract_type == "CDI"
    assert ashby_offers[0].years_required == "0-2 years"

    lever_payload = [
        {
            "id": "lv1",
            "text": "Product Owner",
            "categories": {"location": "Paris", "commitment": "Full-time"},
            "country": "FR",
            "createdAt": 1766102400000,
            "hostedUrl": "https://jobs.lever.co/blablacar/lv1",
            "descriptionPlain": "Rejoignez BlaBlaCar à Paris. Profil jeune diplômé, français courant et anglais B2.",
            "lists": [{"text": "Missions", "content": "<li>Piloter le backlog</li>"}],
        }
    ]
    lever_offers = parse_lever_jobs(lever_payload, "BlaBlaCar", cfg)
    assert len(lever_offers) == 1
    assert lever_offers[0].source == "ats:lever"
    assert "Piloter le backlog" in lever_offers[0].description
    assert lever_offers[0].years_required == "0-1 year (Entry-level)"

    sr_list = {
        "content": [
            {
                "id": "sr1",
                "name": "Project Manager",
                "location": {"city": "Lyon", "country": "fr"},
                "typeOfEmployment": {"label": "Full-time"},
                "releasedDate": "2026-12-15T10:00:00Z",
            }
        ]
    }
    sr_seeds = parse_smartrecruiters_list(sr_list, "Sodexo", "Sodexo", cfg)
    assert len(sr_seeds) == 1
    assert sr_seeds[0]["location"] == "Lyon"
    sr_desc = extract_smartrecruiters_description(
        {"jobAd": {"sections": {"jobDescription": {"title": "Role", "text": "<p>Manage projects in Lyon.</p>"}}}}
    )
    assert "Manage projects in Lyon." in sr_desc



def test_hellowork_canonicalize_url_and_geo_department_suffixes():
    raw = "http://www.hellowork.com/fr-fr/emplois/86635479.html?utm_source=google&p=2#postuler"
    assert canonicalize_url(raw) == "https://www.hellowork.com/fr-fr/emplois/86635479.html"
    assert extract_hellowork_job_id(raw) == "hw-86635479"

    assert is_in_france("Morlaix - 29") == (True, "Morlaix")
    assert is_in_france("Saint-Estève - 66") == (True, "Saint-Estève")
    assert is_in_france("Ajaccio - 2A") == (True, "Ajaccio")
    assert is_in_france("Genève - Suisse")[0] is False
    assert is_in_france("Luxembourg")[0] is False



def test_hellowork_relative_date_and_build_search_url():
    from datetime import datetime, timezone

    now = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
    assert parse_relative_fr_date("aujourd'hui", now=now) == "2026-12-20"
    assert parse_relative_fr_date("hier", now=now) == "2026-12-19"
    assert parse_relative_fr_date("il y a 2 jours", now=now) == "2026-12-18"
    assert parse_relative_fr_date("il y a 3 semaines", now=now) == "2026-11-29"

    url = build_search_url(
        base_url="https://www.hellowork.com/fr-fr/emploi/recherche.html",
        keyword="Product Manager",
        contract_types=["CDI", "CDD"],
        entry_level_only=True,
        page=2,
    )
    assert "k=Product+Manager" in url
    assert "c=CDI" in url and "c=CDD" in url
    assert "e=deb" in url and "e=0-1y" in url and "e=2-3y" in url
    assert "p=2" in url



def test_hellowork_parse_search_page():
    html = """
    <ul>
      <li data-id-storage-target="item" data-id-storage-item-id="86615729">
        <a data-cy="offerTitle" href="/fr-fr/emplois/86615729.html?utm_source=test" title="Product Manager H/F - Le Télégramme">
          <h3><span>Product Manager H/F</span><span>Le Télégramme</span></h3>
        </a>
        <div data-cy="localisationCard">Morlaix - 29</div>
        <div data-cy="contractCard">CDI</div>
        <div class="typo-s">il y a 2 jours</div>
      </li>
    </ul>
    <nav>
      <button name="p" value="1">1</button>
      <button name="p" value="2">2</button>
      <button name="p" value="14">14</button>
    </nav>
    """
    seeds, last_page = parse_search_page(html)
    assert last_page == 14
    assert len(seeds) == 1
    s = seeds[0]
    assert s["job_id"] == "hw-86615729"
    assert s["url"] == "https://www.hellowork.com/fr-fr/emplois/86615729.html"
    assert s["title"] == "Product Manager H/F"
    assert s["company"] == "Le Télégramme"
    assert s["location"] == "Morlaix - 29"
    assert s["contract_type"] == "CDI"
    assert len(s["posted_date"]) == 10



def test_hellowork_parse_detail_page_direct_apply_and_external():
    html_direct = """<!doctype html>
    <html><head>
      <script type="application/ld+json">
      {
        "@context": "https://schema.org/",
        "@type": "JobPosting",
        "title": "Product Manager H/F",
        "datePosted": "2026-12-18T16:16:13Z",
        "directApply": true,
        "employmentType": "FULL_TIME",
        "hiringOrganization": {"@type": "Organization", "name": "Le Télégramme"},
        "jobLocation": {"@type": "Place", "address": {"addressCountry": "FR", "addressLocality": "Morlaix", "postalCode": "29600"}},
        "experienceRequirements": {"@type": "OccupationalExperienceRequirements", "monthsOfExperience": 12},
        "description": "<h2>Les missions</h2><p>Piloter la roadmap produit à Morlaix.</p>",
        "qualifications": "<ul><li>Français courant (C1) et anglais professionnel (B2).</li></ul>"
      }
      </script>
    </head><body>
      <ul><li>Morlaix - 29</li><li>CDD</li></ul>
      <ul><li>Exp. 1 à 3 ans</li><li>Bac +5</li></ul>
      <div id="postuler"><a href="#postuler">Postuler</a></div>
    </body></html>"""
    det_direct = parse_detail_page(html_direct, "https://www.hellowork.com/fr-fr/emplois/86615729.html")
    assert det_direct["easy_apply"] == "Yes"
    assert det_direct["contract_type"] == "CDD"
    assert det_direct["years_required"] == "1-3 years"
    assert "Piloter la roadmap produit" in det_direct["description"]
    assert "Profil recherché" in det_direct["description"]
    assert "French" in det_direct["required_languages"]
    assert "English" in det_direct["required_languages"]

    html_ext = html_direct.replace('"directApply": true', '"directApply": false').replace(
        "Exp. 1 à 3 ans", "Exp. 5 ans min."
    ).replace(
        '<a href="#postuler">Postuler</a>',
        'Finalisez votre candidature sur le site du recruteur',
    )
    det_ext = parse_detail_page(html_ext, "https://www.hellowork.com/fr-fr/emplois/86258423.html")
    assert det_ext["easy_apply"] == "No"
    assert det_ext["years_required"] == "5+ years"



def test_hellowork_scraper_filters_dedups_and_handles_403(monkeypatch):
    from layers.scraping.base import HumanInterventionRequiredError
    import layers.scraping.boards.hellowork as hw_mod

    search_html_p1 = """
    <ul>
      <li data-id-storage-target="item" data-id-storage-item-id="1">
        <a data-cy="offerTitle" href="/fr-fr/emplois/1.html" title="Junior Product Manager - GoodCo"><h3><span>Junior Product Manager</span><span>GoodCo</span></h3></a>
        <div data-cy="localisationCard">Paris - 75</div>
        <div data-cy="contractCard">CDI</div>
      </li>
      <li data-id-storage-target="item" data-id-storage-item-id="2">
        <a data-cy="offerTitle" href="/fr-fr/emplois/2.html" title="Senior Product Manager - SeniorCo"><h3><span>Senior Product Manager</span><span>SeniorCo</span></h3></a>
        <div data-cy="localisationCard">Paris - 75</div>
        <div data-cy="contractCard">CDI</div>
      </li>
      <li data-id-storage-target="item" data-id-storage-item-id="3">
        <a data-cy="offerTitle" href="/fr-fr/emplois/3.html" title="Product Manager - ForeignCo"><h3><span>Product Manager</span><span>ForeignCo</span></h3></a>
        <div data-cy="localisationCard">Luxembourg</div>
        <div data-cy="contractCard">CDI</div>
      </li>
      <li data-id-storage-target="item" data-id-storage-item-id="4">
        <a data-cy="offerTitle" href="/fr-fr/emplois/4.html" title="Product Manager - ExpSeniorCo"><h3><span>Product Manager</span><span>ExpSeniorCo</span></h3></a>
        <div data-cy="localisationCard">Lyon - 69</div>
        <div data-cy="contractCard">CDI</div>
      </li>
      <li data-id-storage-target="item" data-id-storage-item-id="5">
        <a data-cy="offerTitle" href="/fr-fr/emplois/5.html" title="Product Manager - BlockedCo"><h3><span>Product Manager</span><span>BlockedCo</span></h3></a>
        <div data-cy="localisationCard">Nantes - 44</div>
        <div data-cy="contractCard">CDI</div>
      </li>
    </ul>
    """
    det_good = """<html><head><script type="application/ld+json">{
      "@type":"JobPosting","title":"Junior Product Manager","directApply":true,
      "hiringOrganization":{"name":"GoodCo"},
      "jobLocation":{"address":{"addressCountry":"FR","addressLocality":"Paris","postalCode":"75001"}},
      "experienceRequirements":{"monthsOfExperience":12},
      "description":"<p>Rejoignez GoodCo à Paris pour piloter notre produit SaaS B2B.</p>"
    }</script></head><body><ul><li>Exp. 1 à 2 ans</li></ul></body></html>"""
    det_senior_pill = det_good.replace("Junior Product Manager", "Product Manager").replace(
        "GoodCo", "ExpSeniorCo"
    ).replace("Exp. 1 à 2 ans", "Exp. 5 ans min.")

    class _Resp:
        def __init__(self, status: int, html_content: str):
            self.status = status
            self.html_content = html_content
            self.body = html_content.encode("utf-8")

    responses = {
        "recherche.html": _Resp(200, search_html_p1),
        "/emplois/1.html": _Resp(200, det_good),
        "/emplois/4.html": _Resp(200, det_senior_pill),
        "/emplois/5.html": _Resp(403, "Forbidden"),
    }

    class _FakeSessionCM:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, **kwargs):
            for key, resp in responses.items():
                if key in url:
                    return resp
            return _Resp(404, "")

    monkeypatch.setattr(hw_mod, "FetcherSession", _FakeSessionCM)
    monkeypatch.setattr(HelloWorkScraper, "polite_delay", staticmethod(lambda *a, **kw: 0.0))

    cfg = SearchConfig(
        keywords=["Product Manager"],
        contract_types=["CDI", "CDD"],
        france_only=True,
        entry_level_only=True,
        exclude_title_terms=["senior"],
    )
    scraper = HelloWorkScraper(logger=lambda _: None)
    try:
        scraper.scrape(cfg, max_pages=1, max_jobs=0)
        raise AssertionError("Expected HumanInterventionRequiredError on HTTP 403")
    except HumanInterventionRequiredError as exc:
        assert "403" in exc.reason
        assert len(exc.partial_offers) == 1
        assert exc.partial_offers[0].company == "GoodCo"
        assert exc.partial_offers[0].easy_apply == "Yes"
        assert exc.partial_offers[0].years_required == "1-2 years"



def test_hellowork_cross_source_layer2_dedup():
    existing_wttj = JobOffer(
        job_id="wttj-acme-junior-pm_paris",
        source="welcometothejungle",
        title="Junior Product Manager",
        company="Acme",
        location="Paris",
        contract_type="CDI",
        posted_date="2026-12-19",
        url="https://www.welcometothejungle.com/fr/companies/acme/jobs/junior-pm_paris",
        description="",
        language="fr",
        fetched_at="2026-12-20T12:00:00+00:00",
        content_hash="",
    )
    hw_candidate = JobOffer(
        job_id="hw-99999",
        source="hellowork",
        title="Junior Product Manager",
        company="Acme",
        location="Paris - 75",
        contract_type="CDI",
        posted_date="2026-12-20",
        url="https://www.hellowork.com/fr-fr/emplois/99999.html",
        description="",
        language="fr",
        fetched_at="2026-12-20T12:05:00+00:00",
        content_hash="",
    )
    res = check_duplicate(hw_candidate, [existing_wttj])
    assert res.is_duplicate is True
    assert res.layer == "composite"



def test_hellowork_retries_on_remote_disconnected_with_fresh_session(monkeypatch):
    import layers.scraping.boards.hellowork as hw_mod

    search_p1 = """
    <ul>
      <li data-id-storage-target="item" data-id-storage-item-id="10">
        <a data-cy="offerTitle" href="/fr-fr/emplois/10.html" title="PMO Junior - Alpha"><h3><span>PMO Junior</span><span>Alpha</span></h3></a>
        <div data-cy="localisationCard">Paris - 75</div>
        <div data-cy="contractCard">CDI</div>
      </li>
    </ul>
    <button name="p" value="2">2</button>
    """
    search_p2 = """
    <ul>
      <li data-id-storage-target="item" data-id-storage-item-id="11">
        <a data-cy="offerTitle" href="/fr-fr/emplois/11.html" title="PMO Analyst - Beta"><h3><span>PMO Analyst</span><span>Beta</span></h3></a>
        <div data-cy="localisationCard">Lyon - 69</div>
        <div data-cy="contractCard">CDI</div>
      </li>
    </ul>
    <button name="p" value="2">2</button>
    """
    det_html = """<html><head><script type="application/ld+json">{
      "@type":"JobPosting","title":"PMO Junior","directApply":true,
      "hiringOrganization":{"name":"Alpha"},
      "jobLocation":{"address":{"addressCountry":"FR","addressLocality":"Paris","postalCode":"75001"}},
      "description":"<p>Mission PMO junior à Paris.</p>"
    }</script></head><body><ul><li>Exp. 0 à 1 an</li></ul></body></html>"""

    class _Resp:
        def __init__(self, status: int, html_content: str):
            self.status = status
            self.html_content = html_content
            self.body = html_content.encode("utf-8")

    sessions_created = []
    p2_attempts = {"count": 0}

    class _FakeSessionCM:
        def __init__(self, **kwargs):
            self.closed = False
            sessions_created.append(self)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.closed = True
            return False

        def get(self, url, **kwargs):
            if "p=2" in url:
                p2_attempts["count"] += 1
                if p2_attempts["count"] == 1:
                    raise ConnectionError("RemoteDisconnected")
                return _Resp(200, search_p2)
            if "recherche.html" in url:
                return _Resp(200, search_p1)
            return _Resp(200, det_html)

    monkeypatch.setattr(hw_mod, "FetcherSession", _FakeSessionCM)
    monkeypatch.setattr(HelloWorkScraper, "polite_delay", staticmethod(lambda *a, **kw: 0.0))

    from shared.models import ScraperSettings

    cfg = SearchConfig(
        keywords=["PMO"],
        contract_types=["CDI"],
        france_only=True,
        entry_level_only=True,
        scraper=ScraperSettings(concurrency=1),
    )
    offers = HelloWorkScraper(logger=lambda _: None).scrape(cfg, max_pages=2, max_jobs=0)
    assert len(offers) == 2
    assert p2_attempts["count"] == 2
    assert len(sessions_created) == 2
    assert sessions_created[0].closed is True



def test_hellowork_exhausted_search_retries_preserves_prior_seeds(monkeypatch):
    import layers.scraping.boards.hellowork as hw_mod

    search_p1 = """
    <ul>
      <li data-id-storage-target="item" data-id-storage-item-id="20">
        <a data-cy="offerTitle" href="/fr-fr/emplois/20.html" title="PMO - KeepCo"><h3><span>PMO</span><span>KeepCo</span></h3></a>
        <div data-cy="localisationCard">Paris - 75</div>
        <div data-cy="contractCard">CDI</div>
      </li>
    </ul>
    <button name="p" value="2">2</button>
    """
    det_html = """<html><head><script type="application/ld+json">{
      "@type":"JobPosting","title":"PMO","directApply":true,
      "hiringOrganization":{"name":"KeepCo"},
      "jobLocation":{"address":{"addressCountry":"FR","addressLocality":"Paris","postalCode":"75001"}},
      "description":"<p>Mission PMO à Paris.</p>"
    }</script></head><body><ul><li>Exp. 1 à 2 ans</li></ul></body></html>"""

    class _Resp:
        def __init__(self, status: int, html_content: str):
            self.status = status
            self.html_content = html_content
            self.body = html_content.encode("utf-8")

    class _FakeSessionCM:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, **kwargs):
            if "p=2" in url:
                raise ConnectionError("RemoteDisconnected")
            if "recherche.html" in url:
                return _Resp(200, search_p1)
            return _Resp(200, det_html)

    monkeypatch.setattr(hw_mod, "FetcherSession", _FakeSessionCM)
    monkeypatch.setattr(HelloWorkScraper, "polite_delay", staticmethod(lambda *a, **kw: 0.0))

    cfg = SearchConfig(
        keywords=["PMO"],
        contract_types=["CDI"],
        france_only=True,
        entry_level_only=True,
    )
    offers = HelloWorkScraper(logger=lambda _: None).scrape(cfg, max_pages=2, max_jobs=0)
    assert len(offers) == 1
    assert offers[0].company == "KeepCo"



def test_hellowork_incremental_skips_known_and_streams_new(monkeypatch):
    import layers.scraping.boards.hellowork as hw_mod

    search_html = """
    <ul>
      <li data-id-storage-target="item" data-id-storage-item-id="30">
        <a data-cy="offerTitle" href="/fr-fr/emplois/30.html" title="PMO - AlreadySaved"><h3><span>PMO</span><span>AlreadySaved</span></h3></a>
        <div data-cy="localisationCard">Paris - 75</div>
        <div data-cy="contractCard">CDI</div>
      </li>
      <li data-id-storage-target="item" data-id-storage-item-id="31">
        <a data-cy="offerTitle" href="/fr-fr/emplois/31.html" title="PMO - FreshCo"><h3><span>PMO</span><span>FreshCo</span></h3></a>
        <div data-cy="localisationCard">Lyon - 69</div>
        <div data-cy="contractCard">CDI</div>
      </li>
    </ul>
    """
    det_html = """<html><head><script type="application/ld+json">{
      "@type":"JobPosting","title":"PMO","directApply":true,
      "hiringOrganization":{"name":"FreshCo"},
      "jobLocation":{"address":{"addressCountry":"FR","addressLocality":"Lyon","postalCode":"69001"}},
      "description":"<p>Mission PMO chez FreshCo à Lyon.</p>"
    }</script></head><body><ul><li>Exp. 1 à 2 ans</li></ul></body></html>"""

    class _Resp:
        def __init__(self, status: int, html_content: str):
            self.status = status
            self.html_content = html_content
            self.body = html_content.encode("utf-8")

    fetched_urls = []

    class _FakeSessionCM:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, **kwargs):
            fetched_urls.append(url)
            if "recherche.html" in url:
                return _Resp(200, search_html)
            return _Resp(200, det_html)

    monkeypatch.setattr(hw_mod, "FetcherSession", _FakeSessionCM)
    monkeypatch.setattr(HelloWorkScraper, "polite_delay", staticmethod(lambda *a, **kw: 0.0))

    streamed = []
    scraper = HelloWorkScraper(logger=lambda _: None)
    scraper.configure_incremental(
        known_described_urls={"https://www.hellowork.com/fr-fr/emplois/30.html"},
        on_offer=streamed.append,
    )
    cfg = SearchConfig(
        keywords=["PMO"],
        contract_types=["CDI"],
        france_only=True,
        entry_level_only=True,
    )
    offers = scraper.scrape(cfg, max_pages=1, max_jobs=0)
    assert len(offers) == 1
    assert len(streamed) == 1
    assert streamed[0].company == "FreshCo"
    assert not any("/30.html" in u for u in fetched_urls)



def test_jobteaser_parse_detail_page_jsonld_and_metadata():
    from layers.scraping.boards.jobteaser import parse_jobteaser_detail_page

    url = "https://www.jobteaser.com/fr/job-offers/aaaaaaaa-1111-2222-3333-444444444444-deloitte-product-owner-cdi-paris"
    html = """
    <html>
      <head>
        <script type="application/ld+json">{
          "@context": "https://schema.org",
          "@type": "JobPosting",
          "title": "Junior Product Owner",
          "hiringOrganization": {"@type": "Organization", "name": "Deloitte France"},
          "jobLocation": {"address": {"addressCountry": "FR", "addressLocality": "Paris", "postalCode": "75008"}},
          "employmentType": "CDI",
          "datePosted": "2026-12-18T09:00:00+01:00",
          "directApply": true,
          "description": "<p>Join our team with 1-2 years of experience. Fluent English (C1) and professional French (B2) required.</p>",
          "qualifications": "<p>SQL, Agile backlog management.</p>"
        }</script>
      </head>
      <body><h1>Junior Product Owner</h1></body>
    </html>
    """
    parsed = parse_jobteaser_detail_page(html, url, seed={"job_id": "aaaaaaaa-1111-2222-3333-444444444444"})
    assert parsed["title"] == "Junior Product Owner"
    assert parsed["company"] == "Deloitte France"
    assert parsed["location"] == "Paris - 75"
    assert parsed["address_country"] == "FR"
    assert parsed["contract_type"] == "CDI"
    assert parsed["posted_date"] == "2026-12-18"
    assert parsed["easy_apply"] == "Yes"
    assert parsed["years_required"] == "1-2 years"
    assert "English" in parsed["required_languages"]
    assert "French" in parsed["required_languages"]
    assert "Agile backlog management" in parsed["description"]



def test_jobteaser_parse_detail_page_html_fallback():
    from layers.scraping.boards.jobteaser import parse_jobteaser_detail_page

    url = "https://www.jobteaser.com/fr/job-offers/bbbbbbbb-1111-2222-3333-444444444444-acme-chef-de-projet-paris"
    html = """
    <html>
      <body>
        <h1>Chef de projet Digital Junior (CDI)</h1>
        <span data-testid="job-header-company-name">Acme Digital</span>
        <time datetime="2026-12-10T12:00:00Z">10 Dec 2026</time>
        <div data-testid="jobad-DetailView__Description">
          <p>Première expérience souhaitée (0 à 2 ans d'expérience) pour piloter nos projets transformation digitale à Paris.</p>
          <p>Français courant et anglais professionnel (B2).</p>
        </div>
        <a href="/fr/job-offers/bbbbbbbb/apply_to_extern_url">Postuler sur le site</a>
      </body>
    </html>
    """
    parsed = parse_jobteaser_detail_page(html, url, seed={"location": "Paris"})
    assert parsed["title"] == "Chef de projet Digital Junior (CDI)"
    assert parsed["company"] == "Acme Digital"
    assert parsed["contract_type"] == "CDI"
    assert parsed["posted_date"] == "2026-12-10"
    assert parsed["location"] == "Paris"
    assert parsed["easy_apply"] == "No"
    assert parsed["years_required"] == "0-2 years"
    assert "transformation digitale" in parsed["description"]



def test_jobteaser_scraper_fetch_details_success_and_incremental(monkeypatch):
    import layers.scraping.boards.jobteaser as jt_mod
    from layers.scraping.boards.jobteaser import JobTeaserScraper

    sitemap_index = b"""<?xml version="1.0" encoding="UTF-8"?>
    <sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <sitemap><loc>https://assets-cf.jobteaser.com/sitemaps/job_ads_sitemap_1.xml.gz</loc></sitemap>
    </sitemapindex>"""
    sitemap_shard = b"""<?xml version="1.0" encoding="UTF-8"?>
    <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url>
        <loc>https://www.jobteaser.com/fr/job-offers/11111111-1111-1111-1111-111111111111-oldco-product-manager-cdi-paris</loc>
        <lastmod>2026-12-15T10:00:00+01:00</lastmod>
      </url>
      <url>
        <loc>https://www.jobteaser.com/fr/job-offers/22222222-2222-2222-2222-222222222222-newco-product-manager-cdi-lyon</loc>
        <lastmod>2026-12-18T10:00:00+01:00</lastmod>
      </url>
    </urlset>"""
    detail_html = """
    <html><head><script type="application/ld+json">{
      "@type": "JobPosting",
      "title": "Junior Product Manager",
      "hiringOrganization": {"name": "NewCo"},
      "jobLocation": {"address": {"addressCountry": "FR", "addressLocality": "Lyon", "postalCode": "69002"}},
      "employmentType": "CDI",
      "datePosted": "2026-12-18",
      "directApply": true,
      "description": "<p>Rejoignez NewCo à Lyon comme Product Manager junior (1 à 2 ans). Français et anglais courant.</p>"
    }</script></head><body></body></html>
    """

    class _Resp:
        def __init__(self, status: int, body: bytes):
            self.status = status
            self.body = body
            self.html_content = body.decode("utf-8", errors="replace")

    class _FakeFetcher:
        @staticmethod
        def get(url, **kwargs):
            if url.endswith("sitemap.xml"):
                return _Resp(200, sitemap_index)
            return _Resp(200, sitemap_shard)

    fetched_details = []

    class _FakeSessionCM:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, **kwargs):
            fetched_details.append(url)
            return _Resp(200, detail_html.encode("utf-8"))

    monkeypatch.setattr(jt_mod, "Fetcher", _FakeFetcher)
    monkeypatch.setattr(jt_mod, "FetcherSession", _FakeSessionCM)
    monkeypatch.setattr(JobTeaserScraper, "polite_delay", staticmethod(lambda *a, **kw: 0.0))

    streamed = []
    scraper = JobTeaserScraper(logger=lambda _: None)
    scraper.configure_incremental(
        known_described_urls={
            "https://www.jobteaser.com/fr/job-offers/11111111-1111-1111-1111-111111111111-oldco-product-manager-cdi-paris"
        },
        on_offer=streamed.append,
    )
    cfg = SearchConfig(
        keywords=["Product Manager"],
        contract_types=["CDI"],
        france_only=True,
        entry_level_only=True,
    )
    offers = scraper.scrape(cfg, max_pages=1, max_jobs=0)
    assert len(offers) == 1
    assert len(streamed) == 1
    assert offers[0].company == "NewCo"
    assert offers[0].location == "Lyon"
    assert offers[0].easy_apply == "Yes"
    assert len(offers[0].description) >= 40
    assert offers[0].content_hash != ""
    assert len(fetched_details) == 1
    assert "22222222" in fetched_details[0]



def test_jobteaser_scraper_stops_cleanly_on_turnstile_blocker(monkeypatch):
    import pytest
    import layers.scraping.boards.jobteaser as jt_mod
    from layers.scraping.base import HumanInterventionRequiredError
    from layers.scraping.boards.jobteaser import JobTeaserScraper

    sitemap_index = b"""<?xml version="1.0" encoding="UTF-8"?>
    <sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <sitemap><loc>https://assets-cf.jobteaser.com/sitemaps/job_ads_sitemap_1.xml.gz</loc></sitemap>
    </sitemapindex>"""
    sitemap_shard = b"""<?xml version="1.0" encoding="UTF-8"?>
    <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url>
        <loc>https://www.jobteaser.com/fr/job-offers/33333333-3333-3333-3333-333333333333-co1-product-manager-cdi-paris</loc>
        <lastmod>2026-12-19T10:00:00+01:00</lastmod>
      </url>
      <url>
        <loc>https://www.jobteaser.com/fr/job-offers/44444444-4444-4444-4444-444444444444-co2-product-manager-cdi-lyon</loc>
        <lastmod>2026-12-18T10:00:00+01:00</lastmod>
      </url>
    </urlset>"""
    ok_detail = """
    <html><head><script type="application/ld+json">{
      "@type": "JobPosting",
      "title": "Product Manager",
      "hiringOrganization": {"name": "Co1"},
      "jobLocation": {"address": {"addressCountry": "FR", "addressLocality": "Paris", "postalCode": "75001"}},
      "employmentType": "CDI",
      "description": "<p>Great junior Product Manager role in Paris with cross-functional team.</p>"
    }</script></head><body></body></html>
    """
    turnstile_html = "<html><head><title>Just a moment</title></head><body><div class='cf-turnstile'>Verify you are human</div></body></html>"

    class _Resp:
        def __init__(self, status: int, body: bytes):
            self.status = status
            self.body = body
            self.html_content = body.decode("utf-8", errors="replace")

    class _FakeFetcher:
        @staticmethod
        def get(url, **kwargs):
            if url.endswith("sitemap.xml"):
                return _Resp(200, sitemap_index)
            return _Resp(200, sitemap_shard)

    class _FakeSessionCM:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, **kwargs):
            if "33333333" in url:
                return _Resp(200, ok_detail.encode("utf-8"))
            return _Resp(403, turnstile_html.encode("utf-8"))

    monkeypatch.setattr(jt_mod, "Fetcher", _FakeFetcher)
    monkeypatch.setattr(jt_mod, "FetcherSession", _FakeSessionCM)
    monkeypatch.setattr(JobTeaserScraper, "polite_delay", staticmethod(lambda *a, **kw: 0.0))

    cfg = SearchConfig(
        keywords=["Product Manager"],
        contract_types=["CDI"],
        france_only=True,
        entry_level_only=True,
    )
    with pytest.raises(HumanInterventionRequiredError) as exc_info:
        JobTeaserScraper(logger=lambda _: None).scrape(cfg, max_pages=1, max_jobs=0)

    # Preserves both the already-enriched offer and the remaining sitemap entry.
    assert len(exc_info.value.partial_offers) == 2
    assert any(o.company == "Co1" and len(o.description) >= 40 for o in exc_info.value.partial_offers)
    assert any("44444444" in o.job_id for o in exc_info.value.partial_offers)



def test_jobteaser_france_full_country_name_and_contract_testid(monkeypatch):
    import layers.scraping.boards.jobteaser as jt_mod
    from layers.scraping.boards.jobteaser import JobTeaserScraper, parse_jobteaser_detail_page

    url = "https://www.jobteaser.com/fr/job-offers/66666666-6666-6666-6666-666666666666-theodo-product-manager-paris"
    html = """
    <html>
      <head>
        <script type="application/ld+json">{
          "@type": "JobPosting",
          "title": "Product Manager",
          "hiringOrganization": {"name": "Theodo"},
          "jobLocation": {"address": {"addressCountry": "France", "addressLocality": "Paris ", "addressRegion": "Paris"}},
          "employmentType": "FULL_TIME",
          "experienceRequirements": "no requirements",
          "datePosted": "2026-11-23",
          "directApply": false,
          "description": "<p>Rejoignez Theodo comme Product Manager à Paris avec 2+ ans d'expérience produit.</p>"
        }</script>
      </head>
      <body>
        <span data-testid="jobad-DetailView__CandidacyDetails__contract">CDI</span>
      </body>
    </html>
    """
    parsed = parse_jobteaser_detail_page(html, url)
    assert parsed["address_country"] == "FRANCE"
    assert parsed["location"] == "Paris"
    assert parsed["contract_type"] == "CDI"
    assert parsed["years_required"] == "2+ years"
    assert parsed["easy_apply"] == "No"

    sitemap_index = b"""<?xml version="1.0" encoding="UTF-8"?>
    <sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <sitemap><loc>https://assets-cf.jobteaser.com/sitemaps/job_ads_sitemap_1.xml.gz</loc></sitemap>
    </sitemapindex>"""
    sitemap_shard = b"""<?xml version="1.0" encoding="UTF-8"?>
    <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url>
        <loc>https://www.jobteaser.com/fr/job-offers/66666666-6666-6666-6666-666666666666-theodo-product-manager-paris</loc>
        <lastmod>2026-11-23T10:00:00+01:00</lastmod>
      </url>
    </urlset>"""

    class _Resp:
        def __init__(self, status: int, body: bytes):
            self.status = status
            self.body = body
            self.html_content = body.decode("utf-8", errors="replace")

    class _FakeFetcher:
        @staticmethod
        def get(u, **kwargs):
            if u.endswith("sitemap.xml"):
                return _Resp(200, sitemap_index)
            return _Resp(200, sitemap_shard)

    class _FakeSessionCM:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, u, **kwargs):
            return _Resp(200, html.encode("utf-8"))

    monkeypatch.setattr(jt_mod, "Fetcher", _FakeFetcher)
    monkeypatch.setattr(jt_mod, "FetcherSession", _FakeSessionCM)
    monkeypatch.setattr(JobTeaserScraper, "polite_delay", staticmethod(lambda *a, **kw: 0.0))

    cfg = SearchConfig(
        keywords=["Product Manager"],
        contract_types=["CDI"],
        france_only=True,
        entry_level_only=True,
    )
    offers = JobTeaserScraper(logger=lambda _: None).scrape(cfg, max_pages=1, max_jobs=3)
    assert len(offers) == 1
    assert offers[0].company == "Theodo"
    assert offers[0].location == "Paris"
    assert offers[0].contract_type == "CDI"
    assert offers[0].years_required == "2+ years"
    assert len(offers[0].description) >= 40



def test_scrapling_http_client_retries_and_raises_on_blocker():
    import pytest
    from layers.scraping.base import HumanInterventionRequiredError, ScraplingHttpClient

    class _Resp:
        def __init__(self, status: int, body: str):
            self.status = status
            self.html_content = body
            self.body = body.encode("utf-8")

    sessions = []
    calls = {"count": 0}

    class _FakeSessionCM:
        def __init__(self, **kwargs):
            self.closed = False
            sessions.append(self)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.closed = True
            return False

        def get(self, url):
            calls["count"] += 1
            if calls["count"] == 1:
                raise ConnectionError("transient disconnect")
            if "json" in url:
                raw_json = '{"job": {"name": "PM"}}'
                resp = _Resp(200, raw_json)
                resp.html_content = f"<html><body><p>{raw_json}</p></body></html>"
                return resp
            if "blocked" in url:
                return _Resp(403, "<html><body>cf-turnstile</body></html>")
            return _Resp(200, "<html><body>ok</body></html>")

    with ScraplingHttpClient(
        session_factory=_FakeSessionCM,
        headers={"User-Agent": "test"},
        timeout_sec=10.0,
        delay_fn=lambda *a: 0.0,
        log_fn=lambda _: None,
        source_label="test",
    ) as client:
        assert "ok" in client.get("https://example.com/ok")
        assert len(sessions) == 2
        assert sessions[0].closed is True
        assert client.get_json("https://example.com/json") == {"job": {"name": "PM"}}

        with pytest.raises(HumanInterventionRequiredError) as exc_info:
            client.get("https://example.com/blocked")
        assert "403" in exc_info.value.reason

    assert sessions[1].closed is True


def test_wttj_build_api_url_preserves_case():
    from layers.scraping.boards.welcometothejungle import build_wttj_api_url

    url = (
        "http://www.welcometothejungle.com/fr/companies/societe-generale/jobs/"
        "analyste-risques_la-defense_SG_R6XZlgd?utm_source=digest#apply"
    )
    assert (
        build_wttj_api_url(url)
        == "https://api.welcometothejungle.com/api/v1/organizations/societe-generale/jobs/analyste-risques_la-defense_SG_R6XZlgd"
    )
    assert build_wttj_api_url("https://example.com/not-wttj") is None


def test_wttj_parse_detail_payload_and_metadata():
    from layers.scraping.boards.welcometothejungle import (
        _extract_wttj_direct_apply,
        _format_wttj_experience_level,
        _normalize_wttj_contract_type,
        parse_wttj_detail_payload,
    )

    assert _normalize_wttj_contract_type("full_time") == "CDI"
    assert _normalize_wttj_contract_type("temporary") == "CDD"
    assert _normalize_wttj_contract_type("internship") == "Stage"
    assert _normalize_wttj_contract_type("part_time") == ""

    assert _format_wttj_experience_level("LESS_THAN_6_MONTHS") == "moins d'1 an"
    assert _format_wttj_experience_level("3_TO_4_YEARS") == "3-4 years"
    assert _format_wttj_experience_level("5_TO_7_YEARS") == "5-7 years"
    assert _format_wttj_experience_level("MORE_THAN_10_YEARS") == "10+ years"
    assert _format_wttj_experience_level("LESS_THAN_2_YEARS") == "0-2 years"

    assert _extract_wttj_direct_apply(None) is True
    assert _extract_wttj_direct_apply("") is True
    assert _extract_wttj_direct_apply("https://www.welcometothejungle.com/apply") is True
    assert _extract_wttj_direct_apply("https://careers.acme.com/jobs/123") is False

    url = "https://www.welcometothejungle.com/fr/companies/orano/jobs/ingenieur-pmo-junior_chatillon"
    payload = {
        "job": {
            "name": "Ingénieur PMO Junior F/H",
            "reference": "ORANO_X3bq1j8",
            "status": "published",
            "archived_at": None,
            "language": "fr",
            "contract_type": "full_time",
            "published_at": "2026-12-11T15:09:27Z",
            "experience_level": "LESS_THAN_6_MONTHS",
            "apply_url": None,
            "organization": {"name": "Orano"},
            "office": {"city": "London", "zip_code": "EC1A", "country_code": "GB"},
            "offices": [
                {"city": "London", "zip_code": "EC1A", "country_code": "GB"},
                {"city": "Châtillon", "zip_code": "92320", "country_code": "FR"},
            ],
            "description": "<p>Orano rel&egrave;ve un d&#39;innovation industrielle.</p>",
            "key_missions": ["<p>Piloter le planning</p>"],
            "profile": "<p>Français courant (C1) et anglais professionnel (B2).</p>",
            "recruitment_process": "<p>1 entretien RH et 1 entretien manager.</p>",
            "skills": [{"name": {"fr": "Gestion de projet", "en": "Project management"}}],
            "tools": [{"name": "Power BI"}],
            "company_description": "<p>SHOULD NOT BE APPENDED WHEN DESCRIPTION EXISTS</p>",
        }
    }
    parsed = parse_wttj_detail_payload(payload, url)
    assert parsed["is_active"] is True
    assert parsed["title"] == "Ingénieur PMO Junior F/H"
    assert parsed["company"] == "Orano"
    assert parsed["job_id"] == "ORANO_X3bq1j8"
    assert parsed["location"] == "Châtillon - 92"
    assert parsed["address_country"] == "FR"
    assert parsed["contract_type"] == "CDI"
    assert parsed["posted_date"] == "2026-12-11"
    assert parsed["easy_apply"] == "Yes"
    assert parsed["years_required"] == "0-1 year (Entry-level)"
    assert "French" in parsed["required_languages"]
    assert "English" in parsed["required_languages"]
    assert "Orano relève un d'innovation industrielle." in parsed["description"]
    assert "Missions principales" in parsed["description"]
    assert "Profil recherché" in parsed["description"]
    assert "Processus de recrutement" in parsed["description"]
    assert "Gestion de projet, Power BI" in parsed["description"]
    assert "SHOULD NOT BE APPENDED" not in parsed["description"]

    # External apply URL and archived status
    ext_payload = {
        "job": {
            "name": "Product Manager",
            "status": "archived",
            "archived_at": "2026-12-20T00:00:00Z",
            "contract_type": "temporary",
            "experience_level": "5_TO_7_YEARS",
            "apply_url": "https://jobs.smartrecruiters.com/Acme/123",
            "description": "<p>Role description here.</p>",
        }
    }
    ext = parse_wttj_detail_payload(ext_payload, url)
    assert ext["is_active"] is False
    assert ext["contract_type"] == "CDD"
    assert ext["easy_apply"] == "No"
    assert ext["years_required"] == "5-7 years"


def test_wttj_scraper_fetch_details_incremental_and_filtering(monkeypatch):
    import json
    import layers.scraping.boards.welcometothejungle as wttj_mod
    from layers.scraping.boards.welcometothejungle import WelcomeToTheJungleScraper

    sitemap_index = b"""<?xml version="1.0" encoding="UTF-8"?>
    <sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <sitemap><loc>https://www.welcometothejungle.com/sitemaps/job-listings-1.xml.gz</loc></sitemap>
    </sitemapindex>"""
    sitemap_shard = b"""<?xml version="1.0" encoding="UTF-8"?>
    <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url>
        <loc>https://www.welcometothejungle.com/fr/companies/saved-co/jobs/product-manager_paris_SAVED_Ab1</loc>
        <lastmod>2026-12-18T10:00:00Z</lastmod>
      </url>
      <url>
        <loc>https://www.welcometothejungle.com/fr/companies/good-co/jobs/product-manager_paris_GOOD_Cd2</loc>
        <lastmod>2026-12-19T10:00:00Z</lastmod>
      </url>
      <url>
        <loc>https://www.welcometothejungle.com/fr/companies/gone-co/jobs/product-manager_paris_GONE_Ef3</loc>
        <lastmod>2026-12-17T10:00:00Z</lastmod>
      </url>
      <url>
        <loc>https://www.welcometothejungle.com/fr/companies/intern-co/jobs/product-manager_lyon_INT_Gh4</loc>
        <lastmod>2026-12-16T10:00:00Z</lastmod>
      </url>
      <url>
        <loc>https://www.welcometothejungle.com/fr/companies/exp-co/jobs/product-manager_nantes_EXP_Ij5</loc>
        <lastmod>2026-12-15T10:00:00Z</lastmod>
      </url>
    </urlset>"""

    def _job_json(name, org, city, ct, exp, apply_url=None):
        return json.dumps(
            {
                "job": {
                    "name": name,
                    "status": "published",
                    "language": "fr",
                    "contract_type": ct,
                    "published_at": "2026-12-19T10:00:00Z",
                    "experience_level": exp,
                    "apply_url": apply_url,
                    "organization": {"name": org},
                    "office": {"city": city, "zip_code": "75001", "country_code": "FR"},
                    "description": "<p>Rejoignez notre équipe produit pour piloter la roadmap et collaborer avec la tech.</p>",
                    "profile": "<p>Français courant et anglais professionnel (B2).</p>",
                }
            }
        )

    api_responses = {
        "GOOD_Cd2": (200, _job_json("Junior Product Manager", "Good Co", "Paris", "full_time", "1_TO_2_YEARS")),
        "GONE_Ef3": (404, '{"error":"Not Found"}'),
        "INT_Gh4": (200, _job_json("Product Manager", "Intern Co", "Lyon", "internship", "LESS_THAN_6_MONTHS")),
        "EXP_Ij5": (200, _job_json("Product Manager", "Exp Co", "Nantes", "full_time", "5_TO_7_YEARS")),
    }

    class _Resp:
        def __init__(self, status: int, body: bytes):
            self.status = status
            self.body = body
            self.html_content = f"<html><body><p>{body.decode('utf-8', errors='replace')}</p></body></html>"

    class _FakeFetcher:
        @staticmethod
        def get(u, **kwargs):
            if u.endswith("index.xml.gz"):
                return _Resp(200, sitemap_index)
            return _Resp(200, sitemap_shard)

    requested_api_urls = []

    class _FakeSessionCM:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, u, **kwargs):
            requested_api_urls.append(u)
            for marker, (status, body) in api_responses.items():
                if marker in u:
                    return _Resp(status, body.encode("utf-8"))
            return _Resp(404, b'{"error":"Not Found"}')

    monkeypatch.setattr(wttj_mod, "Fetcher", _FakeFetcher)
    monkeypatch.setattr(wttj_mod, "FetcherSession", _FakeSessionCM)
    monkeypatch.setattr(WelcomeToTheJungleScraper, "polite_delay", staticmethod(lambda *a, **kw: 0.0))

    streamed = []
    scraper = WelcomeToTheJungleScraper(logger=lambda _: None)
    scraper.configure_incremental(
        known_described_urls={
            "https://www.welcometothejungle.com/fr/companies/saved-co/jobs/product-manager_paris_SAVED_Ab1"
        },
        on_offer=streamed.append,
    )
    cfg = SearchConfig(
        keywords=["Product Manager"],
        contract_types=["CDI", "CDD"],
        france_only=True,
        entry_level_only=True,
        max_years_required=3,
    )
    offers = scraper.scrape(cfg, max_pages=1, max_jobs=0)

    # Only Good Co survives; SAVED skipped incrementally, GONE skipped on 404, INT/EXP filtered.
    assert len(offers) == 1
    assert len(streamed) == 1
    assert offers[0].company == "Good Co"
    assert offers[0].contract_type == "CDI"
    assert offers[0].easy_apply == "Yes"
    assert offers[0].years_required == "1-2 years"
    assert len(offers[0].description) >= 40
    assert offers[0].content_hash != ""
    assert not any("SAVED_Ab1" in u for u in requested_api_urls)
    assert any("GOOD_Cd2" in u for u in requested_api_urls)


def test_wttj_scraper_stops_cleanly_on_blocker(monkeypatch):
    import json
    import pytest
    import layers.scraping.boards.welcometothejungle as wttj_mod
    from layers.scraping.base import HumanInterventionRequiredError
    from layers.scraping.boards.welcometothejungle import WelcomeToTheJungleScraper

    sitemap_index = b"""<?xml version="1.0" encoding="UTF-8"?>
    <sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <sitemap><loc>https://www.welcometothejungle.com/sitemaps/job-listings-1.xml.gz</loc></sitemap>
    </sitemapindex>"""
    sitemap_shard = b"""<?xml version="1.0" encoding="UTF-8"?>
    <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url>
        <loc>https://www.welcometothejungle.com/fr/companies/co1/jobs/product-manager_paris_CO1_Abc</loc>
        <lastmod>2026-12-19T10:00:00Z</lastmod>
      </url>
      <url>
        <loc>https://www.welcometothejungle.com/fr/companies/co2/jobs/product-manager_lyon_CO2_Def</loc>
        <lastmod>2026-12-18T10:00:00Z</lastmod>
      </url>
    </urlset>"""
    ok_payload = json.dumps(
        {
            "job": {
                "name": "Product Manager",
                "status": "published",
                "language": "fr",
                "contract_type": "full_time",
                "experience_level": "1_TO_2_YEARS",
                "organization": {"name": "Co1"},
                "office": {"city": "Paris", "zip_code": "75001", "country_code": "FR"},
                "description": "<p>Great junior Product Manager role in Paris with cross-functional team.</p>",
            }
        }
    ).encode("utf-8")

    class _Resp:
        def __init__(self, status: int, body: bytes):
            self.status = status
            self.body = body
            self.html_content = f"<html><body><p>{body.decode('utf-8', errors='replace')}</p></body></html>"

    class _FakeFetcher:
        @staticmethod
        def get(u, **kwargs):
            if u.endswith("index.xml.gz"):
                return _Resp(200, sitemap_index)
            return _Resp(200, sitemap_shard)

    class _FakeSessionCM:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, u, **kwargs):
            if "CO1_Abc" in u:
                return _Resp(200, ok_payload)
            return _Resp(429, b"Too Many Requests")

    monkeypatch.setattr(wttj_mod, "Fetcher", _FakeFetcher)
    monkeypatch.setattr(wttj_mod, "FetcherSession", _FakeSessionCM)
    monkeypatch.setattr(WelcomeToTheJungleScraper, "polite_delay", staticmethod(lambda *a, **kw: 0.0))

    cfg = SearchConfig(
        keywords=["Product Manager"],
        contract_types=["CDI"],
        france_only=True,
        entry_level_only=True,
    )
    with pytest.raises(HumanInterventionRequiredError) as exc_info:
        WelcomeToTheJungleScraper(logger=lambda _: None).scrape(cfg, max_pages=1, max_jobs=0)

    assert "429" in exc_info.value.reason
    assert len(exc_info.value.partial_offers) == 2
    assert any(o.company == "Co1" and len(o.description) >= 40 for o in exc_info.value.partial_offers)
    assert any("CO2_Def" in o.job_id for o in exc_info.value.partial_offers)


def test_load_sitemap_entries_parallel_preserves_order_and_stops_on_blocker():
    import threading
    import time
    from layers.scraping.base import HumanInterventionRequiredError, load_sitemap_entries

    index_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
    <sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <sitemap><loc>https://example.com/sitemaps/job_1.xml</loc></sitemap>
      <sitemap><loc>https://example.com/sitemaps/job_2.xml</loc></sitemap>
      <sitemap><loc>https://example.com/sitemaps/job_3.xml</loc></sitemap>
    </sitemapindex>"""

    def _shard_xml(n: int) -> bytes:
        return (
            f'<?xml version="1.0" encoding="UTF-8"?>'
            f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            f'<url><loc>https://example.com/jobs/{n}</loc><lastmod>2026-12-2{n}</lastmod></url>'
            f'</urlset>'
        ).encode("utf-8")

    class _Resp:
        def __init__(self, status: int, body: bytes):
            self.status = status
            self.body = body
            self.html_content = body.decode("utf-8", errors="replace")

    active_lock = threading.Lock()
    active = {"cur": 0, "max": 0}

    class _FakeFetcher:
        @staticmethod
        def get(u, **kwargs):
            if u.endswith("index.xml"):
                return _Resp(200, index_xml)
            with active_lock:
                active["cur"] += 1
                active["max"] = max(active["max"], active["cur"])
            try:
                time.sleep(0.05)
                n = int(u.rsplit("_", 1)[1].split(".")[0])
                return _Resp(200, _shard_xml(n))
            finally:
                with active_lock:
                    active["cur"] -= 1

    entries, err = load_sitemap_entries(
        "https://example.com/index.xml",
        fetcher=_FakeFetcher,
        shard_filter="job_",
        source_label="test",
        timeout_sec=10.0,
        concurrency=3,
        delay_fn=lambda *a: 0.0,
        log_fn=lambda _: None,
    )
    assert err is None
    assert [loc for loc, _ in entries] == [
        "https://example.com/jobs/1",
        "https://example.com/jobs/2",
        "https://example.com/jobs/3",
    ]
    assert active["max"] >= 2

    class _BlockedFetcher:
        @staticmethod
        def get(u, **kwargs):
            if u.endswith("index.xml"):
                return _Resp(200, index_xml)
            if "job_2.xml" in u:
                return _Resp(429, b"Too Many Requests")
            return _Resp(200, _shard_xml(1))

    entries2, err2 = load_sitemap_entries(
        "https://example.com/index.xml",
        fetcher=_BlockedFetcher,
        shard_filter="job_",
        source_label="test",
        timeout_sec=10.0,
        concurrency=2,
        delay_fn=lambda *a: 0.0,
        log_fn=lambda _: None,
    )
    assert isinstance(err2, HumanInterventionRequiredError)
    assert "429" in err2.reason
    assert len(entries2) >= 1


def test_run_parallel_detail_fetch_concurrency_limit_and_blocker_preservation():
    import threading
    import time
    import pytest
    from layers.scraping.base import HumanInterventionRequiredError, run_parallel_detail_fetch

    class _DummyClient:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    items = [f"item-{i}" for i in range(6)]
    active_lock = threading.Lock()
    active = {"cur": 0, "max": 0}
    emitted: list[str] = []

    def _process(client, idx, total, item):
        with active_lock:
            active["cur"] += 1
            active["max"] = max(active["max"], active["cur"])
        try:
            time.sleep(0.04)
            return _make_job(
                url=f"https://www.jobteaser.com/fr/job-offers/{item}",
                job_id=item,
                title=f"PM {item}",
            )
        finally:
            with active_lock:
                active["cur"] -= 1

    # Respects concurrency and jobs_limit
    offers = run_parallel_detail_fetch(
        items,
        concurrency=3,
        jobs_limit=4,
        client_factory=_DummyClient,
        process_item=_process,
        on_offer=lambda o: emitted.append(o.job_id),
        log_fn=lambda _: None,
        source_label="test",
    )
    assert active["max"] >= 2
    assert len(offers) == 4
    assert len(emitted) == 4

    # Preserves collected + unfetched items on HumanInterventionRequiredError
    def _process_with_block(client, idx, total, item):
        if item == "item-2":
            raise HumanInterventionRequiredError(reason="HTTP 429", url=item)
        time.sleep(0.02)
        return _make_job(
            url=f"https://www.jobteaser.com/fr/job-offers/{item}",
            job_id=item,
            title=f"PM {item}",
        )

    with pytest.raises(HumanInterventionRequiredError) as exc_info:
        run_parallel_detail_fetch(
            items,
            concurrency=2,
            jobs_limit=0,
            client_factory=_DummyClient,
            process_item=_process_with_block,
            preserve_unfetched_items=True,
            log_fn=lambda _: None,
            source_label="test",
        )
    preserved_ids = {o.job_id if hasattr(o, "job_id") else o for o in exc_info.value.partial_offers}
    assert preserved_ids == set(items)


def test_ats_boards_parallel_fetch_and_429_stop(monkeypatch):
    import threading
    import time
    import pytest
    import layers.scraping.boards.ats_boards as ats_mod
    from shared.models import ATSBoardConfig, ScraperSettings
    from layers.scraping.boards.ats_boards import ATSBoardsScraper
    from layers.scraping.base import HumanInterventionRequiredError

    boards = [
        ATSBoardConfig(provider="greenhouse", slug=f"co{i}", company=f"Co{i}")
        for i in range(4)
    ]

    active_lock = threading.Lock()
    active = {"cur": 0, "max": 0}

    def _fake_fetch_json(self, url, timeout_sec):
        with active_lock:
            active["cur"] += 1
            active["max"] = max(active["max"], active["cur"])
        try:
            time.sleep(0.04)
            return {
                "jobs": [
                    {
                        "id": 1,
                        "title": "Junior Product Manager",
                        "location": {"name": "Paris, France"},
                        "absolute_url": f"https://boards.greenhouse.io/{url.split('/')[-2]}/jobs/1",
                        "updated_at": "2026-12-20T10:00:00Z",
                        "content": "<p>Great junior PM role in Paris with 1-2 years experience.</p>",
                    }
                ]
            }
        finally:
            with active_lock:
                active["cur"] -= 1

    monkeypatch.setattr(ATSBoardsScraper, "_fetch_json", _fake_fetch_json)

    cfg = SearchConfig(
        ats_boards=boards,
        keywords=["Product Manager"],
        contract_types=["CDI", "CDD"],
        france_only=True,
        entry_level_only=True,
        scraper=ScraperSettings(concurrency=4),
    )
    streamed = []
    scraper = ATSBoardsScraper(logger=lambda _: None)
    scraper.configure_incremental(on_offer=streamed.append)
    offers = scraper.scrape(cfg)
    assert len(offers) == 4
    assert len(streamed) == 4
    assert active["max"] >= 2

    # 429 on one board raises HumanInterventionRequiredError cleanly
    def _fake_fetch_429(self, url, timeout_sec):
        if "/co1/" in url:
            raise HumanInterventionRequiredError(reason="HTTP 429 rate limit", url=url)
        return {
            "jobs": [
                {
                    "id": 1,
                    "title": "Junior Product Manager",
                    "location": {"name": "Paris, France"},
                    "absolute_url": f"https://boards.greenhouse.io/{url.split('/')[-2]}/jobs/1",
                    "updated_at": "2026-12-20T10:00:00Z",
                    "content": "<p>Great junior PM role in Paris with 1-2 years experience.</p>",
                }
            ]
        }

    monkeypatch.setattr(ATSBoardsScraper, "_fetch_json", _fake_fetch_429)
    with pytest.raises(HumanInterventionRequiredError) as exc_info:
        ATSBoardsScraper(logger=lambda _: None).scrape(cfg)
    assert "429" in exc_info.value.reason


def test_hellowork_parallel_stage_a_and_stage_b(monkeypatch):
    import threading
    import time
    import layers.scraping.boards.hellowork as hw_mod
    from shared.models import ScraperSettings

    class _Resp:
        def __init__(self, status: int, html_content: str):
            self.status = status
            self.html_content = html_content
            self.body = html_content.encode("utf-8")

    search_templates = {
        "PMO": """<ul><li data-id-storage-target="item" data-id-storage-item-id="101">
          <a data-cy="offerTitle" href="/fr-fr/emplois/101.html" title="PMO Junior - Alpha"><h3><span>PMO Junior</span><span>Alpha</span></h3></a>
          <div data-cy="localisationCard">Paris - 75</div><div data-cy="contractCard">CDI</div>
        </li></ul>""",
        "Product+Manager": """<ul><li data-id-storage-target="item" data-id-storage-item-id="102">
          <a data-cy="offerTitle" href="/fr-fr/emplois/102.html" title="Product Manager - Beta"><h3><span>Product Manager</span><span>Beta</span></h3></a>
          <div data-cy="localisationCard">Lyon - 69</div><div data-cy="contractCard">CDI</div>
        </li></ul>""",
    }
    det_html = """<html><head><script type="application/ld+json">{
      "@type":"JobPosting","title":"Junior Role","directApply":true,
      "hiringOrganization":{"name":"Co"},
      "jobLocation":{"address":{"addressCountry":"FR","addressLocality":"Paris","postalCode":"75001"}},
      "description":"<p>Mission junior à Paris en CDI.</p>"
    }</script></head><body><ul><li>Exp. 0 à 1 an</li></ul></body></html>"""

    active_lock = threading.Lock()
    active = {"cur": 0, "max": 0}

    class _FakeSessionCM:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, **kwargs):
            with active_lock:
                active["cur"] += 1
                active["max"] = max(active["max"], active["cur"])
            try:
                time.sleep(0.04)
                for key, body in search_templates.items():
                    if key in url:
                        return _Resp(200, body)
                if "102.html" in url:
                    return _Resp(200, det_html.replace("Junior Role", "Product Manager").replace('"Co"', '"Beta"'))
                return _Resp(200, det_html.replace("Junior Role", "PMO Junior").replace('"Co"', '"Alpha"'))
            finally:
                with active_lock:
                    active["cur"] -= 1

    monkeypatch.setattr(hw_mod, "FetcherSession", _FakeSessionCM)
    monkeypatch.setattr(HelloWorkScraper, "polite_delay", staticmethod(lambda *a, **kw: 0.0))

    streamed = []
    scraper = HelloWorkScraper(logger=lambda _: None)
    scraper.configure_incremental(on_offer=streamed.append)
    cfg = SearchConfig(
        keywords=["PMO", "Product Manager"],
        contract_types=["CDI"],
        france_only=True,
        entry_level_only=True,
        scraper=ScraperSettings(concurrency=2),
    )
    offers = scraper.scrape(cfg, max_pages=1, max_jobs=0)
    assert len(offers) == 2
    assert len(streamed) == 2
    assert active["max"] >= 2


def test_polite_delay_wakes_immediately_on_stop_event():
    import threading
    import time
    from layers.scraping.base import BaseScraper

    ev = threading.Event()
    timer = threading.Timer(0.05, ev.set)
    timer.start()
    t0 = time.perf_counter()
    try:
        BaseScraper.polite_delay(5.0, 5.0, stop_event=ev)
    finally:
        timer.cancel()
    elapsed = time.perf_counter() - t0
    assert elapsed < 0.25


def test_run_parallel_detail_fetch_stops_gracefully_on_stop_event():
    import threading
    from layers.scraping.base import run_parallel_detail_fetch

    class _DummyClient:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    items = [f"item-{i}" for i in range(20)]
    stop_event = threading.Event()
    fetched_count = 0
    lock = threading.Lock()

    def _process(client, idx, total, item):
        nonlocal fetched_count
        with lock:
            fetched_count += 1
            if fetched_count >= 2:
                stop_event.set()
        return _make_job(
            url=f"https://www.jobteaser.com/fr/job-offers/{item}",
            job_id=item,
            title=f"PM {item}",
        )

    offers = run_parallel_detail_fetch(
        items,
        concurrency=1,
        jobs_limit=0,
        client_factory=_DummyClient,
        process_item=_process,
        stop_event=stop_event,
        log_fn=lambda _: None,
        source_label="test",
    )
    assert len(offers) == 2
    assert fetched_count == 2


def test_scrapers_respect_stop_event(monkeypatch):
    import json
    import threading
    import layers.scraping.boards.ats_boards as ats_mod
    import layers.scraping.boards.hellowork as hw_mod
    import layers.scraping.boards.welcometothejungle as wttj_mod
    from shared.models import ATSBoardConfig, ScraperSettings
    from layers.scraping.boards.ats_boards import ATSBoardsScraper
    from layers.scraping.boards.welcometothejungle import WelcomeToTheJungleScraper

    # 1. HelloWork stops after first detail when stop_event is set
    hw_search = """<ul>
      <li data-id-storage-target="item" data-id-storage-item-id="1">
        <a data-cy="offerTitle" href="/fr-fr/emplois/1.html" title="PMO - Co1"><h3><span>PMO</span><span>Co1</span></h3></a>
        <div data-cy="localisationCard">Paris - 75</div><div data-cy="contractCard">CDI</div>
      </li>
      <li data-id-storage-target="item" data-id-storage-item-id="2">
        <a data-cy="offerTitle" href="/fr-fr/emplois/2.html" title="PMO - Co2"><h3><span>PMO</span><span>Co2</span></h3></a>
        <div data-cy="localisationCard">Lyon - 69</div><div data-cy="contractCard">CDI</div>
      </li>
    </ul>"""
    hw_det = """<html><head><script type="application/ld+json">{
      "@type":"JobPosting","title":"PMO","directApply":true,
      "hiringOrganization":{"name":"Co1"},
      "jobLocation":{"address":{"addressCountry":"FR","addressLocality":"Paris","postalCode":"75001"}},
      "description":"<p>Mission PMO à Paris en CDI.</p>"
    }</script></head><body><ul><li>Exp. 0 à 1 an</li></ul></body></html>"""

    class _Resp:
        def __init__(self, status: int, body: bytes, raw_html: str | None = None):
            self.status = status
            self.body = body
            self.html_content = (
                raw_html if raw_html is not None else body.decode("utf-8", errors="replace")
            )

    hw_stop = threading.Event()
    hw_details_fetched = []

    class _HwSession:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, **kwargs):
            if "recherche.html" in url:
                return _Resp(200, hw_search.encode("utf-8"))
            hw_details_fetched.append(url)
            hw_stop.set()
            return _Resp(200, hw_det.encode("utf-8"))

    monkeypatch.setattr(hw_mod, "FetcherSession", _HwSession)
    monkeypatch.setattr(HelloWorkScraper, "polite_delay", staticmethod(lambda *a, **kw: 0.0))
    hw_scraper = HelloWorkScraper(logger=lambda _: None)
    hw_scraper.set_stop_event(hw_stop)
    hw_offers = hw_scraper.scrape(
        SearchConfig(
            keywords=["PMO"],
            contract_types=["CDI"],
            france_only=True,
            entry_level_only=True,
            scraper=ScraperSettings(concurrency=1),
        ),
        max_pages=1,
    )
    assert len(hw_offers) == 1
    assert len(hw_details_fetched) == 1

    # 2. WTTJ returns [] immediately without fetching sitemap when stop_event already set
    wttj_stop = threading.Event()
    wttj_stop.set()

    class _FailIfCalledFetcher:
        @staticmethod
        def get(*a, **kw):
            raise AssertionError("Should not fetch when stop_event is already set")

    monkeypatch.setattr(wttj_mod, "Fetcher", _FailIfCalledFetcher)
    wttj_scraper = WelcomeToTheJungleScraper(logger=lambda _: None)
    wttj_scraper.set_stop_event(wttj_stop)
    assert wttj_scraper.scrape(SearchConfig(keywords=["Product Manager"]), max_pages=1) == []

    # 3. ATSBoardsScraper stops after first board when stop_event is set
    ats_stop = threading.Event()
    ats_calls = []

    def _fake_ats_json(self, url, timeout_sec):
        ats_calls.append(url)
        ats_stop.set()
        return {
            "jobs": [
                {
                    "id": 1,
                    "title": "Junior Product Manager",
                    "location": {"name": "Paris, France"},
                    "absolute_url": "https://boards.greenhouse.io/co0/jobs/1",
                    "updated_at": "2026-12-20T10:00:00Z",
                    "content": "<p>Great junior PM role in Paris with 1-2 years experience.</p>",
                }
            ]
        }

    monkeypatch.setattr(ATSBoardsScraper, "_fetch_json", _fake_ats_json)
    ats_scraper = ATSBoardsScraper(logger=lambda _: None)
    ats_scraper.set_stop_event(ats_stop)
    ats_offers = ats_scraper.scrape(
        SearchConfig(
            ats_boards=[
                ATSBoardConfig(provider="greenhouse", slug="co0", company="Co0"),
                ATSBoardConfig(provider="greenhouse", slug="co1", company="Co1"),
            ],
            keywords=["Product Manager"],
            contract_types=["CDI"],
            france_only=True,
            entry_level_only=True,
            scraper=ScraperSettings(concurrency=1),
        )
    )
    assert len(ats_offers) == 1
    assert len(ats_calls) == 1


def test_canonicalize_url_startupmap():
    from layers.scraping.boards.startupmap import extract_startupmap_job_id

    dirty = "http://www.startupmap.one/job/product-manager-mistral-ai-t3edtmsfbd?utm_source=digest#apply"
    clean = canonicalize_url(dirty)
    assert clean == "https://www.startupmap.one/job/product-manager-mistral-ai-t3edtmsfbd"
    assert extract_startupmap_job_id(clean) == "sm-t3edtmsfbd"
    assert extract_startupmap_job_id("https://startupmap.one/job/custom-slug") == "sm-custom-slug"
    assert extract_startupmap_job_id("https://example.com/not-startupmap") == ""


def test_startupmap_select_hub_urls():
    from layers.cleaning.filters import JobFilters
    from layers.scraping.boards.startupmap import select_startupmap_hub_urls

    locs = [
        "https://startupmap.one/",
        "https://startupmap.one/jobs",
        "https://startupmap.one/jobs/germany",
        "https://startupmap.one/jobs/germany/product-manager",
        "https://startupmap.one/jobs/france",
        "https://startupmap.one/jobs/france/visa-sponsorship",
        "https://startupmap.one/jobs/france/product-manager",
        "https://startupmap.one/jobs/france/operations-manager",
        "https://startupmap.one/jobs/france/project-manager",
        "https://startupmap.one/jobs/france/backend-engineer",
        "https://startupmap.one/jobs/paris",
        "https://startupmap.one/jobs/paris/product",
        "https://startupmap.one/jobs/paris/internship",
        "https://startupmap.one/jobs/lyon",
        "https://startupmap.one/jobs/london/product",
    ]
    filters = JobFilters(
        keywords=["Product Manager", "Operations", "Project Manager"],
        contract_types=["CDI", "CDD"],
        france_only=True,
    )
    selected = select_startupmap_hub_urls(locs, filters)
    assert selected[:4] == [
        "https://startupmap.one/jobs/france/operations-manager",
        "https://startupmap.one/jobs/france/product-manager",
        "https://startupmap.one/jobs/france/project-manager",
        "https://startupmap.one/jobs/paris/product",
    ]
    assert "https://startupmap.one/jobs/france" in selected
    assert "https://startupmap.one/jobs/paris" in selected
    assert "https://startupmap.one/jobs/lyon" in selected
    # Excluded: foreign hubs, unrelated engineering hub, visa-sponsorship, internship
    assert all("germany" not in u and "london" not in u for u in selected)
    assert all("backend-engineer" not in u and "visa-sponsorship" not in u and "internship" not in u for u in selected)

    # Required city filter narrows city hubs while keeping /jobs/france
    filters_paris = JobFilters(
        keywords=["Product Manager"],
        contract_types=["CDI"],
        france_only=True,
        required_locations=["Paris"],
    )
    selected_paris = select_startupmap_hub_urls(locs, filters_paris)
    assert "https://startupmap.one/jobs/lyon" not in selected_paris
    assert "https://startupmap.one/jobs/paris/product" in selected_paris


def test_startupmap_parse_hub_page():
    from layers.scraping.boards.startupmap import parse_startupmap_hub_page

    html = """
    <html>
      <head>
        <script type="application/ld+json">{
          "@context": "https://schema.org",
          "@graph": [{
            "@type": "ItemList",
            "itemListElement": [
              {"@type": "ListItem", "position": 1, "url": "https://startupmap.one/job/junior-pm-qonto-abc1234567", "name": "Junior PM at Qonto"},
              {"@type": "ListItem", "position": 2, "url": "https://startupmap.one/job/ops-analyst-dust-def7654321", "name": "Operations Analyst at Dust"}
            ]
          }]
        }</script>
      </head>
      <body>
        <ul>
          <li><a href="/job/junior-pm-qonto-abc1234567">Junior PM</a> at <a href="/startup/qonto_fr">Qonto</a></li>
        </ul>
      </body>
    </html>
    """
    seeds = parse_startupmap_hub_page(html, "https://startupmap.one/jobs/paris/product")
    assert len(seeds) == 2
    by_id = {s["job_id"]: s for s in seeds}
    assert by_id["sm-abc1234567"]["title"] == "Junior PM"
    assert by_id["sm-abc1234567"]["company"] == "Qonto"
    assert by_id["sm-abc1234567"]["location"] == "Paris"
    assert by_id["sm-def7654321"]["title"] == "Operations Analyst"
    assert by_id["sm-def7654321"]["company"] == "Dust"


def test_startupmap_parse_detail_page_jsonld():
    from layers.scraping.boards.startupmap import parse_startupmap_detail_page

    url = "https://startupmap.one/job/junior-product-manager-mistral-ai-t3edtmsfbd"
    html = """
    <html>
      <head>
        <script type="application/ld+json">{
          "@context": "https://schema.org",
          "@type": "JobPosting",
          "title": "Junior Product Manager",
          "hiringOrganization": {"@type": "Organization", "name": "Mistral AI"},
          "jobLocation": {"@type": "Place", "address": {"@type": "PostalAddress", "addressLocality": "Paris", "addressCountry": "FR"}},
          "employmentType": "FULL_TIME",
          "datePosted": "2026-12-18",
          "directApply": false,
          "description": "<p>Join Mistral AI&#39;s product team in Paris. 1-2 years experience required. Fluent English and French (C1).</p>"
        }</script>
      </head>
      <body><h1>Junior Product Manager</h1></body>
    </html>
    """
    parsed = parse_startupmap_detail_page(html, url)
    assert parsed["job_id"] == "sm-t3edtmsfbd"
    assert parsed["title"] == "Junior Product Manager"
    assert parsed["company"] == "Mistral AI"
    assert parsed["location"] == "Paris"
    assert parsed["address_country"] == "FR"
    assert parsed["contract_type"] == "CDI"
    assert parsed["posted_date"] == "2026-12-18"
    assert parsed["easy_apply"] == "No"
    assert parsed["years_required"] == "1-2 years"
    assert "English" in parsed["required_languages"]
    assert "French" in parsed["required_languages"]
    assert "Mistral AI's product team" in parsed["description"]

    # Explicit title hint ("Alternance - ...") beats generic PART_TIME employmentType
    alt_html = html.replace('"Junior Product Manager"', '"Alternance - Product Manager"').replace(
        '"FULL_TIME"', '"PART_TIME"'
    )
    alt = parse_startupmap_detail_page(alt_html, url)
    assert alt["contract_type"] == "Alternance"


def test_startupmap_scraper_end_to_end_incremental_filtering_and_blocker(monkeypatch):
    import threading
    import pytest
    import layers.scraping.boards.startupmap as sm_mod
    from shared.models import ScraperSettings
    from layers.scraping.base import HumanInterventionRequiredError
    from layers.scraping.boards.startupmap import StartupMapScraper

    sitemap_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
    <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url><loc>https://startupmap.one/jobs/france/product-manager</loc></url>
    </urlset>"""
    jobs_sitemap_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
    <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url><loc>https://startupmap.one/job/product-manager-goodco-11111111aa</loc><lastmod>2026-12-22</lastmod></url>
      <url><loc>https://startupmap.one/job/product-manager-savedco-22222222bb</loc><lastmod>2026-12-21</lastmod></url>
      <url><loc>https://startupmap.one/job/product-manager-ukco-33333333cc</loc><lastmod>2026-12-20</lastmod></url>
      <url><loc>https://startupmap.one/job/product-manager-expco-44444444dd</loc><lastmod>2026-12-19</lastmod></url>
    </urlset>"""
    hub_html = """<html><body><ul>
      <li><a href="/job/product-manager-goodco-11111111aa">Junior Product Manager</a> at <a href="/startup/goodco_fr">GoodCo</a></li>
      <li><a href="/job/product-manager-savedco-22222222bb">Product Manager</a> at <a href="/startup/savedco_fr">SavedCo</a></li>
      <li><a href="/job/product-manager-ukco-33333333cc">Product Manager</a> at <a href="/startup/ukco_gb">UKCo</a></li>
      <li><a href="/job/product-manager-expco-44444444dd">Product Manager</a> at <a href="/startup/expco_fr">ExpCo</a></li>
    </ul></body></html>"""

    def _det(title, org, city, country, ct, desc):
        return f"""<html><head><script type="application/ld+json">{{
          "@type":"JobPosting","title":"{title}","hiringOrganization":{{"name":"{org}"}},
          "jobLocation":{{"address":{{"addressLocality":"{city}","addressCountry":"{country}"}}}},
          "employmentType":"{ct}","datePosted":"2026-12-22","directApply":false,
          "description":"<p>{desc}</p>"
        }}</script></head><body></body></html>""".encode("utf-8")

    class _Resp:
        def __init__(self, status: int, body: bytes):
            self.status = status
            self.body = body
            self.html_content = body.decode("utf-8", errors="replace")

    class _FakeFetcher:
        @staticmethod
        def get(u, **kwargs):
            if u.endswith("sitemap-jobs.xml"):
                return _Resp(200, jobs_sitemap_xml)
            return _Resp(200, sitemap_xml)

    fetched_details = []
    det_map = {
        "11111111aa": _det("Junior Product Manager", "GoodCo", "Paris", "FR", "FULL_TIME", "Join GoodCo in Paris with 1-2 years experience. Fluent English."),
        "33333333cc": _det("Product Manager", "UKCo", "London", "GB", "FULL_TIME", "Join UKCo in London."),
        "44444444dd": _det("Product Manager", "ExpCo", "Paris", "FR", "FULL_TIME", "Requires 5+ years of product leadership experience."),
    }

    class _FakeSession:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, u, **kwargs):
            if "/jobs/" in u:
                return _Resp(200, hub_html.encode("utf-8"))
            fetched_details.append(u)
            for key, body in det_map.items():
                if key in u:
                    return _Resp(200, body)
            return _Resp(404, b"Not Found")

    monkeypatch.setattr(sm_mod, "Fetcher", _FakeFetcher)
    monkeypatch.setattr(sm_mod, "FetcherSession", _FakeSession)
    monkeypatch.setattr(StartupMapScraper, "polite_delay", staticmethod(lambda *a, **kw: 0.0))

    cfg = SearchConfig(
        keywords=["Product Manager"],
        contract_types=["CDI", "CDD"],
        france_only=True,
        entry_level_only=True,
        max_years_required=3,
        scraper=ScraperSettings(concurrency=1),
    )
    streamed = []
    scraper = StartupMapScraper(logger=lambda _: None)
    scraper.configure_incremental(
        known_described_urls={"https://startupmap.one/job/product-manager-savedco-22222222bb"},
        on_offer=streamed.append,
    )
    offers = scraper.scrape(cfg, max_pages=1, max_jobs=0)
    assert len(offers) == 1
    assert len(streamed) == 1
    assert offers[0].company == "GoodCo"
    assert offers[0].source == "startupmap"
    assert offers[0].contract_type == "CDI"
    assert offers[0].years_required == "1-2 years"
    assert not any("22222222bb" in u for u in fetched_details)

    # stop_event already set returns [] immediately
    ev = threading.Event()
    ev.set()
    s_stopped = StartupMapScraper(logger=lambda _: None)
    s_stopped.set_stop_event(ev)
    assert s_stopped.scrape(cfg, max_pages=1) == []

    # HTTP 429 on detail raises HumanInterventionRequiredError preserving partial offers
    class _BlockedSession(_FakeSession):
        def get(self, u, **kwargs):
            if "/jobs/" in u:
                return _Resp(200, hub_html.encode("utf-8"))
            if "11111111aa" in u:
                return _Resp(200, det_map["11111111aa"])
            return _Resp(429, b"Too Many Requests")

    monkeypatch.setattr(sm_mod, "FetcherSession", _BlockedSession)
    with pytest.raises(HumanInterventionRequiredError) as exc_info:
        StartupMapScraper(logger=lambda _: None).scrape(cfg, max_pages=1)
    assert "429" in exc_info.value.reason
    assert len(exc_info.value.partial_offers) == 4
    assert any(o.company == "GoodCo" and len(o.description) >= 40 for o in exc_info.value.partial_offers)


def test_canonicalize_url_stationf():
    from layers.scraping.utils.dedup import canonicalize_url

    assert (
        canonicalize_url(
            "http://jobs.stationf.co/companies/acme-ai/jobs/product-manager-paris?utm_source=linkedin#apply"
        )
        == "https://jobs.stationf.co/companies/acme-ai/jobs/product-manager-paris"
    )


def test_stationf_extract_algolia_config_and_parse_hit():
    import pytest
    from layers.scraping.boards.stationf import extract_stationf_algolia_config, parse_stationf_hit

    search_html = """
    <html><body>
      <input id="algolia_api_key" type="hidden" value="read-only-scoped-key-123" />
      <script>
        window.config = {
          algoliaAppId: "TESTAPP01",
          algoliaIndexSuffix: "production_careers"
        };
      </script>
    </body></html>
    """
    cfg = extract_stationf_algolia_config(search_html)
    assert cfg == {
        "app_id": "TESTAPP01",
        "index_name": "wk_cms_jobs_production_careers",
        "api_key": "read-only-scoped-key-123",
    }

    with pytest.raises(RuntimeError, match="missing"):
        extract_stationf_algolia_config("<html><body>no config</body></html>")

    hit_fr = {
        "objectID": "obj-1",
        "reference": "REF-42",
        "name": "Product Manager",
        "slug": "product-manager-paris",
        "language": "FR",
        "contract_type": "FULL_TIME",
        "published_at": "2026-12-20T10:30:00Z",
        "experience_level_minimum": 1,
        "office": {"city": "London", "country_code": "GB", "country": "United Kingdom"},
        "offices": [
            {"city": "London", "country_code": "GB", "country": "United Kingdom"},
            {"city": "Paris", "country_code": "FR", "country": "France"},
        ],
        "organization": {"name": "StationStartup", "slug": "station-startup"},
    }
    parsed = parse_stationf_hit(hit_fr)
    assert parsed is not None
    assert parsed["job_id"] == "sf-REF-42"
    assert parsed["url"] == "https://jobs.stationf.co/companies/station-startup/jobs/product-manager-paris"
    assert parsed["company"] == "StationStartup"
    assert parsed["location"] == "Paris"
    assert parsed["address_country"] == "FR"
    assert parsed["contract_type"] == "CDI"
    assert parsed["experience_hint"] == "1+ years"
    assert parsed["posted_date"] == "2026-12-20"
    assert parsed["language"] == "fr"

    # Explicit title hint beats generic contract_type and 0.5 maps to "moins d'1 an"
    hit_alt = {
        **hit_fr,
        "name": "Alternance - Product Owner",
        "contract_type": "FULL_TIME",
        "experience_level_minimum": 0.5,
    }
    parsed_alt = parse_stationf_hit(hit_alt)
    assert parsed_alt is not None
    assert parsed_alt["contract_type"] == "Alternance"
    assert parsed_alt["experience_hint"] == "moins d'1 an"

    # Missing org/slug returns None
    assert parse_stationf_hit({"name": "Broken Hit"}) is None


def test_stationf_parse_detail_page_fr_and_en_easy_apply():
    from layers.scraping.boards.stationf import parse_stationf_detail_page

    url = "https://jobs.stationf.co/companies/acme/jobs/junior-pm"
    fr_html = """
    <html><body>
      <div class="job-header"><h1>Product Manager Junior</h1><span>CDI</span></div>
      <div class="job-content text-formated">
        <h2>À propos</h2>
        <p>Acme est une startup française de 200 personnes avec un boilerplate identique sur toutes les offres.</p>
      </div>
      <div class="job-content text-formated">
        <h2>Descriptif du poste</h2>
        <p>Piloter la roadmap produit B2B. 1 à 2 ans d'expérience souhaités.</p>
      </div>
      <div class="job-content text-formated">
        <h2>Profil recherché</h2>
        <p>Français courant et anglais professionnel (B2).</p>
      </div>
      <a class="btn btn-primary" href="https://jobs.lever.co/acme/12345">Postuler</a>
    </body></html>
    """
    parsed_fr = parse_stationf_detail_page(fr_html, url, seed={"job_id": "sf-1", "company": "Acme"})
    assert parsed_fr["title"] == "Product Manager Junior"
    assert parsed_fr["contract_type"] == "CDI"
    assert "boilerplate identique" not in parsed_fr["description"]
    assert "roadmap produit B2B" in parsed_fr["description"]
    assert parsed_fr["easy_apply"] == "No"
    assert parsed_fr["years_required"] == "1-2 years"
    assert "French" in parsed_fr["required_languages"]
    assert "English" in parsed_fr["required_languages"]

    en_html = """
    <html><body>
      <div class="job-header"><h1>Operations Analyst</h1></div>
      <div class="job-content text-formated">
        <h2>About</h2>
        <p>Standard repeated company intro text.</p>
      </div>
      <div class="job-content text-formated">
        <h2>Job Description</h2>
        <p>Own daily operations analytics in Paris. Fluent English required.</p>
      </div>
      <button class="btn btn-primary" data-testid="apply-button">Apply Now</button>
    </body></html>
    """
    parsed_en = parse_stationf_detail_page(en_html, url, seed={"job_id": "sf-2", "company": "Acme", "experience_hint": "2+ years"})
    assert "Standard repeated company intro" not in parsed_en["description"]
    assert "daily operations analytics" in parsed_en["description"]
    assert parsed_en["easy_apply"] == "Yes"
    assert parsed_en["years_required"] == "2+ years"


def test_stationf_scraper_end_to_end_incremental_filtering_and_blocker(monkeypatch):
    import json
    import threading
    import pytest
    import layers.scraping.boards.stationf as sf_mod
    from shared.models import ScraperSettings
    from layers.scraping.base import HumanInterventionRequiredError
    from layers.scraping.boards.stationf import StationFScraper

    search_html = """
    <html><body>
      <input id="algolia_api_key" value="scoped-key-xyz" />
      <script>algoliaAppId: "SFAPP1"; algoliaIndexSuffix: "production_careers";</script>
    </body></html>
    """
    algolia_payload = {
        "nbPages": 1,
        "hits": [
            {
                "objectID": "1",
                "reference": "GOOD1",
                "name": "Junior Product Manager",
                "slug": "junior-pm",
                "language": "en",
                "contract_type": "FULL_TIME",
                "published_at": "2026-12-22T09:00:00Z",
                "experience_level_minimum": 1,
                "office": {"city": "Paris", "country_code": "FR", "country": "France"},
                "organization": {"name": "GoodCo", "slug": "goodco"},
            },
            {
                "objectID": "2",
                "reference": "SAVED2",
                "name": "Product Manager",
                "slug": "pm-saved",
                "language": "en",
                "contract_type": "FULL_TIME",
                "published_at": "2026-12-21T09:00:00Z",
                "experience_level_minimum": 1,
                "office": {"city": "Paris", "country_code": "FR", "country": "France"},
                "organization": {"name": "SavedCo", "slug": "savedco"},
            },
            {
                "objectID": "3",
                "reference": "UK3",
                "name": "Product Manager",
                "slug": "pm-london",
                "language": "en",
                "contract_type": "FULL_TIME",
                "published_at": "2026-12-20T09:00:00Z",
                "experience_level_minimum": 1,
                "office": {"city": "London", "country_code": "GB", "country": "United Kingdom"},
                "organization": {"name": "UKCo", "slug": "ukco"},
            },
            {
                "objectID": "4",
                "reference": "EXP4",
                "name": "Product Manager",
                "slug": "pm-exp",
                "language": "en",
                "contract_type": "FULL_TIME",
                "published_at": "2026-12-19T09:00:00Z",
                "experience_level_minimum": 5,
                "office": {"city": "Paris", "country_code": "FR", "country": "France"},
                "organization": {"name": "ExpCo", "slug": "expco"},
            },
        ],
    }

    detail_good = """
    <html><body>
      <div class="job-header"><h1>Junior Product Manager</h1></div>
      <div class="job-content text-formated"><h2>About</h2><p>Generic GoodCo intro.</p></div>
      <div class="job-content text-formated"><h2>Job Description</h2><p>Work with product and engineering in Paris. 1-2 years experience. Fluent English.</p></div>
      <a class="btn btn-primary" href="https://jobs.lever.co/goodco/1">Apply Now</a>
    </body></html>
    """

    class _Resp:
        def __init__(self, status: int, body: bytes, wrap_html: bool = False):
            self.status = status
            self.body = body
            decoded = body.decode("utf-8", errors="replace")
            self.html_content = f"<html><body><p>{decoded}</p></body></html>" if wrap_html else decoded

    posted_requests = []

    class _FakeFetcher:
        @staticmethod
        def get(u, **kwargs):
            return _Resp(200, search_html.encode("utf-8"))

        @staticmethod
        def post(u, **kwargs):
            posted_requests.append((u, kwargs))
            return _Resp(200, json.dumps(algolia_payload).encode("utf-8"), wrap_html=True)

    fetched_details = []

    class _FakeSession:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, u, **kwargs):
            fetched_details.append(u)
            if "goodco/jobs/junior-pm" in u:
                return _Resp(200, detail_good.encode("utf-8"))
            return _Resp(404, b"Not Found")

    monkeypatch.setattr(sf_mod, "Fetcher", _FakeFetcher)
    monkeypatch.setattr(sf_mod, "FetcherSession", _FakeSession)
    monkeypatch.setattr(StationFScraper, "polite_delay", staticmethod(lambda *a, **kw: 0.0))

    cfg = SearchConfig(
        keywords=["Product Manager"],
        contract_types=["CDI", "CDD"],
        france_only=True,
        entry_level_only=True,
        max_years_required=3,
        scraper=ScraperSettings(concurrency=1),
    )
    streamed = []
    scraper = StationFScraper(logger=lambda _: None)
    scraper.configure_incremental(
        known_described_urls={"https://jobs.stationf.co/companies/savedco/jobs/pm-saved"},
        on_offer=streamed.append,
    )
    offers = scraper.scrape(cfg, max_pages=1, max_jobs=0)
    assert len(posted_requests) == 1
    assert "sfapp1-dsn.algolia.net/1/indexes/wk_cms_jobs_production_careers/query" in posted_requests[0][0]
    assert posted_requests[0][1]["headers"]["X-Algolia-API-Key"] == "scoped-key-xyz"
    assert len(offers) == 1
    assert len(streamed) == 1
    assert offers[0].source == "stationf"
    assert offers[0].company == "GoodCo"
    assert offers[0].easy_apply == "No"
    assert offers[0].years_required == "1+ years"
    assert "Generic GoodCo intro" not in offers[0].description
    assert not any("savedco" in u for u in fetched_details)

    # stop_event already set returns [] immediately
    ev = threading.Event()
    ev.set()
    s_stopped = StationFScraper(logger=lambda _: None)
    s_stopped.set_stop_event(ev)
    assert s_stopped.scrape(cfg, max_pages=1) == []

    # HTTP 429 on Algolia raises HumanInterventionRequiredError
    class _BlockedAlgoliaFetcher(_FakeFetcher):
        @staticmethod
        def post(u, **kwargs):
            return _Resp(429, b"Too Many Requests")

    monkeypatch.setattr(sf_mod, "Fetcher", _BlockedAlgoliaFetcher)
    with pytest.raises(HumanInterventionRequiredError) as exc_info:
        StationFScraper(logger=lambda _: None).scrape(cfg, max_pages=1)
    assert "429" in exc_info.value.reason


def test_load_sitemap_entries_retries_transient_timeout(monkeypatch):
    from layers.scraping import base as base_mod

    index_xml = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        b'<sitemap><loc>https://example.test/job_ads_sitemap1.xml</loc></sitemap>'
        b'<sitemap><loc>https://example.test/job_ads_sitemap2.xml</loc></sitemap>'
        b'</sitemapindex>'
    )
    shard1_xml = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        b'<url><loc>https://example.test/job/1</loc><lastmod>2026-12-24</lastmod></url>'
        b'</urlset>'
    )
    shard2_xml = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        b'<url><loc>https://example.test/job/2</loc><lastmod>2026-12-24</lastmod></url>'
        b'</urlset>'
    )

    class _Resp:
        def __init__(self, status: int, body: bytes):
            self.status = status
            self.body = body
            self.html_content = body.decode("utf-8", errors="replace")

    attempts: dict[str, int] = {}

    class _FakeSession:
        def __init__(self, **kw):
            self.timeout = kw.get("timeout", 0)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def get(self, url: str):
            attempts[url] = attempts.get(url, 0) + 1
            assert self.timeout >= 45.0
            if url.endswith("sitemap.xml"):
                return _Resp(200, index_xml)
            if url.endswith("sitemap1.xml"):
                if attempts[url] == 1:
                    raise TimeoutError("curl: (28) Operation timed out after 25009 ms")
                return _Resp(200, shard1_xml)
            if url.endswith("sitemap2.xml"):
                return _Resp(200, shard2_xml)
            raise AssertionError(url)

    monkeypatch.setattr(base_mod, "_REAL_FETCHER_SESSION", _FakeSession)
    entries, err = base_mod.load_sitemap_entries(
        "https://example.test/sitemap.xml",
        fetcher=base_mod._REAL_FETCHER,
        shard_filter="job_ads_sitemap",
        source_label="test",
        timeout_sec=25.0,
        concurrency=1,
        delay_fn=lambda *a, **kw: 0.0,
        log_fn=lambda _: None,
    )
    assert err is None
    assert sorted(u for u, _ in entries) == [
        "https://example.test/job/1",
        "https://example.test/job/2",
    ]
    assert attempts["https://example.test/job_ads_sitemap1.xml"] == 2


def test_ats_boards_skips_existing_urls_across_providers(monkeypatch):
    from layers.scraping.boards import ats_boards as ats_mod
    from shared.models import ATSBoardConfig, SearchConfig

    cfg = SearchConfig(
        keywords=["Product Manager", "Data Steward"],
        locations=["Paris", "France"],
        contract_types=["CDI"],
        entry_level_only=False,
        max_years_required=None,
        ats_boards=[
            ATSBoardConfig(provider="smartrecruiters", slug="Ubisoft2", company="Ubisoft"),
            ATSBoardConfig(provider="ashby", slug="acme", company="Acme"),
            ATSBoardConfig(provider="greenhouse", slug="ghco", company="GHCo"),
            ATSBoardConfig(provider="lever", slug="levco", company="LevCo"),
        ],
    )
    cfg.scraper.concurrency = 1

    class _FakeResp:
        def __init__(self, status: int, data):
            self.status = status
            self._data = data

        def json(self):
            return self._data

    requested_urls: list[str] = []

    def _fake_get(url: str, **kwargs):
        requested_urls.append(url)
        if "api.smartrecruiters.com/v1/companies/Ubisoft2/postings?" in url:
            return _FakeResp(
                200,
                {
                    "totalFound": 2,
                    "content": [
                        {
                            "id": "744000165234384",
                            "name": "Data Steward",
                            "location": {"city": "Paris", "country": "fr"},
                            "typeOfEmployment": {"label": "Full-time"},
                            "releasedDate": "2026-12-15T10:00:00Z",
                        },
                        {
                            "id": "744000165299999",
                            "name": "Product Manager",
                            "location": {"city": "Paris", "country": "fr"},
                            "typeOfEmployment": {"label": "Full-time"},
                            "releasedDate": "2026-12-16T10:00:00Z",
                        },
                    ],
                },
            )
        if url.endswith("/postings/744000165299999"):
            return _FakeResp(
                200,
                {
                    "postingUrl": "https://jobs.smartrecruiters.com/Ubisoft2/744000165299999-product-manager",
                    "jobAd": {
                        "sections": {
                            "jobDescription": {
                                "title": "Role",
                                "text": "<p>Join Ubisoft Paris as a Product Manager working across teams.</p>",
                            }
                        }
                    },
                },
            )
        if "api.ashbyhq.com/posting-api/job-board/acme" in url:
            return _FakeResp(
                200,
                {
                    "jobs": [
                        {
                            "id": "a1",
                            "title": "Product Manager",
                            "location": "Paris, France",
                            "employmentType": "FullTime",
                            "jobUrl": "https://jobs.ashbyhq.com/acme/a1",
                            "descriptionPlain": "Known Ashby role in Paris.",
                        },
                        {
                            "id": "a2",
                            "title": "Product Manager II",
                            "location": "Paris, France",
                            "employmentType": "FullTime",
                            "jobUrl": "https://jobs.ashbyhq.com/acme/a2",
                            "descriptionPlain": "New Ashby Product Manager role in Paris.",
                        },
                    ]
                },
            )
        if "boards-api.greenhouse.io/v1/boards/ghco/jobs" in url:
            return _FakeResp(
                200,
                {
                    "jobs": [
                        {
                            "id": 1,
                            "title": "Product Manager",
                            "location": {"name": "Paris, France"},
                            "absolute_url": "https://boards.greenhouse.io/ghco/jobs/1",
                            "content": "<p>Known GH role.</p>",
                        },
                        {
                            "id": 2,
                            "title": "Product Manager",
                            "location": {"name": "Paris, France"},
                            "absolute_url": "https://boards.greenhouse.io/ghco/jobs/2",
                            "content": "<p>New GH Product Manager role in Paris.</p>",
                        },
                    ]
                },
            )
        if "api.lever.co/v0/postings/levco" in url:
            return _FakeResp(
                200,
                [
                    {
                        "id": "l1",
                        "text": "Product Manager",
                        "categories": {"location": "Paris", "commitment": "Full-time"},
                        "country": "FR",
                        "hostedUrl": "https://jobs.lever.co/levco/l1",
                        "descriptionPlain": "Known Lever role.",
                    },
                    {
                        "id": "l2",
                        "text": "Product Manager",
                        "categories": {"location": "Paris", "commitment": "Full-time"},
                        "country": "FR",
                        "hostedUrl": "https://jobs.lever.co/levco/l2",
                        "descriptionPlain": "New Lever Product Manager role in Paris.",
                    },
                ],
            )
        raise AssertionError(f"Unexpected URL: {url}")

    class _FakeFetcher:
        get = staticmethod(_fake_get)

    monkeypatch.setattr(ats_mod, "Fetcher", _FakeFetcher)

    scraper = ats_mod.ATSBoardsScraper(logger=lambda _: None)
    scraper.configure_incremental(
        known_described_urls={
            # Slugged SmartRecruiters URL from DB should skip bare list URL .../744000165234384
            "https://jobs.smartrecruiters.com/Ubisoft2/744000165234384-data-steward-financial-planning-h-f-nb-",
            "https://jobs.ashbyhq.com/acme/a1",
            "https://boards.greenhouse.io/ghco/jobs/1",
            "https://jobs.lever.co/levco/l1",
        }
    )

    offers = scraper.scrape(cfg)
    assert not any(u.endswith("/postings/744000165234384") for u in requested_urls)
    assert any(u.endswith("/postings/744000165299999") for u in requested_urls)
    ids = {o.job_id for o in offers}
    assert ids == {"sr-744000165299999", "ashby-a2", "gh-2", "lever-l2"}


def test_glassdoor_helpers_url_id_and_age():
    from datetime import datetime, timezone
    from layers.scraping.boards.glassdoor import (
        build_search_url,
        extract_glassdoor_job_id,
        parse_glassdoor_age,
    )

    assert extract_glassdoor_job_id("https://www.glassdoor.fr/job-listing/pm-JV.htm?jl=1010353792598") == "gd-1010353792598"
    assert extract_glassdoor_job_id("https://www.glassdoor.com/partner/jobListing.htm?jobListingId=987654321&pos=101") == "gd-987654321"
    assert extract_glassdoor_job_id("123456789") == "gd-123456789"
    assert extract_glassdoor_job_id("https://www.glassdoor.com/Job/index.htm") == ""

    ref = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
    assert parse_glassdoor_age(0, now=ref) == "2026-12-27"
    assert parse_glassdoor_age(5, now=ref) == "2026-12-22"
    assert parse_glassdoor_age("3j", now=ref) == "2026-12-24"
    assert parse_glassdoor_age("30j+", now=ref) == "2026-11-27"
    assert parse_glassdoor_age("5d", now=ref) == "2026-12-22"
    assert parse_glassdoor_age("Aujourd'hui", now=ref) == "2026-12-27"
    assert parse_glassdoor_age("Hier", now=ref) == "2026-12-26"
    assert parse_glassdoor_age("2 sem", now=ref) == "2026-12-13"

    assert (
        build_search_url("https://www.glassdoor.com", "Product Manager", france_only=True, page=1)
        == "https://www.glassdoor.com/Job/france-product-manager-jobs-SRCH_IL.0,6_IN86_KO7,22.htm"
    )
    assert (
        build_search_url("https://www.glassdoor.fr", "Chargé de projet", france_only=True, page=2, max_age_days=5)
        == "https://www.glassdoor.fr/Emploi/france-charge-de-projet-emplois-SRCH_IL.0,6_IN86_KO7,23_IP2.htm?fromAge=7"
    )
    assert (
        build_search_url("https://www.glassdoor.com", "Product Owner", france_only=False, page=3)
        == "https://www.glassdoor.com/Job/product-owner-jobs-SRCH_KO0,13_IP3.htm"
    )


def test_glassdoor_parse_search_page_rsc_dom_inline_and_fallback():
    import json
    from layers.scraping.boards.glassdoor import parse_search_page

    rsc_payload = json.dumps(
        {
            "jobListings": [
                {
                    "jobview": {
                        "job": {
                            "listingId": 1001,
                            "jobTitleText": "Junior Product Manager (H/F)",
                            "descriptionFragmentsText": ["Lead discovery and backlog in Paris. CDI."],
                        },
                        "header": {
                            "employerNameFromSearch": "Acme France",
                            "employer": {"name": "Acme Corp", "shortName": "Acme"},
                            "locationName": "Paris",
                            "ageInDays": 3,
                            "easyApply": True,
                            "jobLink": "$51",
                        },
                        "overview": {"shortName": "Acme"},
                    }
                },
                {
                    "jobview": {
                        "job": {
                            "listingId": 1002,
                            "jobTitleText": "Product Owner Junior",
                            "descriptionFragmentsText": ["Work with agile squad in Lyon."],
                        },
                        "header": {
                            "employer": {"shortName": "BetaTech"},
                            "locationName": "Lyon",
                            "ageInDays": 7,
                            "easyApply": False,
                            "jobLink": "$52",
                        },
                    }
                },
            ]
        }
    )
    rsc_js = json.dumps(f"6:{rsc_payload}")
    search_url = "https://www.glassdoor.fr/Emploi/france-product-manager-emplois-SRCH_IL.0,6_IN86_KO7,22.htm"
    html = f"""
    <html><body>
      <h1 data-test="search-title">75 emploi(s) pour Product manager, France</h1>
      <ul>
        <li data-test="jobListing" data-jobid="1001" class="selected">
          <a data-test="job-title" href="https://www.glassdoor.fr/job-listing/junior-pm-acme-JV.htm?jl=1001&utm_source=x">Junior Product Manager (H/F)</a>
          <div data-test="emp-location">Paris</div>
          <div data-test="job-age">3j</div>
        </li>
        <li data-test="jobListing" data-jobid="1002">
          <a data-test="job-title" href="https://www.glassdoor.fr/job-listing/po-beta-JV.htm?jl=1002">Product Owner Junior</a>
          <div data-test="emp-location">Lyon</div>
          <div data-test="job-age">7j</div>
        </li>
      </ul>
      <div id="jd-job-title-1001">Junior Product Manager (H/F)</div>
      <div class="JobDetails_jobDescription__uW_fK">
        <p>Full inline description for Acme France in Paris. 1-2 years experience. Fluent English and French. CDI position.</p>
      </div>
      <script>self.__next_f.push([1,{rsc_js}])</script>
    </body></html>
    """
    seeds, last_page = parse_search_page(html, search_url)
    assert last_page == 3
    assert len(seeds) == 2
    assert seeds[0]["job_id"] == "gd-1001"
    assert seeds[0]["company"] == "Acme France"
    assert seeds[0]["url"] == "https://www.glassdoor.fr/job-listing/junior-pm-acme-JV.htm?jl=1001"
    assert seeds[0]["detail_fetch_url"] == f"{search_url}?jl=1001"
    assert seeds[0]["easy_apply"] == "Yes"
    assert seeds[0]["contract_type"] == "CDI"
    assert "Full inline description for Acme France" in seeds[0]["inline_description"]
    assert seeds[1]["job_id"] == "gd-1002"
    assert seeds[1]["company"] == "BetaTech"
    assert seeds[1]["easy_apply"] == "No"
    assert "inline_description" not in seeds[1]

    # DOM-only fallback when no RSC script is present
    dom_only_html = """
    <html><body>
      <ul>
        <li data-test="jobListing" data-jobid="2001">
          <span class="EmployerProfile_compactEmployerName__LE242">Gamma SAS</span>
          <a data-test="job-title" href="/job-listing/pm-gamma-JV.htm?jl=2001">Product Manager CDI</a>
          <div data-test="emp-location">Nantes</div>
          <div data-test="job-age">2j</div>
          <div data-test="descSnippet">Candidature facile — Rejoignez Gamma SAS.</div>
        </li>
      </ul>
    </body></html>
    """
    dom_seeds, dom_last = parse_search_page(dom_only_html, search_url)
    assert dom_last == 1
    assert len(dom_seeds) == 1
    assert dom_seeds[0]["job_id"] == "gd-2001"
    assert dom_seeds[0]["company"] == "Gamma SAS"
    assert dom_seeds[0]["easy_apply"] == "Yes"
    assert dom_seeds[0]["url"] == "https://www.glassdoor.fr/job-listing/pm-gamma-JV.htm?jl=2001"


def test_glassdoor_parse_detail_page_dom_and_jsonld():
    from layers.scraping.boards.glassdoor import parse_detail_page

    dom_html = """
    <html><body>
      <h1 id="jd-job-title-1002">Product Owner Junior</h1>
      <div class="EmployerProfile_employerNameHeading__bXBYr">BetaTech</div>
      <div data-test="location">Lyon</div>
      <button data-test="applyButton">Candidature facile</button>
      <div class="JobDetails_jobDescription__uW_fK">
        <p>CDI — Manage the product backlog in Lyon. 1 to 2 years experience required. Fluent French and English (B2).</p>
      </div>
    </body></html>
    """
    parsed = parse_detail_page(
        dom_html,
        "https://www.glassdoor.fr/job-listing/po-beta-JV.htm?jl=1002",
        seed={"job_id": "gd-1002", "easy_apply": "No"},
    )
    assert parsed["job_id"] == "gd-1002"
    assert parsed["title"] == "Product Owner Junior"
    assert parsed["company"] == "BetaTech"
    assert parsed["location"] == "Lyon"
    assert parsed["contract_type"] == "CDI"
    assert parsed["easy_apply"] == "Yes"
    assert "Manage the product backlog" in parsed["description"]
    assert parsed["years_required"] == "1-2 years"

    jsonld_html = """
    <html><head>
      <script type="application/ld+json">
      {
        "@context": "https://schema.org",
        "@type": "JobPosting",
        "title": "Digital Transformation Analyst",
        "hiringOrganization": {"@type": "Organization", "name": "Delta SA"},
        "jobLocation": {"@type": "Place", "address": {"addressLocality": "Paris", "postalCode": "75008", "addressCountry": "FR"}},
        "employmentType": "FULL_TIME",
        "datePosted": "2026-12-20",
        "description": "<p>Join our transformation team in Paris. 0-2 years of experience.</p>"
      }
      </script>
    </head><body></body></html>
    """
    jp_parsed = parse_detail_page(jsonld_html, "https://www.glassdoor.fr/job-listing/dt-delta-JV.htm?jl=3003")
    assert jp_parsed["company"] == "Delta SA"
    assert jp_parsed["location"] == "Paris - 75"
    assert jp_parsed["address_country"] == "FR"
    assert jp_parsed["contract_type"] == "CDI"
    assert jp_parsed["posted_date"] == "2026-12-20"


def test_glassdoor_scraper_end_to_end_inline_jl_skip_stop_and_blocker(monkeypatch):
    import json
    import threading
    import pytest
    import layers.scraping.boards.glassdoor as gd_mod
    from shared.models import ScraperSettings
    from layers.scraping.base import HumanInterventionRequiredError
    from layers.scraping.boards.glassdoor import GlassdoorScraper

    rsc_payload = json.dumps(
        {
            "jobListings": [
                {
                    "jobview": {
                        "job": {"listingId": 101, "jobTitleText": "Junior Product Manager (CDI)"},
                        "header": {"employerNameFromSearch": "InlineCo", "locationName": "Paris", "ageInDays": 2, "easyApply": True},
                    }
                },
                {
                    "jobview": {
                        "job": {"listingId": 102, "jobTitleText": "Product Owner (CDI)"},
                        "header": {"employerNameFromSearch": "FetchCo", "locationName": "Lyon", "ageInDays": 4, "easyApply": False},
                    }
                },
                {
                    "jobview": {
                        "job": {"listingId": 103, "jobTitleText": "Product Manager Saved (CDI)"},
                        "header": {"employerNameFromSearch": "SavedCo", "locationName": "Paris", "ageInDays": 1, "easyApply": False},
                    }
                },
            ]
        }
    )
    search_html = f"""
    <html><body>
      <h1 data-test="search-title">3 emploi(s) pour Product Manager, France</h1>
      <ul>
        <li data-test="jobListing" data-jobid="101" class="selected">
          <a data-test="job-title" href="https://www.glassdoor.fr/job-listing/inline-JV.htm?jl=101">Junior Product Manager (CDI)</a>
        </li>
        <li data-test="jobListing" data-jobid="102">
          <a data-test="job-title" href="https://www.glassdoor.fr/job-listing/fetch-JV.htm?jl=102">Product Owner (CDI)</a>
        </li>
        <li data-test="jobListing" data-jobid="103">
          <a data-test="job-title" href="https://www.glassdoor.fr/job-listing/saved-JV.htm?jl=103">Product Manager Saved (CDI)</a>
        </li>
      </ul>
      <div id="jd-job-title-101">Junior Product Manager (CDI)</div>
      <div class="JobDetails_jobDescription__uW_fK">
        <p>InlineCo role in Paris. Lead product discovery, roadmap, and metrics. 1-2 years experience. Fluent English and French.</p>
      </div>
      <script>self.__next_f.push([1,{json.dumps("6:" + rsc_payload)}])</script>
    </body></html>
    """
    detail_102_html = """
    <html><body>
      <h1 id="jd-job-title-102">Product Owner (CDI)</h1>
      <div class="JobDetails_jobDescription__uW_fK">
        <p>FetchCo Product Owner in Lyon. Collaborate with developers and manage backlog. Entry-level welcome.</p>
      </div>
    </body></html>
    """

    class _Resp:
        def __init__(self, status: int, html: str):
            self.status = status
            self.html_content = html
            self.body = html.encode("utf-8")

    requested_urls = []

    class _FakeSession:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, u, **kwargs):
            requested_urls.append(u)
            if "jl=102" in u:
                return _Resp(200, detail_102_html)
            return _Resp(200, search_html)

    monkeypatch.setattr(gd_mod, "FetcherSession", _FakeSession)
    monkeypatch.setattr(GlassdoorScraper, "polite_delay", staticmethod(lambda *a, **kw: 0.0))

    cfg = SearchConfig(
        glassdoor_url="https://www.glassdoor.fr",
        keywords=["Product Manager", "Product Owner"],
        contract_types=["CDI", "CDD"],
        france_only=True,
        entry_level_only=True,
        max_years_required=3,
        scraper=ScraperSettings(concurrency=1),
    )
    streamed = []
    scraper = GlassdoorScraper(logger=lambda _: None)
    scraper.configure_incremental(
        known_described_urls={"https://www.glassdoor.fr/job-listing/saved-JV.htm?jl=103"},
        on_offer=streamed.append,
    )
    offers = scraper.scrape(cfg, max_pages=1, max_jobs=0)
    assert len(offers) == 2
    assert len(streamed) == 2
    assert {o.job_id for o in offers} == {"gd-101", "gd-102"}
    assert all(o.source == "glassdoor" for o in offers)
    # Inline offer (101) did not trigger an extra detail fetch; 102 fetched via ?jl=102 on search URL; 103 skipped.
    assert not any("jl=101" in u for u in requested_urls)
    assert any("france-product-manager-emplois-SRCH" in u and "jl=102" in u for u in requested_urls)
    assert not any("jl=103" in u for u in requested_urls)

    # stop_event already set returns [] immediately
    ev = threading.Event()
    ev.set()
    s_stopped = GlassdoorScraper(logger=lambda _: None)
    s_stopped.set_stop_event(ev)
    assert s_stopped.scrape(cfg, max_pages=1) == []

    # HTTP 403 raises HumanInterventionRequiredError
    class _BlockedSession(_FakeSession):
        def get(self, u, **kwargs):
            return _Resp(403, "<html><body>Forbidden</body></html>")

    monkeypatch.setattr(gd_mod, "FetcherSession", _BlockedSession)
    with pytest.raises(HumanInterventionRequiredError) as exc_info:
        GlassdoorScraper(logger=lambda _: None).scrape(cfg, max_pages=1)
    assert "403" in exc_info.value.reason


