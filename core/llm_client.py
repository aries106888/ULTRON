"""
Local LLM client for MARK XL.

Supports two backends — selected via  "llm_provider"  in config/api_keys.json:

  "llm_provider": "ollama"   (default)
        Uses Ollama's native /api/chat endpoint.
        Download: https://ollama.com
        Default port: 11434

  "llm_provider": "openai"
        Uses any OpenAI-compatible server: LM Studio, Jan, LocalAI,
        llama.cpp server, vLLM, etc.
        LM Studio download: https://lmstudio.ai   (default port: 1234)
        Set  "llm_url": "http://localhost:1234"  in config.
        Note: tool-calling support depends on the model; use a model that
        supports function/tool calls (e.g. Qwen2.5, Llama-3.1, Mistral).
"""
import json
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Generator

import requests

# Matches a sentence boundary: [.!?] followed by whitespace, or a blank line.
# Avoids splitting on decimals (3.5) because those have no space after the dot.
_SENT_END = re.compile(r'(?<=[.!?])\s+|(?<=\n)\s*\n')

def get_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


BASE_DIR    = get_base_dir()
CONFIG_PATH = BASE_DIR / "config" / "api_keys.json"

_DEFAULTS = {
    "llm_url":      "http://localhost:11434",
    "llm_model":    "llama3.2",
    "llm_provider": "ollama",   # "ollama" | "openai"
}


def get_llm_provider() -> str:
    """Returns 'ollama' or 'openai' (covers LM Studio, LocalAI, Jan, etc.)."""
    raw = _load_config().get("llm_provider", "ollama").strip().lower()
    return "openai" if raw in ("openai", "lmstudio", "localai", "jan", "llamacpp") else "ollama"


def _load_config() -> dict:
    try:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def ensure_ollama_running(timeout: int = 15) -> bool:
    """
    For Ollama: ping /api/tags; auto-launch 'ollama serve' if not running.
    For OpenAI-compatible providers: just ping /v1/models (server must be started manually).
    Returns True if the LLM server is reachable.
    """
    url, _   = get_llm_settings()
    provider = get_llm_provider()

    if provider == "openai":
        # OpenAI-compatible servers (LM Studio, LocalAI, etc.) must be started
        # by the user — we just check if they're reachable.
        health = f"{url}/v1/models"
        try:
            ok = requests.get(health, timeout=5).status_code == 200
            if ok:
                print(f"[LLM] OpenAI-compatible server reachable at {url}")
            else:
                print(f"[LLM] Server at {url} returned non-200.  Is it running?")
            return ok
        except Exception as e:
            print(
                f"[LLM] Cannot reach OpenAI-compatible server at {url}.\n"
                "      Make sure LM Studio / LocalAI / Jan is running and the server is started."
            )
            return False

    # ── Ollama ──────────────────────────────────────────────────────────────
    health = f"{url}/api/tags"

    def _is_up() -> bool:
        try:
            return requests.get(health, timeout=3).status_code == 200
        except Exception:
            return False

    if _is_up():
        return True

    print("[LLM] Ollama not running — launching 'ollama serve'…")
    try:
        kwargs: dict = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
        if sys.platform == "win32":
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        subprocess.Popen(["ollama", "serve"], **kwargs)
    except FileNotFoundError:
        print("[LLM] 'ollama' command not found. Install Ollama from https://ollama.com")
        return False
    except Exception as e:
        print(f"[LLM] Could not launch Ollama: {e}")
        return False

    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(1.0)
        if _is_up():
            print("[LLM] Ollama started successfully.")
            return True

    print("[LLM] Ollama did not respond within the timeout.")
    return False


def warmup_model(system_prompt: str | None = None) -> bool:
    """
    Pre-load the model AND prime Ollama's KV prefix cache.

    Why the system_prompt matters
    ─────────────────────────────
    Ollama caches the KV attention state of the prompt prefix across requests.
    If warmup includes the same system prompt that real requests will use, Ollama
    evaluates those tokens ONCE at startup.  Every subsequent request only needs
    to evaluate the small delta (user message ± time context) instead of the full
    300-500 token system prompt → drops first-token latency from ~17 s to <1 s.

    Pass the *static* part of the system prompt (the JARVIS protocol text, without
    timestamps or per-minute context) so the prefix stays valid across calls.
    """
    url, model = get_llm_settings()
    provider   = get_llm_provider()
    print(f"[LLM] Warming up '{model}' ({provider})…")

    messages: list[dict] = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    messages.append({"role": "user", "content": "hi"})

    if provider == "openai":
        # OpenAI-compatible: just fire a minimal request to ensure the model is loaded.
        # No keep_alive or KV-cache priming available — server manages this internally.
        payload = {
            "model":      model,
            "messages":   messages,
            "stream":     False,
            "max_tokens": 1,
        }
        try:
            resp = requests.post(f"{url}/v1/chat/completions", json=payload, timeout=180)
            resp.raise_for_status()
            print(f"[LLM] '{model}' ready (OpenAI-compatible server).")
            return True
        except Exception as e:
            print(f"[LLM] Warmup failed (non-fatal): {e}")
            return False

    # ── Ollama ──────────────────────────────────────────────────────────────
    payload = {
        "model":      model,
        "messages":   messages,
        "stream":     False,
        "keep_alive": -1,
        # num_gpu:99 → push ALL transformer layers to GPU (Ollama caps at available)
        # This is safe even without a GPU — Ollama silently ignores if n_gpu_layers=0
        "options":    {"num_predict": 1, "num_gpu": 99},
    }
    try:
        resp = requests.post(f"{url}/api/chat", json=payload, timeout=180)
        resp.raise_for_status()
        print(f"[LLM] '{model}' loaded and KV cache primed.")
        return True
    except Exception as e:
        print(f"[LLM] Warmup failed (non-fatal): {e}")
        return False


def check_model_available(log: Callable | None = None) -> bool:
    """
    Returns True if the configured model is already pulled in Ollama.
    Logs an actionable warning (to console + optional UI callback) if not.
    Always returns True for non-Ollama providers (cannot inspect their model list).
    """
    if get_llm_provider() != "ollama":
        return True

    url, model = get_llm_settings()
    try:
        resp = requests.get(f"{url}/api/tags", timeout=5)
        resp.raise_for_status()
        pulled = [m.get("name", "") for m in resp.json().get("models", [])]
        model_base = model.split(":")[0]
        found = any(
            m == model or m == model_base or m.startswith(model_base + ":")
            for m in pulled
        )
        if not found:
            available = ", ".join(pulled) if pulled else "none"
            warn = (
                f"WRN: Model '{model}' is not pulled in Ollama.\n"
                f"     Available: {available}\n"
                f"     Fix: ollama pull {model}"
            )
            print(warn)
            if log:
                log(f"WRN: '{model}' not found — run: ollama pull {model}")
        return found
    except Exception:
        return True   # Ollama might still be starting up; non-blocking


def get_llm_settings() -> tuple[str, str]:
    """Returns (base_url, model_name)."""
    cfg   = _load_config()
    url   = cfg.get("llm_url",   _DEFAULTS["llm_url"]).rstrip("/")
    model = cfg.get("llm_model", _DEFAULTS["llm_model"])
    return url, model


def call_llm(
    messages: list,
    tools:    list | None = None,
    timeout:  int = 120,
) -> dict:
    """
    Non-streaming chat request.  Routes to Ollama or OpenAI-compatible backend.

    Returns:
        {"content": str, "tool_calls": list}
    """
    url, model = get_llm_settings()
    provider   = get_llm_provider()

    if provider == "openai":
        endpoint = f"{url}/v1/chat/completions"
        payload: dict = {
            "model":      model,
            "messages":   messages,
            "stream":     False,
            "max_tokens": 150,
        }
        if tools:
            payload["tools"]       = tools
            payload["tool_choice"] = "auto"
        try:
            resp = requests.post(endpoint, json=payload, timeout=timeout)
            resp.raise_for_status()
            choice = resp.json().get("choices", [{}])[0]
            msg    = choice.get("message", {})
            # OpenAI tool_calls format → normalise to Ollama-style
            raw_tc  = msg.get("tool_calls") or []
            tc_list = [
                {
                    "id":       t.get("id", ""),
                    "function": {
                        "name":      t["function"]["name"],
                        "arguments": (
                            json.loads(t["function"]["arguments"])
                            if isinstance(t["function"].get("arguments"), str)
                            else t["function"].get("arguments", {})
                        ),
                    },
                }
                for t in raw_tc
            ]
            return {
                "content":    (msg.get("content") or "").strip(),
                "tool_calls": tc_list,
            }
        except Exception as e:
            raise RuntimeError(f"OpenAI-compatible LLM call failed: {e}")

    # ── Ollama ──────────────────────────────────────────────────────────────
    endpoint = f"{url}/api/chat"
    payload = {
        "model":      model,
        "messages":   messages,
        "stream":     False,
        "keep_alive": -1,
        "options":    {"num_predict": 150, "num_gpu": 99},
    }
    if tools:
        payload["tools"] = tools

    try:
        resp = requests.post(endpoint, json=payload, timeout=timeout)
        resp.raise_for_status()
        data = resp.json()
        msg  = data.get("message", {})
        return {
            "content":    (msg.get("content") or "").strip(),
            "tool_calls": msg.get("tool_calls") or [],
        }
    except requests.exceptions.ConnectionError as e:
        print(f"[LLM] ConnectionError — trying to restart Ollama… ({e})")
        if ensure_ollama_running():
            try:
                resp = requests.post(endpoint, json=payload, timeout=timeout)
                resp.raise_for_status()
                data = resp.json()
                msg  = data.get("message", {})
                return {
                    "content":    (msg.get("content") or "").strip(),
                    "tool_calls": msg.get("tool_calls") or [],
                }
            except Exception:
                pass
        raise RuntimeError(
            f"Cannot connect to Ollama at {url}. "
            "Make sure Ollama is installed and run: ollama serve"
        )
    except requests.exceptions.Timeout:
        raise RuntimeError("Ollama request timed out after 120 s.")
    except requests.exceptions.HTTPError as e:
        print(f"[LLM] HTTPError: {e.response.status_code} — {e.response.text[:200]}")
        raise RuntimeError(f"Ollama HTTP error: {e.response.status_code}")
    except Exception as e:
        print(f"[LLM] Unexpected error: {type(e).__name__}: {e}")
        raise RuntimeError(f"LLM call failed: {e}")


def call_llm_text(
    prompt:  str,
    system:  str | None = None,
    model:   str | None = None,
    timeout: int = 120,
) -> str:
    """
    Simple text-only generation (no tools).
    Used by planner, executor, error_handler, code_helper, dev_agent.
    """
    url, default_model = get_llm_settings()
    endpoint = f"{url}/api/chat"
    m        = model or default_model

    messages: list[dict] = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})

    payload = {"model": m, "messages": messages, "stream": False, "keep_alive": -1, "options": {"num_predict": 600}}

    try:
        resp = requests.post(endpoint, json=payload, timeout=timeout)
        resp.raise_for_status()
        return (resp.json().get("message", {}).get("content") or "").strip()
    except requests.exceptions.ConnectionError:
        if ensure_ollama_running():
            try:
                resp = requests.post(endpoint, json=payload, timeout=timeout)
                resp.raise_for_status()
                return (resp.json().get("message", {}).get("content") or "").strip()
            except Exception:
                pass
        raise RuntimeError(
            f"Cannot connect to Ollama at {url}. "
            "Make sure Ollama is installed and run: ollama serve"
        )
    except Exception as e:
        raise RuntimeError(f"LLM text call failed: {e}")


def _stream_openai(
    messages: list,
    tools:    list | None,
    timeout:  int,
) -> Generator[dict, None, None]:
    """
    Streaming backend for OpenAI-compatible servers (LM Studio, LocalAI, Jan…).

    Parses Server-Sent Events (SSE) and accumulates streaming tool-call fragments
    so the output format is identical to the Ollama backend.
    """
    url, model = get_llm_settings()
    endpoint   = f"{url}/v1/chat/completions"

    payload: dict = {
        "model":      model,
        "messages":   messages,
        "stream":     True,
        "max_tokens": 150,
    }
    if tools:
        payload["tools"]       = tools
        payload["tool_choice"] = "auto"

    try:
        with requests.post(endpoint, json=payload, timeout=timeout, stream=True) as resp:
            resp.raise_for_status()
            full_content = ""
            buf          = ""
            # tool_call fragments: index → {"id", "function": {"name", "arguments"}}
            tc_fragments: dict[int, dict] = {}

            for raw in resp.iter_lines():
                if not raw:
                    continue
                # SSE lines look like: b"data: {...}" or b"data: [DONE]"
                line = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else raw
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    chunk = json.loads(data)
                except json.JSONDecodeError:
                    continue

                choice = chunk.get("choices", [{}])[0]
                delta  = choice.get("delta", {})
                text   = delta.get("content") or ""

                full_content += text
                buf          += text

                # Accumulate sentence boundaries for streaming TTS
                while True:
                    m = _SENT_END.search(buf)
                    if not m:
                        break
                    sentence = buf[: m.start() + 1].strip()
                    buf      = buf[m.end():]
                    if sentence:
                        yield {"type": "sentence", "text": sentence}

                # Accumulate streaming tool-call fragments
                for tc in (delta.get("tool_calls") or []):
                    idx = tc.get("index", 0)
                    if idx not in tc_fragments:
                        tc_fragments[idx] = {"id": "", "function": {"name": "", "arguments": ""}}
                    frag = tc_fragments[idx]
                    frag["id"] = frag["id"] or tc.get("id", "")
                    fn = tc.get("function", {})
                    frag["function"]["name"]      += fn.get("name") or ""
                    frag["function"]["arguments"] += fn.get("arguments") or ""

                finish = choice.get("finish_reason")
                if finish in ("stop", "tool_calls", "length"):
                    break

            # Flush any trailing content
            if buf.strip():
                yield {"type": "sentence", "text": buf.strip()}

            # Parse accumulated tool-call argument strings → dicts
            tool_calls: list = []
            for idx in sorted(tc_fragments):
                frag = tc_fragments[idx]
                args = frag["function"]["arguments"]
                try:
                    args = json.loads(args)
                except Exception:
                    pass   # leave as raw string; _execute_tool handles it
                tool_calls.append({
                    "id":       frag["id"],
                    "function": {"name": frag["function"]["name"], "arguments": args},
                })

            yield {
                "type":       "done",
                "content":    full_content.strip(),
                "tool_calls": tool_calls,
            }

    except requests.exceptions.ConnectionError:
        raise RuntimeError(
            f"Cannot reach OpenAI-compatible server at {url}.\n"
            "Make sure LM Studio / LocalAI / Jan is running and the server is started."
        )
    except requests.exceptions.Timeout:
        raise RuntimeError("OpenAI-compatible stream timed out.")
    except requests.exceptions.HTTPError as e:
        raise RuntimeError(f"OpenAI-compatible HTTP error: {e.response.status_code}")
    except Exception as e:
        raise RuntimeError(f"OpenAI-compatible stream failed: {e}")


def call_llm_stream(
    messages: list,
    tools:    list | None = None,
    timeout:  int = 120,
) -> Generator[dict, None, None]:
    """
    Streaming chat request.  Routes to Ollama or OpenAI-compatible backend.

    Yields:
        {"type": "sentence", "text": str}   — each complete sentence as it arrives
        {"type": "done", "content": str, "tool_calls": list}  — when stream ends

    Sentences are split on [.!?] + whitespace so TTS can start immediately.
    Tool calls always appear in the final "done" event.
    """
    provider = get_llm_provider()
    if provider == "openai":
        yield from _stream_openai(messages, tools, timeout)
        return

    url, model = get_llm_settings()
    endpoint   = f"{url}/api/chat"

    payload: dict = {
        "model":      model,
        "messages":   messages,
        "stream":     True,
        "keep_alive": -1,
        # 150 tokens ≈ 100 words ≈ 3-4 sentences — enough for any voice reply.
        # num_gpu:99 pushes all layers to GPU; num_thread removed (Ollama auto-tunes).
        "options":    {"num_predict": 150, "num_gpu": 99},
    }
    if tools:
        payload["tools"] = tools

    def _do_stream() -> Generator[dict, None, None]:
        with requests.post(endpoint, json=payload, timeout=timeout, stream=True) as resp:
            resp.raise_for_status()
            full_content = ""
            tool_calls:  list = []
            buf          = ""

            for raw in resp.iter_lines():
                if not raw:
                    continue
                try:
                    chunk = json.loads(raw)
                except json.JSONDecodeError:
                    continue

                msg   = chunk.get("message", {})
                delta = msg.get("content") or ""

                full_content += delta
                buf          += delta

                # Yield complete sentences as they accumulate
                while True:
                    m = _SENT_END.search(buf)
                    if not m:
                        break
                    sentence = buf[: m.start() + 1].strip()
                    buf      = buf[m.end() :]
                    if sentence:
                        yield {"type": "sentence", "text": sentence}

                tc = msg.get("tool_calls")
                if tc:
                    tool_calls.extend(tc)

                if chunk.get("done"):
                    if buf.strip():
                        yield {"type": "sentence", "text": buf.strip()}

                    yield {
                        "type":       "done",
                        "content":    full_content.strip(),
                        "tool_calls": tool_calls,
                    }
                    return

    try:
        yield from _do_stream()
    except requests.exceptions.ConnectionError as e:
        print(f"[LLM] Stream ConnectionError — trying to restart Ollama… ({e})")
        if ensure_ollama_running():
            yield from _do_stream()
            return
        raise RuntimeError(
            f"Cannot connect to Ollama at {url}. "
            "Make sure Ollama is installed and run: ollama serve"
        )
    except requests.exceptions.Timeout:
        raise RuntimeError("Ollama stream timed out.")
    except requests.exceptions.HTTPError as e:
        raise RuntimeError(f"Ollama HTTP error: {e.response.status_code}")
    except Exception as e:
        print(f"[LLM] Stream error: {type(e).__name__}: {e}")
        raise RuntimeError(f"LLM stream failed: {e}")


# ── Unified Multi-Provider Dispatcher ───────────────────────────────────────

def _format_tools_for_openai(raw_tools: list) -> list:
    """Transform ActionRegistry declarations into OpenAI/Ollama function format."""
    def _lower_types(schema):
        if not isinstance(schema, dict):
            return schema
        s = dict(schema)
        if "type" in s and isinstance(s["type"], str):
            s["type"] = s["type"].lower()
        if "properties" in s and isinstance(s["properties"], dict):
            s["properties"] = {k: _lower_types(v) for k, v in s["properties"].items()}
        if "items" in s and isinstance(s["items"], dict):
            s["items"] = _lower_types(s["items"])
        return s

    formatted = []
    for t in raw_tools:
        if isinstance(t, dict):
            if "function" in t:
                f = dict(t["function"])
                if "parameters" in f:
                    f["parameters"] = _lower_types(f["parameters"])
                formatted.append({"type": "function", "function": f})
            else:
                params = t.get("parameters", {"type": "object", "properties": {}})
                formatted.append({
                    "type": "function",
                    "function": {
                        "name": t.get("name", ""),
                        "description": t.get("description", ""),
                        "parameters": _lower_types(params),
                    }
                })
    return formatted


def call_unified(
    prompt_or_messages,
    system: str | None = None,
    tools: list | None = None,
    provider: str | None = None,
    model: str | None = None,
    timeout: int = 60,
) -> dict:
    """
    Unified multi-provider client for Ultron.
    Supports:
      - 'gemini': Google GenAI API
      - 'ollama': Local or remote Ollama server
      - 'gpt': OpenAI API
      - 'nvidia_nim': NVIDIA NIM API
      - 'opencode_zen': OpenCode Zen API
      - 'claude': Anthropic API
      - 'deepseek': DeepSeek API
      - 'groq': Groq Cloud API
      - 'openrouter': OpenRouter / Custom OpenAI-compatible API

    Returns:
      {"content": str, "tool_calls": list}
    """
    from memory import config_manager

    p = (provider or config_manager.get_ai_provider() or "gemini").lower()
    m = model or config_manager.get_ai_model()
    key = config_manager.get_provider_key(p)
    base_url = config_manager.get_provider_url(p)

    # Standardize messages
    if isinstance(prompt_or_messages, str):
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt_or_messages})
    else:
        messages = list(prompt_or_messages)
        if system and not any(msg.get("role") == "system" for msg in messages):
            messages.insert(0, {"role": "system", "content": system})

    # 1. Gemini (Free-Tier Quota-Resilient Multi-Model Cascade + Live Fallback)
    if p == "gemini":
        gemini_key = key or config_manager.get_gemini_key() or ""
        if not gemini_key:
            raise ValueError("No Gemini API key configured.")

        # Cooldown persistence file (gitignored under memory/)
        cooldown_file = BASE_DIR / "memory" / "model_cooldowns.json"
        if not hasattr(call_unified, "_gemini_model_cooldowns"):
            loaded_cd: dict[str, float] = {}
            try:
                if cooldown_file.exists():
                    raw_cd = json.loads(cooldown_file.read_text(encoding="utf-8"))
                    now_wall = time.time()
                    loaded_cd = {k: float(v) for k, v in raw_cd.items() if float(v) > now_wall}
            except Exception:
                loaded_cd = {}
            call_unified._gemini_model_cooldowns = loaded_cd
        cooldowns: dict[str, float] = call_unified._gemini_model_cooldowns

        def _persist_cooldowns() -> None:
            try:
                cooldown_file.parent.mkdir(parents=True, exist_ok=True)
                now_w = time.time()
                live_cd = {k: v for k, v in cooldowns.items() if v > now_w}
                cooldown_file.write_text(json.dumps(live_cd, indent=2), encoding="utf-8")
            except Exception:
                pass

        # Build contents + system instruction supporting conversation lists
        sys_parts: list[str] = []
        contents: list[dict] = []
        for msg in messages:
            role = (msg.get("role") or "user").lower()
            content_val = (msg.get("content") or "").strip()
            if not content_val:
                continue
            if role == "system":
                sys_parts.append(content_val)
            else:
                g_role = "model" if role in ("assistant", "model") else "user"
                contents.append({"role": g_role, "parts": [{"text": content_val}]})
        if not contents:
            contents = [{"role": "user", "parts": [{"text": str(prompt_or_messages)}]}]

        base_payload: dict = {"contents": contents}
        if sys_parts:
            base_payload["systemInstruction"] = {"parts": [{"text": "\n\n".join(sys_parts)}]}

        # Format tools into Gemini functionDeclarations if provided
        gemini_tools_payload = None
        if tools:
            def _to_gemini_schema(schema):
                if not isinstance(schema, dict):
                    return {"type": "STRING"}
                allowed = {"type", "description", "properties", "required", "items", "enum"}
                out = {}
                for k, v in schema.items():
                    if k not in allowed:
                        continue
                    if k == "type" and isinstance(v, str):
                        out["type"] = v.upper()
                    elif k == "properties" and isinstance(v, dict):
                        out["properties"] = {pk: _to_gemini_schema(pv) for pk, pv in v.items()}
                    elif k == "items" and isinstance(v, dict):
                        out["items"] = _to_gemini_schema(v)
                    else:
                        out[k] = v
                return out

            fn_decls = []
            for t in tools:
                if not isinstance(t, dict):
                    continue
                fn = t.get("function", t)
                name = (fn.get("name") or "").strip()
                if not name:
                    continue
                decl = {
                    "name": name,
                    "description": (fn.get("description") or name)[:512],
                }
                params = fn.get("parameters")
                if isinstance(params, dict) and params.get("properties"):
                    decl["parameters"] = _to_gemini_schema(params)
                else:
                    decl["parameters"] = {"type": "OBJECT", "properties": {}}
                fn_decls.append(decl)
            if fn_decls:
                gemini_tools_payload = [{"functionDeclarations": fn_decls}]

        # High-quota free model cascade:
        #   1) User/config primary (skipping deprecated 2.5 if already known 404 or cooling)
        #   2) Fast Flash-Lite tiers (separate quota pools, low latency)
        #   3) Open Gemma 4 tiers (14,400 RPD free quota tier)
        #   4) Flash / Preview / Latest tiers (additional independent daily quotas)
        primary_model = (m or "gemini-3.5-flash-lite").strip()
        static_ladder = [
            primary_model,
            "gemini-3.5-flash-lite",
            "gemini-flash-lite-latest",
            "gemini-3.1-flash-lite",
            "gemini-3.1-flash-lite-preview",
            "gemma-4-26b-a4b-it",
            "gemma-4-31b-it",
            "gemini-3.5-flash",
            "gemini-3.7-flash",
            "gemini-3.8-flash",
            "gemini-3.6-flash",
            "gemini-3-flash-preview",
            "gemini-flash-latest",
            "gemini-omni-1.2-flash",
            "gemini-omni-1.1-flash",
        ]

        # Dynamic /v1beta/models discovery (cached 1h) so newly added free models are auto-included
        now = time.time()
        if not hasattr(call_unified, "_discovered_models_cache"):
            call_unified._discovered_models_cache = (0.0, [])
        disc_ts, disc_models = call_unified._discovered_models_cache
        if now - disc_ts > 3600:
            try:
                lr = requests.get(
                    "https://generativelanguage.googleapis.com/v1beta/models",
                    headers={"x-goog-api-key": gemini_key},
                    params={"pageSize": 200},
                    timeout=8,
                )
                if lr.status_code == 200:
                    fresh = []
                    for item in lr.json().get("models", []):
                        mname = item.get("name", "").removeprefix("models/")
                        methods = item.get("supportedGenerationMethods", [])
                        ml = mname.lower()
                        if (
                            "generateContent" in methods
                            and ("flash" in ml or "gemma" in ml)
                            and not any(bad in ml for bad in ("live", "tts", "image", "transcribe", "embedding", "robotics", "computer-use", "2.5"))
                        ):
                            fresh.append(mname)
                    disc_models = fresh
                    call_unified._discovered_models_cache = (now, disc_models)
            except Exception:
                pass

        fallback_models = []
        for candidate in static_ladder + list(disc_models):
            cand = candidate.strip()
            if cand and cand not in fallback_models and "live" not in cand.lower():
                fallback_models.append(cand)

        models_to_try = [mod for mod in fallback_models if cooldowns.get(mod, 0) <= now]
        if not models_to_try:
            # All cooled — pick earliest-expiring non-404 candidates
            models_to_try = sorted(fallback_models, key=lambda x: cooldowns.get(x, 0))[:6]

        def _parse_retry_delay(err_txt: str) -> float:
            # Parse Google RetryInfo ("retryDelay": "55363s") or "Please retry in ...s"
            try:
                data = json.loads(err_txt)
                for det in data.get("error", {}).get("details", []):
                    rd = det.get("retryDelay", "")
                    if isinstance(rd, str) and rd.endswith("s"):
                        return float(rd[:-1])
            except Exception:
                pass
            m_sec = re.search(r"retryDelay[\"'\s:]+(\d+)s", err_txt)
            if m_sec:
                return float(m_sec.group(1))
            return 0.0

        req_headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": gemini_key,
        }

        last_err = None
        for mod in models_to_try:
            mod_payload = dict(base_payload)
            if gemini_tools_payload:
                mod_payload["tools"] = gemini_tools_payload

            ml = mod.lower()
            if ml.startswith("gemini-3") or ml.startswith("gemma-4"):
                mod_payload["generationConfig"] = {
                    "thinkingConfig": {"thinkingLevel": "MINIMAL"}
                }

            api_url = f"https://generativelanguage.googleapis.com/v1beta/models/{mod}:generateContent"
            try:
                resp = requests.post(api_url, headers=req_headers, json=mod_payload, timeout=min(timeout, 20))

                # Retry once without thinkingConfig/tools if a specific model rejects them with 400
                if resp.status_code == 400:
                    cleaned = dict(base_payload)
                    resp = requests.post(api_url, headers=req_headers, json=cleaned, timeout=min(timeout, 20))

                if resp.status_code == 200:
                    cand = resp.json().get("candidates", [{}])[0]
                    parts = cand.get("content", {}).get("parts", [])
                    non_thought_texts = [
                        p.get("text", "")
                        for p in parts
                        if p.get("text") and not p.get("thought")
                    ]
                    if not non_thought_texts:
                        non_thought_texts = [p.get("text", "") for p in parts if p.get("text")]
                    text_out = "".join(non_thought_texts).strip()

                    tc_list = []
                    for idx, p in enumerate(parts):
                        fc = p.get("functionCall")
                        if isinstance(fc, dict) and fc.get("name"):
                            tc_list.append({
                                "id": fc.get("id") or f"call_{idx}",
                                "function": {
                                    "name": fc["name"],
                                    "arguments": fc.get("args") or {},
                                },
                            })

                    if mod != primary_model:
                        print(f"[LLM] Gemini free cascade switched to '{mod}' (primary '{primary_model}' skipped/busy)")
                    return {"content": text_out, "tool_calls": tc_list}

                last_err = resp.text
                status = resp.status_code
                err_lower = (last_err or "").lower()
                if status in (404, 403) or "not_found" in err_lower or "no longer available" in err_lower:
                    cooldowns[mod] = now + 21600  # 6 hours for removed/unavailable models
                    _persist_cooldowns()
                    print(f"[LLM] Gemini '{mod}' unavailable ({status}) — parked 6h, trying next free model...")
                elif status == 429 or "resource_exhausted" in err_lower or "quota" in err_lower:
                    rd = _parse_retry_delay(last_err)
                    is_daily = "perday" in err_lower or "free_tier_requests" in err_lower or rd > 300
                    cd = min(max(rd, 3600.0), 43200.0) if is_daily else max(rd, 90.0)
                    cooldowns[mod] = now + cd
                    _persist_cooldowns()
                    print(f"[LLM] Gemini '{mod}' hit 429 quota limit — parked {int(cd // 60)}m, failing over to next free model...")
                elif status in (503, 504) or "unavailable" in err_lower or "deadline" in err_lower:
                    cooldowns[mod] = now + 180
                    _persist_cooldowns()
                    print(f"[LLM] Gemini '{mod}' overloaded ({status}) — cooling 3m, failing over...")
            except Exception as e:
                last_err = f"{type(e).__name__}: {str(e)[:120]}"
                err_lower = last_err.lower()
                if any(k in err_lower for k in ("timeout", "timed out", "not_found", "unavailable", "503", "429")):
                    cooldowns[mod] = now + 180
                    _persist_cooldowns()
                continue

        # Cross-pool fallback A: Gemini Live throwaway session (separate quota pool)
        if not tools:
            try:
                from core import gemini as _gem_mod
                live_res = _gem_mod._live_call("\n\n".join(p["parts"][0]["text"] for p in contents if "parts" in p), None, 15000, gemini_key)
                if live_res and getattr(live_res, "text", "").strip():
                    print("[LLM] REST Gemini quota exhausted — answered via Gemini Live separate quota pool.")
                    return {"content": live_res.text.strip(), "tool_calls": []}
            except Exception:
                pass

        # Cross-provider fallback B: Local Ollama or another free configured provider (Groq/OpenRouter/NIM/DeepSeek)
        for alt_p in ("ollama", "groq", "openrouter", "nvidia_nim", "deepseek"):
            try:
                if alt_p == "ollama":
                    oll_url = config_manager.get_provider_url("ollama") or "http://localhost:11434"
                    if requests.get(f"{oll_url.rstrip('/')}/api/tags", timeout=1.0).status_code != 200:
                        continue
                    alt_model = _load_config().get("llm_model") or "llama3.2"
                    print(f"[LLM] All Gemini REST quotas busy — failing over to local Ollama ({alt_model})...")
                    return call_unified(prompt_or_messages, system=system, tools=tools, provider="ollama", model=alt_model, timeout=timeout)
                alt_key = config_manager.get_provider_key(alt_p)
                if alt_key:
                    print(f"[LLM] Gemini quotas busy — failing over to configured provider '{alt_p}'...")
                    return call_unified(prompt_or_messages, system=system, tools=tools, provider=alt_p, timeout=timeout)
            except Exception:
                continue

        if last_err:
            # Summarize error without dumping raw multi-KB JSON blobs or secrets
            short_err = last_err
            try:
                ej = json.loads(last_err).get("error", {})
                short_err = f"{ej.get('code', '')} {ej.get('status', '')}: {ej.get('message', '')[:160]}".strip()
            except Exception:
                short_err = str(last_err)[:200]
            print(f"[LLM] Gemini call failed across cascade ({len(models_to_try)} models tried): {short_err}")
            raise RuntimeError(f"Gemini free models temporarily busy/quota-limited: {short_err}")

    # 2. Claude (Anthropic)
    if p == "claude":
        try:
            headers = {
                "x-api-key": key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            }
            url = (base_url or "https://api.anthropic.com/v1").rstrip("/") + "/messages"
            sys_msg = next((msg["content"] for msg in messages if msg.get("role") == "system"), "")
            user_msgs = [msg for msg in messages if msg.get("role") != "system"]
            payload = {
                "model": m or "claude-3-7-sonnet-20250219",
                "max_tokens": 2048,
                "messages": user_msgs,
            }
            if sys_msg:
                payload["system"] = sys_msg
            resp = requests.post(url, headers=headers, json=payload, timeout=timeout)
            resp.raise_for_status()
            data = resp.json()
            blocks = data.get("content", [])
            text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
            return {"content": text.strip(), "tool_calls": []}
        except Exception as e:
            print(f"[LLM] Claude call failed: {e}")
            raise

    # 3. Ollama (Native)
    if p == "ollama":
        url = base_url or "http://localhost:11434"
        endpoint = f"{url.rstrip('/')}/api/chat"
        active_prov = (config_manager.get_ai_provider() or "").lower()
        ollama_model = (
            model
            or (_load_config().get("llm_model") if active_prov != "ollama" else None)
            or (m if active_prov == "ollama" else None)
            or "llama3.2"
        )
        # Auto-pick a pulled local model if configured model isn't pulled yet
        try:
            tags_resp = requests.get(f"{url.rstrip('/')}/api/tags", timeout=2)
            if tags_resp.status_code == 200:
                pulled = [it.get("name", "") for it in tags_resp.json().get("models", []) if it.get("name")]
                if pulled and not any(pm == ollama_model or pm.startswith(ollama_model.split(":")[0] + ":") for pm in pulled):
                    ollama_model = pulled[0]
        except Exception:
            pass
        payload = {
            "model": ollama_model,
            "messages": messages,
            "stream": False,
            "keep_alive": -1,
        }
        if tools:
            payload["tools"] = _format_tools_for_openai(tools)
        try:
            resp = requests.post(endpoint, json=payload, timeout=timeout)
            resp.raise_for_status()
            data = resp.json()
            msg = data.get("message", {})
            raw_tc = msg.get("tool_calls") or []
            tc_list = []
            for tc in raw_tc:
                fn = tc.get("function", {})
                args = fn.get("arguments", {})
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except Exception:
                        pass
                tc_list.append({
                    "id": tc.get("id", ""),
                    "function": {
                        "name": fn.get("name", ""),
                        "arguments": args,
                    }
                })
            return {
                "content": (msg.get("content") or "").strip(),
                "tool_calls": tc_list,
            }
        except Exception as e:
            print(f"[LLM] Ollama call failed: {e}")
            raise

    # 4. OpenAI & Compatible Providers (GPT, Nvidia NIM, OpenCode Zen, DeepSeek, Groq, OpenRouter)
    default_urls = {
        "gpt": "https://api.openai.com/v1",
        "nvidia_nim": "https://integrate.api.nvidia.com/v1",
        "opencode_zen": "https://api.opencode.zen/v1",
        "deepseek": "https://api.deepseek.com",
        "groq": "https://api.groq.com/openai/v1",
        "openrouter": "https://openrouter.ai/api/v1",
    }
    target_base = (base_url or default_urls.get(p, "https://api.openai.com/v1")).rstrip("/")
    if target_base.endswith("/chat/completions"):
        endpoint = target_base
    elif target_base.endswith("/v1"):
        endpoint = f"{target_base}/chat/completions"
    else:
        # Check if deepseek or others without /v1
        endpoint = f"{target_base}/v1/chat/completions" if p not in ("deepseek",) else f"{target_base}/chat/completions"

    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    if p == "openrouter":
        headers["HTTP-Referer"] = "https://ultron.ai"
        headers["X-Title"] = "Ultron AI"

    payload = {
        "model": m,
        "messages": messages,
        "temperature": 0.7,
    }
    if tools:
        payload["tools"] = _format_tools_for_openai(tools)
        payload["tool_choice"] = "auto"

    try:
        resp = requests.post(endpoint, headers=headers, json=payload, timeout=timeout)
        resp.raise_for_status()
        res_json = resp.json()
        choice = res_json.get("choices", [{}])[0]
        msg = choice.get("message", {})
        raw_tc = msg.get("tool_calls") or []
        tc_list = []
        for t in raw_tc:
            fn = t.get("function", {})
            args = fn.get("arguments", {})
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except Exception:
                    pass
            tc_list.append({
                "id": t.get("id", ""),
                "function": {
                    "name": fn.get("name", ""),
                    "arguments": args,
                }
            })
        return {
            "content": (msg.get("content") or "").strip(),
            "tool_calls": tc_list,
        }
    except Exception as e:
        print(f"[LLM] {p} call failed at {endpoint}: {e}")
        raise


def call_unified_text(
    prompt: str,
    system: str | None = None,
    provider: str | None = None,
    model: str | None = None,
    timeout: int = 60,
) -> str:
    """Returns just the text completion from the active (or specified) AI provider."""
    res = call_unified(prompt, system=system, provider=provider, model=model, timeout=timeout)
    return res.get("content", "").strip()
