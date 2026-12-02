"""
actions/venture_ops.py — World News, Project Updates & Income Execution Engine for Ultron AI.

Provides three core capabilities in one auto-discovered tool:
  1. world_news      : Fetches live world/tech/market news (and caches it for offline briefings).
  2. project_updates : Discovers, tracks, inspects, and runs work/builds on any local project.
  3. income_engine   : Researches real ways to make money from your skills/projects, builds an
                       actionable execution plan, and dispatches mini subagents to execute steps.

Auto-discovered by core/action_loader.py.
"""
from __future__ import annotations

import datetime
import json
import os
import subprocess
from pathlib import Path
from typing import Any

_BASE_DIR = Path(__file__).resolve().parent.parent
_MEMORY_DIR = _BASE_DIR / "memory"
_NEWS_CACHE = _MEMORY_DIR / "news_cache.json"
_PROJECTS_FILE = _MEMORY_DIR / "tracked_projects.json"
_INCOME_DIR = _MEMORY_DIR / "income_plans"
_MEMORY_DIR.mkdir(parents=True, exist_ok=True)
_INCOME_DIR.mkdir(parents=True, exist_ok=True)


def _load_json(path: Path, default: Any) -> Any:
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return default


def _save_json(path: Path, data: Any) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


# ── 1. World News (Live + Offline Cache) ─────────────────────────────────────

def _fetch_world_news(topic: str = "world tech business AI") -> str:
    topic = (topic or "world tech business AI").strip()
    try:
        from actions.web_search import web_search
        res = web_search({"query": f"latest {topic} news today headlines"})
        if res and "error" not in res.lower()[:40]:
            cache = {
                "updated_at": datetime.datetime.now().isoformat(),
                "topic": topic,
                "content": res,
            }
            _save_json(_NEWS_CACHE, cache)
            return f"🌍 LIVE WORLD NEWS ({topic.upper()}):\n{res}"
    except Exception as e:
        err = str(e)
    else:
        err = "Search returned empty"

    # Offline fallback: return cached news if available
    cached = _load_json(_NEWS_CACHE, None)
    if cached and cached.get("content"):
        return (
            f"🌍 OFFLINE NEWS BRIEFING (Cached {cached.get('updated_at', 'earlier')}, "
            f"topic: {cached.get('topic', topic)}):\n{cached['content']}"
        )
    return f"World news unavailable offline ({err}). Connect to internet once to refresh cache."


# ── 2. Project Tracker & Runner (Any Local Project) ──────────────────────────

def _discover_projects() -> list[Path]:
    """Scan Desktop and user workspace for project folders."""
    roots = [
        Path.home() / "Desktop",
        _BASE_DIR.parent,
    ]
    found: list[Path] = []
    seen = set()
    markers = (".git", "package.json", "pyproject.toml", "requirements.txt", "main.py", "Cargo.toml")
    for root in roots:
        if not root.exists():
            continue
        for item in root.iterdir():
            if not item.is_dir() or item.name.startswith("."):
                continue
            resolved = str(item.resolve())
            if resolved in seen:
                continue
            if any((item / m).exists() for m in markers):
                seen.add(resolved)
                found.append(item)
            else:
                # Check 1 level deeper (e.g. Desktop\ULTRON\Ultron)
                try:
                    for sub in item.iterdir():
                        if sub.is_dir() and any((sub / m).exists() for m in markers):
                            sres = str(sub.resolve())
                            if sres not in seen:
                                seen.add(sres)
                                found.append(sub)
                except Exception:
                    pass
    return found[:25]


def _inspect_project(proj_path: Path) -> str:
    if not proj_path.exists():
        return f"Project path not found: {proj_path}"
    lines = [f"📁 {proj_path.name} ({proj_path})"]
    if (proj_path / ".git").exists():
        try:
            branch = subprocess.check_output(
                ["git", "-C", str(proj_path), "rev-parse", "--abbrev-ref", "HEAD"],
                text=True, timeout=5, stderr=subprocess.DEVNULL
            ).strip()
            status = subprocess.check_output(
                ["git", "-C", str(proj_path), "status", "--short"],
                text=True, timeout=5, stderr=subprocess.DEVNULL
            ).strip()
            last_commit = subprocess.check_output(
                ["git", "-C", str(proj_path), "log", "-1", "--oneline"],
                text=True, timeout=5, stderr=subprocess.DEVNULL
            ).strip()
            changed = len(status.splitlines()) if status else 0
            lines.append(f"  Git: branch={branch} | uncommitted={changed} | last='{last_commit}'")
        except Exception:
            lines.append("  Git: repository detected")
    try:
        py_count = sum(1 for _ in proj_path.glob("*.py"))
        js_count = sum(1 for _ in proj_path.glob("*.js")) + sum(1 for _ in proj_path.glob("*.ts"))
        lines.append(f"  Root files: {py_count} .py, {js_count} .js/.ts")
    except Exception:
        pass
    return "\n".join(lines)


def _project_updates(project_name: str = "", command: str = "") -> str:
    tracked = _load_json(_PROJECTS_FILE, [])
    discovered = _discover_projects()
    all_paths: dict[str, Path] = {}
    for p in tracked:
        pp = Path(p)
        if pp.exists():
            all_paths[pp.name.lower()] = pp
    for pp in discovered:
        all_paths.setdefault(pp.name.lower(), pp)

    if project_name:
        key = project_name.strip().lower()
        match = all_paths.get(key) or next(
            (v for k, v in all_paths.items() if key in k),
            Path(project_name) if Path(project_name).exists() else None,
        )
        if not match:
            return f"Project '{project_name}' not found. Available: {', '.join(p.name for p in all_paths.values())}"

        # Register in tracked list
        if str(match) not in tracked:
            tracked.append(str(match))
            _save_json(_PROJECTS_FILE, tracked)

        info = _inspect_project(match)
        if command:
            try:
                proc = subprocess.run(
                    ["powershell", "-NoProfile", "-Command", f"Set-Location '{match}'; {command}"],
                    capture_output=True, text=True, timeout=120
                )
                out = (proc.stdout or proc.stderr or "").strip()
                return f"{info}\n\n⚙️ Executed '{command}' (exit {proc.returncode}):\n{out[:1800]}"
            except Exception as e:
                return f"{info}\n\n❌ Command failed: {e}"
        return info

    if not all_paths:
        return "No local projects found yet. Pass project_name with a folder path to track it."
    reports = [_inspect_project(p) for p in list(all_paths.values())[:10]]
    return "📊 PROJECT UPDATES ON THIS PC:\n\n" + "\n\n".join(reports)


# ── 3. Income / Monetization Engine ("Make Money & Make It Work") ────────────

def _income_engine(goal: str = "", skills: str = "", execute: bool = False) -> str:
    goal = (goal or "build practical income streams using AI, automation, and software").strip()
    skills = (skills or "Python, AI automation, bots, web apps, scripting").strip()

    # Check live opportunities if online
    live_intel = ""
    try:
        from actions.web_search import web_search
        live_intel = web_search({"query": f"high demand freelance automation AI micro-SaaS opportunities {datetime.datetime.now().year}"})
    except Exception:
        live_intel = "(Offline mode — using local strategy & execution templates)"

    plan_id = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    plan_file = _INCOME_DIR / f"income_plan_{plan_id}.md"

    plan_md = f"""# Ultron Income Execution Plan ({plan_id})
- **Goal:** {goal}
- **Skills / Assets:** {skills}

## Actionable Revenue Tracks
1. **Productized AI / Automation Micro-Services (Fastest Cashflow)**
   - Package your Ultron / Python automation scripts (lead scrapers, WhatsApp/Telegram bots, invoice/report automators) as fixed-price setup packages ($150-$800/client).
2. **Freelance Bounties & Technical Gigs**
   - Target Python, API integration, scraping, and AI agent gigs on Upwork, Fiverr, Freelancer, and GitHub bounties.
3. **Micro-SaaS / Paid Tooling**
   - Wrap a working local tool into a hosted API or Gumroad digital product (templates, desktop utilities, AI workflows).

## Live Market Signals
{live_intel[:1500]}

## Next Automated Steps
- Spawn a `ResearchWorker` mini-subagent to find specific open gigs/bounties matching `{skills}`.
- Spawn a `BuilderWorker` mini-subagent to scaffold a ready-to-sell deliverable or landing page in a local project folder.
"""
    try:
        plan_file.write_text(plan_md, encoding="utf-8")
    except Exception:
        pass

    spawned_msg = ""
    if execute:
        try:
            from actions.mini_agents import mini_agents
            r1 = mini_agents({
                "action": "create",
                "name": "IncomeScout",
                "role": "Opportunity & Freelance Market Scout",
                "mode": "auto",
                "task": f"Search for real freelance/bounty/micro-SaaS opportunities for: {skills}. Goal: {goal}",
            })
            spawned_msg = f"\n\n🤖 Autonomous Execution Launched:\n{r1}"
        except Exception as e:
            spawned_msg = f"\n\n(Could not spawn execution subagent: {e})"

    return f"💰 INCOME PLAN READY (saved to {plan_file}):\n\n{plan_md[:1800]}{spawned_msg}"


def venture_ops(parameters: dict, **kwargs) -> str:
    """Unified handler for world news, project updates, and income generation/execution."""
    p = parameters or {}
    action = (p.get("action") or "project_updates").lower().strip()

    if action in ("world_news", "news", "briefing"):
        return _fetch_world_news(topic=p.get("topic") or p.get("query") or "world tech business AI")

    if action in ("project_updates", "projects", "project", "run_project"):
        return _project_updates(
            project_name=p.get("project_name") or p.get("path") or "",
            command=p.get("command") or "",
        )

    if action in ("income", "make_money", "money", "monetize", "execute_income"):
        return _income_engine(
            goal=p.get("goal") or p.get("topic") or "",
            skills=p.get("skills") or "",
            execute=bool(p.get("execute", action == "execute_income")),
        )

    return f"Unknown venture_ops action '{action}'. Use 'world_news', 'project_updates', or 'make_money'."


TOOL = {
    "name": "venture_ops",
    "description": (
        "Fetch world/tech/market news (with offline cache), get updates or run commands on any local "
        "project on this PC, and research + execute practical money-making / monetization plans "
        "(including dispatching mini subagents to find opportunities and build deliverables)."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "'world_news', 'project_updates', 'make_money', or 'execute_income'.",
            },
            "topic": {
                "type": "STRING",
                "description": "News topic or business/income niche.",
            },
            "project_name": {
                "type": "STRING",
                "description": "Local project name or folder path to inspect or work on.",
            },
            "command": {
                "type": "STRING",
                "description": "Optional PowerShell/build/test command to run inside the target project.",
            },
            "goal": {
                "type": "STRING",
                "description": "Income or project goal.",
            },
            "skills": {
                "type": "STRING",
                "description": "Boss's skills or project assets to monetize.",
            },
            "execute": {
                "type": "BOOLEAN",
                "description": "If true, dispatch a mini subagent to start executing the income plan.",
            },
        },
        "required": ["action"],
    },
    "handler": venture_ops,
    "behavior": "NON_BLOCKING",
    "scheduling": "WHEN_IDLE",
}
