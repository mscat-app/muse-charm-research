"""Muse's voice: a Mac voice spoken slowly, then played back faster (higher, softer).

Shared by make_voice.py (fixed lines, built ahead of time) and relay_server.py
(answers made on the fly). Needs macOS `say`, `lame`, numpy.
"""
import os
import subprocess
import tempfile
import wave

import numpy as np

RATE = 22050
VOICE = {"name": "Kyoko", "rate": 140, "up": 1.38}      # candidate B, chosen by the user


def speak(text, voice, rate):
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "v.wav")
        subprocess.run(["say", "-v", voice, "-r", str(rate), "-o", p, "--file-format=WAVE",
                        f"--data-format=LEI16@{RATE}", text], check=True)
        with wave.open(p) as w:
            return np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32)


def cute(x, up):
    """Play back `up` times faster (higher and quicker), trim silence, normalise."""
    n = int(len(x) / up)
    y = np.interp(np.arange(n) * up, np.arange(len(x)), x)
    loud = np.nonzero(np.abs(y) > 300)[0]
    if len(loud):
        y = y[max(0, loud[0] - 400): loud[-1] + 1200]
    y = y / (np.abs(y).max() + 1e-6) * 30000
    fade = min(200, len(y) // 4)
    y[:fade] *= np.linspace(0, 1, fade); y[-fade:] *= np.linspace(1, 0, fade)
    return y.astype(np.int16)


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
