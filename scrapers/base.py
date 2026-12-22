"""Base scraper interface, shared Scrapling HTTP/sitemap client, and HTML/JSON-LD helpers."""

from __future__ import annotations

import gzip
import html as html_lib
import json
import random
import re
import time
import xml.etree.ElementTree as ET
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from scrapling.parser import Selector

from core.dedup import canonicalize_url
from core.models import JobOffer, SearchConfig

DEFAULT_BROWSER_HEADERS: dict[str, str] = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "fr-FR,fr;q=0.9,en-US;q=0.8,en;q=0.7",
}

DEFAULT_JSON_HEADERS: dict[str, str] = {
    "User-Agent": DEFAULT_BROWSER_HEADERS["User-Agent"],
    "Accept": "application/json",
}

SITEMAP_NS = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}

_BLOCKER_MARKERS = (
    "challenges.cloudflare.com",
    "geo.captcha-delivery.com",
    "cf-turnstile",
    "verify you are human",
    "test de sécurité",
    "test de securite",
)


class HumanInterventionRequiredError(Exception):
    """Raised when a CAPTCHA, anti-bot challenge, or rate limit blocks scraping."""

    def __init__(
        self,
        reason: str,
        url: str = "",
        partial_offers: Optional[list[JobOffer]] = None,
    ) -> None:
        super().__init__(reason)
        self.reason = reason
        self.url = url
        self.partial_offers: list[JobOffer] = list(partial_offers or [])


def detect_http_blocker(status_code: int, html: str, url: str = "") -> Optional[str]:
    """Detection-only safety check for HTTP anti-bot blocks or CAPTCHA gates.

    Returns a human-readable reason string if blocked, or None if clear.
    Never attempts to solve or bypass any challenge.
    """
    if status_code in (403, 429, 503):
        return f"HTTP {status_code} response (possible rate limit or anti-bot block)"
    low = (html or "").lower()
    if len(low) < 15000:
        for marker in _BLOCKER_MARKERS:
            if marker in low:
                return f"CAPTCHA/anti-bot challenge detected ('{marker}')"
    return None


def response_html(resp: Any) -> str:
    """Safely extract decoded HTML/text from a Scrapling response object."""
    html = getattr(resp, "html_content", "") or ""
    if html:
        return str(html)
    body = getattr(resp, "body", b"") or b""
    if isinstance(body, (bytes, bytearray)):
        return body.decode("utf-8", errors="replace")
    return str(body)


def html_to_clean_text(raw: str, *, unescape: bool = False) -> str:
    """Convert an HTML fragment (or plain text) into clean newline-separated text."""
    if not raw:
        return ""
    text = html_lib.unescape(raw) if unescape else raw
    if "<" not in text and ">" not in text:
        return re.sub(r"\n{3,}", "\n\n", text).strip()
    doc = Selector(text)
    extracted = str(
        doc.get_all_text(
            separator="\n",
            strip=True,
            ignore_tags=("script", "style", "noscript", "svg"),
        )
        or ""
    )
    lines = [ln.strip() for ln in extracted.splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(ln for ln in lines if ln)).strip()


def node_text(node: Any) -> str:
    """Extract collapsed text content from a Scrapling Selector node."""
    if node is None:
        return ""
    return str(
        node.get_all_text(
            separator=" ",
            strip=True,
            ignore_tags=("script", "style", "noscript", "svg"),
        )
        or node.text
        or ""
    ).strip()


def find_job_posting_jsonld(doc: Selector) -> Optional[dict[str, Any]]:
    """Find the first Schema.org JobPosting object inside JSON-LD script tags."""

    def _walk(node: Any) -> Optional[dict[str, Any]]:
        if isinstance(node, list):
            for item in node:
                found = _walk(item)
                if found:
                    return found
        elif isinstance(node, dict):
            node_type = node.get("@type")
            if node_type == "JobPosting" or (
                isinstance(node_type, list) and "JobPosting" in node_type
            ):
                return node
            for key in ("@graph", "itemListElement", "item"):
                if key in node:
                    found = _walk(node[key])
                    if found:
                        return found
        return None

    for script in doc.css('script[type="application/ld+json"]'):
        raw = str(script.text or "").strip()
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue
        jp = _walk(data)
        if jp:
            return jp
    return None


def format_jsonld_location(job_location: Any) -> tuple[str, str]:
    """Return (formatted_location, address_country) from JobPosting jobLocation."""
    loc_obj = job_location[0] if isinstance(job_location, list) and job_location else job_location
    if not isinstance(loc_obj, dict):
        return "", ""
    addr = loc_obj.get("address") if isinstance(loc_obj.get("address"), dict) else loc_obj
    raw_country = addr.get("addressCountry")
    if isinstance(raw_country, dict):
        country = str(raw_country.get("name") or "").strip().upper()
    else:
        country = str(raw_country or "").strip().upper()
    locality = str(addr.get("addressLocality") or "").strip()
    postal = str(addr.get("postalCode") or "").strip()
    region = str(addr.get("addressRegion") or "").strip()

    if locality and postal and len(postal) >= 2 and postal[:2].isdigit():
        return f"{locality} - {postal[:2]}", country
    if locality and region and locality.lower() != region.lower():
        return f"{locality}, {region}", country
    if locality:
        return locality, country
    if region:
        return region, country
    return "", country


def normalize_iso_date(raw: Any) -> str:
    """Normalize an ISO date string or Unix epoch timestamp (s or ms) to YYYY-MM-DD."""
    if not raw:
        return ""
    if isinstance(raw, (int, float)):
        ts = raw / 1000.0 if raw > 1e11 else raw
        try:
            return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")
        except (ValueError, OSError):
            return ""
    s = str(raw).strip()
    m = re.match(r"(\d{4}-\d{2}-\d{2})", s)
    return m.group(1) if m else s[:20]


class ScraplingHttpClient:
    """Managed standard Scrapling FetcherSession with polite delays, retries, and blocker checks.

    Accepts `session_factory` and `delay_fn` explicitly so scrapers remain easy to test
    with standard monkeypatching and never invoke any anti-bot bypass.
    """

    def __init__(
        self,
        *,
        session_factory: Callable[..., Any],
        headers: dict[str, str],
        timeout_sec: float,
        min_delay_sec: float = 1.5,
        max_delay_sec: float = 3.0,
        max_retries: int = 3,
        delay_fn: Optional[Callable[[float, float], float]] = None,
        log_fn: Optional[Callable[[str], None]] = None,
        source_label: str = "scraper",
    ) -> None:
        self._session_factory = session_factory
        self._headers = headers
        self._timeout_sec = timeout_sec
        self._min_delay_sec = min_delay_sec
        self._max_delay_sec = max_delay_sec
        self._max_retries = max_retries
        self._delay_fn = delay_fn or BaseScraper.polite_delay
        self._log_fn = log_fn or (lambda msg: print(msg))
        self._source_label = source_label
        self._cm: Any = None
        self._session: Any = None
        self._request_count = 0

    def __enter__(self) -> ScraplingHttpClient:
        self._open()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self._close()

    def _open(self) -> None:
        self._cm = self._session_factory(
            headers=self._headers,
            stealthy_headers=False,
            timeout=self._timeout_sec,
            retries=1,
        )
        self._session = self._cm.__enter__()

    def _close(self) -> None:
        if self._cm is None:
            return
        try:
            self._cm.__exit__(None, None, None)
        except Exception:
            pass
        finally:
            self._cm = None
            self._session = None

    def _get_response(
        self,
        url: str,
        *,
        partial_offers: Optional[list[JobOffer]] = None,
    ) -> Any:
        if self._request_count > 0:
            self._delay_fn(self._min_delay_sec, self._max_delay_sec)
        self._request_count += 1

        last_exc: Optional[Exception] = None
        for attempt in range(self._max_retries + 1):
            try:
                resp = self._session.get(url)
            except HumanInterventionRequiredError:
                raise
            except Exception as exc:
                last_exc = exc
                if attempt >= self._max_retries:
                    raise
                backoff = 2.0 * (attempt + 1)
                self._log_fn(
                    f"[{self._source_label}] Connection interrupted ({exc.__class__.__name__}), "
                    f"retrying {attempt + 1}/{self._max_retries} with fresh Scrapling session..."
                )
                self._close()
                self._open()
                self._delay_fn(backoff, backoff + 1.0)
                continue

            status_code = int(getattr(resp, "status", 0) or 0)
            html = response_html(resp)
            reason = detect_http_blocker(status_code, html, url)
            if reason:
                raise HumanInterventionRequiredError(
                    reason=reason,
                    url=url,
                    partial_offers=partial_offers,
                )
            if status_code >= 400:
                raise RuntimeError(f"HTTP {status_code} for {url}")
            return resp

        assert last_exc is not None
        raise last_exc

    def get(
        self,
        url: str,
        *,
        partial_offers: Optional[list[JobOffer]] = None,
    ) -> str:
        return response_html(self._get_response(url, partial_offers=partial_offers))

    def get_json(
        self,
        url: str,
        *,
        partial_offers: Optional[list[JobOffer]] = None,
    ) -> Any:
        resp = self._get_response(url, partial_offers=partial_offers)
        body = getattr(resp, "body", b"")
        if isinstance(body, (bytes, bytearray)) and body:
            return json.loads(body.decode("utf-8", errors="replace"))
        if isinstance(body, str) and body.strip():
            return json.loads(body)
        if callable(getattr(resp, "json", None)):
            return resp.json()
        raise ValueError("Empty API response body")


def fetch_sitemap_xml(
    url: str,
    *,
    fetcher: Any,
    headers: dict[str, str],
    timeout_sec: float,
    source_label: str,
    reject_empty_202: bool = False,
) -> ET.Element:
    """Fetch and parse an XML or gzipped-XML sitemap using standard Scrapling Fetcher."""
    resp = fetcher.get(url, headers=headers, stealthy_headers=False, timeout=timeout_sec)
    status_code = int(getattr(resp, "status", 0) or 0)
    reason = detect_http_blocker(status_code, response_html(resp), url)
    if reason:
        raise HumanInterventionRequiredError(
            reason=f"{reason} while fetching {source_label} sitemap",
            url=url,
        )
    payload = getattr(resp, "body", b"") or b""
    if reject_empty_202 and status_code == 202 and not payload:
        raise HumanInterventionRequiredError(
            reason=f"HTTP 202 empty WAF challenge response while fetching {source_label} sitemap",
            url=url,
        )
    if status_code >= 400:
        raise RuntimeError(f"HTTP {status_code} while fetching {url}")
    if payload[:2] == b"\x1f\x8b":
        payload = gzip.decompress(payload)
    return ET.fromstring(payload)


def load_sitemap_entries(
    index_url: str,
    *,
    fetcher: Any,
    shard_filter: str,
    source_label: str,
    timeout_sec: float,
    max_shards: int = 0,
    min_delay_sec: float = 1.5,
    max_delay_sec: float = 3.0,
    headers: Optional[dict[str, str]] = None,
    reject_empty_202: bool = False,
    delay_fn: Optional[Callable[[float, float], float]] = None,
    log_fn: Optional[Callable[[str], None]] = None,
) -> tuple[list[tuple[str, str]], Optional[HumanInterventionRequiredError]]:
    """Load (loc, lastmod) pairs from a sitemap index and matching shards."""
    active_headers = headers or DEFAULT_BROWSER_HEADERS
    delay = delay_fn or BaseScraper.polite_delay
    log = log_fn or (lambda msg: print(msg))

    log(f"[{source_label}] Fetching sitemap index: {index_url}")
    index_root = fetch_sitemap_xml(
        index_url,
        fetcher=fetcher,
        headers=active_headers,
        timeout_sec=timeout_sec,
        source_label=source_label,
        reject_empty_202=reject_empty_202,
    )

    needle = shard_filter.lower()
    shard_urls = [
        el.text.strip()
        for el in index_root.findall(".//s:loc", SITEMAP_NS)
        if el.text and needle in el.text.lower()
    ]
    if not shard_urls:
        log(f"[{source_label}] No {shard_filter} sitemap shards found in index.")
        return [], None

    selected_shards = shard_urls[:max_shards] if max_shards else shard_urls
    raw_entries: list[tuple[str, str]] = []
    partial_error: Optional[HumanInterventionRequiredError] = None

    for idx, shard_url in enumerate(selected_shards, start=1):
        if idx > 1:
            delay(min_delay_sec, max_delay_sec)
        log(f"[{source_label}] Reading sitemap shard {idx}/{len(selected_shards)}: {shard_url}")
        try:
            shard_root = fetch_sitemap_xml(
                shard_url,
                fetcher=fetcher,
                headers=active_headers,
                timeout_sec=timeout_sec,
                source_label=source_label,
                reject_empty_202=reject_empty_202,
            )
        except HumanInterventionRequiredError as exc:
            partial_error = exc
            break
        shard_count = 0
        for url_el in shard_root.findall("s:url", SITEMAP_NS):
            loc = (url_el.findtext("s:loc", "", SITEMAP_NS) or "").strip()
            lastmod = (url_el.findtext("s:lastmod", "", SITEMAP_NS) or "").strip()
            if loc:
                raw_entries.append((loc, lastmod))
                shard_count += 1
        log(f"[{source_label}] Loaded {shard_count} URLs from shard {idx}")

    return raw_entries, partial_error


class BaseScraper(ABC):
    """Abstract base class for job board scrapers."""

    source_name: str = "base"

    def __init__(self, logger: Optional[Callable[[str], None]] = None) -> None:
        self._log = logger
        self._known_described_urls: set[str] = set()
        self._on_offer: Optional[Callable[[JobOffer], None]] = None

    def configure_incremental(
        self,
        known_described_urls: Optional[set[str]] = None,
        on_offer: Optional[Callable[[JobOffer], None]] = None,
    ) -> None:
        """Configure resume-skipping of already-described URLs and per-offer checkpointing."""
        self._known_described_urls = {
            canonicalize_url(u) for u in (known_described_urls or set()) if u
        }
        self._on_offer = on_offer

    def _info(self, message: str) -> None:
        if self._log is not None:
            self._log(message)
        else:
            print(message)

    @abstractmethod
    def scrape(
        self,
        config: SearchConfig,
        max_pages: Optional[int] = None,
        max_jobs: Optional[int] = None,
        keyword_override: Optional[str] = None,
        listing_only: Optional[bool] = None,
    ) -> list[JobOffer]:
        """Scrape matching job offers and return normalized JobOffer objects."""

    @staticmethod
    def polite_delay(min_sec: float = 1.5, max_sec: float = 3.0) -> float:
        """Sleep a random duration in [min_sec, max_sec] between requests."""
        low = max(0.0, min(min_sec, max_sec))
        high = max(low, max(min_sec, max_sec))
        delay = random.uniform(low, high)
        time.sleep(delay)
        return delay
