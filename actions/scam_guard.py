"""
actions/scam_guard.py — scam / fraud-attempt screening for the voice assistant.

Lets the Boss read out a suspicious SMS, WhatsApp message or link and get a risk
assessment with the reasons, then record whether it really was a scam so the
weighting improves. The detection lives in ultron_core/scam_guard.py.
Auto-discovered by core/action_loader.py.
"""
from __future__ import annotations

from ultron_core import scam_guard as guard

_NOTE = "This is an assessment of the message, not proof about any person."


def _format(result: dict) -> str:
    lines = [f"Risk: {result['band'].upper()} (score {result['score']})."]
    if result["reasons"]:
        lines.append("Indicators:")
        lines.extend(f"- {r}" for r in result["reasons"])
    else:
        lines.append("No fraud indicators found.")
    if result["links"]:
        lines.append("Links: " + ", ".join(result["links"]))
    lines.append("What to do: " + result["advice"])
    lines.append(_NOTE)
    return "\n".join(lines)


def check_for_scam(parameters: dict, player=None, speak=None, **kwargs) -> str:
    params = parameters or {}
    action = str(params.get("action", "check")).strip().lower()
    text = str(params.get("text", "") or "")
    link = str(params.get("link", "") or "")

    try:
        if action == "check":
            if not text and not link:
                return "Paste the message text (or a link) and I will check it."
            return _format(guard.check(text, link))

        if action == "report":
            result = guard.report(text, str(params.get("verdict", "unsure")), link)
            if player is not None and hasattr(player, "write_log"):
                try:
                    player.write_log(
                        f"SYS: Fraud report #{result['id']} recorded — "
                        f"{result['verdict']} (score {result['score']})."
                    )
                except Exception:
                    pass
            return (f"Recorded as {result['verdict']} under report #{result['id']}. "
                    f"I will weight the indicators that fired in this message accordingly.")

        if action == "reports":
            limit = int(params.get("limit") or 20)
            rows = guard.reports(limit)
            if not rows:
                return "No fraud reports recorded yet."
            return "\n".join(
                f"#{r['id']} {r['at']} — {r['verdict']}, score {r['score']}: {r['text'][:80]}"
                for r in rows
            )

        if action == "delete_report":
            guard.delete_report(int(params.get("report_id") or 0))
            return "Report deleted."

        return "Unknown action. Use check, report, reports or delete_report."

    except ValueError as exc:
        return f"Error: {exc}"
    except Exception as exc:
        return f"Error: {exc}"


TOOL = {
    "name": "check_for_scam",
    "description": (
        "Check a suspicious message, SMS, WhatsApp text, email or link for fraud indicators "
        "(requests for a PIN or OTP, fake blocking threats, reversals, payment to a number in "
        "the message, prizes, lookalike domains). Use 'check' when the Boss reads out or pastes "
        "something suspicious and asks if it is a scam. Use 'report' after the Boss confirms "
        "whether it was really a scam, so the weighting learns from it. Use 'reports' to list "
        "what was recorded. This assesses the message only — never claim it proves who sent it."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "check | report | reports | delete_report",
            },
            "text": {
                "type": "STRING",
                "description": "The message text to assess, or the message being reported.",
            },
            "link": {
                "type": "STRING",
                "description": "A link from the message, if any.",
            },
            "verdict": {
                "type": "STRING",
                "description": "For report: scam, safe or unsure (the Boss's own conclusion).",
            },
            "report_id": {
                "type": "INTEGER",
                "description": "For delete_report: the report number.",
            },
            "limit": {
                "type": "INTEGER",
                "description": "For reports: how many to list, default 20.",
            },
        },
        "required": ["action"],
    },
    "handler": check_for_scam,
}
