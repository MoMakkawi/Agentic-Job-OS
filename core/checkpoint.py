"""Durable run checkpointing, URL outcome cache helpers, and internet-outage recovery."""

from __future__ import annotations

import socket
import threading
import time
from typing import Any, Callable, Optional

_NETWORK_ERROR_MARKERS: tuple[str, ...] = (
    "getaddrinfo",
    "failed to resolve",
    "name or service not known",
    "temporary failure in name resolution",
    "nodename nor servname",
    "could not resolve host",
    "network is unreachable",
    "no route to host",
    "connection timed out",
    "timed out",
    "connection reset",
    "connection aborted",
    "connection refused",
    "remote disconnected",
    "remotedisconnected",
    "broken pipe",
    "ssl: eof",
    "curl: (6)",
    "curl: (7)",
    "curl: (28)",
    "curl: (35)",
    "curl: (52)",
    "curl: (56)",
)


def is_network_exception(exc: BaseException) -> bool:
    """Return True when an exception looks like a transport/DNS/socket outage."""
    if isinstance(exc, (ConnectionError, TimeoutError, socket.gaierror, socket.timeout)):
        return True
    name = exc.__class__.__name__.lower()
    if any(
        tok in name
        for tok in ("connection", "timeout", "network", "dns", "socket", "transport", "connecterror")
    ):
        return True
    msg = str(exc).lower()
    return any(marker in msg for marker in _NETWORK_ERROR_MARKERS)


def check_internet_connectivity(timeout_sec: float = 3.0) -> bool:
    """Probe raw TCP reachability to public DNS endpoints (fast, zero HTTP overhead)."""
    for host, port in (("1.1.1.1", 443), ("8.8.8.8", 443)):
        sock: Optional[socket.socket] = None
        try:
            sock = socket.create_connection((host, port), timeout=timeout_sec)
            return True
        except OSError:
            continue
        finally:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
    return False


class NetworkGuard:
    """Coordinates all worker threads during local internet outages.

    Distinguishes single-site errors (probe succeeds -> site_error) from real local
    internet drops (probe fails -> pauses all workers, polls until recovered or
    `offline_wait_sec` expires, then aborts cleanly so progress can be resumed).
    """

    def __init__(
        self,
        *,
        offline_wait_sec: float = 300.0,
        poll_interval_sec: float = 5.0,
        probe_fn: Optional[Callable[[], bool]] = None,
        stop_event: Optional[threading.Event] = None,
        log_fn: Optional[Callable[[str], None]] = None,
    ) -> None:
        self._offline_wait_sec = max(0.0, float(offline_wait_sec))
        self._poll_interval_sec = max(0.01, float(poll_interval_sec))
        self._probe_fn = probe_fn or check_internet_connectivity
        self._stop_event = stop_event
        self._log_fn = log_fn or (lambda msg: print(msg))

        self._lock = threading.Lock()
        self._online_event = threading.Event()
        self._online_event.set()
        self._checking_offline = False
        self.offline_aborted = False
        self.outage_events = 0

    def _is_stopped(self) -> bool:
        return bool(self._stop_event is not None and self._stop_event.is_set())

    def wait_if_offline(self) -> bool:
        """Block while an outage recovery is in progress.

        Returns True when online (safe to proceed), False if stopped or offline timeout hit.
        """
        if self.offline_aborted or self._is_stopped():
            return False
        while not self._online_event.is_set():
            if self.offline_aborted or self._is_stopped():
                return False
            self._online_event.wait(timeout=0.1)
        return not (self.offline_aborted or self._is_stopped())

    def handle_connection_error(
        self,
        exc: BaseException,
        source_label: str = "scraper",
    ) -> str:
        """Classify a failure and optionally pause until connectivity returns.

        Returns:
          - "site_error": not a local internet outage; caller should use normal retry logic.
          - "recovered": internet dropped and came back; caller should retry without penalty.
          - "offline_timeout": outage exceeded offline_wait_sec or user stopped; pause & exit.
        """
        if not is_network_exception(exc):
            return "site_error"
        if self.offline_aborted or self._is_stopped():
            return "offline_timeout"

        is_leader = False
        with self._lock:
            if self.offline_aborted or self._is_stopped():
                return "offline_timeout"
            if self._checking_offline:
                is_leader = False
            else:
                self._checking_offline = True
                is_leader = True

        if not is_leader:
            return "recovered" if self.wait_if_offline() else "offline_timeout"

        # Probe connectivity while holding leader role.
        try:
            if self._probe_fn():
                return "site_error"

            # Confirmed offline — pause all sibling workers.
            with self._lock:
                self._online_event.clear()
                self.outage_events += 1

            t_start = time.monotonic()
            if self._offline_wait_sec <= 0.0:
                with self._lock:
                    self.offline_aborted = True
                    self._online_event.set()
                self._log_fn(
                    f"[network] Internet connection lost ({source_label}). "
                    "Progress is checkpointed in jobs.db — run 'python main.py --resume' once back online."
                )
                return "offline_timeout"

            self._log_fn(
                f"[network] Internet connection lost ({source_label}). "
                f"Pausing all workers and waiting up to {int(self._offline_wait_sec)}s to reconnect "
                "(progress is checkpointed in jobs.db)..."
            )
            while True:
                if self._is_stopped():
                    with self._lock:
                        self.offline_aborted = True
                        self._online_event.set()
                    return "offline_timeout"

                elapsed = time.monotonic() - t_start
                remaining = self._offline_wait_sec - elapsed
                if remaining <= 0.0:
                    with self._lock:
                        self.offline_aborted = True
                        self._online_event.set()
                    self._log_fn(
                        f"[network] Still offline after {int(elapsed)}s. "
                        "Pausing cleanly — run 'python main.py --resume' anytime to continue."
                    )
                    return "offline_timeout"

                sleep_for = min(self._poll_interval_sec, remaining)
                if self._stop_event is not None:
                    self._stop_event.wait(sleep_for)
                else:
                    time.sleep(sleep_for)

                if self._is_stopped():
                    with self._lock:
                        self.offline_aborted = True
                        self._online_event.set()
                    return "offline_timeout"

                if self._probe_fn():
                    downtime = time.monotonic() - t_start
                    with self._lock:
                        self._online_event.set()
                    self._log_fn(
                        f"[network] Connection restored after {downtime:.1f}s — resuming automatically."
                    )
                    return "recovered"
        finally:
            with self._lock:
                self._checking_offline = False
                if not self._online_event.is_set() and self.offline_aborted:
                    self._online_event.set()


class RunCheckpoint:
    """Thread-safe facade over SQLite durable checkpoint & URL cache tables."""

    SOURCE_DONE_UNIT = "__source_done__"

    def __init__(
        self,
        storage: Any,
        session_id: str,
        *,
        resumed: bool = False,
    ) -> None:
        self._storage = storage
        self.session_id = session_id
        self.resumed = resumed

    def is_source_done(self, source: str) -> bool:
        return self.SOURCE_DONE_UNIT in self.get_completed_units(source)

    def mark_source_done(self, source: str) -> None:
        self.mark_unit_done(source, self.SOURCE_DONE_UNIT)

    def is_unit_done(self, source: str, unit_key: str) -> bool:
        return unit_key in self.get_completed_units(source)

    def mark_unit_done(self, source: str, unit_key: str) -> None:
        self._storage.mark_checkpoint_unit(self.session_id, source, unit_key)

    def get_completed_units(self, source: str) -> set[str]:
        return self._storage.get_checkpoint_units(self.session_id, source)

    def save_candidates(
        self,
        source: str,
        items: list[tuple[str, dict[str, Any]]],
    ) -> None:
        if not items:
            return
        self._storage.save_pending_candidates(self.session_id, source, items)

    def load_pending_candidates(self, source: str) -> list[dict[str, Any]]:
        return self._storage.get_pending_candidates(self.session_id, source)

    def mark_candidate(self, source: str, url: str, status: str) -> None:
        if not url:
            return
        self._storage.mark_pending_candidate(self.session_id, source, url, status)

    def record_url_outcome(
        self,
        url: str,
        source: str,
        outcome: str,
        reason: str = "",
    ) -> None:
        if not url:
            return
        self._storage.record_url_outcome(url, source, outcome, reason=reason)

    def mark_paused(self, reason: str = "") -> None:
        self._storage.update_scrape_session(
            self.session_id, status="PAUSED", pause_reason=reason
        )

    def mark_completed(self) -> None:
        self._storage.update_scrape_session(
            self.session_id, status="COMPLETED", pause_reason=""
        )

    def get_progress(self) -> dict[str, Any]:
        return self._storage.get_session_progress(self.session_id)
