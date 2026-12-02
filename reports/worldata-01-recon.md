# World Data Layer — Phase 1 Reconnaissance Report

**Scope:** Read-only inspection of `main.py`, `ui.py`, `core/`, `memory/`, `actions/`, `plugins/`, `config/`, and `dashboard/server.py` inside `C:\Users\Kevin\Desktop\ULTRON\Ultron`.  
**Legend:** Every finding is marked **[verified]** (directly observed in files/command output), **[inferred]**, or **[unknown]**.

---

## 1. Plugin & Action Discovery, Validation, and LLM Tool Exposure

Ultron has two parallel, near-identical drop-in tool registries initialized once inside `JarvisLive.__init__` (`main.py:627-652`) **[verified]**:

| Layer | Loader & Path | Contract | Validation & Isolation |
|---|---|---|---|
| **Core Actions** | `core/action_loader.py` → `discover_actions(actions_dir, reserved_names, logger)` (`main.py:633-637`) | Module-level `TOOL` dict (`name`, `description`, `parameters` with `"type": "OBJECT"`, `handler` callable, optional `behavior`, `scheduling`) (`core/action_loader.py:11-20, 134-164`) | Skips `_*` files; checks `^[a-zA-Z_][a-zA-Z0-9_]{0,63}$`; rejects collisions with `TOOL_DECLARATIONS` or earlier actions; wraps each module import & `.run()` in `try/except` (`core/action_loader.py:181-226, 109-118`) **[verified]** |
| **Plugins** | `core/plugin_loader.py` → `discover_plugins(plugins_dir, core_tool_names, logger, notify)` (`main.py:641-649`) | Module-level `PLUGIN` dict (`name`, `description`, `parameters`, optional `behavior`, `scheduling`), callable `run(parameters, ...)` (signature-inspected for `player` / `session_memory`), optional `PLUGIN_SETTINGS` (`core/plugin_loader.py:152-203`, `plugins/_template.py:8-35`) | Skips `_*` files; rejects collisions with `core_tool_names` (`_inline_names \| action_registry.names()`) or other plugins; isolates import & `run()` errors in `try/except`; supports opt-out enable/disable via `get_plugin_enabled(name)` without restart (`core/plugin_loader.py:5-7, 64-76, 97-110, 231-295`) **[verified]** |

- **LLM Exposure:** `JarvisLive._build_full_system_prompt()` (`main.py:726-772`) aggregates `TOOL_DECLARATIONS` + `self._action_registry.get_tool_declarations()` + `self._plugin_registry.get_tool_declarations()` **[verified]**.
- **Dispatch:**
  - **Unified/REST mode:** `JarvisLive._execute_tool_sync(name, args)` (`main.py:1541-1875`) resolves `alias_map`, checks inline tools, then `self._action_registry.run(...)`, then `self._plugin_registry.run(...)` **[verified]**.
  - **Gemini Live mode:** Runs tool calls asynchronously via `loop.run_in_executor(None, ...)` (`main.py:2229-2250`) and reads `scheduling()` (`WHEN_IDLE` / `SILENT` / `INTERRUPT`) (`main.py:2277-2278`) **[verified]**.
- **Recommended Plug-in Point:** `plugins/` (plus `PLUGIN_SETTINGS` for any user-configured API keys/sources) is the cleanest zero-core-edit entry point for `world_*` tools, backed by a `worldata/` package **[inferred]**.

---

## 2. Memory Storage & Restart Persistence

- **Long-term memory (`memory/memory_manager.py`):**
  - Stored on disk as JSON at `memory/long_term.json` (`MEMORY_PATH`, `memory/memory_manager.py:16`), thread-safe via `threading.Lock()` (`_lock`, line 17) **[verified]**.
  - Categories: `identity`, `preferences`, `projects`, `relationships`, `wishes`, `notes` (`_empty_memory()`, lines 47-55) **[verified]**.
  - **Survives restarts:** Yes (`save_memory()` writes JSON with `MEMORY_MAX_CHARS = 200_000`; `PROMPT_CORE_CHARS = 900` caps prompt injection while `search_memory()` retrieves deeper entries) (`memory/memory_manager.py:40-45, 57-127`) **[verified]**.
- **Configuration & Plugin Settings (`memory/config_manager.py`):**
  - Stored in `config/api_keys.json` (`CONFIG_FILE`, `memory/config_manager.py:12`) **[verified]**.
  - Plugin enable/disable persisted under `plugins_enabled` (`get_plugin_enabled`, `save_plugin_enabled`, lines 592-594, 637-650); per-plugin settings persisted under `plugin_config[<namespace>]` (`get_plugin_config`, `save_plugin_config`, lines 603-635) **[verified]**.
- **Additional local stores observed (`memory/`):** `cerebro_graph.py`, `workspace_presets.json`, `drone_reports/`, `income_plans/`, `mini_agents/` **[verified]**.
- **Gap for World Data:** None of the existing stores provide relational joins, spatial/time indexing, FTS5 full-text search, provenance tracking, or conflict ranking—justifying SQLite + FTS5 in `worldata/` **[inferred]**.

---

## 3. Event Loop, Threads, and Async Tasks

```
Main Thread (ui.root.mainloop())
  └── PyQt6 / Tkinter / Console UI event loop [main.py:3685-3696]
        │
        ▼ (spawned as daemon Thread: runner())
Asyncio Thread (asyncio.run(ultron.run())) [main.py:3687-3695]
  ├── Dashboard FastAPI/uvicorn task (_safe_dashboard) [main.py:3221-3226]
  ├── _process_dashboard_commands() task [main.py:3228]
  └── Session TaskGroup (_run_unified_mode or Live connect) [main.py:1528, 3283]
        ├── _watch_reconnect()
        ├── _listen_audio()          (sounddevice InputStream)
        ├── _unified_audio_stt_worker()
        ├── _run_system_monitor()
        ├── _run_background_monitor()
        └── _run_sleep_watch()
```

- **UI Thread Isolation:** `ui.root.mainloop()` runs on the main thread; `JarvisLive` runs inside `asyncio.run(ultron.run())` on a dedicated daemon thread (`main.py:3685-3696`) **[verified]**.
- **Blocking Work Pattern:** Synchronous/blocking tool calls are offloaded to the default executor via `await loop.run_in_executor(None, ...)` (`main.py:1310-1313, 2235, 2249`) or `asyncio.to_thread(...)` (`main.py:3231`) **[verified]**.
- **Implication for `worldata/`:** Background ingestion/scheduler tasks must run in an async task using `asyncio.to_thread()` / `run_in_executor()` (for HTTP + SQLite I/O) or a dedicated worker thread, never blocking the `asyncio` loop or main UI thread **[inferred]**.

---

## 4. FastAPI Remote Dashboard

- **Implementation:** `dashboard/server.py` creates `FastAPI(docs_url=None, redoc_url=None)` (`dashboard/server.py:594`) and serves via `uvicorn.Server(cfg).serve()` (`dashboard/server.py:1268`) **[verified]**.
- **Startup:** Started once inside `JarvisLive.run()` before the reconnect loop via `asyncio.create_task(_safe_dashboard())` (`main.py:3221-3226`) **[verified]**. Port resolution via `_free_or_find_port(PORT)` (`dashboard/server.py:1177-1214`) terminates stale Ultron instances on the port or selects the next free port (`+1..+99`) **[verified]**.
- **Exposed Endpoints (`dashboard/server.py:601-1134`) [verified]:**
  - Auth/UI: `GET /`, `GET /login`, `POST /login`, `GET /auto-login`, `POST /api/device-login`, `POST /api/revoke-devices`
  - Control/Comms: `POST /api/command`, `POST /api/wake`, `POST /api/pc-control`, `WS /ws`, `WS /ws/phone-audio`
  - Media/Files/Vision: `GET /api/tts`, `POST /api/upload`, `GET /api/files`, `GET /uploads/{filename}`, `POST /api/phone-vision`, `GET/POST /api/clipboard`, `GET /avatar.png`, `GET /static/crypto.js`
- **Data-Health Integration Point:** Adding `/api/worldata/health` (or extending `/ws` status payloads) in Milestone 7 can reuse the existing `FastAPI` instance without spawning another server **[inferred]**.

---

## 5. Existing Dependencies (from `.\venv\Scripts\python.exe -m pip list`) **[verified]**

| Capability | Installed Package & Version | Notes |
|---|---|---|
| HTTP / Async HTTP | `requests 2.34.2`, `httpx 0.28.1`, `aiohttp 3.14.5`, `urllib3 2.8.0` | Ready for REST/JSON/RSS/Atom connectors |
| HTML / XML Parsing | `beautifulsoup4 4.15.0`, `lxml 6.1.3`, `defusedxml 0.7.1`, `soupsieve 4.1` | `defusedxml` is ideal for safe RSS/Atom/XML parsing |
| PDF / Office / Data | `pdfplumber 0.11.10`, `PyPDF2 3.0.1`, `pdfminer.six 20260107`, `openpyxl 3.1.5`, `python-docx 1.2.0` | No new PDF/Office packages needed |
| Browser / Search | `playwright 1.65.1`, `ddgs 9.16.1` | Available; respect TOS/robots.txt |
| Web Server / Validation | `fastapi 0.162.5`, `uvicorn 0.54.0`, `pydantic 2.14.3` | Pydantic v2 already installed for strict schema validation |
| Config / Retries | `PyYAML 6.0.3`, `tenacity 9.1.4`, `python-dotenv 1.2.4` | `tenacity` available for connector backoff/retries |
| Database / Stdlib | `sqlite3` (Python 3.14 stdlib) | Check FTS5 support in venv at M1 |
| Numeric / ML | `numpy 2.5.4`, `scipy 1.18.1`, `scikit-learn 1.9.1` | Available if needed later |

**No new third-party dependencies are required for M1–M6.**

---

**Phase 1 Status:** Complete. No project source files were modified or deleted. Awaiting your approval to proceed to **Phase 2 (`reports/worldata-02-design.md`)**.
