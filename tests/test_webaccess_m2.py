"""Unit & adversarial SSRF tests for webaccess M2 (web_fetch)."""
from __future__ import annotations

import socket
import unittest
from unittest.mock import MagicMock, patch

from webaccess.fetch import fetch_url
from webaccess.models import ApprovedURLRegistry
from webaccess.security import validate_public_url


def _public_dns(host, port=None):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))]


def _private_dns(host, port=None):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 0))]


def _make_response(status=200, headers=None, body=b""):
    resp = MagicMock()
    resp.status_code = status
    resp.headers = headers or {}
    resp.iter_content.return_value = [body]
    resp.close.return_value = None
    return resp


class TestWebAccessM2(unittest.TestCase):
    def test_adversarial_ssrf_urls_blocked(self):
        bad_urls = [
            "http://127.0.0.1:8000/api/pc-control",
            "http://localhost/admin",
            "http://169.254.169.254/latest/meta-data/",
            "http://10.0.0.1/",
            "http://192.168.1.1/",
            "http://[::1]/",
            "file:///C:/Windows/win.ini",
            "javascript:alert(1)",
        ]
        for u in bad_urls:
            ok, reason = validate_public_url(u, resolver=_public_dns)
            self.assertFalse(ok, f"Expected SSRF block for {u}")
            self.assertIn("Blocked", reason)

        # Hostname resolving to private IP must also be blocked
        ok, reason = validate_public_url("https://rebind.example.com/", resolver=_private_dns)
        self.assertFalse(ok)
        self.assertIn("127.0.0.1", reason)

    def test_redirect_to_metadata_ip_is_blocked(self):
        reg = ApprovedURLRegistry()
        reg.add("https://public.example.com/start")

        session = MagicMock()
        session.get.return_value = _make_response(
            status=302,
            headers={"Location": "http://169.254.169.254/latest/meta-data/"},
        )

        res = fetch_url(
            "https://public.example.com/start",
            approved_urls=reg,
            session=session,
            resolver=_public_dns,
        )
        self.assertFalse(res.ok)
        self.assertIn("Blocked SSRF target", res.error)
        session.get.assert_called_once()

    def test_unapproved_url_is_rejected(self):
        reg = ApprovedURLRegistry()
        res = fetch_url("https://public.example.com/guessed", approved_urls=reg, resolver=_public_dns)
        self.assertFalse(res.ok)
        self.assertIn("not returned by web_search", res.error)

    def test_html_extraction_and_truncation(self):
        reg = ApprovedURLRegistry()
        reg.add("https://public.example.com/news")

        html = (
            "<html><head><title>Test News</title>"
            "<meta property='article:published_time' content='2026-11-25T10:00:00Z'>"
            "<script>alert(1)</script></head>"
            "<body><nav>Home | Menu</nav>"
            "<article><h1>Headline</h1><p>" + ("Real content sentence. " * 40) + "</p></article>"
            "<footer>Copyright</footer></body></html>"
        ).encode("utf-8")

        session = MagicMock()
        session.get.return_value = _make_response(
            status=200,
            headers={"Content-Type": "text/html; charset=utf-8"},
            body=html,
        )

        res = fetch_url(
            "https://public.example.com/news",
            max_chars=500,
            approved_urls=reg,
            session=session,
            resolver=_public_dns,
        )
        self.assertTrue(res.ok)
        self.assertEqual(res.title, "Test News")
        self.assertEqual(res.published_date, "2026-11-25T10:00:00Z")
        self.assertNotIn("alert(1)", res.content_text)
        self.assertNotIn("Home | Menu", res.content_text)
        self.assertIn("Headline", res.content_text)
        self.assertTrue(res.truncated)
        self.assertTrue(len(res.content_hash) == 64)

    def test_json_and_rss_and_pdf_extraction(self):
        reg = ApprovedURLRegistry()
        reg.add_many([
            "https://public.example.com/data.json",
            "https://public.example.com/feed.xml",
            "https://public.example.com/doc.pdf",
        ])

        session = MagicMock()

        # JSON
        session.get.return_value = _make_response(
            status=200,
            headers={"Content-Type": "application/json"},
            body=b'{"city":"Nairobi","temp_c":23}',
        )
        r_json = fetch_url("https://public.example.com/data.json", approved_urls=reg, session=session, resolver=_public_dns)
        self.assertTrue(r_json.ok)
        self.assertIn('"city": "Nairobi"', r_json.content_text)

        # RSS
        rss = b"<rss><channel><title>World Feed</title><item><title>Item 1</title><link>https://x.test/1</link><pubDate>Wed, 25 Nov 2026</pubDate><description>Summary</description></item></channel></rss>"
        session.get.return_value = _make_response(
            status=200,
            headers={"Content-Type": "application/rss+xml"},
            body=rss,
        )
        r_rss = fetch_url("https://public.example.com/feed.xml", approved_urls=reg, session=session, resolver=_public_dns)
        self.assertTrue(r_rss.ok)
        self.assertEqual(r_rss.title, "World Feed")
        self.assertIn("Item 1", r_rss.content_text)

        # PDF
        fake_page = MagicMock()
        fake_page.extract_text.return_value = "Quarterly financial report."
        fake_pdf = MagicMock()
        fake_pdf.pages = [fake_page]
        fake_pdf_cm = MagicMock()
        fake_pdf_cm.__enter__.return_value = fake_pdf
        session.get.return_value = _make_response(
            status=200,
            headers={"Content-Type": "application/pdf"},
            body=b"%PDF-1.4...",
        )
        with patch("pdfplumber.open", return_value=fake_pdf_cm):
            r_pdf = fetch_url("https://public.example.com/doc.pdf", approved_urls=reg, session=session, resolver=_public_dns)
        self.assertTrue(r_pdf.ok)
        self.assertIn("Quarterly financial report.", r_pdf.content_text)


if __name__ == "__main__":
    unittest.main()
