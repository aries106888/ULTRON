"""Typed data models and URL provenance registry for webaccess."""
from __future__ import annotations

from datetime import datetime, timezone
import threading
from typing import Optional
from urllib.parse import urlparse

from pydantic import BaseModel, Field


class SearchResult(BaseModel):
    """A single normalized search hit."""

    title: str = ""
    url: str
    snippet: str = ""
    domain: str = ""
    published_date: Optional[str] = None
    rank: int = 1
    backend: str = "ddgs"


class SearchResponse(BaseModel):
    """Structured outcome of a web_search call."""

    ok: bool = True
    query: str
    mode: str = "search"
    recency: str = "any"
    results: list[SearchResult] = Field(default_factory=list)
    backend_used: str = ""
    error: str = ""
    latency_ms: int = 0
    fetched_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )


class FetchResult(BaseModel):
    """Structured outcome of a web_fetch call."""

    ok: bool = True
    url: str
    final_url: str = ""
    title: str = ""
    content_text: str = ""
    content_hash: str = ""
    published_date: Optional[str] = None
    fetched_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    content_type: str = ""
    status_code: int = 0
    truncated: bool = False
    injection_flags: list[str] = Field(default_factory=list)
    safe_prompt_block: str = ""
    cache_hit: bool = False
    error: str = ""


class ApprovedURLRegistry:
    """Thread-safe registry of URLs authorized for web_fetch (anti-hallucination)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._urls: set[str] = set()

    @staticmethod
    def _normalize(url: str) -> str:
        u = (url or "").strip()
        if not u:
            return ""
        parsed = urlparse(u)
        if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
            return ""
        return u

    def add(self, url: str) -> bool:
        norm = self._normalize(url)
        if not norm:
            return False
        with self._lock:
            self._urls.add(norm)
        return True

    def add_many(self, urls: list[str]) -> int:
        added = 0
        for u in urls:
            if self.add(u):
                added += 1
        return added

    def is_approved(self, url: str) -> bool:
        norm = self._normalize(url)
        if not norm:
            return False
        with self._lock:
            return norm in self._urls

    def count(self) -> int:
        with self._lock:
            return len(self._urls)
