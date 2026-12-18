"""Muse's voice: a Mac voice spoken slowly, then played back faster (higher, softer).

Shared by make_voice.py (fixed lines, built ahead of time) and relay_server.py
(answers made on the fly). Needs macOS `say` and `lame`; numpy is used when it is there, otherwise
plain Python does the same (2026-12-18: the Mac's python3 has no numpy; the watch log server makes
Muse's answers in this voice, POST /speak).
"""
import os
import subprocess
import tempfile
import wave

try:
    import numpy as np
    if not hasattr(np, "frombuffer"): np = None
except ImportError:
    np = None
from array import array

RATE = 22050
VOICE = {"name": "Kyoko", "rate": 140, "up": 1.38}      # candidate B


def speak(text, voice, rate):
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "v.wav")
        subprocess.run(["say", "-v", voice, "-r", str(rate), "-o", p, "--file-format=WAVE",
                        f"--data-format=LEI16@{RATE}", text], check=True)
        with wave.open(p) as w:
            raw = w.readframes(w.getnframes())
        if np is not None:
            return np.frombuffer(raw, np.int16).astype(np.float32)
        a = array("h"); a.frombytes(raw)
        return a


def cute(x, up):
    """Play back `up` times faster (higher and quicker), trim silence, normalise."""
    if np is None:
        return cute_py(x, up)
    n = int(len(x) / up)
    y = np.interp(np.arange(n) * up, np.arange(len(x)), x)
    loud = np.nonzero(np.abs(y) > 300)[0]
    if len(loud):
        y = y[max(0, loud[0] - 400): loud[-1] + 1200]
    y = y / (np.abs(y).max() + 1e-6) * 30000
    fade = min(200, len(y) // 4)
    y[:fade] *= np.linspace(0, 1, fade); y[-fade:] *= np.linspace(1, 0, fade)
    return y.astype(np.int16)


def cute_py(x, up):
    """cute() without numpy: the same steps on an array('h')."""
    n = int(len(x) / up)
    last = len(x) - 1
    y = [0.0] * n
    for i in range(n):
        t = i * up; j = int(t)
        if j >= last: y[i] = float(x[last]); continue
        f = t - j; y[i] = x[j] + (x[j + 1] - x[j]) * f
    loud = [i for i in range(n) if abs(y[i]) > 300]
    if loud:
        y = y[max(0, loud[0] - 400): loud[-1] + 1200]
    peak = max((abs(v) for v in y), default=0.0) + 1e-6
    g = 30000 / peak
    y = [v * g for v in y]
    fade = min(200, len(y) // 4)
    for i in range(fade):
        y[i] *= i / max(1, fade - 1)
        y[len(y) - 1 - i] *= i / max(1, fade - 1)
    return array("h", (int(max(-32768, min(32767, v))) for v in y))


def mp3(samples, path):
    with tempfile.TemporaryDirectory() as d:
        w = os.path.join(d, "o.wav")
        with wave.open(w, "wb") as f:
            f.setnchannels(1); f.setsampwidth(2); f.setframerate(RATE); f.writeframes(samples.tobytes())
        subprocess.run(["lame", "--quiet", "-m", "m", "-b", "48", "--resample", "22.05", w, path], check=True)



def say_mp3(text, path, voice=VOICE):
    """Speak `text` in Muse's voice into an MP3 file; returns its length in ms."""
    y = cute(speak(text, voice["name"], voice["rate"]), voice["up"])
    mp3(y, path)
    return round(len(y) / RATE * 1000)
