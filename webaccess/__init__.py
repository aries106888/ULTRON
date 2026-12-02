"""webaccess — Live Web Access layer for Ultron AI."""

from webaccess.cache import WebAccessCache
from webaccess.citations import Citation, build_citations, format_citations_panel
from webaccess.fetch import fetch_url
from webaccess.models import ApprovedURLRegistry, FetchResult, SearchResponse, SearchResult
from webaccess.reliability import CircuitBreaker, DomainRateLimiter
from webaccess.researcher import classify_query, research
from webaccess.search import search_web

__all__ = [
    "ApprovedURLRegistry",
    "Citation",
    "CircuitBreaker",
    "DomainRateLimiter",
    "FetchResult",
    "SearchResponse",
    "SearchResult",
    "WebAccessCache",
    "build_citations",
    "fetch_url",
    "format_citations_panel",
    "classify_query",
    "research",
    "search_web",
]