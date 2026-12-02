"""Isolated, throwaway headless Playwright fallback for JS-heavy pages (M7).

Never touches the user's real Chrome, Brave, or Firefox profiles in actions/browser_control.py.
"""
from __future__ import annotations

from typing import Optional


def fetch_rendered_html(url: str, timeout_ms: int = 12000) -> tuple[bool, str, str]:
    """
    Fetch rendered HTML using an ephemeral headless Chromium context with no cookies/logins.
    Returns (ok, html_or_empty, error_or_empty).
    """
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        return False, "", f"Playwright unavailable: {exc}"

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(
                java_script_enabled=True,
                ignore_https_errors=False,
            )
            page = context.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            page.wait_for_timeout(1200)
            html = page.content()
            context.close()
            browser.close()
            return True, html, ""
    except Exception as exc:
        return False, "", f"Playwright render failed: {exc}"
