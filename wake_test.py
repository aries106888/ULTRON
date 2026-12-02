"""
wake_test.py : live microphone and "Hey Jarvis" test, one device at a time.

Run from the Ultron folder with the venv active:

    python wake_test.py          (tests every input device, 8 seconds each)
    python wake_test.py 2        (tests only device number 2)

For each device it shows a live level meter and the wake word score.
Talk the whole time: say "Hey Jarvis" a few times with normal pauses.
It changes nothing and sends nothing anywhere.
"""
import sys
import time

import numpy as np
import sounddevice as sd

SECONDS = 8
RATE = 16000
FRAME = 1280  # what openwakeword wants per step


def load_model():
    try:
        from openwakeword.model import Model
        return Model(wakeword_models=["hey_jarvis"], inference_framework="onnx")
    except Exception as e:
        print(f"Wake model not available ({e}). Level meter only.")
        return None


def test_device(idx, name, model):
    print(f"\n--- Device {idx}: {name}")
    peak_rms, best = 0.0, 0.0
    t_end = time.time() + SECONDS
    try:
        with sd.InputStream(samplerate=RATE, channels=1, dtype="int16",
                            blocksize=FRAME, device=idx) as st:
            while time.time() < t_end:
                data, _ = st.read(FRAME)
                x = data.reshape(-1)
                rms = float(np.sqrt(np.mean(x.astype(np.float32) ** 2)))
                peak_rms = max(peak_rms, rms)
                score = 0.0
                if model is not None:
                    s = model.predict(x)
                    score = float(max(s.values())) if s else 0.0
                    best = max(best, score)
                bar = "#" * min(40, int(rms / 25))
                print(f"\r rms {rms:7.1f} |{bar:<40}| wake {score:.2f}", end="", flush=True)
    except Exception as e:
        print(f"\n  FAILED to open: {e}")
        return
    print(f"\n  peak rms {peak_rms:.1f}   best wake score {best:.2f}")
    if peak_rms < 14:
        print("  VERDICT: silent or blocked. Not usable. See the checklist in the chat.")
    elif best >= 0.5:
        print("  VERDICT: WORKS. Use this device.")
    else:
        print("  VERDICT: mic works, wake phrase not recognised. Say 'Hey Jarvis' closer and clearer.")


def main():
    devs = [(i, d["name"]) for i, d in enumerate(sd.query_devices()) if d["max_input_channels"] > 0]
    if len(sys.argv) > 1:
        devs = [x for x in devs if x[0] == int(sys.argv[1])]
    model = load_model()
    for idx, name in devs:
        if model is not None:
            model.reset()
        test_device(idx, name, model)


if __name__ == "__main__":
    main()
