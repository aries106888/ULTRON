"""Local scam and fraud-attempt screening for messages and links.

WHAT THIS IS
    A checker for the messages and links that arrive *at the user* — SMS, WhatsApp,
    email, a link someone sent — and a local log of what the user decided about
    each one. It scores the message, shows which indicators fired, and drafts the
    safe next step.

WHAT THIS IS NOT
    It does not identify, track or profile people, and it holds no list of
    "known scammers". A score is an assessment of one message at one moment, not
    a verdict on a person: the same number can be spoofed, and a legitimate
    message can carry a link shortener. Every result says so.

LEARNING
    There is no opaque model here. Each indicator has a fixed weight, and the
    weights are adjusted by the user's own verdicts (report verdict="scam" or
    "safe"): indicators that keep appearing in messages the user confirms as scam
    gain weight, indicators that keep appearing in confirmed-legitimate messages
    lose it. The adjustment is bounded (0.5x–1.5x) so a handful of reports can
    never turn the checker into a rubber stamp. That is what "learning" means in
    this module, honestly: feedback on rules, not a self-training classifier.

PRIVACY
    Everything stays in the same local SQLite file as tasks (~/.ultron/ultron.db).
    Reported message text is stored truncated so the user can audit and delete it.
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
from datetime import datetime
from typing import Iterable

from . import task_store as store

DATE_FORMAT = store.DATE_FORMAT
MAX_STORED_TEXT = 600

SCHEMA = """
CREATE TABLE IF NOT EXISTS scam_reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    score INTEGER NOT NULL,
    verdict TEXT NOT NULL,          -- scam | safe | unsure
    hits TEXT NOT NULL,             -- JSON list of indicator ids that fired
    text TEXT NOT NULL              -- truncated copy, local only
);
"""

_lock = threading.Lock()

# (id, pattern, weight, reason). Patterns run against lowercased text.
# Weights are relative: 1 weak hint, 4 decisive on its own.
RULES: tuple[tuple[str, str, int, str], ...] = (
    # Credential and PIN harvesting — the one thing a real provider never asks for.
    # 'pin' also means a map location pin, so those are excluded here.
    (r"asks_for_secret",
     r"\b(?:send|share|give|enter|confirm|reply with|provide)\b[^.\n]{0,40}"
     r"\b(?:(?<!location )(?<!map )pin|otp|password|passcode|one[- ]time password|secret code|activation code)\b",
     4, "Asks you to share a PIN, OTP or password. No bank, telco or agent ever needs these."),

    # Impersonation of a provider, plus a prompt to act on the account.
    (r"impersonates_provider",
     r"\b(?:safaricom|m-?pesa|mpesa|airtel money|telkom|equity|kcb|co-?op|ncba|absa|"
     r"stanbic|dtb|family bank|ecobank|paybill|till number)\b",
     1, "Mentions a bank or mobile-money provider. Legitimate ones still never ask for your PIN."),

    # Reversal / refund scam, the most common M-PESA pattern in Kenya.
    (r"reversal_scam",
     r"\b(?:reversal|reverse|refund|refunded|wrongly (?:sent|received)|"
     r"received\b[^.\n]{0,60}\bby mistake|"
     r"transaction (?:has been|was) reversed|confirm (?:the )?transaction|"
     r"cancel (?:the )?transaction)\b",
     3, "Talks about a reversal or refund you must 'confirm'. Scammers use this to make you send money back."),

    # Threats and false deadlines.
    (r"false_urgency",
     r"\b(?:immediately|urgent(?:ly)?|within \d{1,2} ?(?:minutes?|hours?)|"
     r"expires? (?:today|in|soon)|act now|last chance|final (?:notice|warning)|"
     r"before (?:midnight|it is too late))\b",
     2, "Pressures you to act fast. Urgency is the main tool of a fraud attempt."),

    (r"account_threat",
     r"\b(?:account|line|sim|card)\b[^.\n]{0,40}"
     r"\b(?:will be (?:blocked|closed|suspended|deactivated|frozen)|has been (?:blocked|suspended|deactivated))\b|"
     r"\bavoid (?:your )?(?:account|line|sim) (?:suspension|closure|being (?:blocked|closed|suspended))\b",
     3, "Threatens that your account or SIM will be blocked. Providers do not run this over SMS."),

    # Money-moving instructions.
    (r"send_money",
     r"\b(?:send|sending|deposit|depositing|pay|paying|transfer|transferring)\b"
     r"[^.\n]{0,40}\b(?:kes|ksh|sh|usd|\d{3,})\b",
     2, "Asks you to send or deposit money."),
    (r"pay_to_contact",
     r"\b(?:send|sending|pay|paying|deposit|transfer|transferring)\b[^.\n]{0,40}"
     r"\b(?:to (?:this|that|the following) (?:number|line|till|paybill|account)|"
     r"on (?:this|that) number|to \+?\d{9,12}\b)",
     3, "Directs a payment to a number, till or paybill given inside the message itself."),
    (r"fee_before_reward",
     r"\b(?:registration|processing|clearance|customs|delivery|activation|release) fee\b",
     3, "A fee must be paid before you receive something. That is an advance-fee scam."),

    # Prizes and easy money.
    (r"prize",
     r"\b(?:congratulations|you have won|winner|jackpot|lottery|promo(?:tion)? winner|"
     r"lucky (?:winner|number)|claim (?:your )?(?:prize|reward|gift))\b",
     3, "Claims you won something you never entered for."),
    (r"too_good_investment",
     r"\b(?:double your|guaranteed (?:profit|returns?)|risk[- ]free|"
     r"\d{2,3} ?% (?:profit|returns?|daily|weekly)|forex (?:signal|trading) group)\b",
     3, "Promises guaranteed or outsized returns. That is an investment fraud marker."),

    # Delivery, jobs and impersonated support.
    (r"job_fee",
     r"\b(?:job|employment|vacancy|interview)\b[^.\n]{0,60}"
     r"\b(?:fee|payment|deposit|registration)\b",
     3, "A job that requires payment to start."),
    (r"fake_support",
     r"\b(?:customer (?:care|service)|support team|help ?desk)\b[^.\n]{0,40}"
     r"\b(?:call|whatsapp|contact|text)\b[^.\n]{0,20}\+?\d{9,13}",
     3, "Gives a support number inside the message and asks you to call it. Look the number up yourself."),
    (r"install_app",
     r"\b(?:install|download|update)\b[^.\n]{0,30}\b(?:apk|app|application)\b",
     2, "Asks you to install an app. Side-loaded APKs are a common banking-trojan vector."),
    (r"gift_card",
     r"\b(?:gift card|itunes card|google play card|airtime|bitcoin|crypto wallet|"
     r"usdt|binance)\b",
     2, "Asks for payment in a form that is hard to trace or reverse."),
    (r"whatsapp_only",
     r"\b(?:whatsapp|telegram)\b[^.\n]{0,30}\b(?:me|us|only|\+?\d{9,13})\b",
     1, "Pushes the conversation to WhatsApp or Telegram, away from the official channel."),
)

# A bank's own warning reads like the scam it describes ("never share your PIN").
# The credential rule is skipped when the message is telling you not to share one.
_WARNING_RE = re.compile(r"\b(?:never|do not|don't|dont)\s+(?:share|give|send|reveal|disclose)\b")

_LINK_RE = re.compile(r"(?:https?://|www\.)[^\s<>\"')]+", re.IGNORECASE)

# Providers whose real domains a lookalike is usually imitating.
_OFFICIAL_DOMAINS = (
    "safaricom.co.ke", "m-pesa.com", "airtel.co.ke", "telkom.co.ke",
    "equitybank.co.ke", "kcb.co.ke", "co-opbank.co.ke", "ncbagroup.com",
    "absa.co.ke", "standardbank.co.ke", "dtbafrica.com", "familybank.co.ke",
    "ecobank.com", "stanbicbank.co.ke", "pesalink.co.ke",
)
_BRAND_WORDS = (
    "safaricom", "mpesa", "m-pesa", "airtel", "equity", "kcb", "coop",
    "co-op", "ncba", "absa", "stanbic", "dtb", "ecobank", "pesalink", "paybill",
)
_SHORTENERS = (
    "bit.ly", "tinyurl.com", "t.co", "cutt.ly", "rb.gy", "is.gd", "shorturl.at",
    "rebrand.ly", "ow.ly", "buff.ly", "tiny.cc", "shorte.st", "adf.ly",
)

_IP_URL_RE = re.compile(r"https?://\d{1,3}(?:\.\d{1,3}){3}", re.IGNORECASE)
_PUNYCODE_RE = re.compile(r"https?://[^\s]*xn--", re.IGNORECASE)


def _now() -> str:
    return datetime.now().strftime(DATE_FORMAT)


def _connect() -> sqlite3.Connection:
    store.DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(store.DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def _domains(links: Iterable[str]) -> list[str]:
    out = []
    for link in links:
        host = re.sub(r"^(?:https?://)?", "", link, flags=re.IGNORECASE)
        host = host.split("/")[0].split("?")[0].strip().lower()
        host = host.split("@")[-1].split(":")[0]
        if host:
            out.append(host)
    return out


def _link_findings(links: list[str]) -> list[tuple[str, int, str]]:
    """(id, weight, reason) for every suspicious link."""
    found: list[tuple[str, int, str]] = []
    for host in _domains(links):
        if any(host == d or host.endswith("." + d) for d in _OFFICIAL_DOMAINS):
            continue
        if any(host == s or host.endswith("." + s) for s in _SHORTENERS):
            found.append(("shortened_link", 2,
                          f"Uses a link shortener ({host}), which hides the real destination."))
            continue
        if any(b in host for b in _BRAND_WORDS):
            found.append(("lookalike_domain", 4,
                          f"The link imitates a provider but is not its real domain ({host})."))
    if any(_IP_URL_RE.search(link) for link in links):
        found.append(("ip_link", 3, "Links directly to a numeric IP address instead of a domain."))
    if any(_PUNYCODE_RE.search(link) for link in links):
        found.append(("punycode_link", 3, "Uses a punycode domain, a common way to fake a brand's spelling."))
    return found


def _learned_multipliers() -> dict[str, float]:
    """Per-indicator weight adjustment derived only from the user's own verdicts.

    (1 + 0.5*confirmed_scam) / (1 + 0.5*confirmed_safe), clamped to 0.5–1.5.
    Symmetric and bounded, so neither a lucky streak nor a panic changes much.
    """
    try:
        with _lock:
            conn = _connect()
            try:
                rows = conn.execute("SELECT verdict, hits FROM scam_reports").fetchall()
            finally:
                conn.close()
    except Exception:
        return {}

    scam: dict[str, int] = {}
    safe: dict[str, int] = {}
    for row in rows:
        try:
            hits = json.loads(row["hits"])
        except Exception:
            continue
        bucket = scam if row["verdict"] == "scam" else safe if row["verdict"] == "safe" else None
        if bucket is None:
            continue
        for hit in hits:
            bucket[hit] = bucket.get(hit, 0) + 1

    out: dict[str, float] = {}
    for key in set(scam) | set(safe):
        value = (1.0 + 0.5 * scam.get(key, 0)) / (1.0 + 0.5 * safe.get(key, 0))
        out[key] = round(min(1.5, max(0.5, value)), 2)
    return out


def _band(score: int) -> tuple[str, str]:
    if score >= 8:
        return "high", (
            "Treat this as a fraud attempt. Do not reply, do not send money, do not "
            "share a PIN or OTP, and do not open its links. Verify through the "
            "provider's own app or a number you looked up yourself, then report it "
            "to the provider and to the DCI cybercrime unit."
        )
    if score >= 5:
        return "medium", (
            "Several fraud indicators are present. Do not act on it until you have "
            "verified the claim independently — open the official app or call the "
            "number printed on your card, SIM pack or statement."
        )
    if score >= 2:
        return "low", (
            "A weak hint only. It may be legitimate marketing, but verify anything "
            "involving money or account details before replying."
        )
    return "minimal", "No fraud indicators found in this text. That is not a guarantee."


def check(text: str, link: str = "") -> dict:
    """Score one message (and optionally a link). Pure read: nothing is stored."""
    body = (text or "").strip()
    links = _LINK_RE.findall(body)
    if link:
        links.append(link.strip())
    lowered = body.lower()

    weights = _learned_multipliers()
    reasons: list[str] = []
    hits: list[str] = []
    score = 0

    def add(rule_id: str, weight: int, reason: str) -> None:
        nonlocal score
        if rule_id in hits:
            return
        hits.append(rule_id)
        score += int(round(weight * weights.get(rule_id, 1.0)))
        reasons.append(reason)

    for rule_id, pattern, weight, reason in RULES:
        if rule_id == "asks_for_secret" and _WARNING_RE.search(lowered):
            continue          # this message is warning about the scam, not running it
        if re.search(pattern, lowered):
            add(rule_id, weight, reason)

    for rule_id, weight, reason in _link_findings(links):
        add(rule_id, weight, reason)

    band, advice = _band(score)
    return {
        "score": score,
        "band": band,
        "advice": advice,
        "reasons": reasons,
        "hits": hits,
        "links": sorted(set(links)),
    }


def report(text: str, verdict: str = "unsure", link: str = "") -> dict:
    """Record the user's verdict and the indicators that fired, for learning.

    verdict: 'scam' (confirmed fraud), 'safe' (confirmed legitimate), 'unsure'.
    """
    verdict = (verdict or "unsure").strip().lower()
    if verdict not in ("scam", "safe", "unsure"):
        raise ValueError("Verdict must be scam, safe or unsure.")
    result = check(text, link)
    with _lock:
        conn = _connect()
        try:
            cur = conn.execute(
                "INSERT INTO scam_reports (at, score, verdict, hits, text) VALUES (?, ?, ?, ?, ?)",
                (_now(), result["score"], verdict, json.dumps(result["hits"]),
                 (text or "")[:MAX_STORED_TEXT]),
            )
            conn.commit()
            report_id = cur.lastrowid
        finally:
            conn.close()
    result["id"] = report_id
    result["verdict"] = verdict
    return result


def reports(limit: int = 20) -> list[dict]:
    with _lock:
        conn = _connect()
        try:
            rows = conn.execute(
                "SELECT * FROM scam_reports ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        finally:
            conn.close()
    out = []
    for row in rows:
        item = dict(row)
        item["hits"] = json.loads(item.get("hits") or "[]")
        out.append(item)
    return out


def delete_report(report_id: int) -> None:
    with _lock:
        conn = _connect()
        try:
            conn.execute("DELETE FROM scam_reports WHERE id = ?", (report_id,))
            conn.commit()
        finally:
            conn.close()


def learned_rules() -> list[dict]:
    """Indicator weights as adjusted right now. Useful for inspection."""
    weights = _learned_multipliers()
    return [{"id": rule_id, "base": weight, "current": int(round(weight * weights.get(rule_id, 1.0))),
             "multiplier": weights.get(rule_id, 1.0)}
            for rule_id, _pattern, weight, _reason in RULES]
