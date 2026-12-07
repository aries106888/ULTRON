"""Tools the Ultron agent can call. Every function returns plain text or JSON-friendly data.

Gemini reads each function's name, type hints and docstring to decide when to call it,
so keep the docstrings accurate. Empty string means "not provided" for optional text.
"""
from __future__ import annotations

import json
import subprocess
import urllib.error
import urllib.request
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Callable

from . import task_store as store

WORKSPACE = Path.home() / "UltronWorkspace"
MAX_FILE_CHARS = 20_000
COMMAND_TIMEOUT_SECONDS = 60

# The UI sets this so risky actions ask the user first (a dialog, a spoken yes/no, etc.).
# Default is a console prompt. Return True to allow the action.
confirm_callback: Callable[[str], bool] = lambda message: (
    input(f"\n[Ultron needs approval] {message} (y/n): ").strip().lower() == "y"
)


def _safe_path(relative: str) -> Path:
    """Resolve a path and refuse anything outside the workspace folder."""
    WORKSPACE.mkdir(parents=True, exist_ok=True)
    target = (WORKSPACE / relative).resolve()
    if WORKSPACE.resolve() not in (target, *target.parents):
        raise PermissionError("Path is outside the Ultron workspace.")
    return target


def _task_line(task: dict) -> str:
    due = f", due {task['due']}" if task["due"] else ""
    return (f"#{task['id']} [{task['status']}] P{task['priority']} "
            f"({task['project']}) {task['title']}{due}")


def _guard(action: Callable[[], str]) -> str:
    """Turn expected errors into messages the model can relay instead of crashing the loop."""
    try:
        return action()
    except (store.TaskError, PermissionError, FileNotFoundError, IsADirectoryError) as exc:
        return f"Error: {exc}"


# ---------------------------------------------------------------- tasks

def add_task(title: str, details: str = "", project: str = "general", priority: int = 2,
             due: str = "", remind_at: str = "") -> str:
    """Create a task to track. Use whenever the user gives you something to do or remember.

    Args:
        title: Short description of the task.
        details: Extra context, steps or links.
        project: Group name such as 'work', 'school', 'shambapoint'. Defaults to 'general'.
        priority: 1 urgent, 2 normal, 3 low.
        due: Deadline as 'YYYY-MM-DD' or 'YYYY-MM-DD HH:MM' (convert phrases like 'tomorrow 5pm').
        remind_at: When to speak a reminder, same format as due.
    """
    return _guard(lambda: "Created " + _task_line(
        store.add_task(title, details, project, priority, due or None, remind_at or None)))


def list_tasks(status: str = "open", project: str = "", search: str = "") -> str:
    """List tracked tasks sorted by deadline then priority.

    Args:
        status: 'open' (todo, doing, blocked), 'all', or one of todo, doing, blocked, done, cancelled.
        project: Only show this project.
        search: Only show tasks whose title or details contain this text.
    """
    def run() -> str:
        tasks = store.list_tasks(status, project or None, search or None)
        return "\n".join(_task_line(t) for t in tasks) or "No matching tasks."
    return _guard(run)


def update_task(task_id: int, title: str = "", details: str = "", project: str = "",
                priority: int = 0, status: str = "", due: str = "", remind_at: str = "") -> str:
    """Change fields on an existing task. Only pass the fields that should change.

    Args:
        task_id: The task number.
        title: New title.
        details: New details.
        project: New project.
        priority: 1 urgent, 2 normal, 3 low (0 keeps current).
        status: todo, doing, blocked, done or cancelled.
        due: New deadline 'YYYY-MM-DD' or 'YYYY-MM-DD HH:MM'.
        remind_at: New reminder time, same format.
    """
    return _guard(lambda: "Updated " + _task_line(store.update_task(
        task_id, title=title or None, details=details or None, project=project or None,
        priority=priority or None, status=status or None, due=due or None,
        remind_at=remind_at or None)))


def complete_task(task_id: int) -> str:
    """Mark a task as done."""
    return _guard(lambda: "Completed " + _task_line(store.update_task(task_id, status="done")))


def delete_task(task_id: int) -> str:
    """Permanently delete a task. Prefer complete_task or status 'cancelled' to keep history."""
    def run() -> str:
        task = store.get_task(task_id)
        if not confirm_callback(f"Delete task #{task_id}: {task['title']}?"):
            return "Deletion cancelled by the user."
        store.delete_task(task_id)
        return f"Deleted task #{task_id}."
    return _guard(run)


def task_history(task_id: int) -> str:
    """Show the change log of one task."""
    return _guard(lambda: "\n".join(f"{e['at']}  {e['event']}" for e in store.task_history(task_id))
                  or "No history.")


def daily_briefing() -> str:
    """Summarize what is overdue, due today and in progress. Use for 'what's on my plate?'."""
    data = store.briefing()
    parts = [f"{data['open_count']} open tasks."]
    for label, key in (("Overdue", "overdue"), ("Due today", "due_today"),
                       ("In progress", "in_progress")):
        if data[key]:
            parts.append(f"{label}:\n" + "\n".join(_task_line(t) for t in data[key]))
    return "\n\n".join(parts)


# ---------------------------------------------------------------- notes

def save_note(body: str, topic: str = "general") -> str:
    """Save a piece of information to remember later (ideas, facts, decisions, meeting notes)."""
    return _guard(lambda: f"Saved note #{store.add_note(body, topic)['id']}.")


def find_notes(query: str = "") -> str:
    """Search saved notes by text or topic. Empty query returns the newest notes."""
    notes = store.search_notes(query)
    return "\n".join(f"#{n['id']} [{n['topic']}] {n['body']}" for n in notes) or "No notes found."


# ---------------------------------------------------------------- files (workspace only)

def list_folder(folder: str = "") -> str:
    """List files in the Ultron workspace folder (or a subfolder of it)."""
    def run() -> str:
        base = _safe_path(folder)
        return "\n".join(sorted(p.name + ("/" if p.is_dir() else "") for p in base.iterdir())) or "Empty."
    return _guard(run)


def read_file(path: str) -> str:
    """Read a text file from the Ultron workspace."""
    def run() -> str:
        text = _safe_path(path).read_text(encoding="utf-8", errors="replace")
        return text[:MAX_FILE_CHARS] + ("\n[truncated]" if len(text) > MAX_FILE_CHARS else "")
    return _guard(run)


def write_file(path: str, content: str) -> str:
    """Create or overwrite a text file in the Ultron workspace (reports, drafts, code, plans)."""
    def run() -> str:
        target = _safe_path(path)
        if target.exists() and not confirm_callback(f"Overwrite existing file {path}?"):
            return "Write cancelled by the user."
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return f"Wrote {len(content)} characters to {path}."
    return _guard(run)


# ---------------------------------------------------------------- web and system

class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.chunks: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list) -> None:
        self._skip += tag in ("script", "style", "noscript")

    def handle_endtag(self, tag: str) -> None:
        self._skip -= tag in ("script", "style", "noscript") and self._skip > 0

    def handle_data(self, data: str) -> None:
        if not self._skip and data.strip():
            self.chunks.append(data.strip())


def fetch_webpage(url: str) -> str:
    """Download a web page and return its readable text. Only http and https URLs."""
    if not url.startswith(("http://", "https://")):
        return "Error: only http and https URLs are allowed."
    request = urllib.request.Request(url, headers={"User-Agent": "UltronAssistant/1.0"})
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            html = response.read(2_000_000).decode("utf-8", errors="replace")
    except (urllib.error.URLError, TimeoutError) as exc:
        return f"Error fetching {url}: {exc}"
    parser = _TextExtractor()
    parser.feed(html)
    return " ".join(parser.chunks)[:MAX_FILE_CHARS]


def run_command(command: str) -> str:
    """Run a shell command on the user's PC and return its output. Always asks the user first."""
    if not confirm_callback(f"Run this command?\n  {command}"):
        return "Command cancelled by the user."
    try:
        done = subprocess.run(command, shell=True, capture_output=True, text=True,
                              timeout=COMMAND_TIMEOUT_SECONDS, cwd=_safe_path(""))
    except subprocess.TimeoutExpired:
        return f"Error: command exceeded {COMMAND_TIMEOUT_SECONDS} seconds."
    output = (done.stdout + done.stderr).strip()
    return f"exit code {done.returncode}\n{output[:MAX_FILE_CHARS]}"


def current_datetime() -> str:
    """Return the current local date, time and weekday."""
    return datetime.now().strftime("%A, %Y-%m-%d %H:%M")


ALL_TOOLS = [
    add_task, list_tasks, update_task, complete_task, delete_task, task_history, daily_briefing,
    save_note, find_notes, list_folder, read_file, write_file, fetch_webpage, run_command,
    current_datetime,
]
