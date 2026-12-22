"""Modular site-specific scrapers package (powered by Scrapling)."""

from scrapers.ats_boards import ATSBoardsScraper
from scrapers.base import BaseScraper, HumanInterventionRequiredError, detect_http_blocker
from scrapers.hellowork import HelloWorkScraper
from scrapers.jobteaser import JobTeaserScraper
from scrapers.welcometothejungle import WelcomeToTheJungleScraper

__all__ = [
    "ATSBoardsScraper",
    "BaseScraper",
    "HelloWorkScraper",
    "HumanInterventionRequiredError",
    "JobTeaserScraper",
    "WelcomeToTheJungleScraper",
    "detect_http_blocker",
]
