"""Base scraper interface, shared Scrapling HTTP/sitemap client, and HTML/JSON-LD helpers."""

from __future__ import annotations

import gzip
import html as html_lib
import json
import queue
import random
import re
import threading
import time
import xml.etree.ElementTree as ET
from abc import ABC, abstractmethod
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Callable, Optional, TypeVar

T = TypeVar("T")

from scrapling.fetchers import (
    Fetcher as _REAL_FETCHER,
    FetcherSession as _REAL_FETCHER_SESSION,
)
from scrapling.parser import Selector

from layers.scraping.utils.concurrency import (
    AdaptiveConcurrencyController,
    HostRateLimiterRegistry,
    compute_concurrency_plan,
)
from layers.scraping.utils.dedup import canonicalize_url, url_dedup_aliases
from shared.control import RunCancelledError, get_stop_event
from shared.models import JobOffer, SearchConfig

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


class ScrapingCancelledError(RunCancelledError):
    """Raised internally when the user requests a graceful stop."""


class NetworkOfflineError(Exception):
    """Raised when local internet connectivity drops past offline_wait_sec."""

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


def _interruptible_delay(
    delay_fn: Callable[..., float],
    min_sec: float,
    max_sec: float,
    stop_event: Optional[threading.Event] = None,
) -> float:
    """Sleep with instant wake-up on stop_event while preserving test monkeypatches."""
    if stop_event is not None and stop_event.is_set():
        return 0.0
    if stop_event is not None and delay_fn is BaseScraper.polite_delay:
        return BaseScraper.polite_delay(min_sec, max_sec, stop_event=stop_event)
    return delay_fn(min_sec, max_sec)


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
        stop_event: Optional[threading.Event] = None,
        rate_limiter: Optional[HostRateLimiterRegistry] = None,
        rate_limit_profile: str = "single_host_html",
        network_guard: Optional[Any] = None,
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
        self._stop_event = stop_event
        self._rate_limiter = rate_limiter
        self._rate_limit_profile = rate_limit_profile
        self._network_guard = network_guard
        self._cm: Any = None
        self._session: Any = None
        self._request_count = 0
        self.last_http_latency_sec: float = 0.0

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

    def _request_response(
        self,
        method: str,
        url: str,
        *,
        json_body: Any = None,
        headers: Optional[dict[str, str]] = None,
        partial_offers: Optional[list[JobOffer]] = None,
    ) -> Any:
        self.last_http_latency_sec = 0.0
        if self._stop_event is not None and self._stop_event.is_set():
            raise ScrapingCancelledError("Stopped by user")

        use_host_pacer = (
            self._rate_limiter is not None
            and self._delay_fn is BaseScraper.polite_delay
            and (self._min_delay_sec > 0.0 or self._max_delay_sec > 0.0)
        )
        if use_host_pacer and self._rate_limiter is not None:
            self._rate_limiter.wait_for(
                url,
                profile=self._rate_limit_profile,
                min_delay_sec=self._min_delay_sec,
                max_delay_sec=self._max_delay_sec,
                stop_event=self._stop_event,
            )
            if self._stop_event is not None and self._stop_event.is_set():
                raise ScrapingCancelledError("Stopped by user")
        elif self._request_count > 0:
            _interruptible_delay(
                self._delay_fn,
                self._min_delay_sec,
                self._max_delay_sec,
                self._stop_event,
            )
            if self._stop_event is not None and self._stop_event.is_set():
                raise ScrapingCancelledError("Stopped by user")
        self._request_count += 1

        last_exc: Optional[Exception] = None
        attempt = 0
        recovered_count = 0
        http_method = method.upper()
        while attempt <= self._max_retries:
            if self._stop_event is not None and self._stop_event.is_set():
                raise ScrapingCancelledError("Stopped by user")
            if self._network_guard is not None and not self._network_guard.wait_if_offline():
                if self._stop_event is not None and self._stop_event.is_set():
                    raise ScrapingCancelledError("Stopped by user")
                raise NetworkOfflineError(
                    reason="Internet connection lost",
                    url=url,
                    partial_offers=partial_offers,
                )
            try:
                t_net = time.perf_counter()
                if http_method == "GET":
                    resp = self._session.get(url)
                elif http_method == "POST":
                    kwargs: dict[str, Any] = {}
                    if json_body is not None:
                        kwargs["json"] = json_body
                    if headers:
                        kwargs["headers"] = headers
                    resp = self._session.post(url, **kwargs)
                else:
                    raise ValueError(f"Unsupported HTTP method: {method}")
                self.last_http_latency_sec = time.perf_counter() - t_net
            except (HumanInterventionRequiredError, ScrapingCancelledError, NetworkOfflineError):
                raise
            except Exception as exc:
                last_exc = exc
                if use_host_pacer and self._rate_limiter is not None:
                    self._rate_limiter.backoff(url, profile=self._rate_limit_profile)
                if self._stop_event is not None and self._stop_event.is_set():
                    raise ScrapingCancelledError("Stopped by user") from exc
                if self._network_guard is not None:
                    action = self._network_guard.handle_connection_error(exc, self._source_label)
                    if action == "offline_timeout":
                        raise NetworkOfflineError(
                            reason="Internet connection lost — paused safely",
                            url=url,
                            partial_offers=partial_offers,
                        ) from exc
                    if action == "recovered" and recovered_count < 5:
                        recovered_count += 1
                        self._close()
                        self._open()
                        continue
                if attempt >= self._max_retries:
                    raise
                backoff = 2.0 * (attempt + 1)
                self._log_fn(
                    f"[{self._source_label}] Connection interrupted ({exc.__class__.__name__}), "
                    f"retrying {attempt + 1}/{self._max_retries} with fresh Scrapling session..."
                )
                self._close()
                self._open()
                _interruptible_delay(self._delay_fn, backoff, backoff + 1.0, self._stop_event)
                if self._stop_event is not None and self._stop_event.is_set():
                    raise ScrapingCancelledError("Stopped by user") from exc
                attempt += 1
                continue

            status_code = int(getattr(resp, "status", 0) or 0)
            html = response_html(resp)
            reason = detect_http_blocker(status_code, html, url)
            if reason:
                if use_host_pacer and self._rate_limiter is not None and status_code in (429, 503):
                    self._rate_limiter.backoff(url, profile=self._rate_limit_profile, factor=2.0)
                raise HumanInterventionRequiredError(
                    reason=reason,
                    url=url,
                    partial_offers=partial_offers,
                )
            if status_code >= 400:
                raise RuntimeError(f"HTTP {status_code} for {url}")
            if use_host_pacer and self._rate_limiter is not None:
                self._rate_limiter.on_success(url, profile=self._rate_limit_profile)
            return resp

        assert last_exc is not None
        raise last_exc

    def _get_response(
        self,
        url: str,
        *,
        partial_offers: Optional[list[JobOffer]] = None,
    ) -> Any:
        return self._request_response("GET", url, partial_offers=partial_offers)

    @staticmethod
    def _decode_json_response(resp: Any) -> Any:
        body = getattr(resp, "body", b"")
        if isinstance(body, (bytes, bytearray)) and body:
            return json.loads(body.decode("utf-8", errors="replace"))
        if isinstance(body, str) and body.strip():
            return json.loads(body)
        if callable(getattr(resp, "json", None)):
            return resp.json()
        raise ValueError("Empty API response body")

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
        return self._decode_json_response(resp)

    def post_json(
        self,
        url: str,
        *,
        json_body: Any = None,
        headers: Optional[dict[str, str]] = None,
        partial_offers: Optional[list[JobOffer]] = None,
    ) -> Any:
        req_headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if headers:
            req_headers.update(headers)
        resp = self._request_response(
            "POST",
            url,
            json_body=json_body,
            headers=req_headers,
            partial_offers=partial_offers,
        )
        return self._decode_json_response(resp)


def fetch_sitemap_xml(
    url: str,
    *,
    fetcher: Any,
    headers: dict[str, str],
    timeout_sec: float,
    source_label: str,
    reject_empty_202: bool = False,
    network_guard: Optional[Any] = None,
) -> ET.Element:
    """Fetch and parse an XML or gzipped-XML sitemap using standard Scrapling Fetcher."""
    recovered = 0
    while True:
        if network_guard is not None and not network_guard.wait_if_offline():
            raise NetworkOfflineError(reason="Internet connection lost", url=url)
        try:
            resp = fetcher.get(url, headers=headers, stealthy_headers=False, timeout=timeout_sec)
            break
        except (HumanInterventionRequiredError, ScrapingCancelledError, NetworkOfflineError):
            raise
        except Exception as exc:
            if network_guard is not None:
                action = network_guard.handle_connection_error(exc, source_label)
                if action == "offline_timeout":
                    raise NetworkOfflineError(
                        reason="Internet connection lost while fetching sitemap",
                        url=url,
                    ) from exc
                if action == "recovered" and recovered < 5:
                    recovered += 1
                    continue
            raise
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
    concurrency: int | str = 1,
    active_sources: int = 1,
    delay_fn: Optional[Callable[[float, float], float]] = None,
    log_fn: Optional[Callable[[str], None]] = None,
    stop_event: Optional[threading.Event] = None,
    rate_limiter: Optional[HostRateLimiterRegistry] = None,
    network_guard: Optional[Any] = None,
) -> tuple[list[tuple[str, str]], Optional[HumanInterventionRequiredError]]:
    """Load (loc, lastmod) pairs from a sitemap index and matching shards."""
    if stop_event is not None and stop_event.is_set():
        return [], None

    active_headers = headers or DEFAULT_BROWSER_HEADERS
    delay = delay_fn or BaseScraper.polite_delay
    log = log_fn or (lambda msg: print(msg))
    use_session = fetcher is _REAL_FETCHER
    sitemap_timeout = max(timeout_sec, 45.0)
    use_host_pacer = (
        rate_limiter is not None
        and delay is BaseScraper.polite_delay
        and (min_delay_sec > 0.0 or max_delay_sec > 0.0)
    )

    def _fetch_xml_with(client: Any, target_url: str) -> ET.Element:
        if use_session:
            recovered = 0
            attempt = 0
            max_retries = 3
            active_client = client
            temp_cm: Any = None
            try:
                while True:
                    if stop_event is not None and stop_event.is_set():
                        raise ScrapingCancelledError("Stopped by user")
                    if network_guard is not None and not network_guard.wait_if_offline():
                        raise NetworkOfflineError(reason="Internet connection lost", url=target_url)
                    try:
                        resp = active_client.get(target_url)
                        break
                    except (HumanInterventionRequiredError, ScrapingCancelledError, NetworkOfflineError):
                        raise
                    except Exception as exc:
                        if stop_event is not None and stop_event.is_set():
                            raise ScrapingCancelledError("Stopped by user") from exc
                        if network_guard is not None:
                            action = network_guard.handle_connection_error(exc, source_label)
                            if action == "offline_timeout":
                                raise NetworkOfflineError(
                                    reason="Internet connection lost while fetching sitemap",
                                    url=target_url,
                                ) from exc
                            if action == "recovered" and recovered < 5:
                                recovered += 1
                                if temp_cm is not None:
                                    try:
                                        temp_cm.__exit__(None, None, None)
                                    except Exception:
                                        pass
                                temp_cm = _REAL_FETCHER_SESSION(
                                    headers=active_headers,
                                    stealthy_headers=False,
                                    timeout=sitemap_timeout,
                                    retries=1,
                                )
                                active_client = temp_cm.__enter__()
                                continue
                        if attempt >= max_retries:
                            raise
                        attempt += 1
                        backoff = 2.0 * attempt
                        log(
                            f"[{source_label}] Sitemap fetch interrupted ({exc.__class__.__name__}), "
                            f"retrying {attempt}/{max_retries}..."
                        )
                        _interruptible_delay(delay, backoff, backoff + 1.0, stop_event)
                        if stop_event is not None and stop_event.is_set():
                            raise ScrapingCancelledError("Stopped by user") from exc
                        if temp_cm is not None:
                            try:
                                temp_cm.__exit__(None, None, None)
                            except Exception:
                                pass
                        temp_cm = _REAL_FETCHER_SESSION(
                            headers=active_headers,
                            stealthy_headers=False,
                            timeout=sitemap_timeout,
                            retries=1,
                        )
                        active_client = temp_cm.__enter__()
            finally:
                if temp_cm is not None:
                    try:
                        temp_cm.__exit__(None, None, None)
                    except Exception:
                        pass
            status_code = int(getattr(resp, "status", 0) or 0)
            reason = detect_http_blocker(status_code, response_html(resp), target_url)
            if reason:
                raise HumanInterventionRequiredError(
                    reason=f"{reason} while fetching {source_label} sitemap",
                    url=target_url,
                )
            payload = getattr(resp, "body", b"") or b""
            if reject_empty_202 and status_code == 202 and not payload:
                raise HumanInterventionRequiredError(
                    reason=f"HTTP 202 empty WAF challenge response while fetching {source_label} sitemap",
                    url=target_url,
                )
            if status_code >= 400:
                raise RuntimeError(f"HTTP {status_code} while fetching {target_url}")
            if payload[:2] == b"\x1f\x8b":
                payload = gzip.decompress(payload)
            return ET.fromstring(payload)
        return fetch_sitemap_xml(
            target_url,
            fetcher=fetcher,
            headers=active_headers,
            timeout_sec=sitemap_timeout,
            source_label=source_label,
            reject_empty_202=reject_empty_202,
            network_guard=network_guard,
        )

    def _pace(target_url: str, worker_reqs: int) -> None:
        if use_host_pacer and rate_limiter is not None:
            rate_limiter.wait_for(
                target_url,
                profile="sitemap",
                min_delay_sec=min_delay_sec,
                max_delay_sec=max_delay_sec,
                stop_event=stop_event,
            )
        elif worker_reqs > 0:
            _interruptible_delay(delay, min_delay_sec, max_delay_sec, stop_event)

    log(f"[{source_label}] Fetching sitemap index: {index_url}")
    if use_session:
        with _REAL_FETCHER_SESSION(
            headers=active_headers,
            stealthy_headers=False,
            timeout=sitemap_timeout,
            retries=1,
        ) as idx_session:
            index_root = _fetch_xml_with(idx_session, index_url)
    else:
        index_root = _fetch_xml_with(fetcher, index_url)

    if stop_event is not None and stop_event.is_set():
        return [], None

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

    def _parse_shard(shard_root: ET.Element) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        for url_el in shard_root.findall("s:url", SITEMAP_NS):
            loc = (url_el.findtext("s:loc", "", SITEMAP_NS) or "").strip()
            lastmod = (url_el.findtext("s:lastmod", "", SITEMAP_NS) or "").strip()
            if loc:
                out.append((loc, lastmod))
        return out

    workers = compute_concurrency_plan(
        concurrency,
        source_profile="sitemap",
        min_delay_sec=min_delay_sec,
        max_delay_sec=max_delay_sec,
        active_sources=active_sources,
        item_count=len(selected_shards),
    ).max_workers
    if workers <= 1 or len(selected_shards) <= 1:
        if use_session:
            with _REAL_FETCHER_SESSION(
                headers=active_headers,
                stealthy_headers=False,
                timeout=sitemap_timeout,
                retries=1,
            ) as seq_session:
                for idx, shard_url in enumerate(selected_shards, start=1):
                    if stop_event is not None and stop_event.is_set():
                        break
                    _pace(shard_url, idx - 1)
                    if stop_event is not None and stop_event.is_set():
                        break
                    log(f"[{source_label}] Reading sitemap shard {idx}/{len(selected_shards)}: {shard_url}")
                    try:
                        shard_root = _fetch_xml_with(seq_session, shard_url)
                    except HumanInterventionRequiredError as exc:
                        partial_error = exc
                        break
                    except (NetworkOfflineError, ScrapingCancelledError):
                        raise
                    except Exception as exc:
                        log(
                            f"[{source_label}] Warning: skipping shard {idx}/{len(selected_shards)} "
                            f"after retries ({exc})."
                        )
                        continue
                    entries = _parse_shard(shard_root)
                    raw_entries.extend(entries)
                    log(f"[{source_label}] Loaded {len(entries)} URLs from shard {idx}")
        else:
            for idx, shard_url in enumerate(selected_shards, start=1):
                if stop_event is not None and stop_event.is_set():
                    break
                _pace(shard_url, idx - 1)
                if stop_event is not None and stop_event.is_set():
                    break
                log(f"[{source_label}] Reading sitemap shard {idx}/{len(selected_shards)}: {shard_url}")
                try:
                    shard_root = _fetch_xml_with(fetcher, shard_url)
                except HumanInterventionRequiredError as exc:
                    partial_error = exc
                    break
                except (NetworkOfflineError, ScrapingCancelledError):
                    raise
                except Exception as exc:
                    log(
                        f"[{source_label}] Warning: skipping shard {idx}/{len(selected_shards)} "
                        f"after retries ({exc})."
                    )
                    continue
                entries = _parse_shard(shard_root)
                raw_entries.extend(entries)
                log(f"[{source_label}] Loaded {len(entries)} URLs from shard {idx}")
        return raw_entries, partial_error

    lock = threading.Lock()
    local_stop = threading.Event()
    next_idx = 0
    shard_results: dict[int, list[tuple[str, str]]] = {}

    def _should_stop() -> bool:
        return local_stop.is_set() or (stop_event is not None and stop_event.is_set())

    def _shard_worker() -> None:
        nonlocal next_idx, partial_error
        worker_reqs = 0
        if use_session:
            with _REAL_FETCHER_SESSION(
                headers=active_headers,
                stealthy_headers=False,
                timeout=sitemap_timeout,
                retries=1,
            ) as worker_session:
                while True:
                    with lock:
                        if _should_stop() or next_idx >= len(selected_shards):
                            return
                        idx = next_idx
                        next_idx += 1
                        shard_url = selected_shards[idx]
                    _pace(shard_url, worker_reqs)
                    if _should_stop():
                        return
                    worker_reqs += 1
                    log(f"[{source_label}] Reading sitemap shard {idx + 1}/{len(selected_shards)}: {shard_url}")
                    try:
                        shard_root = _fetch_xml_with(worker_session, shard_url)
                    except HumanInterventionRequiredError as exc:
                        with lock:
                            if partial_error is None:
                                partial_error = exc
                            local_stop.set()
                        return
                    except (NetworkOfflineError, ScrapingCancelledError):
                        raise
                    except Exception as exc:
                        log(
                            f"[{source_label}] Warning: skipping shard {idx + 1}/{len(selected_shards)} "
                            f"after retries ({exc})."
                        )
                        continue
                    entries = _parse_shard(shard_root)
                    with lock:
                        shard_results[idx] = entries
                    log(f"[{source_label}] Loaded {len(entries)} URLs from shard {idx + 1}")
        else:
            while True:
                with lock:
                    if _should_stop() or next_idx >= len(selected_shards):
                        return
                    idx = next_idx
                    next_idx += 1
                    shard_url = selected_shards[idx]
                _pace(shard_url, worker_reqs)
                if _should_stop():
                    return
                worker_reqs += 1
                log(f"[{source_label}] Reading sitemap shard {idx + 1}/{len(selected_shards)}: {shard_url}")
                try:
                    shard_root = _fetch_xml_with(fetcher, shard_url)
                except HumanInterventionRequiredError as exc:
                    with lock:
                        if partial_error is None:
                            partial_error = exc
                        local_stop.set()
                    return
                except (NetworkOfflineError, ScrapingCancelledError):
                    raise
                except Exception as exc:
                    log(
                        f"[{source_label}] Warning: skipping shard {idx + 1}/{len(selected_shards)} "
                        f"after retries ({exc})."
                    )
                    continue
                entries = _parse_shard(shard_root)
                with lock:
                    shard_results[idx] = entries
                log(f"[{source_label}] Loaded {len(entries)} URLs from shard {idx + 1}")

    with ThreadPoolExecutor(max_workers=workers) as ex:
        futures = [ex.submit(_shard_worker) for _ in range(workers)]
        for fut in futures:
            fut.result()

    for idx in sorted(shard_results):
        raw_entries.extend(shard_results[idx])

    return raw_entries, partial_error


def run_parallel_detail_fetch(
    items: list[T],
    *,
    concurrency: int | str,
    jobs_limit: int,
    client_factory: Callable[[], ScraplingHttpClient],
    process_item: Callable[[ScraplingHttpClient, int, int, T], Optional[JobOffer]],
    on_offer: Optional[Callable[[JobOffer], None]] = None,
    preserve_unfetched_items: bool = False,
    max_consecutive_errors: int = 5,
    log_fn: Optional[Callable[[str], None]] = None,
    source_label: str = "scraper",
    stop_event: Optional[threading.Event] = None,
    controller: Optional[AdaptiveConcurrencyController] = None,
) -> list[JobOffer]:
    """Fetch detail pages concurrently using one persistent ScraplingHttpClient per worker.

    Ensures bounded concurrency (fixed or AIMD-adaptive via `controller`), polite
    per-worker delays, immediate stop propagation on user stop, anti-bot blockers/rate
    limits, or repeated failures, and safe out-of-lock `on_offer` callbacks.
    """
    if not items or (stop_event is not None and stop_event.is_set()):
        return []

    log = log_fn or (lambda msg: print(msg))
    if controller is not None:
        workers = max(1, min(controller.max_limit, len(items)))
    elif concurrency == "auto":
        plan = compute_concurrency_plan(
            "auto",
            source_profile="single_host_html",
            item_count=len(items),
            jobs_limit=jobs_limit,
        )
        controller = AdaptiveConcurrencyController(
            plan, log_fn=log, source_label=source_label
        )
        workers = max(1, min(controller.max_limit, len(items)))
    else:
        workers = max(1, min(int(concurrency or 1), len(items)))
    lock = threading.Lock()
    local_stop = threading.Event()
    next_idx = 0
    collected: list[JobOffer] = []
    unfetched_failed: list[tuple[int, T]] = []
    blocker_exc: Optional[HumanInterventionRequiredError] = None
    offline_exc: Optional[NetworkOfflineError] = None
    consecutive_errors = 0
    stopped_for_instability = False

    def _should_stop() -> bool:
        return local_stop.is_set() or (stop_event is not None and stop_event.is_set())

    def _worker() -> None:
        nonlocal next_idx, blocker_exc, offline_exc, consecutive_errors, stopped_for_instability
        with client_factory() as client:
            while True:
                acquired = False
                if controller is not None:
                    if _should_stop():
                        return
                    if not controller.acquire(stop_event=stop_event):
                        return
                    acquired = True

                with lock:
                    if (
                        _should_stop()
                        or (jobs_limit > 0 and len(collected) >= jobs_limit)
                        or next_idx >= len(items)
                    ):
                        if acquired and controller is not None:
                            controller.release_cancelled()
                        return
                    item_idx = next_idx
                    next_idx += 1
                    item = items[item_idx]

                t0 = time.perf_counter()
                try:
                    offer = process_item(client, item_idx + 1, len(items), item)
                except ScrapingCancelledError:
                    if acquired and controller is not None:
                        controller.release_cancelled()
                    return
                except NetworkOfflineError as exc:
                    if acquired and controller is not None:
                        controller.release_cancelled()
                    with lock:
                        unfetched_failed.append((item_idx, item))
                        if offline_exc is None:
                            offline_exc = exc
                        local_stop.set()
                    return
                except HumanInterventionRequiredError as exc:
                    if acquired and controller is not None:
                        controller.release_cancelled()
                    with lock:
                        unfetched_failed.append((item_idx, item))
                        if blocker_exc is None:
                            blocker_exc = exc
                        local_stop.set()
                    return
                except Exception as exc:
                    http_dt = float(getattr(client, "last_http_latency_sec", 0.0) or 0.0)
                    dt = http_dt if http_dt > 0.0 else (time.perf_counter() - t0)
                    if stop_event is not None and stop_event.is_set():
                        if acquired and controller is not None:
                            controller.release_cancelled()
                        return
                    if acquired and controller is not None:
                        controller.release(dt, success=False)
                    with lock:
                        unfetched_failed.append((item_idx, item))
                        consecutive_errors += 1
                        err_count = consecutive_errors
                        if err_count >= max_consecutive_errors:
                            stopped_for_instability = True
                            local_stop.set()
                    log(
                        f"[{source_label}] Warning: failed to fetch detail ({exc}) "
                        f"[{err_count}/{max_consecutive_errors} consecutive errors]."
                    )
                    if err_count >= max_consecutive_errors:
                        return
                    continue

                http_dt = float(getattr(client, "last_http_latency_sec", 0.0) or 0.0)
                dt = http_dt if http_dt > 0.0 else (time.perf_counter() - t0)
                if acquired and controller is not None:
                    controller.release(dt, success=True)

                emit_offer: Optional[JobOffer] = None
                with lock:
                    consecutive_errors = 0
                    if offer is not None:
                        if jobs_limit > 0 and len(collected) >= jobs_limit:
                            local_stop.set()
                            return
                        collected.append(offer)
                        if jobs_limit > 0 and len(collected) >= jobs_limit:
                            local_stop.set()
                        emit_offer = offer

                if emit_offer is not None and on_offer is not None:
                    on_offer(emit_offer)

    if workers == 1:
        _worker()
    else:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futures = [ex.submit(_worker) for _ in range(workers)]
            for fut in futures:
                fut.result()

    if stop_event is not None and stop_event.is_set() and blocker_exc is None and offline_exc is None:
        return collected

    if preserve_unfetched_items:
        remaining: list[Any] = [
            item for _, item in sorted(unfetched_failed, key=lambda pair: pair[0])
        ] + list(items[next_idx:])
    else:
        remaining = []

    if offline_exc is not None:
        offline_exc.partial_offers = collected + remaining
        raise offline_exc

    if blocker_exc is not None:
        blocker_exc.partial_offers = collected + remaining
        raise blocker_exc

    if stopped_for_instability:
        log(
            f"[{source_label}] Stopping detail fetch early due to persistent connection instability "
            "(all collected offers are preserved)."
        )
        return collected + remaining

    return collected


def run_streaming_detail_fetch(
    item_queue: queue.Queue[Optional[T]],
    *,
    jobs_limit: int,
    client_factory: Callable[[], ScraplingHttpClient],
    process_item: Callable[[ScraplingHttpClient, int, int, T], Optional[JobOffer]],
    on_offer: Optional[Callable[[JobOffer], None]] = None,
    max_consecutive_errors: int = 5,
    log_fn: Optional[Callable[[str], None]] = None,
    source_label: str = "scraper",
    stop_event: Optional[threading.Event] = None,
    controller: AdaptiveConcurrencyController,
    on_limit_reached: Optional[Callable[[], None]] = None,
    total_hint_fn: Optional[Callable[[], int]] = None,
) -> list[JobOffer]:
    """Consume items from a queue concurrently while Stage A is still discovering them."""
    log = log_fn or (lambda msg: print(msg))
    workers = max(1, int(controller.max_limit))
    lock = threading.Lock()
    local_stop = threading.Event()
    collected: list[JobOffer] = []
    blocker_exc: Optional[HumanInterventionRequiredError] = None
    offline_exc: Optional[NetworkOfflineError] = None
    consecutive_errors = 0
    stopped_for_instability = False
    processed_count = 0

    def _should_stop() -> bool:
        return local_stop.is_set() or (stop_event is not None and stop_event.is_set())

    def _trigger_limit_reached() -> None:
        if on_limit_reached is not None:
            on_limit_reached()

    def _worker() -> None:
        nonlocal blocker_exc, offline_exc, consecutive_errors, stopped_for_instability, processed_count
        with client_factory() as client:
            while True:
                if _should_stop():
                    return
                try:
                    item = item_queue.get(timeout=0.1)
                except queue.Empty:
                    continue
                if item is None:
                    item_queue.put(None)
                    return

                if _should_stop():
                    return
                if not controller.acquire(stop_event=stop_event):
                    return

                with lock:
                    if _should_stop() or (jobs_limit > 0 and len(collected) >= jobs_limit):
                        controller.release_cancelled()
                        local_stop.set()
                        _trigger_limit_reached()
                        return
                    processed_count += 1
                    idx = processed_count

                total_hint = total_hint_fn() if total_hint_fn is not None else idx
                total_display = max(idx, total_hint)

                t0 = time.perf_counter()
                try:
                    offer = process_item(client, idx, total_display, item)
                except ScrapingCancelledError:
                    controller.release_cancelled()
                    return
                except NetworkOfflineError as exc:
                    controller.release_cancelled()
                    with lock:
                        if offline_exc is None:
                            offline_exc = exc
                        local_stop.set()
                    _trigger_limit_reached()
                    return
                except HumanInterventionRequiredError as exc:
                    controller.release_cancelled()
                    with lock:
                        if blocker_exc is None:
                            blocker_exc = exc
                        local_stop.set()
                    _trigger_limit_reached()
                    return
                except Exception as exc:
                    http_dt = float(getattr(client, "last_http_latency_sec", 0.0) or 0.0)
                    dt = http_dt if http_dt > 0.0 else (time.perf_counter() - t0)
                    if stop_event is not None and stop_event.is_set():
                        controller.release_cancelled()
                        return
                    controller.release(dt, success=False)
                    with lock:
                        consecutive_errors += 1
                        err_count = consecutive_errors
                        if err_count >= max_consecutive_errors:
                            stopped_for_instability = True
                            local_stop.set()
                    log(
                        f"[{source_label}] Warning: failed to fetch detail ({exc}) "
                        f"[{err_count}/{max_consecutive_errors} consecutive errors]."
                    )
                    if err_count >= max_consecutive_errors:
                        _trigger_limit_reached()
                        return
                    continue

                http_dt = float(getattr(client, "last_http_latency_sec", 0.0) or 0.0)
                dt = http_dt if http_dt > 0.0 else (time.perf_counter() - t0)
                controller.release(dt, success=True)

                emit_offer: Optional[JobOffer] = None
                hit_limit = False
                with lock:
                    consecutive_errors = 0
                    if offer is not None:
                        if jobs_limit > 0 and len(collected) >= jobs_limit:
                            local_stop.set()
                            hit_limit = True
                        else:
                            collected.append(offer)
                            emit_offer = offer
                            if jobs_limit > 0 and len(collected) >= jobs_limit:
                                local_stop.set()
                                hit_limit = True

                if emit_offer is not None and on_offer is not None:
                    on_offer(emit_offer)
                if hit_limit:
                    _trigger_limit_reached()
                    return

    if workers == 1:
        _worker()
    else:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futures = [ex.submit(_worker) for _ in range(workers)]
            for fut in futures:
                fut.result()

    if stop_event is not None and stop_event.is_set() and blocker_exc is None and offline_exc is None:
        return collected

    if offline_exc is not None:
        offline_exc.partial_offers = list(collected)
        raise offline_exc

    if blocker_exc is not None:
        blocker_exc.partial_offers = list(collected)
        raise blocker_exc

    if stopped_for_instability:
        log(
            f"[{source_label}] Stopping detail fetch early due to persistent connection instability "
            "(all collected offers are preserved)."
        )

    return collected


class _CombinedStopEvent(threading.Event):
    """Threading event set when either a parent or local stop event is triggered."""

    def __init__(self, parent: Optional[threading.Event], local: threading.Event) -> None:
        super().__init__()
        self._parent = parent
        self._local = local

    def is_set(self) -> bool:  # type: ignore[override]
        return self._local.is_set() or (self._parent is not None and self._parent.is_set())

    def set(self) -> None:  # type: ignore[override]
        self._local.set()

    def wait(self, timeout: Optional[float] = None) -> bool:  # type: ignore[override]
        if self.is_set():
            return True
        if self._parent is None:
            return self._local.wait(timeout)
        deadline = None if timeout is None else (time.monotonic() + timeout)
        while not self.is_set():
            if deadline is None:
                self._local.wait(0.1)
            else:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return self.is_set()
                self._local.wait(min(0.1, remaining))
        return True


def run_parallel_work(
    items: list[T],
    *,
    worker_fn: Callable[[int, int, T, threading.Event], tuple[Any, list[JobOffer]]],
    concurrency: int | str = "auto",
    source_profile: str = "multi_host_api",
    active_sources: int = 1,
    jobs_limit: int = 0,
    log_fn: Optional[Callable[[str], None]] = None,
    source_label: str = "worker",
    stop_event: Optional[threading.Event] = None,
    on_result: Optional[Callable[[Any, list[JobOffer]], None]] = None,
    is_success: Optional[Callable[[Any], bool]] = None,
) -> tuple[list[Any], list[JobOffer]]:
    """Run per-item work sequentially or concurrently with AIMD control and blocker propagation."""
    if not items or (stop_event is not None and stop_event.is_set()):
        return [], []

    log = log_fn or (lambda msg: print(msg))
    plan = compute_concurrency_plan(
        concurrency,
        source_profile=source_profile,
        min_delay_sec=0.0,
        max_delay_sec=0.0,
        active_sources=active_sources,
        item_count=len(items),
        jobs_limit=jobs_limit,
    )
    if plan.mode == "auto":
        log(
            f"[auto-threads] {source_label}: start={plan.initial_workers}, "
            f"max={plan.max_workers} ({plan.reason})"
        )

    workers = plan.max_workers
    total = len(items)
    results_by_idx: dict[int, Any] = {}
    collected_offers: list[JobOffer] = []

    if workers <= 1:
        local_stop = threading.Event()
        combined_stop = _CombinedStopEvent(stop_event, local_stop)
        for idx, item in enumerate(items, start=1):
            if combined_stop.is_set() or (jobs_limit > 0 and len(collected_offers) >= jobs_limit):
                break
            try:
                res, item_offers = worker_fn(idx, total, item, combined_stop)
            except ScrapingCancelledError:
                break
            except NetworkOfflineError as exc:
                if exc.partial_offers:
                    collected_offers.extend(exc.partial_offers)
                exc.partial_offers = collected_offers
                raise
            except HumanInterventionRequiredError as exc:
                if exc.partial_offers:
                    collected_offers.extend(exc.partial_offers)
                exc.partial_offers = collected_offers
                raise

            results_by_idx[idx] = res
            emitted: list[JobOffer] = []
            for offer in item_offers:
                if jobs_limit > 0 and len(collected_offers) >= jobs_limit:
                    break
                collected_offers.append(offer)
                emitted.append(offer)
            if on_result is not None:
                on_result(res, emitted)
        ordered = [results_by_idx[i] for i in sorted(results_by_idx)]
        return ordered, collected_offers

    lock = threading.Lock()
    local_stop = threading.Event()
    combined_stop = _CombinedStopEvent(stop_event, local_stop)
    controller = AdaptiveConcurrencyController(
        plan,
        log_fn=log,
        source_label=source_label,
        latency_backoff=(source_profile != "multi_host_api"),
    )
    item_iter = iter(enumerate(items, start=1))
    blocker_exc: list[HumanInterventionRequiredError] = []
    offline_exc: list[NetworkOfflineError] = []

    def _worker() -> None:
        while True:
            if combined_stop.is_set():
                return
            if not controller.acquire(stop_event=stop_event):
                return
            with lock:
                if combined_stop.is_set() or (jobs_limit > 0 and len(collected_offers) >= jobs_limit):
                    controller.release_cancelled()
                    return
                nxt = next(item_iter, None)
            if nxt is None:
                controller.release_cancelled()
                return
            idx, item = nxt
            t0 = time.perf_counter()
            try:
                res, item_offers = worker_fn(idx, total, item, combined_stop)
            except ScrapingCancelledError:
                controller.release_cancelled()
                return
            except NetworkOfflineError as exc:
                controller.release_cancelled()
                with lock:
                    if exc.partial_offers:
                        collected_offers.extend(exc.partial_offers)
                    if not offline_exc:
                        offline_exc.append(exc)
                    local_stop.set()
                return
            except HumanInterventionRequiredError as exc:
                controller.release_cancelled()
                with lock:
                    if exc.partial_offers:
                        collected_offers.extend(exc.partial_offers)
                    if not blocker_exc:
                        blocker_exc.append(exc)
                    local_stop.set()
                return
            except Exception:
                controller.release(time.perf_counter() - t0, success=False)
                raise

            ok = True if is_success is None else bool(is_success(res))
            controller.release(time.perf_counter() - t0, success=ok)
            emitted: list[JobOffer] = []
            with lock:
                results_by_idx[idx] = res
                for offer in item_offers:
                    if jobs_limit > 0 and len(collected_offers) >= jobs_limit:
                        local_stop.set()
                        break
                    collected_offers.append(offer)
                    emitted.append(offer)
                if jobs_limit > 0 and len(collected_offers) >= jobs_limit:
                    local_stop.set()
            if on_result is not None:
                on_result(res, emitted)

    with ThreadPoolExecutor(max_workers=workers) as ex:
        futures = [ex.submit(_worker) for _ in range(workers)]
        for fut in futures:
            fut.result()

    if offline_exc:
        offline_exc[0].partial_offers = collected_offers
        raise offline_exc[0]

    if blocker_exc:
        blocker_exc[0].partial_offers = collected_offers
        raise blocker_exc[0]

    ordered = [results_by_idx[i] for i in sorted(results_by_idx)]
    return ordered, collected_offers


class BaseScraper(ABC):
    """Abstract base class for job board scrapers."""

    source_name: str = "base"

    def __init__(self, logger: Optional[Callable[[str], None]] = None) -> None:
        self._log = logger
        self._known_described_urls: set[str] = set()
        self._cached_skip_urls: set[str] = set()
        self._on_offer: Optional[Callable[[JobOffer], None]] = None
        self._on_url_outcome: Optional[Callable[[str, str, str], None]] = None
        self._checkpoint: Optional[Any] = None
        self._stop_event: Optional[threading.Event] = None

    def set_stop_event(self, stop_event: Optional[threading.Event]) -> None:
        """Attach a shared threading.Event used for cooperative user cancellation."""
        self._stop_event = stop_event

    def _is_stopped(self) -> bool:
        return bool(self._stop_event is not None and self._stop_event.is_set())

    def configure_incremental(
        self,
        known_described_urls: Optional[set[str]] = None,
        on_offer: Optional[Callable[[JobOffer], None]] = None,
        cached_skip_urls: Optional[set[str]] = None,
        on_url_outcome: Optional[Callable[[str, str, str], None]] = None,
        checkpoint: Optional[Any] = None,
    ) -> None:
        """Configure resume-skipping, URL outcome cache, checkpointing, and per-offer callbacks."""
        self._known_described_urls = set()
        for u in known_described_urls or set():
            if u:
                self._known_described_urls.update(url_dedup_aliases(u))
        self._cached_skip_urls = set()
        for u in cached_skip_urls or set():
            if u:
                self._cached_skip_urls.update(url_dedup_aliases(u))
        self._on_offer = on_offer
        self._on_url_outcome = on_url_outcome
        self._checkpoint = checkpoint

    def _should_skip_url(self, url: str) -> bool:
        keys = url_dedup_aliases(url)
        return any(
            k in self._known_described_urls or k in self._cached_skip_urls
            for k in keys
        )

    def _record_outcome(self, url: str, outcome: str, reason: str = "") -> None:
        canon = canonicalize_url(url)
        if not canon:
            return
        if self._on_url_outcome is not None:
            self._on_url_outcome(canon, outcome, reason)
        elif self._checkpoint is not None:
            self._checkpoint.record_url_outcome(canon, self.source_name, outcome, reason)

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
    ) -> list[JobOffer]:
        """Scrape matching job offers and return normalized JobOffer objects."""

    @staticmethod
    def polite_delay(
        min_sec: float = 1.5,
        max_sec: float = 3.0,
        stop_event: Optional[threading.Event] = None,
    ) -> float:
        """Sleep a random duration in [min_sec, max_sec] between requests.

        When `stop_event` is provided, waits interruptibly so cancellation wakes immediately.
        """
        low = max(0.0, min(min_sec, max_sec))
        high = max(low, max(min_sec, max_sec))
        delay = random.uniform(low, high)
        ev = stop_event if stop_event is not None else get_stop_event()
        if ev is not None:
            ev.wait(delay)
        else:
            time.sleep(delay)
        return delay
