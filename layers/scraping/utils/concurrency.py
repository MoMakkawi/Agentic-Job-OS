"""Multi-factor automatic concurrency planning, AIMD adaptation, and per-host rate limiting."""

from __future__ import annotations

import os
import random
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable, Optional
from urllib.parse import urlsplit

from shared.control import get_stop_event

_PROFILE_SPECS: dict[str, tuple[Callable[[int], int], float, Optional[float]]] = {
    # profile -> (profile_cap_fn(cpus), est_rtt_sec, max_rps_or_None)
    "multi_host_api": (lambda cpus: min(max(6, cpus), 16), 0.35, None),
    "single_host_api": (lambda cpus: min(max(4, (cpus * 2) // 3), 8), 0.4, 5.0),
    "single_host_html": (lambda cpus: min(max(3, cpus // 2), 6), 0.6, 3.0),
    "search_html": (lambda cpus: min(max(2, cpus // 3), 5), 0.6, 2.5),
    "sitemap": (lambda cpus: min(max(4, cpus // 2), 8), 0.5, 6.0),
    "llm_api": (lambda cpus: min(max(4, cpus // 2), 8), 1.5, None),
}

_FIXED_PROFILE_CAPS: dict[str, int] = {
    "search_html": 6,
    "sitemap": 8,
    "multi_host_api": 16,
}


def profile_max_rps(profile: str) -> Optional[float]:
    """Return the configured max requests-per-second cap for a host profile, if any."""
    spec = _PROFILE_SPECS.get(profile)
    return spec[2] if spec is not None else None


def parse_concurrency_setting(raw: Any) -> int | str:
    """Parse a concurrency config/CLI value into 'auto' or a positive integer."""
    if raw is None:
        return "auto"
    if isinstance(raw, bool):
        raise ValueError(f"Invalid concurrency value {raw!r}; expected 'auto' or a positive integer.")
    if isinstance(raw, int):
        if raw < 1:
            raise ValueError(f"Invalid concurrency value {raw!r}; must be >= 1 or 'auto'.")
        return raw
    text = str(raw).strip().lower()
    if not text or text == "auto":
        return "auto"
    if text.isdigit():
        val = int(text)
        if val >= 1:
            return val
    raise ValueError(f"Invalid concurrency value {raw!r}; expected 'auto' or a positive integer.")


@dataclass(frozen=True)
class ConcurrencyPlan:
    """Computed initial and maximum worker bounds along with the factors used."""

    mode: str  # "auto" | "fixed"
    initial_workers: int
    max_workers: int
    adaptive: bool
    cpu_count: int
    source_profile: str
    active_sources: int
    avg_delay_sec: float
    reason: str


def compute_concurrency_plan(
    setting: int | str = "auto",
    *,
    source_profile: str = "single_host_html",
    min_delay_sec: float = 1.5,
    max_delay_sec: float = 3.0,
    active_sources: int = 1,
    item_count: int = 0,
    jobs_limit: int = 0,
    cpu_count: Optional[int] = None,
) -> ConcurrencyPlan:
    """Compute a concurrency plan from CPU, host profile, delay (Little's Law), and workload."""
    parsed = parse_concurrency_setting(setting)
    profile = source_profile if source_profile in _PROFILE_SPECS else "single_host_html"
    cpus = max(1, int(cpu_count if cpu_count is not None else (os.cpu_count() or 2)))
    low_delay = max(0.0, float(min_delay_sec or 0.0))
    high_delay = max(low_delay, float(max_delay_sec or 0.0))
    avg_delay = (low_delay + high_delay) / 2.0
    sources = max(1, int(active_sources or 1))

    if parsed != "auto":
        workers = int(parsed)
        hard_cap = _FIXED_PROFILE_CAPS.get(profile)
        if hard_cap is not None:
            workers = min(workers, hard_cap)
        if item_count > 0:
            workers = min(workers, item_count)
        if jobs_limit > 0:
            workers = min(workers, jobs_limit)
        workers = max(1, workers)
        return ConcurrencyPlan(
            mode="fixed",
            initial_workers=workers,
            max_workers=workers,
            adaptive=False,
            cpu_count=cpus,
            source_profile=profile,
            active_sources=sources,
            avg_delay_sec=avg_delay,
            reason=f"fixed={parsed}, host={profile}",
        )

    cap_fn, est_rtt, max_rps = _PROFILE_SPECS[profile]
    profile_cap = cap_fn(cpus)
    process_budget = max(8, min(cpus * 6, 64))
    per_source_budget = max(2, process_budget // sources)
    cycle_sec = avg_delay + est_rtt
    rate_cap = profile_cap if max_rps is None else max(1, int(round(max_rps * cycle_sec)))

    max_w = max(1, min(profile_cap, rate_cap, per_source_budget))
    if item_count > 0:
        max_w = min(max_w, item_count)
    if jobs_limit > 0:
        max_w = min(max_w, jobs_limit)
    max_w = max(1, max_w)

    init_w = 1 if max_w <= 1 else min(max_w, max(2, (max_w * 2) // 3))
    if init_w == max_w and max_w >= 3:
        init_w = max_w - 1
    reason = f"cpu={cpus}, host={profile}, delay={avg_delay:.1f}s, sources={sources}"
    return ConcurrencyPlan(
        mode="auto",
        initial_workers=init_w,
        max_workers=max_w,
        adaptive=max_w > 1,
        cpu_count=cpus,
        source_profile=profile,
        active_sources=sources,
        avg_delay_sec=avg_delay,
        reason=reason,
    )


class AdaptiveConcurrencyController:
    """Thread-safe AIMD concurrency gate (slow-start, additive increase, multiplicative decrease)."""

    def __init__(
        self,
        plan: ConcurrencyPlan,
        *,
        log_fn: Optional[Callable[[str], None]] = None,
        source_label: str = "scraper",
        ewma_alpha: float = 0.25,
        latency_backoff: bool = True,
    ) -> None:
        self._cond = threading.Condition()
        self._min_limit = 1
        self._max_limit = max(1, int(plan.max_workers))
        self._limit = max(1, min(int(plan.initial_workers), self._max_limit))
        self._adaptive = bool(plan.adaptive and self._max_limit > 1)
        self._latency_backoff = bool(latency_backoff)
        self._in_flight = 0
        self._ewma_alpha = float(ewma_alpha)
        self._ewma_latency: Optional[float] = None
        self._recent_latencies: deque[float] = deque(maxlen=30)
        self._success_streak = 0
        self._log_fn = log_fn or (lambda msg: print(msg))
        self._source_label = source_label

    @property
    def current_limit(self) -> int:
        with self._cond:
            return self._limit

    @property
    def max_limit(self) -> int:
        return self._max_limit

    @property
    def ewma_latency(self) -> Optional[float]:
        with self._cond:
            return self._ewma_latency

    def acquire(self, stop_event: Optional[threading.Event] = None) -> bool:
        """Block until a concurrency slot is available, waking promptly on stop_event."""
        with self._cond:
            while self._in_flight >= self._limit:
                if stop_event is not None and stop_event.is_set():
                    return False
                self._cond.wait(timeout=0.1)
            if stop_event is not None and stop_event.is_set():
                return False
            self._in_flight += 1
            return True

    def release_cancelled(self) -> None:
        """Release a slot without updating AIMD latency/error metrics."""
        with self._cond:
            if self._in_flight > 0:
                self._in_flight -= 1
            self._cond.notify_all()

    def release(self, latency_sec: float, *, success: bool) -> None:
        """Release a slot and update the AIMD concurrency limit based on request outcome."""
        log_msg: Optional[str] = None
        lat = max(0.0, float(latency_sec))

        with self._cond:
            if self._in_flight > 0:
                self._in_flight -= 1

            if self._adaptive:
                if not success:
                    self._success_streak = 0
                    new_limit = max(self._min_limit, self._limit // 2)
                    if new_limit < self._limit:
                        old = self._limit
                        self._limit = new_limit
                        log_msg = (
                            f"[auto-threads] {self._source_label}: backing off "
                            f"{old} -> {new_limit} worker(s) (transient error)"
                        )
                else:
                    if self._ewma_latency is None:
                        self._ewma_latency = lat
                    else:
                        self._ewma_latency = (
                            self._ewma_alpha * lat
                            + (1.0 - self._ewma_alpha) * self._ewma_latency
                        )
                    sample_base = max(lat, 0.05)
                    self._recent_latencies.append(sample_base)
                    base_lat = min(self._recent_latencies)

                    if (
                        self._latency_backoff
                        and lat > 0.5
                        and self._ewma_latency > max(base_lat * 2.5, base_lat + 1.5)
                    ):
                        self._success_streak = 0
                        new_limit = max(self._min_limit, self._limit // 2)
                        if new_limit < self._limit:
                            old = self._limit
                            self._limit = new_limit
                            log_msg = (
                                f"[auto-threads] {self._source_label}: backing off "
                                f"{old} -> {new_limit} worker(s) "
                                f"(latency spike: {self._ewma_latency:.2f}s avg vs {base_lat:.2f}s base)"
                            )
                    else:
                        self._success_streak += 1
                        threshold = max(3, self._limit)
                        if self._limit < self._max_limit and self._success_streak >= threshold:
                            old = self._limit
                            self._limit += 1
                            self._success_streak = 0
                            log_msg = (
                                f"[auto-threads] {self._source_label}: scaling up "
                                f"{old} -> {self._limit}/{self._max_limit} worker(s) "
                                f"(healthy streak, avg latency {self._ewma_latency:.2f}s)"
                            )

            self._cond.notify_all()

        if log_msg:
            self._log_fn(log_msg)


class HostRateLimiter:
    """Thread-safe smooth dispatch pacer using slot reservation (no startup bursts)."""

    def __init__(
        self,
        base_interval_sec: float,
        *,
        max_interval_sec: float = 5.0,
        jitter_ratio: float = 0.15,
    ) -> None:
        self._lock = threading.Lock()
        self._base_interval = max(0.0, float(base_interval_sec))
        self._max_interval = max(self._base_interval, float(max_interval_sec))
        self._current_interval = self._base_interval
        self._jitter_ratio = max(0.0, float(jitter_ratio))
        self._next_slot = 0.0
        self._success_streak = 0

    @property
    def current_interval(self) -> float:
        with self._lock:
            return self._current_interval

    def wait(self, stop_event: Optional[threading.Event] = None) -> float:
        """Reserve the next dispatch slot and sleep interruptibly until that time."""
        if self._base_interval <= 0.0:
            return 0.0
        eff_stop = stop_event if stop_event is not None else get_stop_event()
        if eff_stop is not None and eff_stop.is_set():
            return 0.0

        with self._lock:
            now = time.monotonic()
            interval = self._current_interval
            if interval <= 0.0:
                return 0.0
            jitter = (
                random.uniform(1.0 - self._jitter_ratio, 1.0 + self._jitter_ratio)
                if self._jitter_ratio > 0.0
                else 1.0
            )
            step = interval * jitter
            if now >= self._next_slot:
                dispatch_at = now
                self._next_slot = now + step
            else:
                dispatch_at = self._next_slot
                self._next_slot = dispatch_at + step
            delay = dispatch_at - now

        if delay <= 0.0:
            return 0.0
        if eff_stop is not None:
            eff_stop.wait(delay)
        else:
            time.sleep(delay)
        return delay

    def backoff(self, factor: float = 1.5) -> None:
        """Increase inter-request interval on transient failures."""
        if self._base_interval <= 0.0:
            return
        with self._lock:
            self._success_streak = 0
            self._current_interval = min(
                self._max_interval,
                max(self._base_interval, self._current_interval * max(1.0, factor)),
            )

    def on_success(self) -> None:
        """Gradually decay interval back toward base_interval after sustained successes."""
        if self._base_interval <= 0.0:
            return
        with self._lock:
            if self._current_interval <= self._base_interval:
                return
            self._success_streak += 1
            if self._success_streak >= 5:
                self._success_streak = 0
                self._current_interval = max(
                    self._base_interval,
                    self._current_interval * 0.85,
                )


class HostRateLimiterRegistry:
    """Shares HostRateLimiter instances keyed by (hostname, profile) across all workers."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._limiters: dict[tuple[str, str], HostRateLimiter] = {}
        self._noop = HostRateLimiter(0.0)

    @staticmethod
    def _hostname(url: str) -> str:
        return (urlsplit(url or "").hostname or "").strip().lower()

    def for_url(
        self,
        url: str,
        *,
        profile: str = "single_host_html",
        min_delay_sec: float = 0.0,
        max_delay_sec: float = 0.0,
    ) -> HostRateLimiter:
        """Return (and lazily create) the shared limiter for a URL's hostname and profile."""
        low = max(0.0, float(min_delay_sec or 0.0))
        high = max(low, float(max_delay_sec or 0.0))
        if low <= 0.0 and high <= 0.0:
            return self._noop

        avg_delay = (low + high) / 2.0
        max_rps = profile_max_rps(profile)
        if max_rps is None:
            return self._noop

        interval = min(avg_delay, max(0.05, 1.0 / max_rps))
        host = self._hostname(url)
        if not host:
            return self._noop
        key = (host, profile)
        with self._lock:
            limiter = self._limiters.get(key)
            if limiter is None:
                limiter = HostRateLimiter(
                    interval,
                    max_interval_sec=max(5.0, high * 2.0),
                )
                self._limiters[key] = limiter
            return limiter

    def wait_for(
        self,
        url: str,
        *,
        profile: str = "single_host_html",
        min_delay_sec: float = 0.0,
        max_delay_sec: float = 0.0,
        stop_event: Optional[threading.Event] = None,
    ) -> float:
        limiter = self.for_url(
            url,
            profile=profile,
            min_delay_sec=min_delay_sec,
            max_delay_sec=max_delay_sec,
        )
        return limiter.wait(stop_event=stop_event)

    def backoff(
        self,
        url: str,
        *,
        profile: str = "single_host_html",
        factor: float = 1.5,
    ) -> None:
        host = self._hostname(url)
        if not host:
            return
        with self._lock:
            limiter = self._limiters.get((host, profile))
        if limiter is not None:
            limiter.backoff(factor=factor)

    def on_success(self, url: str, *, profile: str = "single_host_html") -> None:
        host = self._hostname(url)
        if not host:
            return
        with self._lock:
            limiter = self._limiters.get((host, profile))
        if limiter is not None:
            limiter.on_success()
