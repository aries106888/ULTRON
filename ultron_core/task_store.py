"""Persistent task tracking for Ultron (SQLite, stdlib only)."""
from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Iterator

DATA_DIR = Path.home() / ".ultron"
DB_PATH = DATA_DIR / "ultron.db"

VALID_STATUSES = ("todo", "doing", "blocked", "done", "cancelled")
OPEN_STATUSES = ("todo", "doing", "blocked")
DATE_FORMAT = "%Y-%m-%d %H:%M"

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    details TEXT DEFAULT '',
    project TEXT DEFAULT 'general',
    priority INTEGER DEFAULT 2,          -- 1 urgent, 2 normal, 3 low
    status TEXT DEFAULT 'todo',
    due TEXT,                            -- 'YYYY-MM-DD HH:MM'
    remind_at TEXT,                      -- 'YYYY-MM-DD HH:MM'
    reminded INTEGER DEFAULT 0,
    created TEXT NOT NULL,
    updated TEXT NOT NULL,
    completed TEXT
);
CREATE TABLE IF NOT EXISTS task_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL,
    at TEXT NOT NULL,
    event TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    topic TEXT DEFAULT 'general',
    body TEXT NOT NULL,
    created TEXT NOT NULL
);
"""

_lock = threading.Lock()


class TaskError(ValueError):
    """Raised for invalid task input so the agent can explain the problem."""


def _now() -> str:
    return datetime.now().strftime(DATE_FORMAT)


def normalize_datetime(value: str | None) -> str | None:
    """Accept 'YYYY-MM-DD' or 'YYYY-MM-DD HH:MM' (also with a 'T') and normalize it."""
    if not value:
        return None
    text = value.strip().replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            parsed = datetime.strptime(text, fmt)
        except ValueError:
            continue
        if fmt == "%Y-%m-%d":
            parsed = parsed.replace(hour=23, minute=59)  # date-only means end of that day
        return parsed.strftime(DATE_FORMAT)
    raise TaskError(f"Invalid date '{value}'. Use YYYY-MM-DD or YYYY-MM-DD HH:MM.")


@contextmanager
def _connect() -> Iterator[sqlite3.Connection]:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with _lock:
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        try:
            conn.executescript(SCHEMA)
            yield conn
            conn.commit()
        finally:
            conn.close()


def _log(conn: sqlite3.Connection, task_id: int, event: str) -> None:
    conn.execute(
        "INSERT INTO task_events (task_id, at, event) VALUES (?, ?, ?)",
        (task_id, _now(), event),
    )


def add_task(title: str, details: str = "", project: str = "general",
             priority: int = 2, due: str | None = None,
             remind_at: str | None = None) -> dict:
    if not title.strip():
        raise TaskError("A task needs a title.")
    if priority not in (1, 2, 3):
        raise TaskError("Priority must be 1 (urgent), 2 (normal) or 3 (low).")
    now = _now()
    with _connect() as conn:
        cur = conn.execute(
            "INSERT INTO tasks (title, details, project, priority, due, remind_at, created, updated) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (title.strip(), details, project.strip().lower() or "general", priority,
             normalize_datetime(due), normalize_datetime(remind_at), now, now),
        )
        task_id = cur.lastrowid
        _log(conn, task_id, "created")
        return dict(conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone())


def get_task(task_id: int) -> dict:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    if row is None:
        raise TaskError(f"No task with id {task_id}.")
    return dict(row)


def list_tasks(status: str = "open", project: str | None = None,
               search: str | None = None, limit: int = 50) -> list[dict]:
    clauses, params = [], []
    if status == "open":
        clauses.append(f"status IN ({','.join('?' * len(OPEN_STATUSES))})")
        params += list(OPEN_STATUSES)
    elif status != "all":
        if status not in VALID_STATUSES:
            raise TaskError(f"Status must be open, all, or one of {VALID_STATUSES}.")
        clauses.append("status = ?")
        params.append(status)
    if project:
        clauses.append("project = ?")
        params.append(project.strip().lower())
    if search:
        clauses.append("(title LIKE ? OR details LIKE ?)")
        params += [f"%{search}%", f"%{search}%"]
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    query = (f"SELECT * FROM tasks {where} "
             "ORDER BY (due IS NULL), due, priority, id LIMIT ?")
    with _connect() as conn:
        return [dict(r) for r in conn.execute(query, (*params, limit)).fetchall()]


def update_task(task_id: int, **fields: object) -> dict:
    allowed = {"title", "details", "project", "priority", "status", "due", "remind_at"}
    unknown = set(fields) - allowed
    if unknown:
        raise TaskError(f"Cannot update: {sorted(unknown)}")
    updates: dict[str, object] = {k: v for k, v in fields.items() if v is not None}
    if "status" in updates and updates["status"] not in VALID_STATUSES:
        raise TaskError(f"Status must be one of {VALID_STATUSES}.")
    if "priority" in updates and updates["priority"] not in (1, 2, 3):
        raise TaskError("Priority must be 1, 2 or 3.")
    for key in ("due", "remind_at"):
        if key in updates:
            updates[key] = normalize_datetime(str(updates[key]))
            if key == "remind_at":
                updates["reminded"] = 0
    if updates.get("status") == "done":
        updates["completed"] = _now()
    if not updates:
        return get_task(task_id)
    updates["updated"] = _now()
    assignments = ", ".join(f"{col} = ?" for col in updates)
    with _connect() as conn:
        cur = conn.execute(f"UPDATE tasks SET {assignments} WHERE id = ?",
                           (*updates.values(), task_id))
        if cur.rowcount == 0:
            raise TaskError(f"No task with id {task_id}.")
        _log(conn, task_id, "updated: " + ", ".join(k for k in updates if k != "updated"))
        return dict(conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone())


def delete_task(task_id: int) -> None:
    with _connect() as conn:
        cur = conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
        if cur.rowcount == 0:
            raise TaskError(f"No task with id {task_id}.")
        _log(conn, task_id, "deleted")


def task_history(task_id: int) -> list[dict]:
    with _connect() as conn:
        rows = conn.execute(
            "SELECT at, event FROM task_events WHERE task_id = ? ORDER BY id", (task_id,)
        ).fetchall()
    return [dict(r) for r in rows]


def briefing() -> dict:
    """Overdue, due today, and in-progress tasks, plus counts."""
    now = datetime.now()
    today_end = now.strftime("%Y-%m-%d") + " 23:59"
    open_tasks = list_tasks("open", limit=500)
    overdue = [t for t in open_tasks if t["due"] and t["due"] < now.strftime(DATE_FORMAT)]
    due_today = [t for t in open_tasks
                 if t["due"] and now.strftime(DATE_FORMAT) <= t["due"] <= today_end]
    return {
        "open_count": len(open_tasks),
        "overdue": overdue,
        "due_today": due_today,
        "in_progress": [t for t in open_tasks if t["status"] == "doing"],
    }


def due_reminders() -> list[dict]:
    """Tasks whose reminder time has passed and that have not been announced yet."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM tasks WHERE remind_at IS NOT NULL AND reminded = 0 "
            "AND remind_at <= ? AND status IN ('todo','doing','blocked')",
            (_now(),),
        ).fetchall()
        for row in rows:
            conn.execute("UPDATE tasks SET reminded = 1 WHERE id = ?", (row["id"],))
    return [dict(r) for r in rows]


def add_note(body: str, topic: str = "general") -> dict:
    if not body.strip():
        raise TaskError("A note needs some text.")
    with _connect() as conn:
        cur = conn.execute("INSERT INTO notes (topic, body, created) VALUES (?, ?, ?)",
                           (topic.strip().lower() or "general", body.strip(), _now()))
        return dict(conn.execute("SELECT * FROM notes WHERE id = ?", (cur.lastrowid,)).fetchone())


def search_notes(query: str = "", limit: int = 20) -> list[dict]:
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM notes WHERE body LIKE ? OR topic LIKE ? ORDER BY id DESC LIMIT ?",
            (f"%{query}%", f"%{query}%", limit),
        ).fetchall()
    return [dict(r) for r in rows]
