"""M6 — Cache and reliability tests.

Covers:
  - WebAccessCache: put/get for search and fetch, TTL expiry
  - CircuitBreaker: trips after N failures, resets after cooldown
  - DomainRateLimiter: enforces minimum interval between calls

Real signatures (verified from source):
  cache.get_search(query, mode, recency) -> dict | None
  cache.put_search(query, mode, recency, payload, ttl_sec=600)
  cache.get_fetch(url) -> dict | None
  cache.put_fetch(url, final_url, content_hash, payload, ttl_sec=86400)
  CircuitBreaker(failure_threshold=3, cooldown_sec=300.0)
  DomainRateLimiter(min_interval_sec=0.8)
"""
import sys
import os
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from webaccess.cache import WebAccessCache
from webaccess.reliability import CircuitBreaker, DomainRateLimiter


def _tmp_cache() -> WebAccessCache:
    """Return a WebAccessCache backed by a temp file (not :memory:, which breaks mkdir)."""
    with tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False) as f:
        return WebAccessCache(db_path=Path(f.name))


_PAYLOAD = {"ok": True, "query": "test", "results": [{"title": "R1", "url": "https://x.com"}]}
_FETCH_PAYLOAD = {"ok": True, "url": "https://x.com/page", "content_text": "some content"}


class TestWebAccessCacheSearch(unittest.TestCase):
    """SQLite cache for search results."""

    def setUp(self):
        self.cache = _tmp_cache()

    def test_search_cache_put_and_get_hit(self):
        """put_search + get_search within TTL must return the cached payload."""
        self.cache.put_search("Nairobi weather", "search", "", _PAYLOAD, ttl_sec=300)
        result = self.cache.get_search("Nairobi weather", "search", "")
        self.assertIsNotNone(result, "Expected a cache hit, got None")
        self.assertEqual(result["query"], "test")

    def test_search_cache_miss_on_different_query(self):
        """A different query must not return a cached result."""
        self.cache.put_search("BTC price", "search", "", _PAYLOAD, ttl_sec=300)
        result = self.cache.get_search("ETH price", "search", "")
        self.assertIsNone(result, "Expected cache miss, got a result")

    def test_search_cache_miss_on_different_mode(self):
        """Same query with different mode must miss."""
        self.cache.put_search("Kenya news", "search", "", _PAYLOAD, ttl_sec=300)
        result = self.cache.get_search("Kenya news", "news", "")
        self.assertIsNone(result, "Expected cache miss on different mode")

    def test_search_cache_ttl_expiry(self):
        """A result stored with ttl_sec=0 must be treated as already expired."""
        self.cache.put_search("expired query", "search", "", _PAYLOAD, ttl_sec=0)
        time.sleep(0.05)
        result = self.cache.get_search("expired query", "search", "")
        self.assertIsNone(result, "Expected TTL-expired cache to return None")

    def test_search_cache_overwrite_updates(self):
        """Storing the same query again must replace the old entry."""
        p1 = {**_PAYLOAD, "results": [{"title": "Old", "url": "https://old.com"}]}
        p2 = {**_PAYLOAD, "results": [{"title": "New", "url": "https://new.com"}]}
        self.cache.put_search("update test", "search", "", p1, ttl_sec=300)
        self.cache.put_search("update test", "search", "", p2, ttl_sec=300)
        result = self.cache.get_search("update test", "search", "")
        self.assertIsNotNone(result)
        self.assertEqual(result["results"][0]["title"], "New")


class TestWebAccessCacheFetch(unittest.TestCase):
    """SQLite cache for fetched pages."""

    def setUp(self):
        self.cache = _tmp_cache()

    def test_fetch_cache_put_and_hit(self):
        """put_fetch + get_fetch within TTL must return the cached payload."""
        url = "https://bbc.com/news/123"
        self.cache.put_fetch(url, url, "hashvalue", _FETCH_PAYLOAD, ttl_sec=600)
        cached = self.cache.get_fetch(url)
        self.assertIsNotNone(cached, "Expected fetch cache hit")
        self.assertTrue(cached["ok"])

    def test_fetch_cache_miss_on_different_url(self):
        """Different URL must not hit cached result."""
        self.cache.put_fetch("https://bbc.com/news/123", "https://bbc.com/news/123",
                             "h", _FETCH_PAYLOAD, ttl_sec=600)
        self.assertIsNone(self.cache.get_fetch("https://bbc.com/news/999"))

    def test_fetch_cache_expired(self):
        """ttl_sec=0 must yield a miss on retrieval."""
        url = "https://reuters.com/old"
        self.cache.put_fetch(url, url, "h", _FETCH_PAYLOAD, ttl_sec=0)
        time.sleep(0.05)
        self.assertIsNone(self.cache.get_fetch(url))


class TestCircuitBreaker(unittest.TestCase):
    """Circuit breaker trips after N failures and resets after cooldown."""

    def test_allow_before_failures(self):
        cb = CircuitBreaker(failure_threshold=3, cooldown_sec=60)
        self.assertTrue(cb.allow("example.com"))

    def test_trips_after_threshold_failures(self):
        cb = CircuitBreaker(failure_threshold=3, cooldown_sec=60)
        for _ in range(3):
            cb.record_failure("example.com")
        self.assertFalse(cb.allow("example.com"), "Expected OPEN after 3 failures")

    def test_does_not_trip_different_domain(self):
        cb = CircuitBreaker(failure_threshold=3, cooldown_sec=60)
        for _ in range(3):
            cb.record_failure("broken.example.com")
        self.assertTrue(cb.allow("other.example.com"))

    def test_resets_after_cooldown(self):
        """After cooldown_sec elapses, the breaker must allow again."""
        cb = CircuitBreaker(failure_threshold=2, cooldown_sec=0.1)
        cb.record_failure("test.com")
        cb.record_failure("test.com")
        self.assertFalse(cb.allow("test.com"))
        time.sleep(0.15)
        self.assertTrue(cb.allow("test.com"), "Expected reset after cooldown")

    def test_success_resets_failure_count(self):
        """A recorded success must clear the failure counter before the threshold."""
        cb = CircuitBreaker(failure_threshold=3, cooldown_sec=60)
        cb.record_failure("reset.com")
        cb.record_failure("reset.com")
        cb.record_success("reset.com")
        cb.record_failure("reset.com")  # only 1 failure now — should not trip
        self.assertTrue(cb.allow("reset.com"), "Expected success to reset failure count")

    def test_two_failures_below_threshold_allowed(self):
        """Two failures below threshold=3 must still allow calls."""
        cb = CircuitBreaker(failure_threshold=3, cooldown_sec=60)
        cb.record_failure("partial.com")
        cb.record_failure("partial.com")
        self.assertTrue(cb.allow("partial.com"))


class TestDomainRateLimiter(unittest.TestCase):
    """Rate limiter enforces minimum interval between requests to the same domain."""

    def test_first_call_allowed_immediately(self):
        """The very first call to a domain must not be blocked."""
        rl = DomainRateLimiter(min_interval_sec=5.0)
        start = time.monotonic()
        rl.wait("newdomain.com")
        elapsed = time.monotonic() - start
        self.assertLess(elapsed, 1.0, "First call should not wait")

    def test_second_call_respects_interval(self):
        """Second call within the interval must wait the remaining time."""
        rl = DomainRateLimiter(min_interval_sec=0.3)
        rl.wait("rate.test.com")       # first call — no wait
        start = time.monotonic()
        rl.wait("rate.test.com")       # second call — must wait ~0.3s
        elapsed = time.monotonic() - start
        self.assertGreaterEqual(elapsed, 0.25, f"Expected >=0.25s wait, got {elapsed:.3f}s")

    def test_different_domains_not_throttled(self):
        """Throttling on domain A must not delay calls to domain B."""
        rl = DomainRateLimiter(min_interval_sec=5.0)
        rl.wait("domain-a.com")
        start = time.monotonic()
        rl.wait("domain-b.com")     # separate domain — first call, no wait
        elapsed = time.monotonic() - start
        self.assertLess(elapsed, 1.0, "Different domain should not be throttled")

    def test_wait_after_interval_does_not_delay(self):
        """After the interval has fully elapsed, the next call must not wait."""
        rl = DomainRateLimiter(min_interval_sec=0.1)
        rl.wait("quick.com")
        time.sleep(0.2)             # fully elapsed
        start = time.monotonic()
        rl.wait("quick.com")
        elapsed = time.monotonic() - start
        self.assertLess(elapsed, 0.1, f"Should not wait after interval, got {elapsed:.3f}s")


if __name__ == "__main__":
    unittest.main(verbosity=2)
