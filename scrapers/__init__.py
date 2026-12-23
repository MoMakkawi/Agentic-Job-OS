"""Modular site-specific scrapers package (powered by Scrapling)."""

from scrapers.ats_boards import ATSBoardsScraper
from scrapers.base import (
    BaseScraper,
    HumanInterventionRequiredError,
    ScrapingCancelledError,
    detect_http_blocker,
)
from scrapers.companies import CompanySitesScraper
from scrapers.hellowork import HelloWorkScraper
from scrapers.jobteaser import JobTeaserScraper
from scrapers.startupmap import StartupMapScraper
from scrapers.stationf import StationFScraper
from scrapers.welcometothejungle import WelcomeToTheJungleScraper

__all__ = [
    "ATSBoardsScraper",
    "BaseScraper",
    "CompanySitesScraper",
    "HelloWorkScraper",
    "HumanInterventionRequiredError",
    "JobTeaserScraper",
    "ScrapingCancelledError",
    "StartupMapScraper",
    "StationFScraper",
    "WelcomeToTheJungleScraper",
    "detect_http_blocker",
]
