"""Live web search with typed results, recency mapping, and backend failover."""
from __future__ import annotations

import time
from typing import Callable, Optional
from urllib.parse import urlparse

import requests

from webaccess.cache import WebAccessCache, _DEFAULT_CACHE
from webaccess.models import ApprovedURLRegistry, SearchResponse, SearchResult
from webaccess.reliability import CircuitBreaker, _DEFAULT_BREAKER

_RECENCY_TO_DDG = {
    "day": "d",
    "today": "d",
    "24h": "d",
    "week": "w",
    "month": "m",
    "year": "y",
}

_DEFAULT_APPROVED_URLS = ApprovedURLRegistry()


def _extract_domain(url: str) -> str:
    try:
        return (urlparse(url).netloc or "").lower().removeprefix("www.")
    except Exception:
        return ""


def _ddgs_backend(query: str, mode: str, max_results: int, recency: str) -> list[SearchResult]:
    from ddgs import DDGS

    timelimit = _RECENCY_TO_DDG.get((recency or "").strip().lower())
    raw_items: list[dict] = []

    with DDGS() as ddgs:
        if mode == "news":
            kwargs = {"max_results": max_results}
            if timelimit:
                kwargs["timelimit"] = timelimit
            raw_items = list(ddgs.news(query, **kwargs) or [])
        else:
            kwargs = {"max_results": max_results}
            if timelimit:
                kwargs["timelimit"] = timelimit
            raw_items = list(ddgs.text(query, **kwargs) or [])

    results: list[SearchResult] = []
    for idx, item in enumerate(raw_items, start=1):
        url = (item.get("href") or item.get("url") or "").strip()
        if not url:
            continue
        results.append(
            SearchResult(
                title=(item.get("title") or "").strip(),
                url=url,
                snippet=(item.get("body") or item.get("snippet") or "").strip(),
                domain=_extract_domain(url),
                published_date=(item.get("date") or None),
                rank=idx,
                backend="ddgs",
            )
        )
    return results


def _keyed_provider_backend(query: str, mode: str, max_results: int, recency: str) -> list[SearchResult]:
    """Optional keyed search backend (Brave Search API or Tavily) configured in plugin_config.webaccess."""
    from memory.config_manager import get_plugin_config

    cfg = get_plugin_config("webaccess")
    provider = (cfg.get("search_provider") or "").strip().lower()
    api_key = (cfg.get("search_api_key") or "").strip()
    if not provider or not api_key:
        raise RuntimeError("No keyed search provider configured.")

    if provider == "brave":
        resp = requests.get(
            "https://api.search.brave.com/res/v1/web/search",
            headers={"Accept": "application/json", "X-Subscription-Token": api_key},
            params={"q": query, "count": max_results},
            timeout=10,
        )
        resp.raise_for_status()
        items = resp.json().get("web", {}).get("results", [])
        return [
            SearchResult(
                title=(it.get("title") or "").strip(),
                url=(it.get("url") or "").strip(),
                snippet=(it.get("description") or "").strip(),
                domain=_extract_domain(it.get("url") or ""),
                published_date=it.get("page_age"),
                rank=idx,
                backend="brave",
            )
            for idx, it in enumerate(items[:max_results], start=1)
            if it.get("url")
        ]

    if provider == "tavily":
        resp = requests.post(
            "https://api.tavily.com/search",
            json={"api_key": api_key, "query": query, "max_results": max_results},
            timeout=10,
        )
        resp.raise_for_status()
        items = resp.json().get("results", [])
        return [
            SearchResult(
                title=(it.get("title") or "").strip(),
                url=(it.get("url") or "").strip(),
                snippet=(it.get("content") or "").strip(),
                domain=_extract_domain(it.get("url") or ""),
                rank=idx,
                backend="tavily",
            )
            for idx, it in enumerate(items[:max_results], start=1)
            if it.get("url")
        ]

    raise RuntimeError(f"Unsupported keyed search provider '{provider}'.")


BackendFn = Callable[[str, str, int, str], list[SearchResult]]


def search_web(
    query: str,
    mode: str = "search",
    max_results: int = 5,
    recency: str = "any",
    backends: Optional[list[tuple[str, BackendFn]]] = None,
    approved_urls: Optional[ApprovedURLRegistry] = None,
    force_refresh: bool = False,
    cache: Optional[WebAccessCache] = None,
    breaker: Optional[CircuitBreaker] = None,
) -> SearchResponse:
    """
    Search the live web using prioritized backends with automatic failover,
    SQLite TTL caching, and per-backend circuit breakers.
    Never fabricates results: if every backend fails, returns ok=False with the error.
    """
    clean_q = " ".join((query or "").split()).strip()
    clean_mode = (mode or "search").strip().lower()
    clean_recency = (recency or "any").strip().lower()
    capped_n = max(1, min(int(max_results or 5), 15))

    if not clean_q:
        return SearchResponse(
            ok=False,
            query="",
            mode=clean_mode,
            recency=clean_recency,
            error="Empty search query.",
        )

    active_cache = cache if cache is not None else _DEFAULT_CACHE
    active_breaker = breaker if breaker is not None else _DEFAULT_BREAKER
    registry = approved_urls if approved_urls is not None else _DEFAULT_APPROVED_URLS

    if not force_refresh:
        cached = active_cache.get_search(clean_q, clean_mode, clean_recency)
        if cached:
            resp_obj = SearchResponse(**cached)
            registry.add_many([r.url for r in resp_obj.results])
            active_cache.log_event("web_search", clean_q, "cache", "ok", 0, len(resp_obj.results), True)
            return resp_obj

    if backends is not None:
        chain = backends
    else:
        chain = [("ddgs", _ddgs_backend), ("keyed_api", _keyed_provider_backend)]

    t0 = time.monotonic()
    errors: list[str] = []

    for name, fn in chain:
        if not active_breaker.allow(name):
            errors.append(f"{name}: circuit breaker open")
            continue
        try:
            hits = fn(clean_q, clean_mode, capped_n, clean_recency)
            latency_ms = int((time.monotonic() - t0) * 1000)
            active_breaker.record_success(name)
            registry.add_many([r.url for r in hits])
            resp_obj = SearchResponse(
                ok=True,
                query=clean_q,
                mode=clean_mode,
                recency=clean_recency,
                results=hits,
                backend_used=name,
                latency_ms=latency_ms,
            )
            ttl = 600 if clean_mode == "news" or clean_recency in ("day", "today", "24h") else 3600
            active_cache.put_search(clean_q, clean_mode, clean_recency, resp_obj.model_dump(), ttl_sec=ttl)
            active_cache.log_event("web_search", clean_q, name, "ok", latency_ms, len(hits), False)
            return resp_obj
        except Exception as exc:
            active_breaker.record_failure(name)
            errors.append(f"{name}: {exc}")

    latency_ms = int((time.monotonic() - t0) * 1000)
    active_cache.log_event("web_search", clean_q, "none", "error", latency_ms, 0, False)
    return SearchResponse(
        ok=False,
        query=clean_q,
        mode=clean_mode,
        recency=clean_recency,
        results=[],
        backend_used="",
        error=" | ".join(errors) if errors else "No search backends configured.",
        latency_ms=latency_ms,
    )
