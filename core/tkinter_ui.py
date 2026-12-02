"""
core/tkinter_ui.py — Tkinter Desktop UI for Ultron AI.

A full-featured desktop window that works even when PyQt6 / sip is blocked by
Windows Application Control (WDAC).  Tkinter ships with every CPython install
and loads zero external DLLs.

Drop-in replacement for ConsoleJarvisUI — same public API, fully threadsafe.
"""
from __future__ import annotations

import sys
import threading
import time
import tkinter as tk
from tkinter import font as tkfont
from typing import Callable, Optional


# ── Colour palette (matches Ultron's dark-red theme) ─────────────────────────
BG        = "#07080c"
PANEL     = "#0d0f15"
PANEL2    = "#12151f"
BORDER    = "#251218"
PRI       = "#ff1f43"
ACC       = "#ff5533"
ACC2      = "#ffaa22"
GREEN     = "#00ff88"
RED       = "#ff1f43"
MUTED_C   = "#7a3845"
TEXT      = "#f0f4fc"
TEXT_DIM  = "#6b778d"
TEXT_MED  = "#9aa8c0"

_STATE_COLORS = {
    "ONLINE":       GREEN,
    "LISTENING":    GREEN,
    "THINKING":     ACC2,
    "PROCESSING":   ACC2,
    "SPEAKING":     ACC,
    "SLEEPING":     MUTED_C,
    "INITIALISING": TEXT_DIM,
}


class TkinterJarvisUI:
    """Tkinter desktop window — drop-in for ConsoleJarvisUI / JarvisUI."""

    # ── Callbacks (set by main.py exactly as with the other UIs) ─────────────
    on_text_command:        Optional[Callable[[str], None]] = None
    on_remote_clicked:      Optional[Callable[[], None]]   = None
    on_telegram_update:     Optional[Callable]              = None
    on_interrupt:           Optional[Callable[[], None]]   = None
    on_voice_change:        Optional[Callable[[], None]]   = None
    on_audio_device_change: Optional[Callable[[], None]]   = None
    on_ai_provider_change:  Optional[Callable[[], None]]   = None
    on_push_to_talk:        Optional[Callable]              = None
    ptt_hold:               Optional[Callable]              = None
    get_plugins:            Optional[Callable]              = None
    get_plugin_settings:    Optional[Callable]              = None
    on_wake_toggle:         Optional[Callable[[], None]]   = None
    on_wake_manual:         Optional[Callable[[], None]]   = None
    wake_get_state:         Optional[Callable]              = None

    def __init__(self, face_path: str = "", size=None):
        self._muted          = False
        self._state          = "INITIALISING"
        self._assistant_name = "Ultron"
        self._ready          = False
        self._running        = True

        # Thread that owns Tk must be the same one that calls mainloop().
        # We build the window here but don't start mainloop yet — that happens
        # inside root.mainloop() which main.py calls on the main thread.
        self._tk_ready = threading.Event()
        self._pending_logs: list[tuple[str, str]] = []   # (text, tag) before window ready
        self._pending_lock  = threading.Lock()

        self._build_window()
        self._tk_ready.set()
        self._ready = True

    # ── Window construction ───────────────────────────────────────────────────

    def _build_window(self):
        self.root = _TkRoot(self)
        root = self.root._win

        root.title("⚡ ULTRON — AUTONOMOUS AI SYSTEM")
        root.configure(bg=BG)
        root.geometry("820x620")
        root.minsize(640, 480)
        root.protocol("WM_DELETE_WINDOW", self._on_close)

        try:
            root.iconbitmap(default="")   # suppress default Tk icon on Windows
        except Exception:
            pass

        # ── Top bar ──────────────────────────────────────────────────────────
        top = tk.Frame(root, bg=PANEL, height=48)
        top.pack(fill=tk.X, padx=0, pady=0)
        top.pack_propagate(False)

        tk.Label(top, text="⚡ ULTRON", bg=PANEL, fg=PRI,
                 font=("Consolas", 15, "bold")).pack(side=tk.LEFT, padx=14, pady=10)

        self._status_dot  = tk.Label(top, text="●", bg=PANEL, fg=TEXT_DIM, font=("Consolas", 18))
        self._status_dot.pack(side=tk.LEFT, padx=4)
        self._status_lbl  = tk.Label(top, text="INITIALISING", bg=PANEL, fg=TEXT_DIM,
                                     font=("Consolas", 10, "bold"))
        self._status_lbl.pack(side=tk.LEFT, padx=2)

        # Interrupt button (top-right)
        tk.Button(top, text="✖ INTERRUPT", bg=PANEL2, fg=RED, relief=tk.FLAT,
                  font=("Consolas", 9, "bold"), cursor="hand2",
                  command=self._interrupt).pack(side=tk.RIGHT, padx=12, pady=10)

        # Mute toggle
        self._mute_btn = tk.Button(top, text="🎙 MIC ON", bg=PANEL2, fg=GREEN, relief=tk.FLAT,
                                   font=("Consolas", 9, "bold"), cursor="hand2",
                                   command=self._toggle_mute)
        self._mute_btn.pack(side=tk.RIGHT, padx=4, pady=10)

        # Wake / Listen button
        tk.Button(top, text="⚡ LISTEN", bg=PANEL2, fg=ACC2, relief=tk.FLAT,
                  font=("Consolas", 9, "bold"), cursor="hand2",
                  command=self._wake_now).pack(side=tk.RIGHT, padx=4, pady=10)

        # Always-on-top pin toggle
        self._pinned = False
        self._pin_btn = tk.Button(top, text="📌 PIN", bg=PANEL2, fg=TEXT_DIM, relief=tk.FLAT,
                                  font=("Consolas", 9, "bold"), cursor="hand2",
                                  command=self._toggle_pin)
        self._pin_btn.pack(side=tk.RIGHT, padx=4, pady=10)

        # ── Chat log ─────────────────────────────────────────────────────────
        log_frame = tk.Frame(root, bg=BG)
        log_frame.pack(fill=tk.BOTH, expand=True, padx=8, pady=(4, 0))

        scrollbar = tk.Scrollbar(log_frame, bg=PANEL, troughcolor=BG, relief=tk.FLAT)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        self._log = tk.Text(
            log_frame,
            bg=BG, fg=TEXT, insertbackground=PRI,
            font=("Consolas", 10),
            wrap=tk.WORD, state=tk.DISABLED,
            relief=tk.FLAT, padx=10, pady=8,
            yscrollcommand=scrollbar.set,
            selectbackground=BORDER, selectforeground=TEXT,
        )
        self._log.pack(fill=tk.BOTH, expand=True)
        scrollbar.config(command=self._log.yview)

        # Text tags for coloured output
        self._log.tag_configure("sys",    foreground=ACC2,     font=("Consolas", 10))
        self._log.tag_configure("err",    foreground=RED,      font=("Consolas", 10, "bold"))
        self._log.tag_configure("user",   foreground=GREEN,    font=("Consolas", 10, "bold"))
        self._log.tag_configure("ai",     foreground=ACC,      font=("Consolas", 10, "bold"))
        self._log.tag_configure("tool",   foreground=ACC2,     font=("Consolas", 10))
        self._log.tag_configure("dim",    foreground=TEXT_DIM, font=("Consolas", 10))
        self._log.tag_configure("normal", foreground=TEXT,     font=("Consolas", 10))

        # ── Divider ───────────────────────────────────────────────────────────
        tk.Frame(root, bg=BORDER, height=1).pack(fill=tk.X, padx=8)

        # ── Input row ────────────────────────────────────────────────────────
        inp_frame = tk.Frame(root, bg=PANEL, height=52)
        inp_frame.pack(fill=tk.X, padx=8, pady=6)
        inp_frame.pack_propagate(False)

        tk.Label(inp_frame, text="Boss ›", bg=PANEL, fg=PRI,
                 font=("Consolas", 11, "bold")).pack(side=tk.LEFT, padx=(10, 4))

        self._entry = tk.Entry(
            inp_frame,
            bg=PANEL2, fg=TEXT, insertbackground=PRI,
            font=("Consolas", 11), relief=tk.FLAT,
            selectbackground=BORDER, selectforeground=TEXT,
        )
        self._entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=4, ipady=6)
        self._entry.bind("<Return>",       self._on_enter)
        self._entry.bind("<KP_Enter>",     self._on_enter)
        self._entry.bind("<Up>",           self._history_up)
        self._entry.bind("<Down>",         self._history_down)
        self._entry.focus_set()

        tk.Button(
            inp_frame, text="SEND ▶", bg=PRI, fg=TEXT,
            font=("Consolas", 10, "bold"), relief=tk.FLAT, cursor="hand2",
            activebackground=ACC, activeforeground=TEXT,
            command=self._send,
        ).pack(side=tk.RIGHT, padx=(4, 10), pady=6)

        # ── Status bar ───────────────────────────────────────────────────────
        bar = tk.Frame(root, bg=PANEL2, height=22)
        bar.pack(fill=tk.X)
        bar.pack_propagate(False)
        self._statusbar = tk.Label(bar, text="  Ultron ready.", bg=PANEL2, fg=TEXT_DIM,
                                   font=("Consolas", 8), anchor=tk.W)
        self._statusbar.pack(fill=tk.X, padx=8)

        # Input history
        self._history:     list[str] = []
        self._history_idx: int       = -1

        # Flush any log messages that arrived before the window was up
        with self._pending_lock:
            for txt, tag in self._pending_logs:
                self._append_log(txt, tag)
            self._pending_logs.clear()

    # ── Event handlers ────────────────────────────────────────────────────────

    def _on_enter(self, event=None):
        self._send()

    def _send(self):
        text = self._entry.get().strip()
        if not text:
            return
        self._entry.delete(0, tk.END)
        # History
        if not self._history or self._history[-1] != text:
            self._history.append(text)
        self._history_idx = -1

        if text.lower() in ("quit", "exit", "shutdown"):
            self.write_log("SYS: Shutdown requested.")
            self._on_close()
            return

        self.write_log(f"You: {text}")
        if self.on_text_command:
            # Fire on a background thread so the GUI stays live
            threading.Thread(target=self.on_text_command, args=(text,), daemon=True).start()
        else:
            self.write_log("SYS: Waiting for Ultron to initialise...")

    def _interrupt(self):
        self.write_log("SYS: Interrupt sent.")
        if self.on_interrupt:
            threading.Thread(target=self.on_interrupt, daemon=True).start()

    def _toggle_mute(self):
        self.muted = not self._muted

    def _wake_now(self):
        if self.muted:
            self.muted = False
        if self.on_wake_manual:
            threading.Thread(target=self.on_wake_manual, daemon=True).start()
        elif self.on_text_command:
            threading.Thread(target=self.on_text_command, args=("listen",), daemon=True).start()

    def _toggle_pin(self):
        self._pinned = not self._pinned
        try:
            self.root._win.attributes("-topmost", self._pinned)
            self._pin_btn.config(fg=PRI if self._pinned else TEXT_DIM)
        except Exception:
            pass

    def _history_up(self, event=None):
        if not self._history:
            return
        self._history_idx = max(0, (len(self._history) - 1
                                    if self._history_idx == -1
                                    else self._history_idx - 1))
        self._entry.delete(0, tk.END)
        self._entry.insert(0, self._history[self._history_idx])

    def _history_down(self, event=None):
        if self._history_idx == -1:
            return
        self._history_idx += 1
        self._entry.delete(0, tk.END)
        if self._history_idx < len(self._history):
            self._entry.insert(0, self._history[self._history_idx])
        else:
            self._history_idx = -1

    def _on_close(self):
        self._running = False
        try:
            self.root._win.quit()
            self.root._win.destroy()
        except Exception:
            pass
        sys.exit(0)

    # ── Log helpers (thread-safe) ─────────────────────────────────────────────

    def _pick_tag(self, text: str) -> str:
        c = (text or "").strip()
        if c.startswith("SYS:"):      return "sys"
        if c.startswith("ERR:"):      return "err"
        if c.startswith("NET:"):      return "dim"
        if c.startswith("You:") or c.startswith("🎤"): return "user"
        if ("Ultron:" in c[:14] or c.startswith("🤖")):  return "ai"
        if c.startswith("SYS: Calling tool"):            return "tool"
        return "normal"

    def _append_log(self, text: str, tag: str):
        """Must only be called from the Tk thread."""
        self._log.configure(state=tk.NORMAL)
        prefix = {
            "sys":  "  ⚡ ",
            "err":  "  ❌ ",
            "user": "\n",
            "ai":   "\n🤖 ",
            "tool": "  ⚙️  ",
            "dim":  "  🌐 ",
        }.get(tag, "  ◈ ")
        line = f"{prefix}{text.strip()}\n"
        self._log.insert(tk.END, line, tag)
        self._log.configure(state=tk.DISABLED)
        self._log.see(tk.END)

    def _safe_log(self, text: str, tag: str):
        """Thread-safe: schedule _append_log on the Tk thread."""
        if not self._ready:
            with self._pending_lock:
                self._pending_logs.append((text, tag))
            return
        try:
            self.root._win.after(0, lambda: self._append_log(text, tag))
        except Exception:
            pass   # window may have been destroyed

    def _safe_status(self, state: str):
        color = _STATE_COLORS.get(state, TEXT_DIM)
        def _upd():
            try:
                self._status_dot.config(fg=color)
                self._status_lbl.config(text=state, fg=color)
                self._statusbar.config(text=f"  Ultron — {state.lower()}")
            except Exception:
                pass
        try:
            self.root._win.after(0, _upd)
        except Exception:
            pass

    # ── Public API (matches JarvisUI / ConsoleJarvisUI) ───────────────────────

    @property
    def muted(self) -> bool:
        return self._muted

    @muted.setter
    def muted(self, v: bool):
        self._muted = bool(v)
        label = "🔇 MUTED" if self._muted else "🎙 MIC ON"
        color = MUTED_C        if self._muted else GREEN
        def _upd():
            try:
                self._mute_btn.config(text=label, fg=color)
            except Exception:
                pass
        try:
            self.root._win.after(0, _upd)
        except Exception:
            pass
        self.write_log(f"SYS: Microphone {'MUTED' if self._muted else 'ACTIVE'}.")

    @property
    def current_file(self) -> str | None:
        return None

    @property
    def assistant_name(self) -> str:
        return self._assistant_name

    def write_log(self, text: str) -> None:
        tag = self._pick_tag(text)
        self._safe_log(text, tag)

    def set_state(self, state: str) -> None:
        self._state = state
        self._safe_status(state)

    def set_active_task(self, task_name: str, label: str = "", details: str = "") -> None:
        desc = label or f"EXECUTING // {task_name.upper()}"
        det  = f" ({details})" if details and details != "{}" else ""
        self.write_log(f"SYS: Calling tool '{desc}'{det}")

    def clear_active_task(self, success: bool = True) -> None:
        pass

    def set_audio_level(self, level: float) -> None:
        pass

    def push_visemes(self, frames, hop: float, at: float) -> None:
        pass

    def show_content(self, title: str, text: str) -> None:
        sep = "─" * 56
        self.write_log(f"SYS: {sep}")
        self.write_log(f"SYS: 📋 {title.upper()}")
        self.write_log(f"SYS: {sep}")
        for line in (text or "").strip().splitlines():
            self.write_log(f"SYS: {line}")
        self.write_log(f"SYS: {sep}")

    def show_confirm(self, title: str, detail: str) -> None:
        self.write_log(f"ERR: ⚠️  CONFIRMATION REQUIRED: {title} — {detail}")

    def hide_confirm(self) -> None:
        pass

    def wait_for_api_key(self) -> None:
        from memory.config_manager import load_api_keys
        cfg = load_api_keys()
        k = cfg.get("gemini_api_key") or cfg.get("api_key") or ""
        if not k:
            self.write_log("ERR: No API key found in config/api_keys.json.")

    def prompt_reconfig(self) -> None:
        self.write_log("ERR: API key re-configuration requested.")

    def notify_phone_connected(self) -> None:
        self.write_log("SYS: 📱 Remote mobile client connected.")

    def show_camera_frame(self, img_bytes: bytes) -> None:
        pass

    def show_video(self, source: str, title: str = "", muted: bool = True, audio_source: str = "") -> None:
        self.write_log(f"SYS: 🎬 Video stream: '{title or source}'")

    def stop_video(self) -> None:
        pass

    def set_video_muted(self, muted: bool) -> None:
        pass

    def video_is_playing(self) -> bool:
        return False

    def start_camera_stream(self) -> None:
        self.write_log("SYS: 📷 Camera stream engaged.")

    def stop_camera_stream(self) -> None:
        self.write_log("SYS: 📷 Camera stream closed.")

    def start_speaking(self) -> None:
        self.set_state("SPEAKING")

    def stop_speaking(self) -> None:
        self.set_state("ONLINE")


# ── Thin wrapper so main.py's root.mainloop() / root.after() still work ───────

class _TkRoot:
    """Bridges the tkinter.Tk window to the same interface that JarvisUI exposes
    via self.root (a QApplication / _ConsoleRootShim).  main.py calls
    root.mainloop() — we just forward that call."""

    def __init__(self, ui: TkinterJarvisUI):
        self._ui  = ui
        self._win = tk.Tk()

    def mainloop(self) -> None:
        """Block the calling thread running the Tk event loop."""
        # Print a minimal banner so the terminal log is not blank
        print("\n" + "=" * 68)
        print("          ⚡ ULTRON AUTONOMOUS AI SYSTEM ACTIVE ⚡")
        print("=" * 68)
        print("  Desktop UI launched.  Type in the window, or speak freely.")
        print("  Close the window or type 'quit' to shut down.")
        print("=" * 68 + "\n")

        # Keep the Tk loop alive — it ends when _on_close() calls quit()/destroy()
        try:
            self._win.mainloop()
        except KeyboardInterrupt:
            self._ui._on_close()

    # Expose after() so callers can schedule tasks on the Tk thread
    def after(self, ms: int, fn, *args):
        return self._win.after(ms, fn, *args)
