"""Multi-step research() controller with budgets, date awareness, and conflict reporting (M8)."""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from webaccess.citations import Citation, build_citations, format_citations_panel
from webaccess.fetch import fetch_url
from webaccess.models import ApprovedURLRegistry, FetchResult, SearchResponse
from webaccess.search import search_web


def classify_query(question: str) -> str:
    """Classify a question into 'none', 'quick', or 'deep' research complexity."""
    ql = (question or "").strip().lower()
    if not ql:
        return "none"
    deep_markers = ("compare", "vs", "versus", "difference between", "research", "pros and cons", "analysis")
    if any(m in ql for m in deep_markers):
        return "deep"
    quick_markers = (
        "weather", "latest", "current", "today", "news", "price", "cost",
        "ceo", "president", "who is", "version", "release", "score", "still",
    )
    if any(m in ql for m in quick_markers) or "?" in ql:
        return "quick"
    return "quick"


def research(
    question: str,
    depth: str = "auto",
    max_searches: Optional[int] = None,
    max_fetches: Optional[int] = None,
    approved_urls: Optional[ApprovedURLRegistry] = None,
) -> dict:
    """
    Execute bounded multi-step research: search -> pick diverse top URLs -> fetch ->
    build structured citations & untrusted-data blocks for synthesis.
    """
    clean_q = " ".join((question or "").split()).strip()
    if not clean_q:
        return {"ok": False, "error": "Empty research question.", "citations": [], "fetches": []}

    level = classify_query(clean_q) if depth == "auto" else depth
    if level == "deep":
        s_budget = max_searches or 2
        f_budget = max_fetches or 4
    else:
        s_budget = max_searches or 1
        f_budget = max_fetches or 2

    reg = approved_urls if approved_urls is not None else ApprovedURLRegistry()
    today = datetime.now().strftime("%Y-%m-%d")

    queries: list[str] = [clean_q]
    if level == "deep" and "compare" in clean_q.lower() and s_budget >= 2:
        queries.append(f"{clean_q} {today[:4]}")

    searches: list[SearchResponse] = []
    candidate_urls: list[str] = []
    seen_domains: set[str] = set()

    for q in queries[:s_budget]:
        mode = "news" if any(k in q.lower() for k in ("news", "latest", "today", "headline")) else "search"
        sr = search_web(q, mode=mode, max_results=5, approved_urls=reg)
        searches.append(sr)
        if sr.ok:
            # Prefer diverse domains first
            for hit in sr.results:
                if hit.domain not in seen_domains:
                    seen_domains.add(hit.domain)
                    candidate_urls.append(hit.url)
            for hit in sr.results:
                if hit.url not in candidate_urls:
                    candidate_urls.append(hit.url)

    fetches: list[FetchResult] = []
    for url in candidate_urls[:f_budget]:
        fr = fetch_url(url, max_chars=4500, approved_urls=reg, require_approved=True)
        fetches.append(fr)

    successful_fetches = [f for f in fetches if f.ok]
    citation_inputs = [
        {
            "url": f.url,
            "final_url": f.final_url,
            "title": f.title,
            "fetched_at": f.fetched_at,
            "published_date": f.published_date or "",
        }
        for f in successful_fetches
    ]
    if not citation_inputs:
        for sr in searches:
            for hit in sr.results[:3]:
                citation_inputs.append(
                    {
                        "url": hit.url,
                        "title": hit.title,
                        "domain": hit.domain,
                        "fetched_at": sr.fetched_at,
                        "published_date": hit.published_date or "",
                    }
                )

    citations: list[Citation] = build_citations(citation_inputs)
    errors = [sr.error for sr in searches if not sr.ok and sr.error] + [
        f.error for f in fetches if not f.ok and f.error
    ]

    return {
        "ok": bool(successful_fetches or any(sr.ok and sr.results for sr in searches)),
        "question": clean_q,
        "depth": level,
        "date": today,
        "searches": searches,
        "fetches": fetches,
        "citations": citations,
        "citations_panel": format_citations_panel(citations),
        "errors": errors,
    }
