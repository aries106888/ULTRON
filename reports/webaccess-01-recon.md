# Live Web Access — Phase 1 Reconnaissance Report

**Scope:** Read-only inspection of `main.py`, `ui.py`, `core/`, `actions/`, `plugins/`, `memory/`, `config/`, `dashboard/server.py`, and `requirements.txt` inside `C:\Users\Kevin\Desktop\ULTRON\Ultron`.  
**Legend:** Every finding is marked **[verified]** (directly observed in files/command output), **[inferred]**, or **[unknown]**.

---

## 1. Existing `web_search` Action, Limits & Failure Modes

- **Exists:** Yes, `actions/web_search.py` exposes `web_search(parameters, response=None, player=None, session_memory=None)` via `TOOL` (`actions/web_search.py:345-416`) **[verified]**.
- **How it works (`actions/web_search.py:81-377`) [verified]:**
  - `_get_ddgs()` tries `from ddgs import DDGS` first, then falls back to legacy `from duckduckgo_search import DDGS` with a deprecation warning (`actions/web_search.py:110-127`).
  - `_search`, `_research`, `_price`, `_compare` call **Gemini grounded search** (`gemini.call(..., config={"tools": [{"google_search": {}}]}`) at lines 81-107) **first**, then fall back to `_ddg_search()` / `_ddg_news()` (`actions/web_search.py:243-340`).
  - `_news` calls `_ddg_news()` first (5s bounded thread) and falls back to `_gemini_search()` (6s bounded thread) (`actions/web_search.py:253-284`).
  - Quota circuit breaker: `_note_gemini_error()` trips a 15-minute (`_QUOTA_COOLDOWN_SEC = 900`) cooldown on `429` / `RESOURCE_EXHAUSTED` (`actions/web_search.py:13-36`).
- **Limits & Failure Modes [verified]:**
  - **No full-page fetch in `web_search`:** DDG results return only `title`, `snippet` (`body`), and `url` (`href`/`url`) (`actions/web_search.py:135-158`).
  - **No structured citations/freshness metadata:** Output is formatted plain text (`_format_ddg`, `_format_news`, lines 168-197) without `fetched_at`, `content_hash`, or `published_at`.
  - **Gemini grounding dependency:** Default `search` mode hits Gemini grounding first, which fails when offline (`ConnectError` / `getaddrinfo failed`) or quota-limited (`429`).
  - **No SSRF guard, no domain rate limiter, no prompt-injection delimiter** on returned snippets.

---

## 2. Plugin/Tool Discovery, Registration & Result Return

- **Discovery (`main.py:627-652`) [verified]:**
  - `JarvisLive.__init__` calls `discover_actions(actions_dir="actions")` (`core/action_loader.py:167-231`) and `discover_plugins(plugins_dir="plugins", core_tool_names=...)` (`core/plugin_loader.py:231-295`).
  - Plugins expose `PLUGIN = {"name", "description", "parameters", ...}` and `def run(parameters: dict, player=None, session_memory=None) -> str` (`plugins/_template.py:8-35`, `core/plugin_loader.py:165-203`).
- **LLM Exposure (`main.py:767-772`) [verified]:**
  - `_build_full_system_prompt()` combines `TOOL_DECLARATIONS` + `_action_registry.get_tool_declarations()` + `_plugin_registry.get_tool_declarations()`.
- **Tool Result Return [verified]:**
  - **Unified/REST mode (`main.py:1310-1343`):** `_execute_tool_sync()` returns a `str`, which is passed as text into a follow-up `llm_client.call_unified()` prompt.
  - **Gemini Live mode (`main.py:2229-2284`):** Runs in `loop.run_in_executor(None, ...)` and returns `types.FunctionResponse(id=fc.id, name=name, response={"result": result}, **_extra)`.

---

## 3. Single-Step vs. Multi-Step LLM Tool Loop

- **Unified/REST mode (`_handle_unified_text_command`, `main.py:1237-1344`) [verified]:**
  - **Single tool-calling round per turn.** `llm_client.call_unified(..., tools=tools_decl)` is called **once** (lines 1239-1245). If `tool_calls` are returned, `for tc in tool_calls:` runs each tool, and then `followup = llm_client.call_unified(...)` is called **without `tools=tools_decl`** (lines 1328-1342).
  - **Impact:** In Unified/REST mode today, the LLM **cannot** sequentially execute `web_search -> web_fetch -> web_fetch -> answer` across turns unless either (a) `_handle_unified_text_command` is upgraded to a bounded multi-turn tool loop, or (b) a `research()` controller executes multi-step `search -> fetch` internally, or both **[inferred]**.
- **Gemini Live mode (`main.py:2229-2284`) [verified]:**
  - Returns `types.FunctionResponse` to the live `session`, allowing Gemini Live to issue follow-up tool calls across turns **[verified]**.

---

## 4. Threads, Async & Non-Blocking I/O

- `ui.root.mainloop()` runs on the **main thread** (`main.py:3685-3696`) **[verified]**.
- `JarvisLive.run()` runs inside `asyncio.run(ultron.run())` on a **daemon `runner()` thread** (`main.py:3687-3695`) **[verified]**.
- Synchronous tools (`actions/` and `plugins/`) are offloaded to a thread pool via `await loop.run_in_executor(None, ...)` (`main.py:1310-1313, 1321-1324, 2235, 2247-2250`) **[verified]**.
- Therefore, synchronous `requests` / `pdfplumber` / `ddgs` calls inside a plugin will not block the `asyncio` event loop, wake word, TTS, or HUD as long as they stay bounded by timeouts and run through the standard tool executor **[inferred]**.

---

## 5. Existing Use of `requests`, `bs4`, `playwright`, `pdfplumber`, `ddgs`, and Browsers

| Library / Browser | Verified Usage & Profile/Sandboxing |
|---|---|
| `ddgs 9.16.1` | `actions/web_search.py:118-165` (`DDGS().text()` / `DDGS().news()`); `requirements.txt:115` (`ddgs>=9,<10`) **[verified]** |
| `requests 2.34.2` + `beautifulsoup4 4.15.0` | `actions/web_autopilot.py:19-62` (`requests.get` + `BeautifulSoup(html, "html.parser")` stripping `script`, `style`, `nav`, `footer`, `header`, `noscript`, `aside`, `svg`); `actions/bounty_hunter.py:19-25` **[verified]** |
| `pdfplumber 0.11.10` + `PyPDF2 3.0.1` | `actions/file_processor.py:186-232` (local PDF text & table extraction) **[verified]** |
| `playwright 1.65.1` | `actions/browser_control.py:15-16, 447, 516-628` — launches **headed** (`"headless": False` at lines 539, 563, 577) using `launch_persistent_context` on the user's **real Chrome, Brave, or Firefox profile** (`browser_control.py:70-150, 548-619`) **[verified]** |
| `core/installer.py` | Auto-installs `playwright` + Chromium (`playwright install chromium`) if missing (`core/installer.py:125-135`) **[verified]** |

- **Security Gap in Existing Browser Code:** `browser_control.py` intentionally attaches to the user's real Chrome/Brave/Firefox profiles (`headless=False`) for interactive tasks **[verified]**. `webaccess/` must **not** reuse those real profiles for automated fetching; its JS fallback must use an isolated, headless, throwaway Playwright context with no cookies/logins **[inferred]**.

---

## 6. How the HUD & UI Show Status and Sources Today

- **PyQt6 HUD (`ui.py:6575-6601`):**
  - `set_state(state)` emits `_state_sig` (`ui.py:6575-6576`) **[verified]**.
  - `set_active_task(task_name, label, details)` / `clear_active_task(success)` drive procedural task animations (`ui.py:491-501, 6578-6589`) **[verified]**.
  - `show_content(title, text)` displays up to 4000 chars (`title[:48], text[:4000]`) in the panel below the HUD (`ui.py:6599-6601`); `main.py:2238-2243` mirrors `web_search` / `web_autopilot` results into `show_content()` **[verified]**.
  - `write_log(text)` emits `_log_sig` (`ui.py:6592-6593`) **[verified]**.
- **Fallback Desktop/Console UIs (`core/tkinter_ui.py`, `core/console_ui.py`):** Both implement the same `set_state`, `set_active_task`, `clear_active_task`, `write_log`, and `show_content` methods **[verified]**.
- **FastAPI Dashboard (`dashboard/server.py:1134`):** Broadcasts `log` and `sys` events over `WS /ws` (`main.py:1220-1227, 1311-1317`) **[verified]**.

---

**Phase 1 Status:** Complete. No existing project files were modified or deleted. Awaiting your approval to proceed to **Phase 2 (`reports/webaccess-02-design.md`)**.
