"""Comprehensive tests for the Part 2 direct company career-site architecture."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, ClassVar, Iterator, Optional

import pytest
import yaml

from shared.models import CompanyOverrideConfig, JobOffer, SearchConfig, load_config
from layers.scraping.base import HumanInterventionRequiredError, ScraplingHttpClient
from layers.scraping.companies import (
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
from layers.scraping.companies import base as comp_base
from layers.scraping.companies.adapters.eightfold import (
    build_eightfold_detail_url,
    build_eightfold_list_url,
    parse_eightfold_detail,
    parse_eightfold_listing,
)
from layers.scraping.companies.adapters.lever import (
    build_lever_list_url,
    normalize_lever_contract,
    parse_lever_listing,
)
from layers.scraping.companies.adapters.oracle_cloud import (
    build_oracle_detail_url,
    build_oracle_list_url,
    build_oracle_public_url,
    parse_oracle_detail,
    parse_oracle_listing,
)
from layers.scraping.companies.adapters.phenom import (
    build_phenom_detail_payload,
    build_phenom_search_payload,
    build_phenom_widgets_url,
    normalize_phenom_contract,
    parse_phenom_detail,
    parse_phenom_listing,
)
from layers.scraping.companies.adapters.smartrecruiters import (
    build_smartrecruiters_detail_url,
    build_smartrecruiters_list_url,
    normalize_smartrecruiters_contract,
    parse_smartrecruiters_detail,
    parse_smartrecruiters_listing,
)
from layers.scraping.companies.adapters.successfactors import (
    build_successfactors_search_url,
    clean_successfactors_location,
    parse_successfactors_date,
    parse_successfactors_detail,
    parse_successfactors_listings,
    parse_successfactors_total,
)
from layers.scraping.companies.adapters.teamtailor import (
    build_teamtailor_list_url,
    parse_teamtailor_detail,
    parse_teamtailor_listings,
)
from layers.scraping.companies.adapters.workday import (
    build_workday_detail_url,
    build_workday_list_url,
    build_workday_public_url,
    build_workday_search_payload,
    parse_workday_detail,
    parse_workday_listing,
    parse_workday_posted_on,
    resolve_workday_location_facet,
)
from layers.scraping.companies.sites.adient import AdientScraper, clean_adient_location
from layers.scraping.companies.sites.antolin import AntolinScraper
from layers.scraping.companies.sites.aptiv import AptivScraper, clean_aptiv_location
from layers.scraping.companies.sites.aumovio import AumovioScraper
from layers.scraping.companies.sites.astemo import AstemoScraper, parse_astemo_detail, parse_astemo_listings
from layers.scraping.companies.sites.autoliv import AutolivScraper
from layers.scraping.companies.sites.borgwarner import BorgWarnerScraper
from layers.scraping.companies.sites.bosch import BoschScraper
from layers.scraping.companies.sites.constellium import ConstelliumScraper
from layers.scraping.companies.sites.delfingen import DelfingenScraper
from layers.scraping.companies.sites.denso import DensoScraper
from layers.scraping.companies.sites.forvia import ForviaScraper, clean_forvia_location
from layers.scraping.companies.sites.garrett import GarrettScraper
from layers.scraping.companies.sites.knorr_bremse import KnorrBremseScraper
from layers.scraping.companies.sites.lear import LearScraper
from layers.scraping.companies.sites.magna import MagnaScraper
from layers.scraping.companies.sites.mahle import MahleScraper
from layers.scraping.companies.sites.marelli import MarelliScraper
from layers.scraping.companies.sites.michelin import MichelinScraper
from layers.scraping.companies.sites.motherson import MothersonScraper, parse_motherson_detail, parse_motherson_listings
from layers.scraping.companies.sites.novares import NovaresScraper
from layers.scraping.companies.sites.nxp import NxpScraper
from layers.scraping.companies.sites.opmobility import OpmobilityScraper
from layers.scraping.companies.sites.orange import OrangeScraper, clean_orange_location
from layers.scraping.companies.sites.phinia import PhiniaScraper, clean_phinia_location
from layers.scraping.companies.sites.purflux import PurfluxScraper, clean_purflux_location, parse_purflux_listings
from layers.scraping.companies.sites.renault import RenaultScraper
from layers.scraping.companies.sites.saint_gobain import SaintGobainScraper
from layers.scraping.companies.sites.schaeffler import SchaefflerScraper
from layers.scraping.companies.sites.skf import SkfScraper
from layers.scraping.companies.sites.sogefi import SogefiScraper
from layers.scraping.companies.sites.te_connectivity import TeConnectivityScraper, parse_te_sitemap_listings
from layers.scraping.companies.sites.tenneco import TennecoScraper
from layers.scraping.companies.sites.treves import TrevesScraper, parse_treves_listings
from layers.scraping.companies.sites.valeo import ValeoScraper, clean_valeo_location
from layers.scraping.companies.sites.verkor import VerkorScraper
from layers.scraping.companies.sites.zf import ZfScraper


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


def test_eightfold_blocker_preserves_partial(monkeypatch):
    cfg = _sample_config(
        keywords=["Product", "Project Manager", "Chef de projet", "Digital Transformation", "Amélioration continue"]
    )
    cfg.scraper.concurrency = 1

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

    import layers.scraping.companies.runner as runner_mod

    monkeypatch.setattr(
        runner_mod,
        "discover_companies",
        lambda: {"forvia": _GoodSite, "broken": _BrokenSite, "empty": _EmptySite},
    )

    cfg = _sample_config(
        keywords=["Product", "Project Manager", "Chef de projet", "Digital Transformation", "Amélioration continue"]
    )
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
    assert "marelli" in out
    assert "bosch" in out
    assert "zf" in out
    assert "autoliv" in out
    assert "teamtailor" in out
    assert "garrett" in out
    assert "oracle_cloud" in out
    assert "phinia" in out
    assert "valeo" in out
    assert "orange" in out
    assert "phenom" in out
    assert "adient" in out
    assert "antolin" in out
    assert "successfactors" in out
    assert "aptiv" in out
    assert "workday" in out
    assert "aumovio" in out
    assert "smartrecruiters" in out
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


# ---------------------------------------------------------------------------
# Phenom People adapter & Orange direct company scraper tests
# ---------------------------------------------------------------------------


class _FakePostSession:
    def __init__(self, post_handler) -> None:
        self._post_handler = post_handler

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None

    def get(self, url: str) -> _FakeResponse:
        raise AssertionError(f"Unexpected GET {url}")

    def post(self, url: str, json: Any = None, headers: Optional[dict[str, str]] = None) -> _FakeResponse:
        return self._post_handler(url, json, headers)


def test_registry_auto_discovers_orange():
    discovered = discover_companies()
    assert "orange" in discovered
    assert get_company_class("orange") is OrangeScraper
    assert any(cls is OrangeScraper for cls in list_company_classes())


def test_scrapling_http_client_post_json_and_blocker():
    captured: list[tuple[str, Any, Optional[dict[str, str]]]] = []

    def _handler(url: str, body: Any, headers: Optional[dict[str, str]]) -> _FakeResponse:
        captured.append((url, body, headers))
        if "blocked" in url:
            return _FakeResponse(429, "Too Many Requests")
        return _FakeResponse(200, {"ok": True, "echo": body})

    with ScraplingHttpClient(
        session_factory=lambda **kw: _FakePostSession(_handler),
        headers={"Accept": "application/json"},
        timeout_sec=10.0,
        min_delay_sec=0.0,
        max_delay_sec=0.0,
        source_label="test:post",
    ) as client:
        data = client.post_json("https://orange.jobs/widgets", json_body={"ddoKey": "refineSearch"})
        assert data == {"ok": True, "echo": {"ddoKey": "refineSearch"}}
        assert captured[0][0] == "https://orange.jobs/widgets"
        assert captured[0][1] == {"ddoKey": "refineSearch"}
        assert captured[0][2] is not None
        assert captured[0][2]["Content-Type"] == "application/json"
        assert captured[0][2]["Accept"] == "application/json"

        with pytest.raises(HumanInterventionRequiredError, match="HTTP 429"):
            client.post_json("https://orange.jobs/blocked", json_body={"x": 1})


def test_phenom_builders_and_parsers():
    assert build_phenom_widgets_url("https://orange.jobs/") == "https://orange.jobs/widgets"
    assert build_phenom_widgets_url("https://orange.jobs", "api/widgets") == "https://orange.jobs/api/widgets"

    search_body = build_phenom_search_payload(
        lang="fr_fr",
        country="fr",
        from_offset=100,
        size=100,
        selected_fields={"country": ["FRANCE"]},
    )
    assert search_body["ddoKey"] == "refineSearch"
    assert search_body["from"] == 100
    assert search_body["size"] == 100
    assert search_body["selected_fields"] == {"country": ["FRANCE"]}

    detail_body = build_phenom_detail_payload(
        lang="fr_fr",
        country="fr",
        job_seq_no="OYVOCZGBCTS202656272EXTERNALFRFR",
    )
    assert detail_body == {
        "lang": "fr_fr",
        "deviceType": "desktop",
        "country": "fr",
        "pageName": "job",
        "ddoKey": "jobDetail",
        "jobSeqNo": "OYVOCZGBCTS202656272EXTERNALFRFR",
        "siteType": "external",
    }

    assert normalize_phenom_contract("CDI") == "CDI"
    assert normalize_phenom_contract("CDD") == "CDD"
    assert normalize_phenom_contract("Stage") == "Stage"
    assert normalize_phenom_contract("Apprentissage") == "Alternance"
    assert normalize_phenom_contract("Autre") == ""
    assert normalize_phenom_contract("Non spécifié") == ""

    listing = parse_phenom_listing(
        {
            "jobId": "CTS-2026-56272",
            "reqId": "CTS-2026-56272",
            "jobSeqNo": "OYVOCZGBCTS202656272EXTERNALFRFR",
            "title": "Chef de projet Digital Transformation",
            "location": "CHÂTILLON,FRANCE",
            "multi_location": ["CHÂTILLON,FRANCE", "PARIS,FRANCE"],
            "contractType": "CDI",
            "postedDate": "2026-12-17T13:23:55.000+0000",
            "descriptionTeaser": "A very long teaser description that must never replace the full description.",
            "category": "IT & Ingénierie",
            "company": "Orange SA",
            "workModel": "Hybride",
            "externalApply": False,
        },
        OrangeScraper.meta,
        job_url_prefix="https://orange.jobs/fr/fr/job",
    )
    assert listing is not None
    assert listing.url == "https://orange.jobs/fr/fr/job/CTS-2026-56272"
    assert listing.description == ""
    assert listing.extra["job_seq_no"] == "OYVOCZGBCTS202656272EXTERNALFRFR"
    assert listing.extra["external_apply"] is False

    detail = parse_phenom_detail(
        {
            "jobDetail": {
                "data": {
                    "job": {
                        "description": "<p>Full role description &amp; missions.</p>",
                        "contractType": "CDI",
                        "location": "CHÂTILLON,FRANCE",
                        "postedDate": "2026-12-17T13:23:55.000+0000",
                        "applyUrl": "https://careers-jobin.icims.com/jobs/1/login",
                        "workModel": "Hybride",
                    }
                }
            }
        }
    )
    assert detail.description == "Full role description & missions."
    assert detail.contract_type == "CDI"
    assert detail.apply_url == "https://careers-jobin.icims.com/jobs/1/login"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("PARIS 13E ARRONDISSEMENT,FRANCE", "Paris 13e Arrondissement, France"),
        ("CHÂTILLON,FRANCE", "Châtillon, France"),
        ("CESSON-SÉVIGNÉ,FRANCE", "Cesson-Sévigné, France"),
        ("AIX-EN-PROVENCE,FRANCE", "Aix-en-Provence, France"),
        ("FLEURY-LES-AUBRAIS,FRANCE", "Fleury-les-Aubrais, France"),
        ("DRAGUIGNAN (83), PROVENCE-COTE D'AZUR, FRANCE", "Draguignan, France"),
        ("GIVORS (69), AUVERGNE-RHÔNE-ALPES, FRANCE", "Givors, France"),
        ("NON SPÉCIFIÉ,FRANCE", "France"),
        ("COPENHAGEN,DENMARK", "Copenhagen, Denmark"),
    ],
)
def test_clean_orange_location_real_formats(raw: str, expected: str):
    assert clean_orange_location(raw) == expected


def test_orange_scrape_company_pagination_filters_and_easy_apply(monkeypatch):
    cfg = _sample_config(
        keywords=["Product", "Project Manager", "Chef de projet", "Digital Transformation", "Amélioration continue"]
    )
    cfg.scraper.concurrency = 1
    seen_payloads: list[dict[str, Any]] = []

    def _handler(url: str, body: dict[str, Any], headers: Optional[dict[str, str]]) -> _FakeResponse:
        assert url == "https://orange.jobs/widgets"
        seen_payloads.append(body)
        ddo = body.get("ddoKey")
        if ddo == "refineSearch":
            assert body["selected_fields"] == {"country": ["FRANCE"]}
            offset = body["from"]
            if offset == 0:
                return _FakeResponse(
                    200,
                    {
                        "refineSearch": {
                            "totalHits": 5,
                            "data": {
                                "jobs": [
                                    {
                                        "jobId": "CTS-2026-100",
                                        "reqId": "CTS-2026-100",
                                        "jobSeqNo": "SEQ100",
                                        "title": "Chef de projet Digital Transformation",
                                        "location": "CHÂTILLON,FRANCE",
                                        "contractType": "CDI",
                                        "postedDate": "2026-12-20T10:00:00.000+0000",
                                        "descriptionTeaser": "Long teaser should still trigger detail fetch call.",
                                        "externalApply": False,
                                    },
                                    {
                                        "jobId": "STG-2026-200",
                                        "reqId": "STG-2026-200",
                                        "jobSeqNo": "SEQ200",
                                        "title": "Product Manager",
                                        "location": "PARIS,FRANCE",
                                        "contractType": "Stage",
                                    },
                                    {
                                        "jobId": "SR-2026-300",
                                        "reqId": "SR-2026-300",
                                        "jobSeqNo": "SEQ300",
                                        "title": "Senior Product Manager",
                                        "location": "LYON,FRANCE",
                                        "contractType": "CDI",
                                    },
                                ]
                            },
                        }
                    },
                )
            if offset == 3:
                return _FakeResponse(
                    200,
                    {
                        "refineSearch": {
                            "totalHits": 5,
                            "data": {
                                "jobs": [
                                    {
                                        "jobId": "IOS-2026-400",
                                        "reqId": "IOS-2026-400",
                                        "jobSeqNo": "SEQ400",
                                        "title": "Digital Transformation Project Manager",
                                        "location": "PARIS 13E ARRONDISSEMENT,FRANCE",
                                        "contractType": "CDI",
                                        "postedDate": "2026-12-21T10:00:00.000+0000",
                                        "applyUrl": "https://careers-jobin.icims.com/jobs/400/login",
                                        "externalApply": True,
                                    },
                                    {
                                        "jobId": "KNOWN-2026-500",
                                        "reqId": "KNOWN-2026-500",
                                        "jobSeqNo": "SEQ500",
                                        "title": "Product Manager",
                                        "location": "NANTES,FRANCE",
                                        "contractType": "CDI",
                                    },
                                ]
                            },
                        }
                    },
                )
            raise AssertionError(f"Unexpected offset: {offset}")

        if ddo == "jobDetail":
            seq = body["jobSeqNo"]
            if seq == "SEQ100":
                return _FakeResponse(
                    200,
                    {
                        "jobDetail": {
                            "data": {
                                "job": {
                                    "description": "<p>CDI chef de projet transformation digitale à Châtillon. Français et anglais.</p>",
                                    "contractType": "CDI",
                                    "applyUrl": None,
                                }
                            }
                        }
                    },
                )
            if seq == "SEQ400":
                return _FakeResponse(
                    200,
                    {
                        "jobDetail": {
                            "data": {
                                "job": {
                                    "description": "<p>Junior Digital Transformation Project Manager in Paris. English &amp; French.</p>",
                                    "contractType": "CDI",
                                    "applyUrl": "https://careers-jobin.icims.com/jobs/400/login",
                                }
                            }
                        }
                    },
                )
            raise AssertionError(f"Unexpected detail seq: {seq}")

        raise AssertionError(f"Unexpected ddoKey: {ddo}")

    monkeypatch.setattr(comp_base, "FetcherSession", lambda **kw: _FakePostSession(_handler))

    offers, res = OrangeScraper().scrape_company(
        cfg,
        known_described_urls={"https://orange.jobs/fr/fr/job/KNOWN-2026-500"},
    )
    assert res.scanned == 5
    assert res.matched_listings == 3
    assert res.skipped_known == 1
    assert res.collected == 2
    assert res.status == "ok"

    search_offsets = [p["from"] for p in seen_payloads if p["ddoKey"] == "refineSearch"]
    assert search_offsets == [0, 3]
    detail_seqs = {p["jobSeqNo"] for p in seen_payloads if p["ddoKey"] == "jobDetail"}
    assert detail_seqs == {"SEQ100", "SEQ400"}

    by_id = {o.job_id: o for o in offers}
    assert set(by_id) == {"orange-CTS-2026-100", "orange-IOS-2026-400"}
    assert by_id["orange-CTS-2026-100"].source == "company:orange"
    assert by_id["orange-CTS-2026-100"].easy_apply == "Yes"
    assert by_id["orange-CTS-2026-100"].location == "Chatillon"

    assert by_id["orange-IOS-2026-400"].source == "company:orange"
    assert by_id["orange-IOS-2026-400"].easy_apply == "No"
    assert by_id["orange-IOS-2026-400"].location == "Paris"
    assert "English & French" in by_id["orange-IOS-2026-400"].description


def test_orange_blocker_preserves_partial(monkeypatch):
    cfg = _sample_config(
        keywords=["Product", "Project Manager", "Chef de projet", "Digital Transformation", "Amélioration continue"]
    )
    cfg.scraper.concurrency = 1

    def _handler(url: str, body: dict[str, Any], headers: Optional[dict[str, str]]) -> _FakeResponse:
        if body["ddoKey"] == "refineSearch":
            return _FakeResponse(
                200,
                {
                    "refineSearch": {
                        "totalHits": 2,
                        "data": {
                            "jobs": [
                                {
                                    "jobId": "CTS-1",
                                    "reqId": "CTS-1",
                                    "jobSeqNo": "SEQ1",
                                    "title": "Product Manager",
                                    "location": "PARIS,FRANCE",
                                    "contractType": "CDI",
                                },
                                {
                                    "jobId": "CTS-2",
                                    "reqId": "CTS-2",
                                    "jobSeqNo": "SEQ2",
                                    "title": "Project Manager",
                                    "location": "LYON,FRANCE",
                                    "contractType": "CDI",
                                },
                            ]
                        },
                    }
                },
            )
        if body["jobSeqNo"] == "SEQ1":
            return _FakeResponse(
                200,
                {
                    "jobDetail": {
                        "data": {
                            "job": {
                                "description": "<p>Junior Product Manager in Paris. English and French.</p>"
                            }
                        }
                    }
                },
            )
        if body["jobSeqNo"] == "SEQ2":
            return _FakeResponse(429, "Too Many Requests")
        raise AssertionError(body)

    monkeypatch.setattr(comp_base, "FetcherSession", lambda **kw: _FakePostSession(_handler))
    with pytest.raises(HumanInterventionRequiredError) as exc_info:
        OrangeScraper().scrape_company(cfg)
    assert len(exc_info.value.partial_offers) == 1
    assert exc_info.value.partial_offers[0].job_id == "orange-CTS-1"


# ---------------------------------------------------------------------------
# Workday CXS adapter & Aptiv direct company scraper tests
# ---------------------------------------------------------------------------


class _FakeMixedSession:
    def __init__(self, get_handler, post_handler) -> None:
        self._get_handler = get_handler
        self._post_handler = post_handler

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None

    def get(self, url: str) -> _FakeResponse:
        return self._get_handler(url)

    def post(
        self,
        url: str,
        json: Any = None,
        headers: Optional[dict[str, str]] = None,
    ) -> _FakeResponse:
        return self._post_handler(url, json, headers)


def test_registry_auto_discovers_aptiv():
    discovered = discover_companies()
    assert "aptiv" in discovered
    assert get_company_class("aptiv") is AptivScraper
    assert any(cls is AptivScraper for cls in list_company_classes())


def test_workday_builders_facets_and_parsers():
    from datetime import date

    assert (
        build_workday_list_url("https://aptiv.wd5.myworkdayjobs.com/", "aptiv", "APTIV_CAREERS")
        == "https://aptiv.wd5.myworkdayjobs.com/wday/cxs/aptiv/APTIV_CAREERS/jobs"
    )
    assert (
        build_workday_detail_url(
            "https://aptiv.wd5.myworkdayjobs.com/",
            "aptiv",
            "APTIV_CAREERS",
            "/job/Epernon-France/IT-Manager_J000679065",
        )
        == "https://aptiv.wd5.myworkdayjobs.com/wday/cxs/aptiv/APTIV_CAREERS/job/Epernon-France/IT-Manager_J000679065"
    )
    assert (
        build_workday_public_url(
            "https://aptiv.wd5.myworkdayjobs.com/",
            "APTIV_CAREERS",
            "/job/Epernon-France/IT-Manager_J000679065",
        )
        == "https://aptiv.wd5.myworkdayjobs.com/APTIV_CAREERS/job/Epernon-France/IT-Manager_J000679065"
    )

    body = build_workday_search_payload(offset=20, limit=100, applied_facets={"Country": ["fr-id"]})
    assert body == {
        "appliedFacets": {"Country": ["fr-id"]},
        "limit": 20,
        "offset": 20,
        "searchText": "",
    }

    ref = date(2026, 12, 24)
    assert parse_workday_posted_on("Posted Today", today=ref) == "2026-12-24"
    assert parse_workday_posted_on("Posted Yesterday", today=ref) == "2026-12-23"
    assert parse_workday_posted_on("Posted 10 Days Ago", today=ref) == "2026-12-14"
    assert parse_workday_posted_on("Posted 30+ Days Ago", today=ref) == ""

    # Top-level Country facet match
    status, resolved = resolve_workday_location_facet(
        [
            {
                "facetParameter": "Country",
                "descriptor": "Country",
                "values": [
                    {"id": "us-id", "descriptor": "United States"},
                    {"id": "fr-id", "descriptor": "France"},
                ],
            }
        ],
        "France",
    )
    assert (status, resolved) == ("matched", {"Country": ["fr-id"]})

    # Nested locationHierarchy -> locationCountry facet match
    status, resolved = resolve_workday_location_facet(
        [
            {
                "facetParameter": "locationHierarchy",
                "descriptor": "Locations",
                "values": [
                    {
                        "facetParameter": "locationCountry",
                        "descriptor": "Country",
                        "values": [{"id": "nested-fr", "descriptor": "France"}],
                    }
                ],
            }
        ],
        "France",
    )
    assert (status, resolved) == ("matched", {"locationCountry": ["nested-fr"]})

    # City match in Location facet
    status, resolved = resolve_workday_location_facet(
        [
            {
                "facetParameter": "Location",
                "descriptor": "Location",
                "values": [
                    {"id": "ep-id", "descriptor": "Epernon, France"},
                    {"id": "vil-id", "descriptor": "Villepinte, France"},
                    {"id": "bl-id", "descriptor": "Bangalore, India"},
                ],
            }
        ],
        "France",
    )
    assert (status, resolved) == ("matched", {"Location": ["ep-id", "vil-id"]})

    # Facet exists but no match -> no_match
    status, resolved = resolve_workday_location_facet(
        [
            {
                "facetParameter": "Country",
                "descriptor": "Country",
                "values": [{"id": "us-id", "descriptor": "United States"}],
            }
        ],
        "France",
    )
    assert (status, resolved) == ("no_match", {})

    # No country/location facets -> fallback_search
    status, resolved = resolve_workday_location_facet(
        [{"facetParameter": "workerSubType", "descriptor": "Job Type", "values": []}],
        "France",
    )
    assert (status, resolved) == ("fallback_search", {})

    # Normal listing
    l_norm = parse_workday_listing(
        {
            "title": "Responsable de la transformation numérique (H/F)",
            "externalPath": "/job/Epernon-France/IT-Manager_J000679065",
            "locationsText": "Epernon, France",
            "postedOn": "Posted 30+ Days Ago",
            "bulletFields": ["J000679065"],
        },
        AptivScraper.meta,
        site="APTIV_CAREERS",
        applied_location="France",
    )
    assert l_norm is not None
    assert l_norm.external_id == "J000679065"
    assert l_norm.description == ""
    assert l_norm.posted_date == ""
    assert l_norm.location == "Epernon, France"
    assert l_norm.url == "https://aptiv.wd5.myworkdayjobs.com/APTIV_CAREERS/job/Epernon-France/IT-Manager_J000679065"

    # Multi-location "2 Locations" fallback from externalPath
    l_multi = parse_workday_listing(
        {
            "title": "Product Manager",
            "externalPath": "/job/Epernon-France/Product-Manager_J000700001",
            "locationsText": "2 Locations",
            "postedOn": "Posted 5 Days Ago",
        },
        AptivScraper.meta,
        site="APTIV_CAREERS",
        applied_location="France",
    )
    assert l_multi is not None
    assert l_multi.external_id == "J000700001"
    assert l_multi.location == "Epernon France"
    assert l_multi.all_locations == ("France",)

    # Detail parsing
    detail = parse_workday_detail(
        {
            "jobPostingInfo": {
                "jobDescription": "<p>CDI mission &amp; roadmap.</p>",
                "startDate": "2026-03-20",
                "location": "Epernon, France",
                "externalUrl": "https://aptiv.wd5.myworkdayjobs.com/APTIV_CAREERS/job/Epernon-France/IT-Manager_J000679065",
                "remoteType": "Hybrid",
            }
        }
    )
    assert detail.description == "CDI mission & roadmap."
    assert detail.posted_date == "2026-03-20"
    assert detail.work_mode == "Hybrid"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Epernon, France", "Epernon, France"),
        ("Villepinte, France", "Villepinte, France"),
        ("FRA France Home Office - WR", "France (Home Office)"),
        ("FRA Epernon - MFG", "Epernon, France"),
        ("Bangalore, India", "Bangalore, India"),
    ],
)
def test_clean_aptiv_location_real_formats(raw: str, expected: str):
    assert clean_aptiv_location(raw) == expected


def test_aptiv_scrape_company_facet_pagination_and_details(monkeypatch):
    cfg = _sample_config(
        keywords=[
            "Product",
            "Project Manager",
            "Digital Transformation",
            "Transformation numérique",
            "Amélioration continue",
        ]
    )
    cfg.scraper.concurrency = 1
    post_calls: list[dict[str, Any]] = []
    get_calls: list[str] = []

    def _post_handler(url: str, body: dict[str, Any], headers: Optional[dict[str, str]]) -> _FakeResponse:
        assert url == "https://aptiv.wd5.myworkdayjobs.com/wday/cxs/aptiv/APTIV_CAREERS/jobs"
        post_calls.append(body)
        if body["limit"] == 1 and not body["appliedFacets"]:
            return _FakeResponse(
                200,
                {
                    "total": 817,
                    "jobPostings": [],
                    "facets": [
                        {
                            "facetParameter": "Country",
                            "descriptor": "Country",
                            "values": [
                                {"id": "us-id", "descriptor": "United States", "count": 200},
                                {"id": "54c5b6971ffb4bf0b116fe7651ec789a", "descriptor": "France", "count": 4},
                            ],
                        }
                    ],
                },
            )
        assert body["appliedFacets"] == {"Country": ["54c5b6971ffb4bf0b116fe7651ec789a"]}
        if body["offset"] == 0:
            return _FakeResponse(
                200,
                {
                    "total": 4,
                    "jobPostings": [
                        {
                            "title": "Responsable de la transformation numérique (H/F)",
                            "externalPath": "/job/Epernon-France/IT-Manager_J000679065",
                            "locationsText": "Epernon, France",
                            "postedOn": "Posted 30+ Days Ago",
                            "bulletFields": ["J000679065"],
                        },
                        {
                            "title": "Apprentice Product Manager",
                            "externalPath": "/job/Epernon-France/Apprentice-PM_J000698710",
                            "locationsText": "Epernon, France",
                            "postedOn": "Posted 30+ Days Ago",
                            "bulletFields": ["J000698710"],
                        },
                    ],
                },
            )
        if body["offset"] == 2:
            # Simulate Workday returning total=0 on offset > 0!
            return _FakeResponse(
                200,
                {
                    "total": 0,
                    "jobPostings": [
                        {
                            "title": "Senior Product Manager",
                            "externalPath": "/job/Villepinte-France/Senior-PM_J000700001",
                            "locationsText": "Villepinte, France",
                            "postedOn": "Posted 10 Days Ago",
                            "bulletFields": ["J000700001"],
                        },
                        {
                            "title": "Product Manager",
                            "externalPath": "/job/Villepinte-France/Product-Manager_J000705053",
                            "locationsText": "Villepinte, France",
                            "postedOn": "Posted 10 Days Ago",
                            "bulletFields": ["J000705053"],
                        },
                    ],
                },
            )
        raise AssertionError(f"Unexpected body: {body}")

    def _get_handler(url: str) -> _FakeResponse:
        get_calls.append(url)
        if url.endswith("/job/Epernon-France/IT-Manager_J000679065"):
            return _FakeResponse(
                200,
                {
                    "jobPostingInfo": {
                        "jobDescription": "<p>CDI transformation numérique à Epernon. Français et anglais.</p>",
                        "startDate": "2026-03-20",
                        "location": "Epernon, France",
                        "externalUrl": "https://aptiv.wd5.myworkdayjobs.com/APTIV_CAREERS/job/Epernon-France/IT-Manager_J000679065",
                    }
                },
            )
        raise AssertionError(f"Unexpected GET: {url}")

    monkeypatch.setattr(
        comp_base,
        "FetcherSession",
        lambda **kw: _FakeMixedSession(_get_handler, _post_handler),
    )

    scraper = AptivScraper()
    offers, res = scraper.scrape_company(
        cfg,
        known_described_urls={
            "https://aptiv.wd5.myworkdayjobs.com/APTIV_CAREERS/job/Villepinte-France/Product-Manager_J000705053"
        },
    )
    assert res.scanned == 4
    assert res.matched_listings == 2
    assert res.skipped_known == 1
    assert res.collected == 1
    assert res.status == "ok"
    assert [c["offset"] for c in post_calls[1:]] == [0, 2]
    assert len(get_calls) == 1

    offer = offers[0]
    assert offer.job_id == "aptiv-J000679065"
    assert offer.source == "company:aptiv"
    assert offer.posted_date == "2026-03-20"
    assert offer.easy_apply == "Yes"
    assert offer.location == "Epernon, France"


def test_aptiv_blocker_preserves_partial(monkeypatch):
    cfg = _sample_config(
        keywords=["Product", "Project Manager", "Chef de projet", "Digital Transformation", "Amélioration continue"]
    )
    cfg.scraper.concurrency = 1

    def _post_handler(url: str, body: dict[str, Any], headers: Optional[dict[str, str]]) -> _FakeResponse:
        if body["limit"] == 1:
            return _FakeResponse(
                200,
                {
                    "total": 2,
                    "jobPostings": [],
                    "facets": [
                        {
                            "facetParameter": "Country",
                            "descriptor": "Country",
                            "values": [{"id": "fr-id", "descriptor": "France"}],
                        }
                    ],
                },
            )
        return _FakeResponse(
            200,
            {
                "total": 2,
                "jobPostings": [
                    {
                        "title": "Product Manager",
                        "externalPath": "/job/Epernon-France/PM-1_J1",
                        "locationsText": "Epernon, France",
                        "bulletFields": ["J1"],
                    },
                    {
                        "title": "Project Manager",
                        "externalPath": "/job/Epernon-France/PM-2_J2",
                        "locationsText": "Epernon, France",
                        "bulletFields": ["J2"],
                    },
                ],
            },
        )

    def _get_handler(url: str) -> _FakeResponse:
        if url.endswith("_J1"):
            return _FakeResponse(
                200,
                {
                    "jobPostingInfo": {
                        "jobDescription": "<p>Junior Product Manager in Epernon. English and French.</p>",
                        "startDate": "2026-12-14",
                    }
                },
            )
        if url.endswith("_J2"):
            return _FakeResponse(429, "Too Many Requests")
        raise AssertionError(url)

    monkeypatch.setattr(
        comp_base,
        "FetcherSession",
        lambda **kw: _FakeMixedSession(_get_handler, _post_handler),
    )

    with pytest.raises(HumanInterventionRequiredError) as exc_info:
        AptivScraper().scrape_company(cfg)
    assert len(exc_info.value.partial_offers) == 1
    assert exc_info.value.partial_offers[0].job_id == "aptiv-J1"


# ---------------------------------------------------------------------------
# SmartRecruiters direct-company adapter & AUMOVIO scraper tests
# ---------------------------------------------------------------------------


def test_registry_auto_discovers_aumovio():
    discovered = discover_companies()
    assert "aumovio" in discovered
    assert get_company_class("aumovio") is AumovioScraper
    assert any(cls is AumovioScraper for cls in list_company_classes())


def test_smartrecruiters_builders_and_parsers():
    assert (
        build_smartrecruiters_list_url("Aumovio", offset=100, limit=200, country="fr")
        == "https://api.smartrecruiters.com/v1/companies/Aumovio/postings?limit=100&offset=100&country=fr"
    )
    assert (
        build_smartrecruiters_detail_url("Aumovio", "744000167895469")
        == "https://api.smartrecruiters.com/v1/companies/Aumovio/postings/744000167895469"
    )

    # Title cues must override SmartRecruiters' misleading "Full-time" label.
    assert normalize_smartrecruiters_contract("Full-time", "UI/UX Designer (H/F) - Stage") == "Stage"
    assert normalize_smartrecruiters_contract("Full-time", "Chargé ADV (H/F) - Alternance") == "Alternance"
    assert normalize_smartrecruiters_contract("Full-time", "Business Development Manager") == "CDI"
    assert normalize_smartrecruiters_contract("Contract", "Project Coordinator") == "CDD"

    listing = parse_smartrecruiters_listing(
        {
            "id": "744000167895469",
            "refNumber": "REF82271H",
            "name": "Business Development & Sales Manager - Defense & Security (H/F)",
            "location": {"city": "Toulouse", "country": "fr"},
            "typeOfEmployment": {"id": "permanent", "label": "Full-time"},
            "releasedDate": "2026-12-18T14:15:20.482Z",
            "department": {"label": "Sales"},
            "company": {"name": "Aumovio"},
        },
        AumovioScraper.meta,
        sr_slug="Aumovio",
    )
    assert listing is not None
    assert listing.description == ""
    assert listing.location == "Toulouse, France"
    assert listing.contract_type == "CDI"
    assert listing.posted_date == "2026-12-18"
    assert listing.url == "https://jobs.smartrecruiters.com/Aumovio/744000167895469"
    assert listing.extra["ref_number"] == "REF82271H"

    detail = parse_smartrecruiters_detail(
        {
            "name": "Business Development Manager",
            "typeOfEmployment": {"label": "Full-time"},
            "releasedDate": "2026-12-18T14:15:20.482Z",
            "applyUrl": "https://jobs.smartrecruiters.com/Aumovio/744000167895469?oga=true",
            "jobAd": {
                "sections": {
                    "companyDescription": {"title": "Company", "text": "<p>AUMOVIO mobility.</p>"},
                    "jobDescription": {"title": "Role", "text": "<p>Lead sales &amp; growth.</p>"},
                    "qualifications": {"title": "Profile", "text": "<p>French &amp; English.</p>"},
                    "additionalInformation": {"title": "Extra", "text": "<p>Hybrid Toulouse.</p>"},
                }
            },
        }
    )
    assert "Company\nAUMOVIO mobility." in detail.description
    assert "Role\nLead sales & growth." in detail.description
    assert "Profile\nFrench & English." in detail.description
    assert "Extra\nHybrid Toulouse." in detail.description
    assert detail.posted_date == "2026-12-18"
    assert detail.apply_url == "https://jobs.smartrecruiters.com/Aumovio/744000167895469?oga=true"


def test_aumovio_scrape_company_pagination_filters_and_details(monkeypatch):
    cfg = _sample_config(
        keywords=["Product", "Business Developer", "Project Manager", "Business Development"]
    )
    cfg.scraper.concurrency = 1
    seen_urls: list[str] = []

    def _handler(url: str) -> _FakeResponse:
        seen_urls.append(url)
        if "/postings?" in url and "offset=0" in url:
            assert "country=fr" in url
            return _FakeResponse(
                200,
                {
                    "totalFound": 3,
                    "content": [
                        {
                            "id": "744000167895469",
                            "refNumber": "REF82271H",
                            "name": "Business Development & Sales Manager (H/F)",
                            "location": {"city": "Toulouse", "country": "fr"},
                            "typeOfEmployment": {"label": "Full-time"},
                            "releasedDate": "2026-12-18T14:15:20.482Z",
                        },
                        {
                            "id": "744000163877339",
                            "refNumber": "REF82420R",
                            "name": "Product Manager (H/F) - Stage",
                            "location": {"city": "Rambouillet", "country": "fr"},
                            "typeOfEmployment": {"label": "Full-time"},
                            "releasedDate": "2026-11-26T13:48:34.145Z",
                        },
                    ],
                },
            )
        if "/postings?" in url and "offset=2" in url:
            return _FakeResponse(
                200,
                {
                    "totalFound": 3,
                    "content": [
                        {
                            "id": "744000999999999",
                            "refNumber": "REF99999Z",
                            "name": "Product Manager (H/F)",
                            "location": {"city": "Toulouse", "country": "fr"},
                            "typeOfEmployment": {"label": "Full-time"},
                            "releasedDate": "2026-12-19T10:00:00.000Z",
                        }
                    ],
                },
            )
        if url.endswith("/postings/744000167895469"):
            return _FakeResponse(
                200,
                {
                    "releasedDate": "2026-12-18T14:15:20.482Z",
                    "applyUrl": "https://jobs.smartrecruiters.com/Aumovio/744000167895469?oga=true",
                    "typeOfEmployment": {"label": "Full-time"},
                    "jobAd": {
                        "sections": {
                            "companyDescription": {"title": "Entreprise", "text": "<p>AUMOVIO France.</p>"},
                            "jobDescription": {"title": "Poste", "text": "<p>CDI Business Development à Toulouse.</p>"},
                            "qualifications": {"title": "Profil", "text": "<p>Français et anglais. 2 ans d'expérience.</p>"},
                        }
                    },
                },
            )
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(comp_base, "FetcherSession", lambda **kw: _FakeSession(_handler))

    offers, res = AumovioScraper().scrape_company(
        cfg,
        known_described_urls={
            "https://jobs.smartrecruiters.com/aumovio/744000999999999-product-manager-h-f"
        },
    )
    assert res.scanned == 3
    assert res.matched_listings == 2
    assert res.skipped_known == 1
    assert res.collected == 1
    assert res.status == "ok"
    assert any("offset=2" in u for u in seen_urls)
    assert not any("/postings/744000999999999" in u for u in seen_urls)

    offer = offers[0]
    assert offer.job_id == "aumovio-REF82271H"
    assert offer.source == "company:aumovio"
    assert offer.company == "AUMOVIO"
    assert offer.location == "Toulouse"
    assert offer.easy_apply == "Yes"
    assert "Entreprise\nAUMOVIO France." in offer.description
    assert "Profil\nFrançais et anglais." in offer.description


def test_aumovio_blocker_preserves_partial(monkeypatch):
    cfg = _sample_config(
        keywords=["Product", "Project Manager", "Chef de projet", "Digital Transformation", "Amélioration continue"]
    )
    cfg.scraper.concurrency = 1

    def _handler(url: str) -> _FakeResponse:
        if "/postings?" in url:
            return _FakeResponse(
                200,
                {
                    "totalFound": 2,
                    "content": [
                        {
                            "id": "101",
                            "refNumber": "REF1",
                            "name": "Product Manager",
                            "location": {"city": "Toulouse", "country": "fr"},
                            "typeOfEmployment": {"label": "Full-time"},
                        },
                        {
                            "id": "102",
                            "refNumber": "REF2",
                            "name": "Project Manager",
                            "location": {"city": "Toulouse", "country": "fr"},
                            "typeOfEmployment": {"label": "Full-time"},
                        },
                    ],
                },
            )
        if url.endswith("/postings/101"):
            return _FakeResponse(
                200,
                {
                    "jobAd": {
                        "sections": {
                            "jobDescription": {"title": "Job", "text": "<p>Junior Product Manager in Toulouse. English and French.</p>"}
                        }
                    }
                },
            )
        if url.endswith("/postings/102"):
            return _FakeResponse(429, "Too Many Requests")
        raise AssertionError(url)

    monkeypatch.setattr(comp_base, "FetcherSession", lambda **kw: _FakeSession(_handler))
    with pytest.raises(HumanInterventionRequiredError) as exc_info:
        AumovioScraper().scrape_company(cfg)
    assert len(exc_info.value.partial_offers) == 1
    assert exc_info.value.partial_offers[0].job_id == "aumovio-REF1"


# ---------------------------------------------------------------------------
# Adient direct-company scraper tests (reuses Workday CXS adapter)
# ---------------------------------------------------------------------------


def test_registry_auto_discovers_adient():
    discovered = discover_companies()
    assert "adient" in discovered
    assert get_company_class("adient") is AdientScraper
    assert any(cls is AdientScraper for cls in list_company_classes())


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("France,Strasbourg", "Strasbourg, France"),
        ("France, Paris", "Paris, France"),
        ("Adient France", "France"),
        ("Adient Strasbourg, France", "Strasbourg, France"),
        ("Plymouth, MI", "Plymouth, MI"),
        ("Germany,Rastatt", "Germany, Rastatt"),
    ],
)
def test_clean_adient_location_formats(raw: str, expected: str):
    assert clean_adient_location(raw) == expected


def test_adient_scrape_company_no_france_match_and_france_match(monkeypatch):
    cfg = _sample_config(
        keywords=["Product", "Project Manager", "Chef de projet", "Digital Transformation", "Amélioration continue"]
    )
    cfg.scraper.concurrency = 1

    # Case A: Location_Country facet has no France -> exits cleanly after 1 probe POST
    probe_calls: list[dict[str, Any]] = []

    def _no_fr_post(url: str, body: dict[str, Any], headers: Optional[dict[str, str]]) -> _FakeResponse:
        assert url == "https://adient.wd3.myworkdayjobs.com/wday/cxs/adient/External/jobs"
        probe_calls.append(body)
        return _FakeResponse(
            200,
            {
                "total": 187,
                "jobPostings": [],
                "facets": [
                    {
                        "facetParameter": "Location_Country",
                        "descriptor": "Country",
                        "values": [
                            {"id": "us-id", "descriptor": "United States of America", "count": 87},
                            {"id": "de-id", "descriptor": "Germany", "count": 6},
                        ],
                    }
                ],
            },
        )

    monkeypatch.setattr(
        comp_base,
        "FetcherSession",
        lambda **kw: _FakeMixedSession(lambda u: (_ for _ in ()).throw(AssertionError(u)), _no_fr_post),
    )

    offers_a, res_a = AdientScraper().scrape_company(cfg)
    assert offers_a == []
    assert res_a.scanned == 0
    assert res_a.status == "ok"
    assert len(probe_calls) == 1

    # Case B: Location_Country facet includes France -> fetches listing + detail
    def _with_fr_post(url: str, body: dict[str, Any], headers: Optional[dict[str, str]]) -> _FakeResponse:
        if body["limit"] == 1:
            return _FakeResponse(
                200,
                {
                    "total": 10,
                    "jobPostings": [],
                    "facets": [
                        {
                            "facetParameter": "Location_Country",
                            "descriptor": "Country",
                            "values": [{"id": "fr-id", "descriptor": "France", "count": 1}],
                        }
                    ],
                },
            )
        assert body["appliedFacets"] == {"Location_Country": ["fr-id"]}
        return _FakeResponse(
            200,
            {
                "total": 1,
                "jobPostings": [
                    {
                        "title": "Project Manager",
                        "externalPath": "/job/FranceStrasbourg/Project-Manager_R-30162",
                        "locationsText": "France,Strasbourg",
                        "postedOn": "Posted 3 Days Ago",
                        "bulletFields": ["R-30162"],
                    }
                ],
            },
        )

    def _with_fr_get(url: str) -> _FakeResponse:
        assert url.endswith("/wday/cxs/adient/External/job/FranceStrasbourg/Project-Manager_R-30162")
        return _FakeResponse(
            200,
            {
                "jobPostingInfo": {
                    "jobDescription": "<p>Junior Project Manager CDI in Strasbourg. English and French.</p>",
                    "startDate": "2026-12-21",
                    "location": "France,Strasbourg",
                    "externalUrl": "https://adient.wd3.myworkdayjobs.com/External/job/FranceStrasbourg/Project-Manager_R-30162",
                }
            },
        )

    monkeypatch.setattr(
        comp_base,
        "FetcherSession",
        lambda **kw: _FakeMixedSession(_with_fr_get, _with_fr_post),
    )

    offers_b, res_b = AdientScraper().scrape_company(cfg)
    assert res_b.scanned == 1
    assert res_b.collected == 1
    assert res_b.status == "ok"
    assert offers_b[0].job_id == "adient-R-30162"
    assert offers_b[0].source == "company:adient"
    assert offers_b[0].location == "Strasbourg"
    assert offers_b[0].easy_apply == "Yes"
    assert offers_b[0].posted_date == "2026-12-21"


# ---------------------------------------------------------------------------
# SAP SuccessFactors RMK adapter & Antolin scraper tests
# ---------------------------------------------------------------------------


def test_registry_auto_discovers_antolin():
    discovered = discover_companies()
    assert "antolin" in discovered
    assert get_company_class("antolin") is AntolinScraper
    assert any(cls is AntolinScraper for cls in list_company_classes())


def test_successfactors_builders_and_parsers():
    assert (
        build_successfactors_search_url(
            "https://careers.antolin.com/",
            startrow=25,
            country_code="FR",
            locale="en_US",
        )
        == "https://careers.antolin.com/search/?createNewAlert=false&q=&sortColumn=referencedate&sortDirection=desc&startrow=25&optionsFacetsDD_country=FR&locale=en_US"
    )

    assert parse_successfactors_date("Dec 24, 2026") == "2026-12-24"
    assert parse_successfactors_date("Thu Dec 24 02:00:00 UTC 2026") == "2026-12-24"
    assert parse_successfactors_date("2026-12-20") == "2026-12-20"
    assert parse_successfactors_date("invalid") == ""

    assert parse_successfactors_total('<span class="paginationLabel">Results 1 – 25 of 142</span>') == 142
    assert parse_successfactors_total('<span class="paginationLabel">Resultados 1 – 13 de 13</span>') == 13
    assert parse_successfactors_total("<div>no label</div>") == 0

    assert clean_successfactors_location("Vernon, FR") == "Vernon, France"
    assert clean_successfactors_location("Paris, 75, FR") == "Paris, 75, France"
    assert clean_successfactors_location("FR") == "France"
    assert clean_successfactors_location("Marlette, MI, US") == "Marlette, MI, US"

    list_html = """
    <table>
      <tr class="data-row">
        <td><a class="jobTitle-link" href="/job/Vernon-Project-Manager/1441094233/">Project Manager</a></td>
        <td><span class="jobLocation">Vernon, FR</span></td>
        <td><span class="jobDate">Dec 24, 2026</span></td>
        <td><span class="jobDepartment">Operations</span></td>
      </tr>
    </table>
    """
    rows = parse_successfactors_listings(list_html, AntolinScraper.meta)
    assert len(rows) == 1
    assert rows[0].external_id == "1441094233"
    assert rows[0].url == "https://careers.antolin.com/job/Vernon-Project-Manager/1441094233"
    assert rows[0].location == "Vernon, FR"
    assert rows[0].posted_date == "2026-12-24"
    assert rows[0].department == "Operations"
    assert rows[0].description == ""

    detail_html = """
    <html><head><meta itemprop="datePosted" content="Thu Dec 24 02:00:00 UTC 2026"></head>
    <body>
      <span class="jobGeoLocation">Vernon, FR</span>
      <a class="apply" href="#">Apply Now</a>
      <a class="apply" href="/talentcommunity/apply/1441094233/?locale=en_US">Apply now</a>
      <span class="jobdescription"><p>CDI Project Manager in Vernon &amp; Paris. English and French.</p></span>
    </body></html>
    """
    detail = parse_successfactors_detail(detail_html, AntolinScraper.meta)
    assert detail.description == "CDI Project Manager in Vernon & Paris. English and French."
    assert detail.posted_date == "2026-12-24"
    assert detail.apply_url == "https://careers.antolin.com/talentcommunity/apply/1441094233/?locale=en_US"
    assert detail.location == "Vernon, FR"


def test_antolin_scrape_company_pagination_filters_and_details(monkeypatch):
    cfg = _sample_config(
        keywords=["Product", "Project Manager", "Chef de projet", "Digital Transformation", "Amélioration continue"]
    )
    cfg.scraper.concurrency = 1
    seen_urls: list[str] = []

    def _handler(url: str) -> _FakeResponse:
        seen_urls.append(url)
        if "/search/?" in url and "startrow=0" in url:
            return _FakeResponse(
                200,
                """
                <span class="paginationLabel">Results 1 – 2 of 3</span>
                <table>
                  <tr class="data-row">
                    <td><a class="jobTitle-link" href="/job/Marlette-Project-Manager-MI/111111/">Project Manager</a></td>
                    <td><span class="jobLocation">Marlette, MI, US</span></td>
                    <td><span class="jobDate">Dec 24, 2026</span></td>
                  </tr>
                  <tr class="data-row">
                    <td><a class="jobTitle-link" href="/job/Vernon-Project-Manager/1441094233/">Project Manager</a></td>
                    <td><span class="jobLocation">Vernon, FR</span></td>
                    <td><span class="jobDate">Dec 24, 2026</span></td>
                  </tr>
                </table>
                """,
            )
        if "/search/?" in url and "startrow=2" in url:
            return _FakeResponse(
                200,
                """
                <span class="paginationLabel">Results 3 – 3 of 3</span>
                <table>
                  <tr class="data-row">
                    <td><a class="jobTitle-link" href="/job/Paris-Product-Manager/999999/">Product Manager</a></td>
                    <td><span class="jobLocation">Paris, FR</span></td>
                    <td><span class="jobDate">Dec 22, 2026</span></td>
                  </tr>
                </table>
                """,
            )
        if url.endswith("/1441094233"):
            return _FakeResponse(
                200,
                """
                <meta itemprop="datePosted" content="Thu Dec 24 02:00:00 UTC 2026">
                <a class="apply" href="/talentcommunity/apply/1441094233/?locale=en_US">Apply now</a>
                <span class="jobdescription"><p>Junior Project Manager CDI in Vernon. English and French.</p></span>
                """,
            )
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(comp_base, "FetcherSession", lambda **kw: _FakeSession(_handler))

    offers, res = AntolinScraper().scrape_company(
        cfg,
        known_described_urls={"https://careers.antolin.com/job/Paris-Product-Manager/999999/"},
    )
    assert res.scanned == 3
    assert res.matched_listings == 2
    assert res.skipped_known == 1
    assert res.collected == 1
    assert res.status == "ok"
    assert any("startrow=2" in u for u in seen_urls)
    assert not any("/999999/" in u for u in seen_urls)

    offer = offers[0]
    assert offer.job_id == "antolin-1441094233"
    assert offer.source == "company:antolin"
    assert offer.company == "Antolin"
    assert offer.location == "Vernon, France"
    assert offer.posted_date == "2026-12-24"
    assert offer.easy_apply == "Yes"
    assert "Junior Project Manager CDI in Vernon." in offer.description


def test_antolin_blocker_preserves_partial(monkeypatch):
    cfg = _sample_config(
        keywords=["Product", "Project Manager", "Chef de projet", "Digital Transformation", "Amélioration continue"]
    )
    cfg.scraper.concurrency = 1

    def _handler(url: str) -> _FakeResponse:
        if "/search/?" in url:
            return _FakeResponse(
                200,
                """
                <span class="paginationLabel">Results 1 – 2 of 2</span>
                <table>
                  <tr class="data-row">
                    <td><a class="jobTitle-link" href="/job/Paris-PM/101/">Product Manager</a></td>
                    <td><span class="jobLocation">Paris, FR</span></td>
                    <td><span class="jobDate">Dec 24, 2026</span></td>
                  </tr>
                  <tr class="data-row">
                    <td><a class="jobTitle-link" href="/job/Lyon-PM/102/">Project Manager</a></td>
                    <td><span class="jobLocation">Lyon, FR</span></td>
                    <td><span class="jobDate">Dec 24, 2026</span></td>
                  </tr>
                </table>
                """,
            )
        if url.endswith("/101"):
            return _FakeResponse(
                200,
                '<span class="jobdescription"><p>Junior Product Manager in Paris. English and French.</p></span>',
            )
        if url.endswith("/102"):
            return _FakeResponse(429, "Too Many Requests")
        raise AssertionError(url)

    monkeypatch.setattr(comp_base, "FetcherSession", lambda **kw: _FakeSession(_handler))
    with pytest.raises(HumanInterventionRequiredError) as exc_info:
        AntolinScraper().scrape_company(cfg)
    assert len(exc_info.value.partial_offers) == 1
    assert exc_info.value.partial_offers[0].job_id == "antolin-101"


# ---------------------------------------------------------------------------
# SuccessFactors Tile View & Marelli direct-company scraper tests
# ---------------------------------------------------------------------------


def test_registry_auto_discovers_marelli():
    discovered = discover_companies()
    assert "marelli" in discovered
    assert get_company_class("marelli") is MarelliScraper
    assert any(cls is MarelliScraper for cls in list_company_classes())


def test_successfactors_tile_view_and_postal_fr_location():
    assert parse_successfactors_total('<span id="tile-search-results-label">Showing 1 to 15 of 72 Jobs</span>') == 72
    assert parse_successfactors_total('<span id="tile-search-results-label">Showing 1 Job</span>') == 1

    assert clean_successfactors_location("Saint-Julien-du-Sault, FR, 89330") == "Saint-Julien-du-Sault, France"
    assert clean_successfactors_location("London, GB, W1S 3DJ") == "London, GB, W1S 3DJ"

    tile_html = """
    <ul id="job-tile-list">
      <li class="job-tile job-id-1377716157" data-url="/job/London-HR-Governance-W1S-3DJ/1377716157/">
        <div class="sub-section-desktop">
          <a class="jobTitle-link" href="/job/London-HR-Governance-W1S-3DJ/1377716157/">HR Governance Specialist</a>
          <div id="job-1377716157-desktop-section-location-value">London, GB, W1S 3DJ</div>
        </div>
        <div class="sub-section-mobile">
          <a class="jobTitle-link" href="/job/London-HR-Governance-W1S-3DJ/1377716157/">HR Governance Specialist</a>
          <div id="job-1377716157-mobile-section-location-value">London, GB, W1S 3DJ</div>
        </div>
      </li>
      <li class="job-tile job-id-1377716158" data-url="/job/Saint-Julien-Project-Manager/1377716158/">
        <div class="sub-section-desktop">
          <a class="jobTitle-link" href="/job/Saint-Julien-Project-Manager/1377716158/">Project Manager</a>
          <div id="job-1377716158-desktop-section-location-value">Saint-Julien-du-Sault, FR, 89330</div>
          <div id="job-1377716158-desktop-section-date-value">Dec 20, 2026</div>
        </div>
      </li>
    </ul>
    """
    rows = parse_successfactors_listings(tile_html, MarelliScraper.meta)
    assert len(rows) == 2
    assert rows[0].external_id == "1377716157"
    assert rows[0].location == "London, GB, W1S 3DJ"
    assert rows[1].external_id == "1377716158"
    assert rows[1].location == "Saint-Julien-du-Sault, FR, 89330"
    assert rows[1].posted_date == "2026-12-20"
    assert rows[1].url == "https://jobs.marelli.com/job/Saint-Julien-Project-Manager/1377716158"


def test_marelli_scrape_company_tile_view_filters_and_detail(monkeypatch):
    cfg = _sample_config(
        keywords=["Product", "Project Manager", "Chef de projet", "Digital Transformation", "Amélioration continue"]
    )
    cfg.scraper.concurrency = 1

    def _handler(url: str) -> _FakeResponse:
        if "/search/?" in url:
            return _FakeResponse(
                200,
                """
                <span id="tile-search-results-label">Showing 1 to 2 of 2 Jobs</span>
                <ul id="job-tile-list">
                  <li class="job-tile" data-url="/job/London-Project-Manager/1377716157/">
                    <div class="sub-section-desktop">
                      <a class="jobTitle-link" href="/job/London-Project-Manager/1377716157/">Project Manager</a>
                      <div id="job-1377716157-desktop-section-location-value">London, GB, W1S 3DJ</div>
                    </div>
                  </li>
                  <li class="job-tile" data-url="/job/Saint-Julien-Project-Manager/1377716158/">
                    <div class="sub-section-desktop">
                      <a class="jobTitle-link" href="/job/Saint-Julien-Project-Manager/1377716158/">Project Manager</a>
                      <div id="job-1377716158-desktop-section-location-value">Saint-Julien-du-Sault, FR, 89330</div>
                    </div>
                  </li>
                </ul>
                """,
            )
        if url.endswith("/1377716158"):
            return _FakeResponse(
                200,
                """
                <meta itemprop="datePosted" content="Wed Dec 16 00:00:00 UTC 2026">
                <a class="apply" href="/talentcommunity/apply/1377716158/?locale=en_US">Apply now</a>
                <span class="jobdescription"><p>Junior Project Manager CDI in Saint-Julien-du-Sault. English and French.</p></span>
                """,
            )
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(comp_base, "FetcherSession", lambda **kw: _FakeSession(_handler))

    offers, res = MarelliScraper().scrape_company(cfg)
    assert res.scanned == 2
    assert res.matched_listings == 1
    assert res.collected == 1
    assert res.status == "ok"

    offer = offers[0]
    assert offer.job_id == "marelli-1377716158"
    assert offer.source == "company:marelli"
    assert offer.company == "Marelli"
    assert offer.location == "Saint-Julien-du-Sault, France"
    assert offer.posted_date == "2026-12-16"
    assert offer.easy_apply == "Yes"
    assert "Junior Project Manager CDI in Saint-Julien-du-Sault." in offer.description


# ---------------------------------------------------------------------------
# Robert Bosch France & ZF direct-company scraper tests
# ---------------------------------------------------------------------------


def test_registry_auto_discovers_bosch_and_zf():
    discovered = discover_companies()
    assert "bosch" in discovered
    assert "zf" in discovered
    assert get_company_class("bosch") is BoschScraper
    assert get_company_class("zf") is ZfScraper
    classes = list_company_classes()
    assert any(cls is BoschScraper for cls in classes)
    assert any(cls is ZfScraper for cls in classes)


def test_bosch_and_zf_scrape_company_end_to_end(monkeypatch):
    cfg = _sample_config(
        keywords=["Product", "Project Manager", "Chef de projet", "Digital Transformation", "Amélioration continue"]
    )
    cfg.scraper.concurrency = 1

    # 1. Bosch (SmartRecruiters)
    def _bosch_handler(url: str) -> _FakeResponse:
        if "/v1/companies/BoschGroup/postings?" in url:
            assert "country=fr" in url
            return _FakeResponse(
                200,
                {
                    "totalFound": 1,
                    "content": [
                        {
                            "id": "744000165762736",
                            "refNumber": "REF302568R",
                            "name": "Product Manager Power Tools France",
                            "location": {"city": "Saint-Ouen-sur-Seine", "country": "fr"},
                            "typeOfEmployment": {"label": "Full-time"},
                            "releasedDate": "2026-12-15T09:00:00.000Z",
                        }
                    ],
                },
            )
        if url.endswith("/v1/companies/BoschGroup/postings/744000165762736"):
            return _FakeResponse(
                200,
                {
                    "releasedDate": "2026-12-15T09:00:00.000Z",
                    "applyUrl": "https://jobs.smartrecruiters.com/BoschGroup/744000165762736?oga=true",
                    "typeOfEmployment": {"label": "Full-time"},
                    "jobAd": {
                        "sections": {
                            "jobDescription": {
                                "title": "Job",
                                "text": "<p>Junior Product Manager CDI in Saint-Ouen-sur-Seine. French and English.</p>",
                            }
                        }
                    },
                },
            )
        raise AssertionError(f"Unexpected Bosch URL: {url}")

    monkeypatch.setattr(comp_base, "FetcherSession", lambda **kw: _FakeSession(_bosch_handler))
    bosch_offers, bosch_res = BoschScraper().scrape_company(cfg)
    assert bosch_res.scanned == 1
    assert bosch_res.collected == 1
    assert bosch_res.status == "ok"
    assert bosch_offers[0].job_id == "bosch-REF302568R"
    assert bosch_offers[0].source == "company:bosch"
    assert bosch_offers[0].location == "Saint-Ouen-sur-Seine"
    assert bosch_offers[0].easy_apply == "Yes"

    # 2. ZF (SuccessFactors RMK Table View)
    def _zf_handler(url: str) -> _FakeResponse:
        if "/search/?" in url:
            return _FakeResponse(
                200,
                """
                <span class="paginationLabel">Results 1 – 1 of 1</span>
                <table>
                  <tr class="data-row">
                    <td><a class="jobTitle-link" href="/job/Puteaux-Product-Manager/1459296833/">Product Manager ADAS</a></td>
                    <td><span class="jobLocation">Puteaux, 92, FR, 92800</span></td>
                    <td><span class="jobDate"></span></td>
                  </tr>
                </table>
                """,
            )
        if url.endswith("/1459296833"):
            return _FakeResponse(
                200,
                """
                <meta itemprop="datePosted" content="Sat Dec 19 00:00:00 UTC 2026">
                <a class="apply" href="/talentcommunity/apply/1459296833/?locale=en_US">Apply now</a>
                <span class="jobdescription"><p>Junior Product Manager CDI in Puteaux. French and English.</p></span>
                """,
            )
        raise AssertionError(f"Unexpected ZF URL: {url}")

    monkeypatch.setattr(comp_base, "FetcherSession", lambda **kw: _FakeSession(_zf_handler))
    zf_offers, zf_res = ZfScraper().scrape_company(cfg)
    assert zf_res.scanned == 1
    assert zf_res.collected == 1
    assert zf_res.status == "ok"
    assert zf_offers[0].job_id == "zf-1459296833"
    assert zf_offers[0].source == "company:zf"
    assert zf_offers[0].location == "Puteaux"
    assert zf_offers[0].posted_date == "2026-12-19"
    assert zf_offers[0].easy_apply == "Yes"


# ---------------------------------------------------------------------------
# Teamtailor (Autoliv), Oracle Cloud (Garrett), Workday (PHINIA & Valeo) tests
# ---------------------------------------------------------------------------


def test_registry_auto_discovers_autoliv_garrett_phinia_valeo():
    discovered = discover_companies()
    for slug, cls in (
        ("autoliv", AutolivScraper),
        ("garrett", GarrettScraper),
        ("phinia", PhiniaScraper),
        ("valeo", ValeoScraper),
    ):
        assert slug in discovered
        assert get_company_class(slug) is cls
        assert any(c is cls for c in list_company_classes())


def test_teamtailor_and_autoliv_scrape_company(monkeypatch):
    assert build_teamtailor_list_url("https://careerfrance.autoliv.com/") == "https://careerfrance.autoliv.com/jobs"
    assert build_teamtailor_list_url("https://careerfrance.autoliv.com", page=2) == "https://careerfrance.autoliv.com/jobs?page=2"

    list_html = """
    <ul>
      <li>
        <a href="https://careerfrance.autoliv.com/jobs/8764836-development-and-application-project-manager">
          <span>Development and Application Project Manager</span>
          <span>Engineering</span> · <span>Autoliv LIVB</span> · <span>On-site</span>
        </a>
      </li>
      <li>
        <a href="https://careerfrance.autoliv.com/jobs/8764836-development-and-application-project-manager">Duplicate card</a>
      </li>
    </ul>
    """
    rows, has_next = parse_teamtailor_listings(list_html, AutolivScraper.meta, current_page=1)
    assert len(rows) == 1
    assert has_next is False
    assert rows[0].external_id == "8764836"
    assert rows[0].location == "Autoliv LIVB"
    assert rows[0].description == ""

    detail_html = """
    <html><head>
      <script type="application/ld+json">
      {
        "@context": "https://schema.org",
        "@type": "JobPosting",
        "title": "Development and Application Project Manager",
        "datePosted": "2026-11-19T07:40:44+01:00",
        "employmentType": "FULL_TIME",
        "description": "<p>Junior Project Manager role in France. English and French.</p>",
        "jobLocation": [{
          "@type": "Place",
          "address": {
            "@type": "PostalAddress",
            "addressLocality": "Pont-de-Buis-lès-Quimerch",
            "postalCode": "29590",
            "addressCountry": "FR"
          }
        }]
      }
      </script>
    </head><body></body></html>
    """
    det = parse_teamtailor_detail(detail_html, AutolivScraper.meta)
    assert det.contract_type == "CDI"
    assert det.posted_date == "2026-11-19"
    assert "Pont-de-Buis-lès-Quimerch" in det.location
    assert det.location.endswith(", France")

    def _handler(url: str) -> _FakeResponse:
        if url.endswith("/jobs"):
            return _FakeResponse(200, list_html)
        if url.endswith("/8764836-development-and-application-project-manager"):
            return _FakeResponse(200, detail_html)
        raise AssertionError(url)

    monkeypatch.setattr(comp_base, "FetcherSession", lambda **kw: _FakeSession(_handler))
    cfg = _sample_config(
        keywords=["Product", "Project Manager", "Chef de projet", "Digital Transformation", "Amélioration continue"]
    )
    cfg.scraper.concurrency = 1
    offers, res = AutolivScraper().scrape_company(cfg)
    assert res.scanned == 1
    assert res.collected == 1
    assert offers[0].job_id == "autoliv-8764836"
    assert offers[0].source == "company:autoliv"
    assert offers[0].contract_type == "CDI"
    assert offers[0].posted_date == "2026-11-19"
    assert offers[0].easy_apply == "Yes"
    assert "Pont-de-Buis-lès-Quimerch" in offers[0].location


def test_oracle_cloud_and_garrett_scrape_company(monkeypatch):
    assert "limit=25,offset=50" in build_oracle_list_url(
        "https://ehth.fa.em2.oraclecloud.com", "CX_2001", offset=50, limit=100
    )
    assert "ById;Id=%2214329%22,siteNumber=CX_2001" in build_oracle_detail_url(
        "https://ehth.fa.em2.oraclecloud.com", "CX_2001", "14329"
    )
    assert (
        build_oracle_public_url("https://ehth.fa.em2.oraclecloud.com", "CX_2001", "14329")
        == "https://ehth.fa.em2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_2001/job/14329"
    )

    def _handler(url: str) -> _FakeResponse:
        if "recruitingCEJobRequisitions" in url:
            if "offset=0" in url:
                return _FakeResponse(
                    200,
                    {
                        "items": [
                            {
                                "TotalJobsCount": 2,
                                "requisitionList": [
                                    {
                                        "Id": "14328",
                                        "Title": "Project Manager",
                                        "PrimaryLocation": "Bucuresti, Romania",
                                        "PrimaryLocationCountry": "RO",
                                        "PostedDate": "2026-12-24",
                                    }
                                ],
                            }
                        ]
                    },
                )
            if "offset=1" in url:
                return _FakeResponse(
                    200,
                    {
                        "items": [
                            {
                                "TotalJobsCount": 2,
                                "requisitionList": [
                                    {
                                        "Id": "14329",
                                        "Title": "Project Manager",
                                        "PrimaryLocation": "Thaon-les-Vosges",
                                        "PrimaryLocationCountry": "FR",
                                        "PostedDate": "2026-12-20",
                                        "WorkplaceType": "Hybrid",
                                    }
                                ],
                            }
                        ]
                    },
                )
        if "recruitingCEJobRequisitionDetails" in url:
            return _FakeResponse(
                200,
                {
                    "items": [
                        {
                            "ExternalDescriptionStr": "<p>CDI Project Manager in France.</p>",
                            "ExternalQualificationsStr": "<p>French and English. 2 years experience.</p>",
                            "PrimaryLocation": "Thaon-les-Vosges",
                            "PrimaryLocationCountry": "FR",
                            "ExternalPostedStartDate": "2026-12-20",
                        }
                    ]
                },
            )
        raise AssertionError(url)

    monkeypatch.setattr(comp_base, "FetcherSession", lambda **kw: _FakeSession(_handler))
    cfg = _sample_config(
        keywords=["Product", "Project Manager", "Chef de projet", "Digital Transformation", "Amélioration continue"]
    )
    cfg.scraper.concurrency = 1
    offers, res = GarrettScraper().scrape_company(cfg)
    assert res.scanned == 2
    assert res.matched_listings == 1
    assert res.collected == 1
    assert offers[0].job_id == "garrett-14329"
    assert offers[0].source == "company:garrett"
    assert offers[0].location == "Thaon-les-Vosges, France"
    assert "CDI Project Manager in France." in offers[0].description


def test_phinia_and_valeo_location_cleanup_and_scrape(monkeypatch):
    assert clean_phinia_location("Blois,  Plant,  PS  - France") == "Blois, France"
    assert clean_phinia_location("Cergy - France") == "Cergy, France"
    assert clean_valeo_location("Étaples") == "Étaples, France"
    assert clean_valeo_location("Châtellerault") == "Châtellerault, France"
    assert clean_valeo_location("Munich") == "Munich"
    assert clean_valeo_location("Paris, France") == "Paris, France"

    cfg = _sample_config(
        keywords=["Product", "Project Manager", "Chef de projet", "Digital Transformation", "Amélioration continue"]
    )
    cfg.scraper.concurrency = 1

    # PHINIA Workday scrape
    def _phinia_post(url: str, body: dict[str, Any], headers: Optional[dict[str, str]]) -> _FakeResponse:
        if body["limit"] == 1:
            return _FakeResponse(
                200,
                {
                    "total": 1,
                    "jobPostings": [],
                    "facets": [
                        {
                            "facetParameter": "Location_Country",
                            "descriptor": "Country",
                            "values": [{"id": "fr-id", "descriptor": "France"}],
                        }
                    ],
                },
            )
        return _FakeResponse(
            200,
            {
                "total": 1,
                "jobPostings": [
                    {
                        "title": "Project Manager",
                        "externalPath": "/job/Blois/PM_R2026-0900",
                        "locationsText": "Blois,  Plant,  PS  - France",
                        "bulletFields": ["R2026-0900"],
                    }
                ],
            },
        )

    def _phinia_get(url: str) -> _FakeResponse:
        return _FakeResponse(
            200,
            {
                "jobPostingInfo": {
                    "jobDescription": "<p>Junior Project Manager CDI in Blois. French and English.</p>",
                    "startDate": "2026-12-20",
                }
            },
        )

    monkeypatch.setattr(
        comp_base, "FetcherSession", lambda **kw: _FakeMixedSession(_phinia_get, _phinia_post)
    )
    p_offers, p_res = PhiniaScraper().scrape_company(cfg)
    assert p_res.collected == 1
    assert p_offers[0].job_id == "phinia-R2026-0900"
    assert p_offers[0].location == "Blois"

    # Valeo Workday scrape (bare French city name 'Étaples')
    def _valeo_post(url: str, body: dict[str, Any], headers: Optional[dict[str, str]]) -> _FakeResponse:
        if body["limit"] == 1:
            return _FakeResponse(
                200,
                {
                    "total": 1,
                    "jobPostings": [],
                    "facets": [
                        {
                            "facetParameter": "locationCountry",
                            "descriptor": "Country",
                            "values": [{"id": "fr-id", "descriptor": "France"}],
                        }
                    ],
                },
            )
        return _FakeResponse(
            200,
            {
                "total": 1,
                "jobPostings": [
                    {
                        "title": "Product Manager",
                        "externalPath": "/job/Etaples/PM_REQ2026099999",
                        "locationsText": "Étaples",
                        "bulletFields": ["REQ2026099999"],
                    }
                ],
            },
        )

    def _valeo_get(url: str) -> _FakeResponse:
        return _FakeResponse(
            200,
            {
                "jobPostingInfo": {
                    "jobDescription": "<p>Junior Product Manager CDI in Etaples. French and English.</p>",
                    "startDate": "2026-12-21",
                }
            },
        )

    monkeypatch.setattr(
        comp_base, "FetcherSession", lambda **kw: _FakeMixedSession(_valeo_get, _valeo_post)
    )
    v_offers, v_res = ValeoScraper().scrape_company(cfg)
    assert v_res.collected == 1
    assert v_offers[0].job_id == "valeo-REQ2026099999"
    assert v_offers[0].location == "Étaples, France"


# ---------------------------------------------------------------------------
# Automotive batch (12 companies) tests
# ---------------------------------------------------------------------------


def test_registry_auto_discovers_automotive_batch():
    discovered = discover_companies()
    expected = {
        "opmobility": OpmobilityScraper,
        "novares": NovaresScraper,
        "sogefi": SogefiScraper,
        "purflux": PurfluxScraper,
        "magna": MagnaScraper,
        "lear": LearScraper,
        "schaeffler": SchaefflerScraper,
        "te_connectivity": TeConnectivityScraper,
        "mahle": MahleScraper,
        "tenneco": TennecoScraper,
        "borgwarner": BorgWarnerScraper,
        "treves": TrevesScraper,
    }
    for slug, cls in expected.items():
        assert slug in discovered
        assert get_company_class(slug) is cls


def test_purflux_and_treves_parsers_and_scrape(monkeypatch):
    assert clean_purflux_location("Vire") == "Vire, France"
    assert clean_purflux_location("Marcillac-Vallon") == "Marcillac-Vallon, France"

    purflux_list_html = """
    <a href="/fr/offer-chef-de-projet-abc123">
      <span>Production</span> | <span>Chef de projet Industriel (H/F)</span> | <span>04/01/2027</span> | <span>Vire</span> | <span>CDI</span>
    </a>
    """
    p_rows = parse_purflux_listings(purflux_list_html, PurfluxScraper.meta)
    assert len(p_rows) == 1
    assert p_rows[0].contract_type == "CDI"
    assert p_rows[0].location == "Vire"

    treves_list_html = """
    <a href="/offres-d-emploi/quality-manager-51">
      Quality Manager | Přestanov 403 17 | REP. TCHEQUE | Qualité | CDI
    </a>
    <a href="/offres-d-emploi/chef-de-projet-136">
      Chef de projet (CDD) | 56803 PLOERMEL CEDEX | FRANCE | Production | CDD
    </a>
    """
    t_rows = parse_treves_listings(treves_list_html, TrevesScraper.meta)
    assert len(t_rows) == 2
    assert t_rows[1].external_id == "136"
    assert t_rows[1].location == "56803 PLOERMEL CEDEX, France"

    cfg = _sample_config(
        keywords=["Product", "Project Manager", "Chef de projet", "Digital Transformation", "Amélioration continue"]
    )
    cfg.scraper.concurrency = 1

    monkeypatch.setattr(
        comp_base,
        "FetcherSession",
        lambda **kw: _FakeSession(
            lambda u: _FakeResponse(200, purflux_list_html)
            if u.endswith("/fr/")
            else _FakeResponse(200, "<main><p>Junior Chef de projet CDI à Vire. Français et anglais.</p></main>")
        ),
    )
    p_offers, p_res = PurfluxScraper().scrape_company(cfg)
    assert p_res.collected == 1
    assert p_offers[0].source == "company:purflux"
    assert p_offers[0].easy_apply == "Yes"

    monkeypatch.setattr(
        comp_base,
        "FetcherSession",
        lambda **kw: _FakeSession(
            lambda u: _FakeResponse(200, treves_list_html)
            if u.endswith("/offres-d-emploi")
            else _FakeResponse(200, "<main><p>Junior Chef de projet CDD à Ploermel. Français et anglais.</p></main>")
        ),
    )
    t_offers, t_res = TrevesScraper().scrape_company(cfg)
    assert t_res.scanned == 2
    assert t_res.matched_listings == 1
    assert t_res.collected == 1
    assert t_offers[0].job_id == "treves-136"
    assert t_offers[0].source == "company:treves"


def test_te_connectivity_sitemap_and_schaeffler_location_fallback(monkeypatch):
    xml = """
    <urlset>
      <url><loc>https://careers.te.com/job/CALW-CONTINUOUS-IMPROVEMENT-BW-75365/12345/</loc></url>
      <url><loc>https://careers.te.com/job/PARIS-PRODUCT-MANAGER-75-75001/67890/</loc></url>
    </urlset>
    """
    rows = parse_te_sitemap_listings(xml, TeConnectivityScraper.meta)
    assert len(rows) == 2
    assert "75365" not in rows[0].location
    assert "France" not in rows[0].location
    assert rows[1].external_id == "67890"
    assert rows[1].location == "Paris, France"

    # Schaeffler empty location falls back to "France" in Stage A and upgrades in Stage B.
    assert SchaefflerScraper().normalize_location("") == "France"
    cfg = _sample_config(
        keywords=["Product", "Project Manager", "Chef de projet", "Digital Transformation", "Amélioration continue"]
    )
    cfg.scraper.concurrency = 1

    def _sf_handler(url: str) -> _FakeResponse:
        if "/search/?" in url:
            return _FakeResponse(
                200,
                """
                <span class="paginationLabel">Results 1 – 1 of 1</span>
                <table>
                  <tr class="data-row">
                    <td><a class="jobTitle-link" href="/job/Haguenau-Product-Manager/555/">Product Manager</a></td>
                    <td><span class="jobLocation"></span></td>
                  </tr>
                </table>
                """,
            )
        if url.endswith("/555"):
            return _FakeResponse(
                200,
                """
                <span class="jobGeoLocation">Haguenau, FR</span>
                <span class="jobdescription"><p>Junior Product Manager CDI in Haguenau. French and English.</p></span>
                """,
            )
        raise AssertionError(url)

    monkeypatch.setattr(comp_base, "FetcherSession", lambda **kw: _FakeSession(_sf_handler))
    s_offers, s_res = SchaefflerScraper().scrape_company(cfg)
    assert s_res.collected == 1
    assert s_offers[0].location == "Haguenau, France"


# ---------------------------------------------------------------------------
# Second automotive batch (12 companies) tests
# ---------------------------------------------------------------------------


def test_registry_auto_discovers_second_automotive_batch():
    discovered = discover_companies()
    expected = {
        "michelin": MichelinScraper,
        "renault": RenaultScraper,
        "delfingen": DelfingenScraper,
        "nxp": NxpScraper,
        "skf": SkfScraper,
        "knorr_bremse": KnorrBremseScraper,
        "constellium": ConstelliumScraper,
        "denso": DensoScraper,
        "saint_gobain": SaintGobainScraper,
        "verkor": VerkorScraper,
        "astemo": AstemoScraper,
        "motherson": MothersonScraper,
    }
    for slug, cls in expected.items():
        assert slug in discovered
        assert get_company_class(slug) is cls


def test_lever_and_verkor_scrape_company(monkeypatch):
    assert build_lever_list_url("verkor") == "https://api.lever.co/v0/postings/verkor?mode=json"
    assert normalize_lever_contract("Full-time", "Product Manager - Stage") == "Stage"
    assert normalize_lever_contract("Full-time", "Project Manager") == "CDI"

    item = {
        "id": "lev-1",
        "text": "Project Manager Industrialization",
        "hostedUrl": "https://jobs.lever.co/verkor/lev-1",
        "applyUrl": "https://jobs.lever.co/verkor/lev-1/apply",
        "country": "FR",
        "createdAt": 1766000000000,
        "categories": {"location": "Grenoble", "commitment": "Full-time", "team": "Ops"},
        "descriptionPlain": "Junior Project Manager CDI in Grenoble. French and English.",
        "lists": [{"text": "Missions", "content": "<li>Coordinate battery plant launch.</li>"}],
    }
    parsed = parse_lever_listing(item, VerkorScraper.meta)
    assert parsed is not None
    assert parsed.location == "Grenoble, France"
    assert parsed.contract_type == "CDI"
    assert "Coordinate battery plant launch." in parsed.description

    cfg = _sample_config()
    cfg.scraper.concurrency = 1
    monkeypatch.setattr(
        comp_base,
        "FetcherSession",
        lambda **kw: _FakeSession(lambda u: _FakeResponse(200, [item])),
    )
    offers, res = VerkorScraper().scrape_company(cfg)
    assert res.collected == 1
    assert offers[0].job_id == "verkor-lev-1"
    assert offers[0].source == "company:verkor"
    assert offers[0].easy_apply == "Yes"


def test_astemo_and_motherson_scrape_company(monkeypatch):
    astemo_list = """
    <a href="/fr/jobs/saved-jobs/">Saved</a>
    <a href="/fr/jobs/j0051287/project-manager-angers/">Project Manager Angers</a>
    """
    astemo_detail = """
    <html><head><script type="application/ld+json">
    {
      "@type": "JobPosting",
      "datePosted": "2026-12-10",
      "employmentType": "FULL_TIME",
      "description": "<p>Junior Project Manager CDI in Angers. French and English.</p>",
      "jobLocation": {"@type": "Place", "address": {"addressLocality": "Angers", "addressCountry": "FR"}}
    }
    </script></head><body></body></html>
    """
    a_rows, a_next = parse_astemo_listings(astemo_list, AstemoScraper.meta)
    assert len(a_rows) == 1
    assert a_next is False
    assert a_rows[0].external_id == "J0051287"

    cfg = _sample_config()
    cfg.scraper.concurrency = 1
    monkeypatch.setattr(
        comp_base,
        "FetcherSession",
        lambda **kw: _FakeSession(
            lambda u: _FakeResponse(200, astemo_list)
            if "/fr/jobs/?" in u or u.endswith("/fr/jobs/")
            else _FakeResponse(200, astemo_detail)
        ),
    )
    a_offers, a_res = AstemoScraper().scrape_company(cfg)
    assert a_res.collected == 1
    assert a_offers[0].job_id == "astemo-J0051287"
    assert a_offers[0].location == "Angers, France"

    motherson_list = """
    <script id="__NEXT_DATA__" type="application/json">
    {"props":{"pageProps":{"allJobs":[
      {"id":"m1","title":"Project Manager","slug":"pm-brive","location":{"name":"Brive","country":{"name":"France"}}},
      {"id":"m2","title":"Project Manager","slug":"pm-de","location":{"name":"Munich","country":{"name":"Germany"}}}
    ]}}}
    </script>
    """
    motherson_detail = """
    <script id="__NEXT_DATA__" type="application/json">
    {"props":{"pageProps":{"job":{
      "introduction":"<p>Junior Project Manager in Brive.</p>",
      "tasks":"<p>Lead projects.</p>",
      "profile":"<p>French and English.</p>",
      "location":{"name":"Brive","country":{"name":"France"}},
      "applyUrl":"https://careers.motherson.com/apply/m1"
    }}}}
    </script>
    """
    m_rows = parse_motherson_listings(motherson_list, MothersonScraper.meta)
    assert len(m_rows) == 2
    m_det = parse_motherson_detail(motherson_detail)
    assert "Lead projects." in m_det.description

    monkeypatch.setattr(
        comp_base,
        "FetcherSession",
        lambda **kw: _FakeSession(
            lambda u: _FakeResponse(200, motherson_list)
            if u.endswith("/en/jobs")
            else _FakeResponse(200, motherson_detail)
        ),
    )
    m_offers, m_res = MothersonScraper().scrape_company(cfg)
    assert m_res.scanned == 2
    assert m_res.matched_listings == 1
    assert m_res.collected == 1
    assert m_offers[0].job_id == "motherson-m1"
    assert m_offers[0].location == "Brive, France"
