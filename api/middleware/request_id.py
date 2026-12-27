"""Request ID correlation, timing, in-memory metrics, and safe access logging."""

from __future__ import annotations

import logging
import re
import threading
import time
import uuid
from typing import Optional

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from shared.logging import get_logger, log_event

logger = get_logger("api.access")

_SAFE_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._\-]{1,64}$")
_QUIET_GET_PATHS = frozenset(
    {
        "/api/v1/jobs",
        "/api/v1/logs",
        "/api/v1/logs/stats",
        "/api/v1/system/tech-health",
        "/api/v1/system/health",
        "/api/v1/system/health/live",
        "/api/v1/system/health/ready",
        "/api/v1/jobs/summary",
        "/api/v1/executions",
    }
)


class RequestMetrics:
    """Thread-safe in-memory HTTP request counters for `/system/metrics`."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.total_requests: int = 0
        self.error_4xx: int = 0
        self.error_5xx: int = 0
        self.total_latency_ms: float = 0.0
        self.by_status: dict[str, int] = {}

    def record(self, status_code: int, latency_ms: float) -> None:
        with self._lock:
            self.total_requests += 1
            self.total_latency_ms += max(0.0, latency_ms)
            bucket = str(status_code)
            self.by_status[bucket] = self.by_status.get(bucket, 0) + 1
            if 400 <= status_code < 500:
                self.error_4xx += 1
            elif status_code >= 500:
                self.error_5xx += 1

    def snapshot(self) -> dict[str, object]:
        with self._lock:
            avg_ms = (
                round(self.total_latency_ms / self.total_requests, 2)
                if self.total_requests > 0
                else 0.0
            )
            return {
                "total_requests": self.total_requests,
                "error_4xx": self.error_4xx,
                "error_5xx": self.error_5xx,
                "avg_latency_ms": avg_ms,
                "by_status": dict(self.by_status),
            }


def _extract_request_id(scope: Scope) -> str:
    headers = scope.get("headers") or []
    for raw_k, raw_v in headers:
        if raw_k.lower() == b"x-request-id":
            candidate = raw_v.decode("latin-1", errors="ignore").strip()
            if _SAFE_REQUEST_ID_RE.match(candidate):
                return candidate
            break
    return f"req_{uuid.uuid4().hex[:12]}"


class RequestIDMiddleware:
    """Pure ASGI middleware attaching `X-Request-ID` and emitting safe access logs."""

    def __init__(self, app: ASGIApp, metrics: Optional[RequestMetrics] = None) -> None:
        self.app = app
        self.metrics = metrics or RequestMetrics()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        req_id = _extract_request_id(scope)
        state = scope.setdefault("state", {})
        state["request_id"] = req_id

        start = time.perf_counter()
        status_code = 500

        async def _send_wrapper(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message.get("status", 500))
                headers = list(message.get("headers") or [])
                if not any(k.lower() == b"x-request-id" for k, _ in headers):
                    headers.append((b"x-request-id", req_id.encode("latin-1")))
                message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, _send_wrapper)
        finally:
            latency_ms = round((time.perf_counter() - start) * 1000.0, 2)
            self.metrics.record(status_code, latency_ms)
            method = scope.get("method", "?")
            path = scope.get("path", "?")
            client = scope.get("client")
            client_ip = client[0] if client else "unknown"
            # Skip noisy routine 2xx GET polling and static asset fetches from pipeline.jsonl
            if method == "GET" and status_code < 400 and (path in _QUIET_GET_PATHS or not path.startswith("/api/")):
                return
            # Never log Authorization, Cookie, or query strings containing tokens
            log_level = (
                logging.ERROR
                if status_code >= 500
                else (logging.WARNING if status_code >= 400 else logging.INFO)
            )
            log_event(
                logger,
                log_level,
                f"{method} {path} -> {status_code} ({latency_ms:.1f}ms) [{req_id}]",
                request_id=req_id,
                method=method,
                path=path,
                status=status_code,
                latency_ms=latency_ms,
                client_ip=client_ip,
            )
