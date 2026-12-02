"""
ultron_doctor.py : find out exactly why Ultron's voice is not working.

Put this file in the Ultron project folder (next to main.py) and run:

    python ultron_doctor.py

It changes nothing. It never prints your API key. Each stage prints PASS, WARN
or FAIL with the fix, so you can see which link in the chain is broken:

  1. Python and packages
  2. Project files and config
  3. Microphone and noise floor
  4. Wake word ("Hey Jarvis") live test
  5. Speech recognition (needs internet)
  6. Voice output (EdgeTTS and Windows SAPI)
"""
import importlib
import json
import platform
import socket
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
RESULTS = []


def say(level, msg):
    print(f"  [{level}] {msg}")
    RESULTS.append(level)


def head(title):
    print(f"\n=== {title} ===")


# 1. Python and packages ------------------------------------------------------
def stage_python():
    head("1. Python and packages")
    v = sys.version_info
    print(f"  Python {v.major}.{v.minor}.{v.micro} on {platform.system()}")
    if v < (3, 11):
        say("FAIL", "Python 3.11 or newer is required (main.py uses asyncio.TaskGroup).")
    elif v >= (3, 14):
        say("WARN", "Python is newer than 3.13. Some wheels may be missing. Use 3.12 if installs fail.")
    else:
        say("PASS", "Python version is supported.")

    needed = {
        "PyQt6": "PyQt6", "sounddevice": "sounddevice", "numpy": "numpy",
        "google.genai": "google-genai", "speech_recognition": "SpeechRecognition",
        "edge_tts": "edge-tts", "miniaudio": "miniaudio", "pyttsx3": "pyttsx3",
        "psutil": "psutil", "requests": "requests",
    }
    for mod, pipname in needed.items():
        try:
            importlib.import_module(mod)
            say("PASS", f"{mod} imports")
        except Exception as e:
            say("FAIL", f"{mod} failed ({type(e).__name__}: {e}). Fix: pip install -U {pipname}")
    try:
        import openwakeword  # noqa: F401
        say("PASS", "openwakeword is installed")
    except Exception:
        say("WARN", "openwakeword is NOT installed, so 'Hey Jarvis' cannot work. Fix: pip install openwakeword")


# 2. Project files and config -------------------------------------------------
def stage_project():
    head("2. Project files and config")
    for rel in ["main.py", "ui.py", "core/wake_word.py", "core/tts.py", "core/gemini.py",
                "core/llm_client.py", "memory/config_manager.py", "core/prompt.txt",
                "ultron_avatar.png"]:
        if (HERE / rel).exists():
            say("PASS", f"{rel} found")
        else:
            say("FAIL", f"{rel} is missing. Re-clone the repository, folders core/, memory/, actions/ are required.")

    cfg_path = HERE / "config" / "api_keys.json"
    if not cfg_path.exists():
        say("FAIL", "config/api_keys.json missing. Copy api_keys.json.example and add your Gemini key.")
        return {}
    try:
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    except Exception as e:
        say("FAIL", f"config/api_keys.json is not valid JSON: {e}")
        return {}

    key = cfg.get("gemini_api_key") or cfg.get("api_key") or ""
    if key and len(key) > 20 and key.upper() != "YOUR_GEMINI_API_KEY":
        say("PASS", f"API key present (length {len(key)}, value hidden)")
    else:
        say("FAIL", "No real Gemini API key in config/api_keys.json")

    provider = cfg.get("provider") or "gemini"
    model = (cfg.get("model") or "").lower()
    live = provider == "gemini" and ("live" in model or "2.0-flash-exp" in model or model == "gemini-2.0-flash")
    print(f"  provider={provider} model={cfg.get('model')!r}")
    if live:
        say("WARN", "This config selects Gemini LIVE mode. Preview live models get retired. "
                    "If Ultron connects then drops, set model to \"gemini-3.5-flash-lite\" for Unified mode.")
    else:
        say("PASS", "Config selects Unified mode (speech recognition + text model + EdgeTTS).")

    wake_keys = {k: v for k, v in cfg.items() if "wake" in k.lower()}
    print(f"  wake-related settings: {wake_keys or 'none stored in api_keys.json'}")
    return cfg


# 3. Microphone and noise floor -----------------------------------------------
def stage_mic():
    head("3. Microphone and noise floor")
    try:
        import numpy as np
        import sounddevice as sd
    except Exception as e:
        say("FAIL", f"Cannot test microphone: {e}")
        return
    try:
        devs = sd.query_devices()
        inputs = [(i, d["name"]) for i, d in enumerate(devs) if d["max_input_channels"] > 0]
        default_in = sd.default.device[0]
    except Exception as e:
        say("FAIL", f"PortAudio could not list devices: {e}")
        return
    if not inputs:
        say("FAIL", "No input devices found. Plug in a mic and check Windows Settings > Privacy > Microphone.")
        return
    for i, n in inputs[:8]:
        print(f"    {'*' if i == default_in else ' '} {i}: {n}")
    try:
        print("  Recording 5 seconds. Stay quiet for the first 2s, then say 'testing one two three'.")
        rec = sd.rec(int(16000 * 5), samplerate=16000, channels=1, dtype="int16", device=None)
        sd.wait()
    except Exception as e:
        say("FAIL", f"Cannot open the microphone at 16 kHz: {e}. "
                    "Another app may hold it exclusively, or Windows blocks mic access for desktop apps.")
        return
    x = rec.astype(np.float32).reshape(-1)
    n = 1024
    rms = np.array([np.sqrt(np.mean(x[i:i + n] ** 2)) for i in range(0, len(x) - n, n)])
    quiet = float(np.median(rms[:30]))
    loud = float(np.percentile(rms, 95))
    print(f"  quiet floor RMS ~ {quiet:.1f}   speech peak RMS ~ {loud:.1f}")
    if loud < 14:
        say("FAIL", "Mic is nearly silent (speech RMS under 14). Raise mic level in Windows Sound settings, "
                    "or pick the right device. Ultron's start threshold is 14 minimum.")
    elif quiet > 14:
        say("WARN", f"Room noise floor ({quiet:.0f}) is above Ultron's old fixed threshold (14). "
                    "The patched main.py calibrates for this. Unpatched, it hears constant speech.")
    elif loud < quiet * 2.5:
        say("WARN", "Speech is barely louder than background noise. Move closer or raise mic gain.")
    else:
        say("PASS", "Mic level and noise floor look healthy.")


# 4. Wake word ----------------------------------------------------------------
def stage_wake():
    head("4. Wake word ('Hey Jarvis' is the built-in phrase, not 'Ultron')")
    try:
        import numpy as np
        import openwakeword
        from openwakeword.model import Model
        import sounddevice as sd
    except Exception as e:
        say("WARN", f"Skipping wake test: {e}")
        return
    try:
        model = Model(wakeword_models=["hey_jarvis"], inference_framework="onnx")
    except Exception as e:
        msg = str(e)
        say("FAIL", f"Wake model failed to load: {msg[:160]}")
        print("      Fix: python -c \"import openwakeword; openwakeword.utils.download_models()\"")
        print("      (needs internet access to GitHub releases)")
        return
    say("PASS", "hey_jarvis model loaded")
    print("  Say 'Hey Jarvis' now. Listening 12 seconds. Scores above 0.5 count as a detection.")
    best = 0.0
    t_end = time.time() + 12
    try:
        with sd.InputStream(samplerate=16000, channels=1, dtype="int16", blocksize=1280) as st:
            while time.time() < t_end:
                data, _ = st.read(1280)
                scores = model.predict(data.reshape(-1))
                s = max(scores.values()) if scores else 0.0
                best = max(best, float(s))
    except Exception as e:
        say("FAIL", f"Live wake test failed: {e}")
        return
    print(f"  best score: {best:.2f}")
    if best >= 0.5:
        say("PASS", "Wake word detection works on this machine.")
    elif best >= 0.15:
        say("WARN", "Heard something close. Speak clearly, closer to the mic, say exactly 'Hey Jarvis'.")
    else:
        say("FAIL", "No detection. Say 'Hey JARVIS' (not Ultron). Check the mic stage above.")


# 5. Speech recognition -------------------------------------------------------
def stage_stt():
    head("5. Speech recognition (Unified mode uses Google's free web recognizer)")
    try:
        socket.create_connection(("www.google.com", 443), timeout=5).close()
        say("PASS", "Internet reachable")
    except Exception as e:
        say("FAIL", f"No internet to Google: {e}. Unified mode cannot transcribe offline. "
                    "faster-whisper is the offline option.")


# 6. Voice output -------------------------------------------------------------
def stage_tts():
    head("6. Voice output")
    try:
        import asyncio
        import tempfile
        import edge_tts
        out = Path(tempfile.gettempdir()) / "ultron_doctor_tts.mp3"

        async def go():
            await edge_tts.Communicate("Systems check.", "en-US-GuyNeural").save(str(out))
        asyncio.run(go())
        if out.exists() and out.stat().st_size > 1000:
            say("PASS", "EdgeTTS produced audio")
        else:
            say("FAIL", "EdgeTTS produced an empty file")
    except Exception as e:
        say("FAIL", f"EdgeTTS failed: {type(e).__name__}: {str(e)[:140]}. "
                    "Fix: pip install -U edge-tts (old versions get HTTP 403 from Microsoft).")
    if platform.system() == "Windows":
        try:
            import pyttsx3
            eng = pyttsx3.init()
            names = [v.name for v in eng.getProperty("voices")]
            say("PASS" if names else "FAIL", f"SAPI voices: {names[:4] or 'none installed'}")
        except Exception as e:
            say("WARN", f"pyttsx3/SAPI unavailable: {e}")


def main():
    print("ULTRON DOCTOR (read-only)")
    stage_python()
    stage_project()
    stage_mic()
    stage_wake()
    stage_stt()
    stage_tts()
    head("Summary")
    print(f"  PASS {RESULTS.count('PASS')}   WARN {RESULTS.count('WARN')}   FAIL {RESULTS.count('FAIL')}")
    print("  Fix the first FAIL from the top, then run this again.")


if __name__ == "__main__":
    main()
