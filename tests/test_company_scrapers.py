"""Comprehensive tests for the Part 2 direct company career-site architecture."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, ClassVar, Iterator, Optional

import pytest
import yaml

from core.models import CompanyOverrideConfig, JobOffer, SearchConfig, load_config
from scrapers.base import HumanInterventionRequiredError, ScraplingHttpClient
from scrapers.companies import (
    BaseCompanyScraper,
    CompanyMeta,
    CompanyRegistry,
    CompanyRunResult,
    CompanySitesScraper,
    RawJobDetail,
    RawListing,
    discover_companies,
    format_company_health_table,
    get_company_class,
    list_company_classes,
)
from scrapers.companies import base as comp_base
from scrapers.companies.adapters.eightfold import (
    build_eightfold_detail_url,
    build_eightfold_list_url,
    parse_eightfold_detail,
    parse_eightfold_listing,
)
from scrapers.companies.sites.forvia import ForviaScraper, clean_forvia_location


class _FakeResponse:
    def __init__(self, status: int, body: Any) -> None:
        self.status = status
        if isinstance(body, (dict, list)):
            self.body = json.dumps(body).encode("utf-8")
            self.html_content = ""
        else:
            raw = str(body)
            self.body = raw.encode("utf-8")
            self.html_content = raw


class _FakeSession:
    def __init__(self, handler) -> None:
        self._handler = handler

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None

    def get(self, url: str) -> _FakeResponse:
        return self._handler(url)


def _sample_config(**kwargs: Any) -> SearchConfig:
    defaults: dict[str, Any] = {
        "keywords": ["Product", "Project Manager", "Digital Transformation", "Amélioration continue"],
        "contract_types": ["CDI", "CDD"],
        "france_only": True,
        "entry_level_only": True,
        "max_years_required": 3,
        "exclude_title_terms": ["stage", "stagiaire", "intern", "apprentice", "head of", "senior"],
        "languages_accepted": ["en", "fr"],
    }
    defaults.update(kwargs)
    cfg = SearchConfig(**defaults)
    cfg.scraper.min_delay_sec = 0.0
    cfg.scraper.max_delay_sec = 0.0
    return cfg


# ---------------------------------------------------------------------------
# Operational companies.yaml config loading tests
# ---------------------------------------------------------------------------


def test_load_config_reads_mapping_companies_yaml(tmp_path: Path):
    companies_file = tmp_path / "companies.yaml"
    companies_file.write_text(
        yaml.safe_dump(
            {
                "companies": {
                    "Forvia": {
                        "enabled": True,
                        "max_pages": 5,
                        "location": "France",
                        "listing_only": False,
                    },
                    "orange": False,
                }
            }
        ),
        encoding="utf-8",
    )
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        yaml.safe_dump({"companies_path": "companies.yaml", "sources": ["companies"]}),
        encoding="utf-8",
    )

    cfg = load_config(cfg_file)
    assert Path(cfg.companies_path) == companies_file
    assert cfg.company_overrides["forvia"] == CompanyOverrideConfig(
        slug="forvia",
        enabled=True,
        max_pages=5,
        location="France",
        listing_only=False,
    )
    assert cfg.company_overrides["orange"].enabled is False


def test_load_config_list_format_and_cli_override(tmp_path: Path):
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        yaml.safe_dump({"companies": {"forvia": {"enabled": True, "max_pages": 2}}}),
        encoding="utf-8",
    )
    alt_file = tmp_path / "alt.yaml"
    alt_file.write_text(
        yaml.safe_dump(
            [
                {"slug": "forvia", "enabled": False, "max_jobs": 10},
                {"slug": "orange", "enabled": True},
            ]
        ),
        encoding="utf-8",
    )

    cfg = load_config(cfg_file, companies_path_override=alt_file)
    assert cfg.company_overrides["forvia"].enabled is False
    assert cfg.company_overrides["forvia"].max_jobs == 10
    assert cfg.company_overrides["orange"].enabled is True


def test_load_config_missing_companies_file_raises(tmp_path: Path):
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(yaml.safe_dump({"companies_path": "missing.yaml"}), encoding="utf-8")
    with pytest.raises(FileNotFoundError):
        load_config(cfg_file)


# ---------------------------------------------------------------------------
# Auto-discovery & Registry tests
# ---------------------------------------------------------------------------


def test_registry_auto_discovers_forvia():
    discovered = discover_companies()
    assert "forvia" in discovered
    assert get_company_class("forvia") is ForviaScraper
    assert any(cls is ForviaScraper for cls in list_company_classes())


def test_registry_custom_registration_and_duplicate_guard():
    reg = CompanyRegistry()

    class _SiteA(BaseCompanyScraper):
        meta: ClassVar[CompanyMeta] = CompanyMeta(
            slug="acme",
            name="Acme",
            careers_url="https://acme.example/careers",
            adapter="custom",
        )

        def iter_listings(self, client, config, **kwargs):
            return iter(())

    class _SiteADup(BaseCompanyScraper):
        meta: ClassVar[CompanyMeta] = CompanyMeta(
            slug="acme",
            name="Acme Dup",
            careers_url="https://acme2.example/careers",
            adapter="custom",
        )

        def iter_listings(self, client, config, **kwargs):
            return iter(())

    reg.register(_SiteA)
    with pytest.raises(ValueError, match="Duplicate company slug"):
        reg.register(_SiteADup)

    with pytest.raises(ValueError, match="Unknown company scraper"):
        reg.get("does-not-exist")


# ---------------------------------------------------------------------------
# Forvia location normalization, job_id, and apply redirect detection
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("ALLENJOIE FAS,FR-I,France", "Allenjoie, France"),
        ("ALLENJOIE FCM,France", "Allenjoie, France"),
        ("ALLENJOIE,FR-I,France", "Allenjoie, France"),
        ("BRIERES,FR-J,France", "Brieres, France"),
        ("BRIERES,France", "Brieres, France"),
        ("CALIGNY R&D,FR-P,France", "Caligny, France"),
        ("CALIGNY R&D,France", "Caligny, France"),
        ("CALIGNY Techno,FR-P,France", "Caligny, France"),
        ("CALIGNY Techno,France", "Caligny, France"),
        ("CALIGNY,FR-P,France", "Caligny, France"),
        ("CUSTINES FCE,FR-M,France", "Custines, France"),
        ("LYON FIS R&D,France", "Lyon, France"),
        ("MAGNY VERNOIS,FR-I,France", "Magny Vernois, France"),
        ("NANTERRE HQ,FR-J,France", "Nanterre, France"),
        ("NANTERRE HQ,France", "Nanterre, France"),
        ("NOGENT SUR VERNISSON,FR-F,France", "Nogent Sur Vernisson, France"),
        ("NOGENT SUR VERNISSON,France", "Nogent Sur Vernisson, France"),
        ("PARIS TECH CENTER,FR-J,France", "Paris, France"),
        ("PARIS TECH CENTER,France", "Paris, France"),
    ],
)
def test_clean_forvia_location_all_real_formats(raw: str, expected: str):
    assert clean_forvia_location(raw) == expected


def test_forvia_preserves_city_and_marks_external_apply_redirect(monkeypatch):
    cfg = _sample_config()

    def _handler(url: str) -> _FakeResponse:
        if "/api/apply/v2/jobs?" in url:
            return _FakeResponse(
                200,
                {
                    "count": 2,
                    "positions": [
                        {
                            "id": 563087415746002,
                            "ats_job_id": "65374",
                            "name": "Responsable Amélioration Continue H/F",
                            "location": "CALIGNY,FR-P,France",
                            "locations": ["CALIGNY,FR-P,France"],
                            "t_create": 1775233007,
                            "canonicalPositionUrl": "https://jobs.faurecia.com/careers/job/563087415746002",
                        },
                        {
                            "id": 563087415999999,
                            "ats_job_id": "99999",
                            "name": "Digital Transformation Project Manager",
                            "location": "NANTERRE HQ,FR-J,France",
                            "locations": ["NANTERRE HQ,FR-J,France"],
                            "t_create": 1775233008,
                            "canonicalPositionUrl": "https://jobs.faurecia.com/careers/job/563087415999999",
                        },
                    ],
                },
            )
        if "/jobs/563087415746002?" in url:
            return _FakeResponse(
                200,
                {
                    "job_description": "<p>CDI amélioration continue à Caligny. Français et anglais.</p>",
                    "apply_redirect_url": (
                        "https://career2.successfactors.eu/careers?company=adpllcP3&career_job_req_id=65374"
                    ),
                },
            )
        if "/jobs/563087415999999?" in url:
            return _FakeResponse(
                200,
                {
                    "job_description": "<p>Lead digital transformation projects in Nanterre. English &amp; French.</p>",
                    "apply_redirect_url": "https://jobs.faurecia.com/careers/apply/563087415999999",
                },
            )
        raise AssertionError(url)

    monkeypatch.setattr(comp_base, "FetcherSession", lambda **kw: _FakeSession(_handler))

    offers, res = ForviaScraper().scrape_company(cfg)
    assert res.scanned == 2
    assert res.matched_listings == 2
    assert res.collected == 2
    assert res.status == "ok"

    by_id = {o.job_id: o for o in offers}
    assert set(by_id) == {"forvia-65374", "forvia-99999"}
    assert by_id["forvia-65374"].location == "Caligny, France"
    assert by_id["forvia-65374"].easy_apply == "No"
    assert by_id["forvia-65374"].source == "company:forvia"

    assert by_id["forvia-99999"].location == "Nanterre"
    assert by_id["forvia-99999"].easy_apply == "Yes"
    assert "English & French" in by_id["forvia-99999"].description


# ---------------------------------------------------------------------------
# Eightfold adapter tests
# ---------------------------------------------------------------------------


def test_eightfold_url_builders_and_parsers():
    assert build_eightfold_list_url(
        "https://jobs.faurecia.com/", "faurecia.com", start=10, num=10, location="France"
    ) == "https://jobs.faurecia.com/api/apply/v2/jobs?domain=faurecia.com&start=10&num=10&location=France"
    assert build_eightfold_detail_url(
        "https://jobs.faurecia.com/", "faurecia.com", 42
    ) == "https://jobs.faurecia.com/api/apply/v2/jobs/42?domain=faurecia.com"

    listing = parse_eightfold_listing(
        {
            "id": 42,
            "ats_job_id": "A-42",
            "name": "Product Owner",
            "location": "PARIS TECH CENTER,FR-J,France",
            "locations": ["PARIS TECH CENTER,FR-J,France"],
            "t_create": 1766000000,
        },
        ForviaScraper.meta,
    )
    assert listing is not None
    assert listing.url == "https://jobs.faurecia.com/careers/job/42"
    assert listing.extra["ats_job_id"] == "A-42"

    detail = parse_eightfold_detail(
        {"job_description": "<div><p>Hello &amp; world</p></div>", "apply_redirect_url": "https://ext.example/apply"}
    )
    assert detail.description == "Hello & world"
    assert detail.apply_url == "https://ext.example/apply"


def test_eightfold_pagination_by_len_positions_and_resume_skip(monkeypatch):
    cfg = _sample_config()
    requested: list[str] = []

    def _handler(url: str) -> _FakeResponse:
        requested.append(url)
        if "/api/apply/v2/jobs?" in url and "start=0" in url:
            return _FakeResponse(
                200,
                {
                    "count": 3,
                    "positions": [
                        {
                            "id": 1,
                            "name": "Product Manager",
                            "location": "PARIS,France",
                            "canonicalPositionUrl": "https://jobs.faurecia.com/careers/job/1",
                        },
                        {
                            "id": 2,
                            "name": "Stagiaire Production",
                            "location": "LYON,France",
                        },
                    ],
                },
            )
        if "/api/apply/v2/jobs?" in url and "start=2" in url:
            return _FakeResponse(
                200,
                {
                    "count": 3,
                    "positions": [
                        {
                            "id": 3,
                            "name": "Project Manager",
                            "location": "NANTERRE HQ,France",
                            "canonicalPositionUrl": "https://jobs.faurecia.com/careers/job/3",
                        }
                    ],
                },
            )
        if "/jobs/3?" in url:
            return _FakeResponse(
                200,
                {"job_description": "<p>Junior project manager role in Nanterre. English and French.</p>"},
            )
        raise AssertionError(url)

    monkeypatch.setattr(comp_base, "FetcherSession", lambda **kw: _FakeSession(_handler))

    offers, res = ForviaScraper().scrape_company(
        cfg,
        known_described_urls={"https://jobs.faurecia.com/careers/job/1"},
    )
    assert any("start=2" in u for u in requested)
    assert not any("/jobs/1?" in u for u in requested)
    assert res.scanned == 3
    assert res.matched_listings == 2
    assert res.skipped_known == 1
    assert res.collected == 1
    assert offers[0].job_id == "forvia-3"


def test_eightfold_listing_only_and_blocker_preserves_partial(monkeypatch):
    cfg = _sample_config()
    cfg.scraper.concurrency = 1
    requested: list[str] = []

    def _listing_handler(url: str) -> _FakeResponse:
        requested.append(url)
        return _FakeResponse(
            200,
            {
                "count": 1,
                "positions": [
                    {
                        "id": 77,
                        "name": "Product Manager",
                        "location": "PARIS,France",
                        "canonicalPositionUrl": "https://jobs.faurecia.com/careers/job/77",
                    }
                ],
            },
        )

    monkeypatch.setattr(comp_base, "FetcherSession", lambda **kw: _FakeSession(_listing_handler))
    offers, res = ForviaScraper().scrape_company(cfg, listing_only=True)
    assert len(requested) == 1
    assert len(offers) == 1
    assert offers[0].description == ""
    assert res.collected == 1

    def _blocker_handler(url: str) -> _FakeResponse:
        if "/api/apply/v2/jobs?" in url:
            return _FakeResponse(
                200,
                {
                    "count": 2,
                    "positions": [
                        {
                            "id": 10,
                            "name": "Product Manager",
                            "location": "PARIS,France",
                            "canonicalPositionUrl": "https://jobs.faurecia.com/careers/job/10",
                        },
                        {
                            "id": 11,
                            "name": "Project Manager",
                            "location": "LYON,France",
                            "canonicalPositionUrl": "https://jobs.faurecia.com/careers/job/11",
                        },
                    ],
                },
            )
        if "/jobs/10?" in url:
            return _FakeResponse(
                200,
                {"job_description": "<p>Junior Product Manager in Paris. English and French.</p>"},
            )
        if "/jobs/11?" in url:
            return _FakeResponse(429, "Too Many Requests")
        raise AssertionError(url)

    monkeypatch.setattr(comp_base, "FetcherSession", lambda **kw: _FakeSession(_blocker_handler))
    with pytest.raises(HumanInterventionRequiredError) as exc_info:
        ForviaScraper().scrape_company(cfg)
    assert len(exc_info.value.partial_offers) == 1
    assert exc_info.value.partial_offers[0].job_id == "forvia-10"


# ---------------------------------------------------------------------------
# Custom bespoke BaseCompanyScraper subclass test
# ---------------------------------------------------------------------------


def test_custom_company_scraper_inherits_full_pipeline(monkeypatch):
    cfg = _sample_config()

    class _BespokeOrange(BaseCompanyScraper):
        meta: ClassVar[CompanyMeta] = CompanyMeta(
            slug="orange",
            name="Orange",
            careers_url="https://orange.jobs",
            adapter="custom",
            base_url="https://orange.jobs",
        )

        def iter_listings(self, client: ScraplingHttpClient, config: SearchConfig, **kwargs) -> Iterator[RawListing]:
            yield RawListing(
                external_id="o1",
                title="Chef de projet Digital Transformation",
                url="https://orange.jobs/fr/jobs/o1",
                location="Paris",
                contract_type="CDI",
            )
            yield RawListing(
                external_id="o2",
                title="Senior Product Manager",
                url="https://orange.jobs/fr/jobs/o2",
                location="Paris",
                contract_type="CDI",
            )

        def fetch_detail(
            self, client: ScraplingHttpClient, listing: RawListing, config: SearchConfig
        ) -> Optional[RawJobDetail]:
            return RawJobDetail(
                description="Pilot digital transformation initiatives in Paris. 1-2 years experience. French and English.",
                apply_url="https://orange.jobs/apply/o1",
            )

    monkeypatch.setattr(comp_base, "FetcherSession", lambda **kw: _FakeSession(lambda u: _FakeResponse(200, "")))

    offers, res = _BespokeOrange().scrape_company(cfg)
    assert res.scanned == 2
    assert res.matched_listings == 1
    assert res.collected == 1
    assert offers[0].job_id == "orange-o1"
    assert offers[0].source == "company:orange"
    assert offers[0].easy_apply == "Yes"


# ---------------------------------------------------------------------------
# Runner orchestrator, health table & CLI tests
# ---------------------------------------------------------------------------


def test_runner_fault_isolation_and_health_table(monkeypatch):
    good_offer = JobOffer(
        job_id="forvia-99",
        source="company:forvia",
        title="Product Manager",
        company="Forvia",
        location="Nanterre, France",
        contract_type="CDI",
        posted_date="2026-12-20",
        url="https://jobs.faurecia.com/careers/job/99",
        description="Junior Product Manager role in Nanterre.",
        language="en",
        fetched_at="2026-12-20T12:00:00+00:00",
        content_hash="abc",
    )

    class _GoodSite(BaseCompanyScraper):
        meta: ClassVar[CompanyMeta] = CompanyMeta(
            slug="forvia",
            name="Forvia",
            careers_url="https://jobs.faurecia.com/careers",
            adapter="eightfold",
        )

        def iter_listings(self, client, config, **kwargs):
            return iter(())

        def scrape_company(self, config, **kwargs):
            return [good_offer], CompanyRunResult(
                slug="forvia", company="Forvia", adapter="eightfold", scanned=61, matched_listings=1, collected=1, elapsed_sec=1.2
            )

    class _BrokenSite(BaseCompanyScraper):
        meta: ClassVar[CompanyMeta] = CompanyMeta(
            slug="broken",
            name="Broken Co",
            careers_url="https://broken.example",
            adapter="custom",
        )

        def iter_listings(self, client, config, **kwargs):
            return iter(())

        def scrape_company(self, config, **kwargs):
            raise RuntimeError("network timeout")

    class _EmptySite(BaseCompanyScraper):
        meta: ClassVar[CompanyMeta] = CompanyMeta(
            slug="empty",
            name="Empty Co",
            careers_url="https://empty.example",
            adapter="custom",
        )

        def iter_listings(self, client, config, **kwargs):
            return iter(())

        def scrape_company(self, config, **kwargs):
            return [], CompanyRunResult(slug="empty", company="Empty Co", adapter="custom", scanned=0)

    import scrapers.companies.runner as runner_mod

    monkeypatch.setattr(
        runner_mod,
        "discover_companies",
        lambda: {"forvia": _GoodSite, "broken": _BrokenSite, "empty": _EmptySite},
    )

    cfg = _sample_config()
    cfg.scraper.concurrency = 1
    logs: list[str] = []
    runner = CompanySitesScraper(logger=logs.append)
    offers = runner.scrape(cfg)

    assert [o.job_id for o in offers] == ["forvia-99"]
    by_slug = {r.slug: r for r in runner.last_results}
    assert by_slug["broken"].status == "error"
    assert by_slug["forvia"].collected == 1
    table = format_company_health_table(runner.last_results)
    assert "WARN (0 scanned)" in table
    assert "error: network timeout" in table


def test_cli_list_companies_boards_and_company_filter(tmp_path: Path, monkeypatch, capsys):
    import main as cli_main

    cfg_file = tmp_path / "config.yaml"
    companies_file = tmp_path / "companies.yaml"
    companies_file.write_text(yaml.safe_dump({"companies": {"forvia": {"enabled": True}}}), encoding="utf-8")
    cfg_file.write_text(
        yaml.safe_dump(
            {
                "sources": ["hellowork", "jobteaser", "welcometothejungle", "ats_boards", "companies"],
                "companies_path": str(companies_file),
                "storage": {
                    "db_path": str(tmp_path / "jobs.db"),
                    "excel_path": str(tmp_path / "jobs.xlsx"),
                    "csv_path": str(tmp_path / "jobs.csv"),
                },
            }
        ),
        encoding="utf-8",
    )

    # --list-companies exits 0 without creating DB
    rc = cli_main.main(["--config", str(cfg_file), "--list-companies"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "forvia" in out
    assert "eightfold" in out
    assert not (tmp_path / "jobs.db").exists()

    # --source boards runs ONLY Part 1 job boards
    called_sources: list[str] = []

    def _make_stub(name: str):
        class _Stub:
            def scrape(self, config, **kwargs):
                called_sources.append(name)
                return []

        return _Stub

    for name in ("hellowork", "jobteaser", "welcometothejungle", "ats_boards", "companies"):
        monkeypatch.setitem(cli_main.SCRAPERS, name, _make_stub(name))

    rc = cli_main.main(["--config", str(cfg_file), "--source", "boards", "--dry-run"])
    assert rc == 0
    assert set(called_sources) == {"hellowork", "jobteaser", "welcometothejungle"}

    # --company narrows --source all to companies and passes parsed slugs
    seen_filter: list[str] = []

    class _CompaniesStub:
        def scrape(self, config, **kwargs):
            seen_filter.extend(config.company_filter)
            return []

    class _ShouldNotRun:
        def scrape(self, config, **kwargs):
            raise AssertionError("Non-company scraper should not run with --company")

    monkeypatch.setitem(cli_main.SCRAPERS, "companies", _CompaniesStub)
    monkeypatch.setitem(cli_main.SCRAPERS, "hellowork", _ShouldNotRun)

    rc = cli_main.main(
        ["--config", str(cfg_file), "--company", "forvia,orange", "--company", "forvia", "--dry-run"]
    )
    assert rc == 0
    assert seen_filter == ["forvia", "orange"]
