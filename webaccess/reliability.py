"""Per-domain rate limiter and per-backend circuit breakers for webaccess (M6)."""
from __future__ import annotations

import threading
import time
from urllib.parse import urlparse


class DomainRateLimiter:
    """Ensures a minimum interval between requests to the same domain."""

    def __init__(self, min_interval_sec: float = 0.8) -> None:
        self.min_interval_sec = min_interval_sec
        self._lock = threading.Lock()
        self._last_hit: dict[str, float] = {}

    def wait(self, url_or_domain: str) -> None:
        host = urlparse(url_or_domain).netloc.lower() or url_or_domain.lower()
        with self._lock:
            now = time.monotonic()
            prev = self._last_hit.get(host, 0.0)
            gap = self.min_interval_sec - (now - prev)
            if gap > 0:
                time.sleep(min(gap, 2.0))
            self._last_hit[host] = time.monotonic()


class CircuitBreaker:
    """Trips open after consecutive failures and auto-resets after cooldown."""

    def __init__(self, failure_threshold: int = 3, cooldown_sec: float = 300.0) -> None:
        self.failure_threshold = failure_threshold
        self.cooldown_sec = cooldown_sec
        self._lock = threading.Lock()
        self._failures: dict[str, int] = {}
        self._open_until: dict[str, float] = {}

    def allow(self, backend: str) -> bool:
        with self._lock:
            until = self._open_until.get(backend, 0.0)
            if until and time.monotonic() < until:
                return False
            if until and time.monotonic() >= until:
                self._open_until.pop(backend, None)
                self._failures[backend] = 0
            return True

    def record_success(self, backend: str) -> None:
        with self._lock:
            self._failures[backend] = 0
            self._open_until.pop(backend, None)

    def record_failure(self, backend: str) -> None:
        with self._lock:
            count = self._failures.get(backend, 0) + 1
            self._failures[backend] = count
            if count >= self.failure_threshold:
                self._open_until[backend] = time.monotonic() + self.cooldown_sec


_DEFAULT_LIMITER = DomainRateLimiter()
_DEFAULT_BREAKER = CircuitBreaker()
