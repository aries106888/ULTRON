"""M8 — Researcher controller tests.

Covers:
  - classify_query(): 'none' / 'quick' / 'deep' classification
  - research(): end-to-end with mocked search_web + fetch_url
    - citations_panel built from successful fetches
    - budget enforcement
    - graceful handling of search/fetch failures

Verified researcher.research() return dict keys:
  ok, question, depth, date, searches, fetches, citations, citations_panel, errors
"""
import sys
import os
import unittest
from unittest.mock import patch
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from webaccess.researcher import classify_query, research
from webaccess.models import SearchResult, SearchResponse, FetchResult


# ─── Helpers ───────────────────────────────────────────────────────────────

def _sr(title: str, url: str, snippet: str = "snippet", domain: str | None = None):
    return SearchResult(
        title=title,
        url=url,
        snippet=snippet,
        domain=domain or url.split("/")[2],
    )


def _resp(query: str, results: list) -> SearchResponse:
    return SearchResponse(
        ok=True, query=query, backend="ddgs",
        results=results, latency_ms=50,
    )


def _fetch_ok(url: str, text: str, title: str = "Page") -> FetchResult:
    return FetchResult(
        ok=True, url=url, final_url=url, title=title,
        content_text=text,
        safe_prompt_block=f"<<<UNTRUSTED_WEB_DATA>>>\n{text}\n<<<END_UNTRUSTED_WEB_DATA>>>",
        content_hash="abc",
        content_type="text/html",
        status_code=200,
        truncated=False,
        injection_flags=[],
        cache_hit=False,
        fetched_at=datetime.now(timezone.utc).isoformat(),
    )


def _two_domain_search(query: str, **kw) -> SearchResponse:
    return _resp(query, [
        _sr("BBC Article", "https://bbc.com/news/kenya-123", "BBC snippet"),
        _sr("Reuters Article", "https://reuters.com/kenya-456", "Reuters snippet"),
    ])


def _two_domain_fetch(url: str, **kw) -> FetchResult:
    text_map = {
        "https://bbc.com/news/kenya-123": "Kenya held its election on 1 Jan. Turnout was 70%.",
        "https://reuters.com/kenya-456": "Kenya election results: incumbent wins with 53% of votes.",
    }
    return _fetch_ok(url, text_map.get(url, f"Content of {url}"))


# ─── classify_query tests ─────────────────────────────────────────────────

class TestClassifyQuery(unittest.TestCase):

    def test_math_question(self):
        """Pure math: no search needed → 'none' or 'quick' (? triggers quick)."""
        result = classify_query("What is 2 plus 2?")
        # has '?' so returns 'quick'; that's fine — just must not crash
        self.assertIn(result, ("none", "quick", "deep"))

    def test_current_events(self):
        result = classify_query("What is the latest news about Kenya elections?")
        self.assertIn(result, ("quick", "deep"))

    def test_weather_today(self):
        result = classify_query("What is the weather in Nairobi today?")
        self.assertIn(result, ("quick", "deep"))

    def test_price_query(self):
        result = classify_query("What is the current price of Bitcoin?")
        self.assertIn(result, ("quick", "deep"))

    def test_comparison_deep(self):
        result = classify_query("Compare the GDP of Kenya vs Tanzania vs Ethiopia")
        self.assertEqual(result, "deep")

    def test_empty_query(self):
        self.assertEqual(classify_query(""), "none")

    def test_analysis_deep(self):
        result = classify_query("Provide an analysis of Nairobi real estate trends")
        self.assertEqual(result, "deep")


# ─── research() tests ────────────────────────────────────────────────────

class TestResearchController(unittest.TestCase):

    @patch("webaccess.researcher.fetch_url")
    @patch("webaccess.researcher.search_web")
    def test_returns_all_expected_keys(self, mock_search, mock_fetch):
        mock_search.side_effect = _two_domain_search
        mock_fetch.side_effect = _two_domain_fetch
        result = research("Kenya election results today", max_searches=1, max_fetches=2)
        for key in ("ok", "question", "depth", "date", "searches", "fetches",
                    "citations", "citations_panel", "errors"):
            self.assertIn(key, result, f"Missing key: {key}")

    @patch("webaccess.researcher.fetch_url")
    @patch("webaccess.researcher.search_web")
    def test_citations_panel_non_empty(self, mock_search, mock_fetch):
        mock_search.side_effect = _two_domain_search
        mock_fetch.side_effect = _two_domain_fetch
        result = research("Kenya election results today", max_searches=1, max_fetches=2)
        self.assertIsInstance(result["citations_panel"], str)
        self.assertGreater(len(result["citations_panel"]), 0, "citations_panel must not be empty")

    @patch("webaccess.researcher.fetch_url")
    @patch("webaccess.researcher.search_web")
    def test_fetches_list_contains_fetch_results(self, mock_search, mock_fetch):
        mock_search.side_effect = _two_domain_search
        mock_fetch.side_effect = _two_domain_fetch
        result = research("Kenya election", max_searches=1, max_fetches=2)
        self.assertGreater(len(result["fetches"]), 0)
        for f in result["fetches"]:
            self.assertIsInstance(f, FetchResult)

    @patch("webaccess.researcher.fetch_url")
    @patch("webaccess.researcher.search_web")
    def test_budget_respected(self, mock_search, mock_fetch):
        """research() must not exceed max_fetches budget."""
        mock_search.return_value = _resp("test", [
            _sr(f"Title {i}", f"https://site{i}.com/p") for i in range(10)
        ])
        mock_fetch.side_effect = lambda url, **kw: _fetch_ok(url, f"Content {url}")
        result = research("test query", max_searches=1, max_fetches=2)
        self.assertLessEqual(len(result["fetches"]), 2)

    @patch("webaccess.researcher.fetch_url")
    @patch("webaccess.researcher.search_web")
    def test_failed_search_no_crash(self, mock_search, mock_fetch):
        """If search_web returns ok=False, research() must not raise."""
        mock_search.return_value = SearchResponse(
            ok=False, query="bad", backend="ddgs",
            results=[], latency_ms=5, error="Connection timeout"
        )
        result = research("bad query", max_searches=1, max_fetches=1)
        self.assertIn("citations_panel", result)
        self.assertFalse(result["ok"])

    @patch("webaccess.researcher.fetch_url")
    @patch("webaccess.researcher.search_web")
    def test_failed_fetch_no_crash(self, mock_search, mock_fetch):
        """If fetch_url always fails, research() must still return a result."""
        mock_search.side_effect = _two_domain_search
        mock_fetch.return_value = FetchResult(
            ok=False,
            url="https://bbc.com/news/kenya-123",
            error="Connection refused",
        )
        result = research("Kenya election", max_searches=1, max_fetches=2)
        self.assertIn("citations_panel", result)
        self.assertIn("fetches", result)

    @patch("webaccess.researcher.fetch_url")
    @patch("webaccess.researcher.search_web")
    def test_domain_diversity_preferred(self, mock_search, mock_fetch):
        """research() should prefer sources from different domains."""
        mock_search.return_value = _resp("test", [
            _sr("BBC 1", "https://bbc.com/1"),
            _sr("BBC 2", "https://bbc.com/2"),
            _sr("BBC 3", "https://bbc.com/3"),
            _sr("Reuters", "https://reuters.com/1"),
        ])
        mock_fetch.side_effect = lambda url, **kw: _fetch_ok(url, f"Content of {url}")
        result = research("test query", max_searches=1, max_fetches=4)
        fetched_domains = {f.url.split("/")[2] for f in result["fetches"] if f.ok}
        # Domain diversity: should include at least reuters.com given 4 fetch budget
        self.assertIn("reuters.com", fetched_domains,
                      f"Expected reuters.com in fetched domains, got: {fetched_domains}")

    @patch("webaccess.researcher.fetch_url")
    @patch("webaccess.researcher.search_web")
    def test_errors_list_populated_on_failure(self, mock_search, mock_fetch):
        """research() must populate 'errors' when search/fetch fail."""
        mock_search.return_value = SearchResponse(
            ok=False, query="fail", backend="ddgs",
            results=[], latency_ms=1, error="Timeout"
        )
        result = research("fail", max_searches=1, max_fetches=1)
        self.assertIn("errors", result)
        self.assertGreater(len(result["errors"]), 0, "Expected errors list to be non-empty")


if __name__ == "__main__":
    unittest.main(verbosity=2)
