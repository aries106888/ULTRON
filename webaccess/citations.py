"""Structured citations and HUD formatting for webaccess (M4)."""
from __future__ import annotations

from typing import Iterable
from urllib.parse import urlparse

from pydantic import BaseModel


class Citation(BaseModel):
    index: int
    title: str
    url: str
    domain: str = ""
    fetched_at: str = ""
    published_date: str = ""


def build_citations(items: Iterable[dict]) -> list[Citation]:
    citations: list[Citation] = []
    seen: set[str] = set()
    for item in items:
        url = (item.get("final_url") or item.get("url") or "").strip()
        if not url or url in seen:
            continue
        seen.add(url)
        domain = (item.get("domain") or urlparse(url).netloc or "").lower().removeprefix("www.")
        citations.append(
            Citation(
                index=len(citations) + 1,
                title=(item.get("title") or domain or url).strip(),
                url=url,
                domain=domain,
                fetched_at=(item.get("fetched_at") or "").strip(),
                published_date=(item.get("published_date") or "").strip(),
            )
        )
    return citations


def format_citations_panel(citations: list[Citation]) -> str:
    if not citations:
        return "No verified web sources."
    lines = ["SOURCES & FRESHNESS", "─" * 44]
    for c in citations:
        date_part = f"published: {c.published_date}, " if c.published_date else ""
        fetch_part = f"fetched: {c.fetched_at[:19]}Z" if c.fetched_at else ""
        meta = f" ({date_part}{fetch_part})".rstrip(", ") if (date_part or fetch_part) else ""
        lines.append(f"[{c.index}] {c.title} [{c.domain}]{meta}\n    {c.url}")
    return "\n".join(lines)
