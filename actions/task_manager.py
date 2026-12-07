"""
actions/task_manager.py — persistent task tracking for the live voice assistant.

The spoken assistant already has a tool registry of its own (core/action_loader),
so the same SQLite store the ultron_core agent uses is exposed here as one
multi-action tool. That keeps a single source of truth for tasks: a task added by
voice is the same row the Tasks panel and the agent's reminders read.

Dates: the model converts "tomorrow at 10" into YYYY-MM-DD HH:MM using the current
date/time already present in its system prompt; task_store normalises the rest.
Auto-discovered by core/action_loader.py.
"""
from __future__ import annotations

from ultron_core import task_store as store


def _line(task: dict) -> str:
    due = f", due {task['due']}" if task.get("due") else ""
    remind = f", remind {task['remind_at']}" if task.get("remind_at") else ""
    return (f"#{task['id']} [{task['status']}] P{task['priority']} "
            f"({task['project']}) {task['title']}{due}{remind}")


def _briefing() -> str:
    data = store.briefing()
    parts = [f"{data['open_count']} open tasks."]
    for label, key in (("Overdue", "overdue"), ("Due today", "due_today"),
                       ("In progress", "in_progress")):
        if data[key]:
            parts.append(f"{label}:\n" + "\n".join(_line(t) for t in data[key]))
    return "\n\n".join(parts)


def manage_tasks(parameters: dict, player=None, speak=None, **kwargs) -> str:
    params = parameters or {}
    action = str(params.get("action", "list")).strip().lower()

    def log(msg: str) -> None:
        if player is not None and hasattr(player, "write_log"):
            try:
                player.write_log(msg)
            except Exception:
                pass

    try:
        if action == "add":
            task = store.add_task(
                title=str(params.get("title", "")),
                details=str(params.get("details", "") or ""),
                project=str(params.get("project", "") or "general"),
                priority=int(params.get("priority", 2) or 2),
                due=str(params.get("due", "") or "") or None,
                remind_at=str(params.get("remind_at", "") or "") or None,
            )
            log(f"SYS: Task #{task['id']} added — {task['title']}")
            return "Created " + _line(task)

        if action == "list":
            tasks = store.list_tasks(
                status=str(params.get("status", "") or "open").strip().lower(),
                project=str(params.get("project", "") or "") or None,
                search=str(params.get("query", "") or "") or None,
            )
            return "\n".join(_line(t) for t in tasks) or "No matching tasks."

        if action == "update":
            fields = {
                "title": params.get("title") or None,
                "details": params.get("details") or None,
                "project": params.get("project") or None,
                "priority": int(params.get("priority") or 0) or None,
                "status": (str(params.get("status", "")) or "").strip().lower() or None,
                "due": params.get("due") or None,
                "remind_at": params.get("remind_at") or None,
            }
            task = store.update_task(int(params.get("task_id", 0)), **fields)
            log(f"SYS: Task #{task['id']} updated — {task['title']}")
            return "Updated " + _line(task)

        if action == "complete":
            task = store.update_task(int(params.get("task_id", 0)), status="done")
            log(f"SYS: Task #{task['id']} completed — {task['title']}")
            return "Completed " + _line(task)

        if action == "delete":
            task_id = int(params.get("task_id", 0))
            task = store.get_task(task_id)
            if player is not None and hasattr(player, "ask_confirm_blocking"):
                if not player.ask_confirm_blocking(f"Delete task #{task_id}: {task['title']}?"):
                    return "Deletion cancelled by the user."
            store.delete_task(task_id)
            log(f"SYS: Task #{task_id} deleted — {task['title']}")
            return f"Deleted task #{task_id}."

        if action == "history":
            rows = store.task_history(int(params.get("task_id", 0)))
            return "\n".join(f"{r['at']}  {r['event']}" for r in rows) or "No history."

        if action == "briefing":
            return _briefing()

        if action == "note":
            body = str(params.get("note_body", "") or params.get("query", "") or "")
            note = store.add_note(body, str(params.get("project", "") or "general"))
            return f"Saved note #{note['id']}."

        if action == "find_notes":
            rows = store.search_notes(str(params.get("query", "") or ""))
            return "\n".join(f"#{n['id']} [{n['topic']}] {n['body']}" for n in rows) \
                or "No notes found."

        return (f"Unknown action '{action}'. Use add, list, update, complete, delete, "
                f"history, briefing, note or find_notes.")

    except store.TaskError as exc:
        return f"Error: {exc}"
    except (TypeError, ValueError) as exc:
        return f"Error: {exc}"


TOOL = {
    "name": "manage_tasks",
    "description": (
        "Track the Boss's tasks and notes permanently in a local database. Use 'add' whenever "
        "the Boss gives you something to do, remember or follow up on — always convert relative "
        "times ('tomorrow at 10', 'Friday 5pm') into an exact date using the current date and "
        "time in your instructions. Use 'briefing' for 'what is on my plate?', 'list' to show "
        "tasks, 'complete' when the Boss says something is finished, and 'update' to change a "
        "task. Tasks survive restarts, appear in the Tasks panel, and 'remind_at' makes you "
        "speak a reminder when the time comes."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "add | list | update | complete | delete | history | briefing | note | find_notes",
            },
            "task_id": {
                "type": "INTEGER",
                "description": "The task number, for update, complete, delete or history.",
            },
            "title": {"type": "STRING", "description": "Short task description (required for add)."},
            "details": {"type": "STRING", "description": "Extra context, steps or links."},
            "project": {
                "type": "STRING",
                "description": "Group name such as work, school, shambapoint. Defaults to general.",
            },
            "priority": {
                "type": "INTEGER",
                "description": "1 urgent, 2 normal, 3 low. Defaults to 2.",
            },
            "due": {
                "type": "STRING",
                "description": "Deadline as 'YYYY-MM-DD' or 'YYYY-MM-DD HH:MM'.",
            },
            "remind_at": {
                "type": "STRING",
                "description": "When to speak a reminder, same format as due.",
            },
            "status": {
                "type": "STRING",
                "description": "todo, doing, blocked, done or cancelled.",
            },
            "query": {
                "type": "STRING",
                "description": "Search text for list, or the text to search in find_notes.",
            },
            "note_body": {"type": "STRING", "description": "The note text for action 'note'."},
        },
        "required": ["action"],
    },
    "handler": manage_tasks,
}
