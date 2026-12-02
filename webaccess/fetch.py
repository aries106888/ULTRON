"""Safe HTTP/HTTPS, HTML, PDF, JSON, and RSS/Atom fetcher for webaccess."""
from __future__ import annotations

import hashlib
import io
import json
import re
import time
from typing import Callable, Optional
from urllib.parse import urljoin

from bs4 import BeautifulSoup
import defusedxml.ElementTree as ET
import requests

from webaccess.browser_fallback import fetch_rendered_html
from webaccess.cache import WebAccessCache, _DEFAULT_CACHE
from webaccess.models import ApprovedURLRegistry, FetchResult
from webaccess.reliability import DomainRateLimiter, _DEFAULT_LIMITER
from webaccess.search import _DEFAULT_APPROVED_URLS
from webaccess.security import (
    scan_prompt_injection,
    validate_public_url,
    wrap_untrusted_web_data,
)

_HEADERS = {
    "User-Agent": "UltronWebAccess/1.0 (+https://github.com/ultron-ai; research-bot)",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/json;q=0.8,application/pdf;q=0.7,*/*;q=0.5",
    "Accept-Language": "en-US,en;q=0.9",
}

_MAX_TEXT_BYTES = 2 * 1024 * 1024   # 2 MB
_MAX_PDF_BYTES  = 5 * 1024 * 1024   # 5 MB
_MAX_REDIRECTS  = 5
_TIMEOUT_SEC    = 10


def _read_bounded(resp: requests.Response, max_bytes: int) -> tuple[bytes, bool]:
    chunks: list[bytes] = []
    total = 0
    truncated = False
    for chunk in resp.iter_content(chunk_size=16384):
        if not chunk:
            continue
        remaining = max_bytes - total
        if len(chunk) > remaining:
            chunks.append(chunk[:remaining])
            truncated = True
            break
        chunks.append(chunk)
        total += len(chunk)
    return b"".join(chunks), truncated


def _extract_html(html: str, extract_mode: str) -> tuple[str, str, Optional[str]]:
    soup = BeautifulSoup(html, "html.parser")
    title = ""
    if soup.title and soup.title.string:
        title = " ".join(soup.title.string.split()).strip()

    pub_date: Optional[str] = None
    for attr in (
        {"property": "article:published_time"},
        {"name": "date"},
        {"name": "pubdate"},
        {"property": "og:updated_time"},
    ):
        tag = soup.find("meta", attrs=attr)
        if tag and tag.get("content"):
            pub_date = str(tag.get("content")).strip()
            break

    for tag in soup(["script", "style", "nav", "footer", "header", "aside", "noscript", "svg", "form"]):
        tag.decompose()

    main = (
        soup.find("article")
        or soup.find("main")
        or soup.find(attrs={"role": "main"})
        or soup.find("div", id=re.compile(r"content|main|article", re.I))
        or soup.body
        or soup
    )

    if extract_mode == "text":
        raw_text = main.get_text(separator=" ")
        return title, " ".join(raw_text.split()), pub_date

    lines: list[str] = []
    for line in main.get_text(separator="\n").splitlines():
        clean = " ".join(line.split()).strip()
        if clean:
            lines.append(clean)
    return title, "\n".join(lines), pub_date


def _extract_pdf(raw_bytes: bytes) -> tuple[str, str]:
    import pdfplumber

    pages_text: list[str] = []
    with pdfplumber.open(io.BytesIO(raw_bytes)) as pdf:
        for idx, page in enumerate(pdf.pages[:25], start=1):
            txt = (page.extract_text() or "").strip()
            if txt:
                pages_text.append(f"[Page {idx}]\n{txt}")
    return "PDF Document", "\n\n".join(pages_text)


def _extract_rss_atom(xml_text: str) -> tuple[str, str]:
    root = ET.fromstring(xml_text)
    items = root.findall(".//item") or root.findall(".//{http://www.w3.org/2005/Atom}entry")
    feed_title = (
        root.findtext("./channel/title")
        or root.findtext("./{http://www.w3.org/2005/Atom}title")
        or "Feed"
    ).strip()

    lines: list[str] = []
    for item in items[:20]:
        t = (
            item.findtext("title")
            or item.findtext("{http://www.w3.org/2005/Atom}title")
            or ""
        ).strip()
        link_el = item.find("link")
        if link_el is None:
            link_el = item.find("{http://www.w3.org/2005/Atom}link")
        link = ""
        if link_el is not None:
            link = (link_el.text or link_el.get("href") or "").strip()
        pub = (
            item.findtext("pubDate")
            or item.findtext("{http://www.w3.org/2005/Atom}updated")
            or ""
        ).strip()
        desc = (
            item.findtext("description")
            or item.findtext("{http://www.w3.org/2005/Atom}summary")
            or ""
        ).strip()
        if t or link:
            lines.append(f"- {t} ({pub}) — {link}\n  {desc[:240]}".strip())
    return feed_title, "\n".join(lines)


def fetch_url(
    url: str,
    extract: str = "markdown",
    max_chars: int = 12000,
    approved_urls: Optional[ApprovedURLRegistry] = None,
    require_approved: bool = True,
    session: Optional[requests.Session] = None,
    resolver: Optional[Callable] = None,
    allowed_domains: Optional[set[str]] = None,
    blocked_domains: Optional[set[str]] = None,
    force_refresh: bool = False,
    js_fallback: bool = False,
    cache: Optional[WebAccessCache] = None,
    rate_limiter: Optional[DomainRateLimiter] = None,
) -> FetchResult:
    """
    Fetch and extract clean content from an approved public HTTP(S) URL.
    Enforces SSRF validation before connecting and on every redirect hop,
    scans for prompt injection, wraps output as untrusted data, and caches by TTL.
    """
    clean_url = (url or "").strip()
    registry = approved_urls if approved_urls is not None else _DEFAULT_APPROVED_URLS
    active_cache = cache if cache is not None else _DEFAULT_CACHE
    limiter = rate_limiter if rate_limiter is not None else _DEFAULT_LIMITER
    t0 = time.monotonic()

    if require_approved and not registry.is_approved(clean_url):
        return FetchResult(
            ok=False,
            url=clean_url,
            error="Blocked: URL was not returned by web_search or explicitly provided by the user.",
        )

    safe, reason = validate_public_url(
        clean_url,
        resolver=resolver,
        allowed_domains=allowed_domains,
        blocked_domains=blocked_domains,
    )
    if not safe:
        active_cache.log_event("web_fetch", clean_url, "ssrf_guard", "blocked", 0, 0, False)
        return FetchResult(ok=False, url=clean_url, error=reason)

    if not force_refresh:
        cached = active_cache.get_fetch(clean_url)
        if cached:
            cached["cache_hit"] = True
            active_cache.log_event(
                "web_fetch", clean_url, "cache", "ok",
                int((time.monotonic() - t0) * 1000),
                len(cached.get("content_text", "")),
                True,
                cached.get("injection_flags", []),
            )
            return FetchResult(**cached)

    limiter.wait(clean_url)
    http = session or requests.Session()
    current_url = clean_url
    resp: Optional[requests.Response] = None

    try:
        for _ in range(_MAX_REDIRECTS + 1):
            resp = http.get(
                current_url,
                headers=_HEADERS,
                timeout=_TIMEOUT_SEC,
                allow_redirects=False,
                stream=True,
            )
            if resp.status_code in (301, 302, 303, 307, 308):
                loc = resp.headers.get("Location", "").strip()
                resp.close()
                if not loc:
                    return FetchResult(
                        ok=False,
                        url=clean_url,
                        final_url=current_url,
                        status_code=resp.status_code,
                        error="Redirect response missing Location header.",
                    )
                next_url = urljoin(current_url, loc)
                safe_hop, hop_reason = validate_public_url(
                    next_url,
                    resolver=resolver,
                    allowed_domains=allowed_domains,
                    blocked_domains=blocked_domains,
                )
                if not safe_hop:
                    return FetchResult(
                        ok=False,
                        url=clean_url,
                        final_url=next_url,
                        status_code=resp.status_code,
                        error=f"Redirect {hop_reason}",
                    )
                current_url = next_url
                continue
            break
        else:
            return FetchResult(
                ok=False,
                url=clean_url,
                final_url=current_url,
                error=f"Too many redirects (>{_MAX_REDIRECTS}).",
            )

        if resp.status_code >= 400:
            return FetchResult(
                ok=False,
                url=clean_url,
                final_url=current_url,
                status_code=resp.status_code,
                error=f"HTTP {resp.status_code} fetching {current_url}",
            )

        ctype = (resp.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        is_pdf = ctype == "application/pdf" or current_url.lower().endswith(".pdf")
        raw_bytes, byte_trunc = _read_bounded(resp, _MAX_PDF_BYTES if is_pdf else _MAX_TEXT_BYTES)
        content_hash = hashlib.sha256(raw_bytes).hexdigest()

        title = ""
        pub_date: Optional[str] = None
        if is_pdf:
            title, text = _extract_pdf(raw_bytes)
        elif ctype in ("application/json", "text/json"):
            title = "JSON Document"
            parsed_json = json.loads(raw_bytes.decode("utf-8", errors="replace"))
            text = json.dumps(parsed_json, indent=2, ensure_ascii=False)
        elif ctype in ("application/rss+xml", "application/atom+xml", "application/xml", "text/xml"):
            title, text = _extract_rss_atom(raw_bytes.decode("utf-8", errors="replace"))
        elif "html" in ctype or ctype == "":
            title, text, pub_date = _extract_html(raw_bytes.decode("utf-8", errors="replace"), extract)
            if js_fallback and len(text.strip()) < 120:
                ok_js, js_html, _ = fetch_rendered_html(current_url)
                if ok_js and js_html:
                    js_title, js_text, js_pub = _extract_html(js_html, extract)
                    if len(js_text) > len(text):
                        title = js_title or title
                        text = js_text
                        pub_date = js_pub or pub_date
        else:
            title = ctype or "Text Document"
            text = raw_bytes.decode("utf-8", errors="replace")

        capped = max(500, int(max_chars or 12000))
        char_trunc = len(text) > capped
        if char_trunc:
            text = text[:capped].rstrip() + "\n...[truncated]"

        flags = scan_prompt_injection(text)
        registry.add(current_url)
        result_obj = FetchResult(
            ok=True,
            url=clean_url,
            final_url=current_url,
            title=title,
            content_text=text,
            content_hash=content_hash,
            published_date=pub_date,
            content_type=ctype or "text/html",
            status_code=resp.status_code,
            truncated=bool(byte_trunc or char_trunc),
            injection_flags=flags,
        )
        result_obj.safe_prompt_block = wrap_untrusted_web_data(
            url=current_url,
            title=title,
            fetched_at=result_obj.fetched_at,
            text=text,
            flags=flags,
        )
        active_cache.put_fetch(clean_url, current_url, content_hash, result_obj.model_dump(), ttl_sec=86400)
        active_cache.log_event(
            "web_fetch", current_url, "requests", "ok",
            int((time.monotonic() - t0) * 1000),
            len(raw_bytes), False, flags,
        )
        return result_obj
    except Exception as exc:
        active_cache.log_event(
            "web_fetch", current_url, "requests", "error",
            int((time.monotonic() - t0) * 1000), 0, False,
        )
        return FetchResult(
            ok=False,
            url=clean_url,
            final_url=current_url,
            error=f"Fetch failed: {exc}",
        )
    finally:
        if resp is not None:
            try:
                resp.close()
            except Exception:
                pass
