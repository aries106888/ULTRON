"""Plugin exposing web_fetch to Ultron's LLM (M3-M7)."""
from __future__ import annotations

from webaccess.citations import build_citations, format_citations_panel
from webaccess.fetch import fetch_url
from webaccess.search import _DEFAULT_APPROVED_URLS

PLUGIN = {
    "name": "web_fetch",
    "description": (
        "Fetch and read the full content of a URL returned by web_search or explicitly provided by the user. "
        "Supports HTML pages, PDFs, JSON, and RSS/Atom feeds with SSRF protection and prompt-injection flagging."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "url": {"type": "STRING", "description": "Exact http/https URL from web_search or the user."},
            "extract": {"type": "STRING", "description": "'markdown' (default) or 'text'."},
            "max_chars": {"type": "INTEGER", "description": "Max characters to return (default 8000)."},
            "force_refresh": {"type": "BOOLEAN", "description": "Bypass cache and fetch live."},
            "js_fallback": {"type": "BOOLEAN", "description": "Use isolated headless Playwright if page requires JS."},
            "user_provided": {"type": "BOOLEAN", "description": "True if the user explicitly typed/pasted this URL."},
        },
        "required": ["url"],
    },
}

PLUGIN_SETTINGS = {
    "namespace": "webaccess",
    "title": "Live Web Access",
    "fields": [
        {"key": "search_provider", "label": "Optional Search Provider (brave / tavily)", "type": "text"},
        {"key": "search_api_key", "label": "Optional Search API Key", "type": "password"},
    ],
}


def run(parameters: dict, player=None, session_memory=None) -> str:
    p = parameters or {}
    url = (p.get("url") or "").strip()
    if not url:
        return "Please provide a URL to fetch."

    if p.get("user_provided"):
        _DEFAULT_APPROVED_URLS.add(url)

    res = fetch_url(
        url=url,
        extract=p.get("extract") or "markdown",
        max_chars=int(p.get("max_chars") or 8000),
        force_refresh=bool(p.get("force_refresh", False)),
        js_fallback=bool(p.get("js_fallback", False)),
    )
    if not res.ok:
        return f"Fetch failed for {url}: {res.error}"

    if res.injection_flags and player and hasattr(player, "write_log"):
        player.write_log(f"ERR: Security warning — prompt-injection pattern flagged in {res.final_url}: {res.injection_flags}")

    if player and hasattr(player, "show_content"):
        cits = build_citations([{
            "url": res.url,
            "final_url": res.final_url,
            "title": res.title,
            "fetched_at": res.fetched_at,
            "published_date": res.published_date or "",
        }])
        player.show_content("WEB SOURCES", format_citations_panel(cits))

    return res.safe_prompt_block or res.content_text
