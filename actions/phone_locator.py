"""
actions/phone_locator.py — "where is my phone", for the Boss's own paired device only.

The request is forwarded to the host through set_location_requester(), because the
tool needs live session state (the dashboard server and the connected phone) that
an action handler does not receive. main.py wires it at startup.

There is deliberately no third-party lookup here: the phone must be paired with
this PC and the person holding it must approve the browser's location prompt.
Auto-discovered by core/action_loader.py.
"""
from __future__ import annotations

from typing import Callable

_requester: Callable[[], str] | None = None


def set_location_requester(fn: Callable[[], str]) -> None:
    """Called once from main.py so this tool can reach the paired phone."""
    global _requester
    _requester = fn


def locate_phone(parameters: dict, player=None, speak=None, **kwargs) -> str:
    if _requester is None:
        return ("The phone uplink is not running, Boss. Open Remote Control on the PC and "
                "pair your phone first.")
    try:
        return _requester()
    except Exception as exc:
        return f"I could not reach your phone: {exc}"


TOOL = {
    "name": "locate_phone",
    "description": (
        "Ask the Boss's own paired phone to share its current location. Use when the Boss says "
        "'where is my phone', 'find my phone' or 'locate my phone'. It only works when the phone "
        "is paired and connected to this PC; the person holding the phone must approve the "
        "browser permission prompt, and exactly one fix is sent. It cannot locate any other "
        "person's device, and must never be described as tracking anyone."
    ),
    "parameters": {"type": "OBJECT", "properties": {}, "required": []},
    "handler": locate_phone,
}
