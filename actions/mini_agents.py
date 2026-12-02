"""
actions/mini_agents.py — Dynamic Mini Subagent Factory for Ultron AI.

Allows Ultron (and the Boss via voice or text) to create, dispatch, inspect,
and terminate custom mini subagents at runtime.

Each mini subagent runs in its own background thread without blocking Ultron's
main loop, and can operate in:
  - "ai"      : Autonomous LLM + tool-calling loop (online, up to 6 steps)
  - "shell"   : Direct local PowerShell / PC command execution (works offline!)
  - "monitor" : Periodic background watcher (CPU/RAM/disk/process/file)
  - "auto"    : Uses AI when online, automatically falls back to local/shell if offline

Auto-discovered by core/action_loader.py.
"""
from __future__ import annotations

import datetime
import json
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Optional

_BASE_DIR = Path(__file__).resolve().parent.parent
_REPORTS_DIR = _BASE_DIR / "memory" / "mini_agents"
_REPORTS_DIR.mkdir(parents=True, exist_ok=True)

_LOCK = threading.Lock()
_AGENTS: dict[str, "MiniSubagent"] = {}
_SEQ = 0


def _next_id(name: str = "") -> str:
    global _SEQ
    with _LOCK:
        _SEQ += 1
        slug = "".join(c if c.isalnum() else "_" for c in (name or "agent").lower()).strip("_")[:18]
        return f"mini_{_SEQ}_{slug or 'worker'}"


class MiniSubagent:
    """A lightweight, autonomous background subagent spawned by Ultron."""

    def __init__(
        self,
        agent_id: str,
        name: str,
        role: str,
        task: str,
        mode: str = "auto",
        interval: int = 15,
        notify_cb=None,
    ):
        self.agent_id = agent_id
        self.name = name or agent_id
        self.role = role or "General Task Worker"
        self.task = task.strip()
        self.mode = (mode or "auto").lower().strip()
        self.interval = max(5, int(interval or 15))
        self.notify_cb = notify_cb

        self.status = "STARTING"
        self.created_at = datetime.datetime.now()
        self.completed_at: Optional[datetime.datetime] = None
        self.logs: list[str] = []
        self.result: str = ""
        self.stop_event = threading.Event()
        self.thread: Optional[threading.Thread] = None
        self.report_path: Optional[Path] = None

    def log(self, msg: str) -> None:
        ts = datetime.datetime.now().strftime("%H:%M:%S")
        self.logs.append(f"[{ts}] {msg}")
        if len(self.logs) > 200:
            self.logs = self.logs[-200:]

    def _notify(self, msg: str) -> None:
        self.log(msg)
        if callable(self.notify_cb):
            try:
                self.notify_cb(f"[{self.name}] {msg}")
            except Exception:
                pass

    def start(self) -> None:
        self.status = "RUNNING"
        self.log(f"Spawned ({self.mode.upper()}) — Role: {self.role} | Task: {self.task}")
        self.thread = threading.Thread(
            target=self._run,
            daemon=True,
            name=f"MiniAgent-{self.agent_id}",
        )
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        if self.status in ("STARTING", "RUNNING"):
            self.status = "STOPPED"
            self.completed_at = datetime.datetime.now()
            self.log("Stopped by directive.")

    def _save_report(self) -> None:
        try:
            p = _REPORTS_DIR / f"{self.agent_id}.json"
            payload = {
                "agent_id": self.agent_id,
                "name": self.name,
                "role": self.role,
                "mode": self.mode,
                "task": self.task,
                "status": self.status,
                "created_at": self.created_at.isoformat(),
                "completed_at": self.completed_at.isoformat() if self.completed_at else None,
                "result": self.result,
                "logs": self.logs[-50:],
            }
            p.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
            self.report_path = p
        except Exception:
            pass

    def _run_shell(self, command: str) -> str:
        self.log(f"Executing local shell: {command}")
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-Command", command],
            capture_output=True,
            text=True,
            timeout=120,
        )
        out = (proc.stdout or "").strip()
        err = (proc.stderr or "").strip()
        if proc.returncode != 0 and err:
            return f"Exit {proc.returncode}: {err}\n{out}".strip()
        return out or "(Command completed with no output)"

    def _run_ai_loop(self) -> str:
        from core import llm_client
        from core.action_loader import discover_actions
        from memory.config_manager import get_ai_provider, get_ai_model

        provider = get_ai_provider() or "gemini"
        model = get_ai_model() or "gemini-3.5-flash-lite"

        registry = discover_actions(_BASE_DIR / "actions", logger=lambda m: None)
        # Prevent infinite self-spawning loops inside mini-agents
        tools_decl = [
            d for d in registry.get_tool_declarations()
            if d.get("name") not in ("mini_agents", "shutdown_jarvis")
        ]

        sys_prompt = (
            f"You are '{self.name}', an autonomous mini subagent created by Ultron.\n"
            f"Your role: {self.role}\n"
            f"Assigned task: {self.task}\n"
            "Complete the task accurately using available tools if needed, then return a concise final report."
        )

        prompt = f"Execute your assigned task now:\n{self.task}"
        transcript: list[str] = []

        for step in range(1, 7):
            if self.stop_event.is_set():
                return "Stopped before completion."
            self.log(f"AI reasoning step {step}/6...")
            res = llm_client.call_unified(
                prompt_or_messages=prompt,
                system=sys_prompt,
                tools=tools_decl,
                provider=provider,
                model=model,
            )
            reply = (res.get("content") or "").strip()
            tool_calls = res.get("tool_calls") or []

            if not tool_calls:
                return reply or "\n".join(transcript) or "Task completed."

            step_outputs = []
            for tc in tool_calls:
                fn = tc.get("function", {}).get("name", "")
                args = tc.get("function", {}).get("arguments", {})
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except Exception:
                        args = {}
                self.log(f"Calling tool '{fn}'...")
                out = registry.run(fn, args, ctx={})
                step_outputs.append(f"[{fn}] -> {str(out)[:1500]}")
                transcript.append(f"Tool {fn}: {str(out)[:400]}")

            prompt = (
                f"Original task: {self.task}\n"
                f"Tool results from step {step}:\n" + "\n".join(step_outputs) + "\n\n"
                "If the task is now complete, write the final concise report. Otherwise call the next tool."
            )

        return reply or "\n".join(transcript) or "Reached step limit."

    def _run_monitor(self) -> str:
        import psutil
        cycles = 0
        alerts = []
        while not self.stop_event.is_set() and cycles < 20:
            cycles += 1
            cpu = psutil.cpu_percent(interval=0.5)
            mem = psutil.virtual_memory().percent
            disk = psutil.disk_usage(str(_BASE_DIR.anchor or "C:\\")).percent
            snap = f"Cycle {cycles}: CPU={cpu:.1f}% RAM={mem:.1f}% Disk={disk:.1f}%"
            self.log(snap)
            if cpu > 90 or mem > 90:
                alert = f"HIGH LOAD ALERT: {snap}"
                alerts.append(alert)
                self._notify(alert)
            self.stop_event.wait(self.interval)
        return f"Monitor finished ({cycles} cycles). Alerts: {len(alerts)}"

    def _run(self) -> None:
        try:
            if self.mode == "shell":
                self.result = self._run_shell(self.task)
            elif self.mode == "monitor":
                self.result = self._run_monitor()
            else:
                try:
                    self.result = self._run_ai_loop()
                except Exception as ai_err:
                    # Offline / API fallback: if task looks like a local command, run it
                    self.log(f"AI mode unavailable ({ai_err}); checking local fallback...")
                    if self.mode == "auto" and any(
                        self.task.lower().startswith(p)
                        for p in ("ps:", "cmd:", "run ", "get-", "dir", "ipconfig", "ping ", "python ")
                    ):
                        cmd = self.task.split(":", 1)[-1].strip() if ":" in self.task[:5] else self.task
                        self.result = self._run_shell(cmd)
                    else:
                        raise ai_err

            if not self.stop_event.is_set():
                self.status = "COMPLETED"
                self.completed_at = datetime.datetime.now()
                self._notify(f"Completed: {self.result[:160]}")
        except Exception as e:
            self.status = "FAILED"
            self.completed_at = datetime.datetime.now()
            self.result = f"Error: {e}"
            self._notify(f"Failed: {e}")
        finally:
            self._save_report()


def mini_agents(parameters: dict, player=None, speak=None, **kwargs) -> str:
    """Create, list, inspect, or stop Ultron's mini subagents."""
    params = parameters or {}
    action = (params.get("action") or "create").lower().strip()
    name = (params.get("name") or "").strip()
    role = (params.get("role") or "Autonomous Mini Subagent").strip()
    task = (params.get("task") or params.get("goal") or params.get("command") or "").strip()
    mode = (params.get("mode") or "auto").lower().strip()
    agent_id = (params.get("agent_id") or "").strip()
    interval = int(params.get("interval") or 15)

    def _ui_notify(msg: str):
        if player is not None and hasattr(player, "write_log"):
            player.write_log(f"SYS: 🤖 Mini-Agent {msg}")

    if action in ("create", "spawn", "start", "run", "new"):
        if not task:
            return "Please specify a 'task' for the mini subagent to perform."
        aid = _next_id(name)
        agent = MiniSubagent(
            agent_id=aid,
            name=name or aid,
            role=role,
            task=task,
            mode=mode,
            interval=interval,
            notify_cb=_ui_notify,
        )
        with _LOCK:
            _AGENTS[aid] = agent
        agent.start()
        return (
            f"Mini subagent '{agent.name}' (ID: {aid}, mode: {agent.mode}) spawned and running "
            f"in background on task: {task}"
        )

    if action in ("list", "status", "ls"):
        with _LOCK:
            items = list(_AGENTS.values())
        if not items:
            return "No mini subagents have been created in this session."
        lines = []
        for a in items:
            preview = (a.result or (a.logs[-1] if a.logs else ""))[:90]
            lines.append(f"- {a.agent_id} | {a.name} ({a.role}) [{a.status}] :: {preview}")
        return "Active/Recent Mini Subagents:\n" + "\n".join(lines)

    if action in ("result", "read", "inspect", "logs"):
        with _LOCK:
            target = _AGENTS.get(agent_id) or next(
                (a for a in _AGENTS.values() if a.name.lower() == (agent_id or name).lower()),
                None,
            )
        if not target:
            return f"Mini subagent '{agent_id or name}' not found."
        recent_logs = "\n".join(target.logs[-10:])
        return (
            f"Mini Subagent: {target.name} ({target.agent_id})\n"
            f"Status: {target.status} | Role: {target.role}\n"
            f"Result:\n{target.result or '(still running)'}\n\n"
            f"Recent Logs:\n{recent_logs}"
        )

    if action in ("stop", "kill", "terminate"):
        if (agent_id or name).lower() == "all":
            with _LOCK:
                count = 0
                for a in _AGENTS.values():
                    if a.status == "RUNNING":
                        a.stop()
                        count += 1
            return f"Stopped {count} running mini subagent(s)."
        with _LOCK:
            target = _AGENTS.get(agent_id) or next(
                (a for a in _AGENTS.values() if a.name.lower() == (agent_id or name).lower()),
                None,
            )
        if not target:
            return f"Mini subagent '{agent_id or name}' not found."
        target.stop()
        return f"Mini subagent '{target.name}' ({target.agent_id}) stopped."

    return f"Unknown mini_agents action '{action}'. Use create, list, result, or stop."


TOOL = {
    "name": "mini_agents",
    "description": (
        "Create, manage, inspect, or stop Ultron's own autonomous mini subagents. "
        "Use this whenever the user asks Ultron to spawn/create a subagent or mini agent, "
        "delegate background work, run parallel PC/research/monitoring tasks, or check on subagents."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "Action to perform: 'create', 'list', 'result', or 'stop'.",
            },
            "name": {
                "type": "STRING",
                "description": "Short human-readable name for the mini subagent (e.g. 'DiskWatcher', 'CodeScout').",
            },
            "role": {
                "type": "STRING",
                "description": "Role or specialty of this mini subagent.",
            },
            "task": {
                "type": "STRING",
                "description": "Detailed task, goal, or local PC command for the mini subagent to execute.",
            },
            "mode": {
                "type": "STRING",
                "description": "'auto' (default, AI with offline fallback), 'ai', 'shell' (local PowerShell), or 'monitor'.",
            },
            "agent_id": {
                "type": "STRING",
                "description": "Target agent ID or name for 'result' or 'stop' (or 'all' to stop all).",
            },
            "interval": {
                "type": "INTEGER",
                "description": "Polling interval in seconds for 'monitor' mode (default 15).",
            },
        },
        "required": ["action"],
    },
    "handler": mini_agents,
    "behavior": "NON_BLOCKING",
    "scheduling": "WHEN_IDLE",
}
