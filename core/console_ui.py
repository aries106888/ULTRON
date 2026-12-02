"""
core/console_ui.py — Terminal / Console UI for Ultron AI.

Provides a full drop-in replacement for PyQt6 JarvisUI when running in headless
environments or when GUI libraries (PyQt6 / sip) are restricted by Windows
Application Control (WDAC). Supports interactive terminal input, real-time
logging, task visualization, and bi-directional voice + text command routing.
"""
from __future__ import annotations

import sys
import time
import threading
from typing import Callable, Optional


class _ConsoleRootShim:
    """Simulates a GUI mainloop via an interactive terminal command loop."""

    def __init__(self, ui: ConsoleJarvisUI):
        self._ui = ui
        self._running = True

    def mainloop(self) -> None:
        print("\n" + "=" * 68)
        print("          ⚡ ULTRON AUTONOMOUS AI SYSTEM ACTIVE ⚡")
        print("=" * 68)
        print("  • Workstation perimeter secured — all protocols online.")
        print("  • Audio matrix active: listening on configured microphone.")
        print("  • Type any directive below and press [Enter] to dispatch tasks.")
        print("  • Speak freely into your microphone at any time.")
        print("  • Type 'quit' or 'exit' or press [Ctrl+C] to shutdown.")
        print("=" * 68 + "\n")

        # Give background asyncio loop a second to connect and print startup briefing
        time.sleep(1.2)

        while self._running:
            try:
                prompt_label = "Boss > "
                user_input = input(prompt_label)
                text = (user_input or "").strip()
                if not text:
                    continue
                if text.lower() in ("quit", "exit", "shutdown"):
                    print("[Ultron] Deactivating system matrix. Farewell, Boss.")
                    break
                if self._ui.on_text_command:
                    self._ui.on_text_command(text)
                else:
                    print(f"[Ultron] Waiting for system initialization... Directive '{text}' queued.")
            except (KeyboardInterrupt, EOFError):
                print("\n[Ultron] Interrupted by user. Shutting down...")
                break
            except Exception as e:
                print(f"[ConsoleUI] Input loop note: {e}")

        self._running = False


class ConsoleJarvisUI:
    """Console / Terminal implementation of JarvisUI."""

    def __init__(self, face_path: str = "", size=None):
        self._muted = False
        self.root = _ConsoleRootShim(self)
        self.on_text_command: Optional[Callable[[str], None]] = None
        self.on_remote_clicked: Optional[Callable[[], None]] = None
        self.on_telegram_update: Optional[Callable] = None
        self.on_interrupt: Optional[Callable[[], None]] = None
        self.on_voice_change: Optional[Callable[[], None]] = None
        self.on_audio_device_change: Optional[Callable[[], None]] = None
        self.on_ai_provider_change: Optional[Callable[[], None]] = None
        self.on_push_to_talk: Optional[Callable] = None
        self.ptt_hold: Optional[Callable] = None
        self.get_plugins: Optional[Callable] = None
        self.get_plugin_settings: Optional[Callable] = None
        self.on_wake_toggle: Optional[Callable] = None
        self.on_wake_manual: Optional[Callable] = None
        self.wake_get_state: Optional[Callable] = None
        self._assistant_name = "Ultron"
        self._state = "ONLINE"
        self._ready = True

    @property
    def muted(self) -> bool:
        return self._muted

    @muted.setter
    def muted(self, v: bool):
        self._muted = bool(v)
        print(f"[Ultron] Microphone {'MUTED' if self._muted else 'ACTIVE'}.")

    @property
    def current_file(self) -> str | None:
        return None

    @property
    def assistant_name(self) -> str:
        return self._assistant_name

    def write_log(self, text: str) -> None:
        clean = (text or "").strip()
        if clean.startswith("SYS:"):
            print(f"  ⚡ {clean}")
        elif clean.startswith("ERR:"):
            print(f"  ❌ {clean}")
        elif clean.startswith("NET:"):
            print(f"  🌐 {clean}")
        elif clean.startswith("User:") or clean.startswith("🎤"):
            print(f"\n{clean}")
        elif clean.startswith("Ultron:") or "Ultron" in clean[:12]:
            print(f"\n🤖 {clean}\n")
        else:
            print(f"  ◈ {clean}")

    def set_state(self, state: str) -> None:
        self._state = state

    def set_active_task(self, task_name: str, label: str = "", details: str = "") -> None:
        desc = label or f"EXECUTING // {task_name.upper()}"
        det = f"({details})" if details and details != "{}" else ""
        print(f"  ⚙️  [{desc}] {det}")

    def clear_active_task(self, success: bool = True) -> None:
        pass

    def set_audio_level(self, level: float) -> None:
        pass

    def push_visemes(self, frames, hop: float, at: float) -> None:
        pass

    def show_content(self, title: str, text: str) -> None:
        print("\n" + "─" * 60)
        print(f"📋 {title.upper()}")
        print("─" * 60)
        print(text.strip())
        print("─" * 60 + "\n")

    def show_confirm(self, title: str, detail: str) -> None:
        print(f"\n⚠️  CONFIRMATION REQUIRED: {title}\n    {detail}\n")

    def hide_confirm(self) -> None:
        pass

    def wait_for_api_key(self) -> None:
        from memory.config_manager import load_api_keys
        cfg = load_api_keys()
        k = cfg.get("gemini_api_key") or cfg.get("api_key") or ""
        if not k:
            print("[Ultron] ⚠️  No API key found in config/api_keys.json.")

    def prompt_reconfig(self) -> None:
        print("[Ultron] ⚠️  API key re-configuration requested.")

    def notify_phone_connected(self) -> None:
        print("  📱 Remote mobile client connected.")

    def show_camera_frame(self, img_bytes: bytes) -> None:
        pass

    def show_video(self, source: str, title: str = "", muted: bool = True, audio_source: str = "") -> None:
        print(f"  🎬 Video stream requested: '{title or source}'")

    def stop_video(self) -> None:
        pass

    def set_video_muted(self, muted: bool) -> None:
        pass

    def video_is_playing(self) -> bool:
        return False

    def start_camera_stream(self) -> None:
        print("  📷 Camera stream engaged.")

    def stop_camera_stream(self) -> None:
        print("  📷 Camera stream closed.")

    def start_speaking(self) -> None:
        self.set_state("SPEAKING")

    def stop_speaking(self) -> None:
        self.set_state("ONLINE")
