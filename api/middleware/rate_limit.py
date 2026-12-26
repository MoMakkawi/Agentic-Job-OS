"""Thread-safe in-memory sliding-window rate limiter."""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from typing import Callable, Optional


class SlidingWindowRateLimiter:
    """Per-(bucket, client_key) sliding-window rate limiter (60s window default)."""

    def __init__(
        self,
        *,
        default_limit: int = 120,
        sensitive_limit: int = 20,
        window_sec: float = 60.0,
        clock: Optional[Callable[[], float]] = None,
    ) -> None:
        self.default_limit = max(1, int(default_limit))
        self.sensitive_limit = max(1, int(sensitive_limit))
        self.window_sec = max(1.0, float(window_sec))
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._buckets: dict[tuple[str, str], deque[float]] = {}

    def check(
        self,
        bucket: str,
        client_key: str,
        *,
        sensitive: bool = False,
        limit_override: Optional[int] = None,
    ) -> tuple[bool, int]:
        """Record a hit and return `(allowed, retry_after_sec)`."""
        limit = (
            max(1, int(limit_override))
            if limit_override is not None
            else (self.sensitive_limit if sensitive else self.default_limit)
        )
        now = self._clock()
        cutoff = now - self.window_sec
        key = (bucket, client_key or "unknown")

        with self._lock:
            dq = self._buckets.get(key)
            if dq is None:
                dq = deque()
                self._buckets[key] = dq
            while dq and dq[0] <= cutoff:
                dq.popleft()
            if len(dq) >= limit:
                oldest = dq[0]
                retry_after = max(1, int(math.ceil((oldest + self.window_sec) - now)))
                return False, retry_after
            dq.append(now)
            # Periodic cleanup of stale empty keys when map grows large
            if len(self._buckets) > 2048:
                stale = [k for k, v in self._buckets.items() if not v or v[-1] <= cutoff]
                for k in stale:
                    self._buckets.pop(k, None)
            return True, 0
