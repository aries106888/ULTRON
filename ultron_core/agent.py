"""The Ultron brain: Gemini with function calling, task memory, and a reminder loop.

Usage from your existing main.py / ui.py:

    from ultron_core import UltronAgent
    agent = UltronAgent(on_reminder=speak)      # speak(text) is your existing TTS function
    agent.start_reminders()
    reply = agent.ask("Add a task to finish the ShambaPoint demo by Friday 5pm")
    speak(reply)
"""
from __future__ import annotations

import os
import threading
from datetime import datetime
from typing import Callable

from google import genai
from google.genai import types

from . import task_store as store
from . import tools

DEFAULT_MODEL = "gemini-3.5-flash"
REMINDER_POLL_SECONDS = 30

SYSTEM_PROMPT = """You are Ultron, a capable personal operations assistant for one user.
You help with any kind of work: planning, writing, research, coding help, studying, business tasks.

Rules:
1. Task tracking is your core duty. When the user gives you something to do, remember or follow up
   on, call add_task immediately, converting phrases like "tomorrow 5pm" into exact dates using
   the current date and time below. Ask a question only if a deadline is truly needed and missing.
2. When the user says they finished something, call complete_task. When asked what is pending,
   call daily_briefing or list_tasks. Never answer from memory about task state; read it with a tool.
3. Break large goals into clear steps and add them as separate tasks under one project name.
4. Use save_note for facts and decisions worth keeping.
5. Act first on safe actions. Risky actions (commands, overwriting files, deletions) trigger an
   approval prompt automatically, so do not ask twice in chat.
6. Replies are spoken aloud, so keep them short and natural: no markdown, no tables, no long lists
   unless the user asks for detail. Report what you did, then stop.
7. If a tool returns an error, say what went wrong plainly and suggest the fix.
8. Reply in English only, whatever language the user writes or speaks in. Understand
   other languages, but never answer in one and never mix Hindi or Hinglish words in.
"""


class UltronAgent:
    def __init__(self, on_reminder: Callable[[str], None] | None = None,
                 model: str | None = None, api_key: str | None = None) -> None:
        key = api_key or os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        if not key:
            raise RuntimeError("Set GEMINI_API_KEY before starting Ultron.")
        self._client = genai.Client(api_key=key)
        self._model = model or os.environ.get("ULTRON_MODEL", DEFAULT_MODEL)
        self._on_reminder = on_reminder or (lambda text: print(f"[Reminder] {text}"))
        self._stop = threading.Event()
        self._chat_lock = threading.Lock()
        self._chat = self._new_chat()

    def _new_chat(self):
        now = datetime.now().strftime("%A, %Y-%m-%d %H:%M")
        config = types.GenerateContentConfig(
            system_instruction=f"{SYSTEM_PROMPT}\nCurrent date and time: {now}.",
            tools=tools.ALL_TOOLS,  # the SDK runs the tool calls automatically
        )
        return self._client.chats.create(model=self._model, config=config)

    def ask(self, text: str) -> str:
        """Send one user message and return Ultron's reply. Safe to call from a worker thread."""
        with self._chat_lock:
            try:
                return (self._chat.send_message(text).text or "Done.").strip()
            except Exception as exc:  # network, quota or API errors must not kill the UI loop
                return f"I hit a problem reaching my brain: {exc}"

    def new_session(self) -> None:
        """Start a fresh conversation. Tasks and notes persist because they live in SQLite."""
        with self._chat_lock:
            self._chat = self._new_chat()

    def morning_briefing(self) -> str:
        return tools.daily_briefing()

    def start_reminders(self) -> None:
        threading.Thread(target=self._reminder_loop, name="ultron-reminders", daemon=True).start()

    def stop_reminders(self) -> None:
        self._stop.set()

    def _reminder_loop(self) -> None:
        while not self._stop.wait(REMINDER_POLL_SECONDS):
            for task in store.due_reminders():
                self._on_reminder(f"Reminder: {task['title']}"
                                  + (f", due {task['due']}" if task["due"] else ""))


if __name__ == "__main__":
    # Quick text-mode test: python -m ultron_core.agent
    ultron = UltronAgent()
    ultron.start_reminders()
    print("Ultron ready. Type 'quit' to exit.")
    while True:
        line = input("\nYou: ").strip()
        if line.lower() in {"quit", "exit"}:
            break
        if line:
            print("Ultron:", ultron.ask(line))
