"""Unit tests and live smoke test for webaccess M1 (web_search)."""
from __future__ import annotations

import sys
import unittest
from unittest.mock import MagicMock, patch

from webaccess.models import ApprovedURLRegistry, SearchResponse, SearchResult
from webaccess.search import search_web


class TestWebAccessM1(unittest.TestCase):
    def test_empty_query_returns_error(self):
        res = search_web("   ")
        self.assertFalse(res.ok)
        self.assertEqual(res.results, [])
        self.assertIn("Empty", res.error)

    def test_ddgs_text_search_returns_typed_results_and_approves_urls(self):
        fake_rows = [
            {
                "title": "Nairobi Weather",
                "href": "https://www.example.org/nairobi-weather",
                "body": "Partly cloudy, 23C.",
            },
            {
                "title": "Kenya Met",
                "href": "https://meteo.example.ke/forecast",
                "body": "Light winds.",
            },
        ]
        mock_ddgs_instance = MagicMock()
        mock_ddgs_instance.text.return_value = fake_rows
        mock_ddgs_cls = MagicMock()
        mock_ddgs_cls.return_value.__enter__.return_value = mock_ddgs_instance

        reg = ApprovedURLRegistry()
        with patch.dict("sys.modules", {"ddgs": MagicMock(DDGS=mock_ddgs_cls)}):
            res = search_web("Nairobi weather", mode="search", max_results=2, recency="day", approved_urls=reg, force_refresh=True)

        self.assertTrue(res.ok)
        self.assertEqual(res.backend_used, "ddgs")
        self.assertEqual(len(res.results), 2)
        self.assertEqual(res.results[0].domain, "example.org")
        self.assertEqual(res.results[0].rank, 1)
        self.assertTrue(reg.is_approved("https://www.example.org/nairobi-weather"))
        self.assertFalse(reg.is_approved("https://unapproved.example.com/guess"))
        mock_ddgs_instance.text.assert_called_once_with("Nairobi weather", max_results=2, timelimit="d")

    def test_failover_and_honest_failure(self):
        def failing_backend(q, m, n, r):
            raise ConnectionError("network unreachable")

        def working_backend(q, m, n, r):
            return [SearchResult(title="Fallback Hit", url="https://fallback.example/1", domain="fallback.example", backend="backup")]

        reg = ApprovedURLRegistry()
        res = search_web("python 3.14", backends=[("primary", failing_backend), ("backup", working_backend)], approved_urls=reg)
        self.assertTrue(res.ok)
        self.assertEqual(res.backend_used, "backup")
        self.assertEqual(len(res.results), 1)
        self.assertTrue(reg.is_approved("https://fallback.example/1"))

        res_fail = search_web("python 3.14", backends=[("primary", failing_backend)], force_refresh=True)
        self.assertFalse(res_fail.ok)
        self.assertEqual(res_fail.results, [])
        self.assertIn("network unreachable", res_fail.error)


def run_live_smoke() -> None:
    print("=== M1 Live Smoke Test: search_web('Nairobi weather', max_results=3) ===")
    res = search_web("Nairobi weather", mode="search", max_results=3, recency="week")
    print(f"ok={res.ok} backend={res.backend_used!r} latency_ms={res.latency_ms} error={res.error!r}")
    for r in res.results:
        print(f"  [{r.rank}] {r.title} ({r.domain}) -> {r.url}")


if __name__ == "__main__":
    if "--live" in sys.argv:
        run_live_smoke()
    else:
        unittest.main()
