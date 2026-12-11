"""The Mac side of Muse: a small web server the watch app talks to.

The watch reaches the internet through the iPhone (WearPro), so when the
iPhone and this Mac are on the same Wi-Fi, the watch can call this server at
the Mac's LAN address.

  GET  /ping              -> {"ok": true, "time": "..."}
  POST /ask               body = the recording (mp3, 16 kHz mono from the watch)
                          -> {"ok": true, "heard": "...", "text": "...",
                              "audio": "/audio/<id>.mp3", "ms": 2300}
  GET  /audio/<id>.mp3    Muse's spoken answer
  POST /voice             body = mp3, only saved (the first connection test)

/ask: mp3 -> wav (lame) -> text (whisper.cpp, on this Mac, free)
      -> answer (brain.py) -> Muse's voice (voicekit.py: macOS say + pitch up)

Needs: lame, whisper-cpp (brew), a whisper model (models/ggml-small.bin),
numpy. Run with the venv python:
  python relay_server.py [port]       (default 8765)
"""
import datetime
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import brain  # noqa: E402
import voicekit  # noqa: E402

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
TOP = os.path.dirname(os.path.dirname(HERE))
REC = os.path.join(TOP, "recordings")
OUT = os.path.join(TOP, "recordings", "answers")
MODEL = os.environ.get("WHISPER_MODEL", os.path.join(TOP, "models", "ggml-small.bin"))
WHISPER = os.environ.get("WHISPER_CLI", "/opt/homebrew/bin/whisper-cli")
MAX_BODY = 4 * 1024 * 1024
KEEP_ANSWERS = 30
LOCK = threading.Lock()          # one question at a time


def now():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def log(msg):
    print(f"[{now()}] {msg}", flush=True)


def to_wav(mp3_path, wav_path):
    """The watch records 16 kHz mono; whisper wants 16 kHz 16-bit wav."""
    subprocess.run(["lame", "--quiet", "--decode", mp3_path, wav_path], check=True)


HINT = "ミューズ、こんにちは。"       # biases recognition towards Muse's name
STT_PORT = 8178
STT = {"proc": None}


def start_stt_server():
    """Keeps whisper loaded (whisper-server) so each question takes ~1 s, not ~5 s."""
    exe = os.path.join(os.path.dirname(WHISPER), "whisper-server")
    if not (os.path.exists(exe) and os.path.exists(MODEL)):
        return
    STT["proc"] = subprocess.Popen([exe, "-m", MODEL, "-l", "ja", "-nt", "-t", "4", "--prompt", HINT,
                                    "--host", "127.0.0.1", "--port", str(STT_PORT)],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(120):            # first start compiles GPU kernels (~20 s)
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{STT_PORT}/", timeout=1)
            log("speech recognition ready")
            return
        except urllib.error.HTTPError:
            log("speech recognition ready")
            return
        except Exception:
            time.sleep(0.5)
    log("speech server did not start; using whisper-cli")


def hear_server(wav_path):
    boundary = "----muse" + str(int(time.time() * 1000))
    with open(wav_path, "rb") as f:
        audio = f.read()
    parts = []
    for name, value in (("response_format", "json"), ("language", "ja")):
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="q.wav"\r\n'
                 f'Content-Type: audio/wav\r\n\r\n'.encode() + audio + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    req = urllib.request.Request(f"http://127.0.0.1:{STT_PORT}/inference", data=b"".join(parts),
                                 headers={"Content-Type": "multipart/form-data; boundary=" + boundary})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode()).get("text", "")


def hear_cli(wav_path):
    if not os.path.exists(MODEL):
        raise RuntimeError("whisper model missing: " + MODEL)
    r = subprocess.run([WHISPER, "-m", MODEL, "-l", "ja", "-nt", "-np", "-t", "4", "--prompt", HINT,
                        "-f", wav_path], capture_output=True, text=True, timeout=120)
    return " ".join(line.strip() for line in r.stdout.splitlines() if line.strip())


def hear(wav_path):
    """Speech to text with whisper.cpp (Japanese), on this Mac."""
    text = ""
    if STT["proc"] and STT["proc"].poll() is None:
        try:
            text = hear_server(wav_path)
        except Exception as e:
            log(f"speech server failed ({e}); using whisper-cli")
            text = hear_cli(wav_path)
    else:
        text = hear_cli(wav_path)
    # whisper writes things like "(音楽)" or "[BLANK_AUDIO]" for silence
    text = re.sub(r"\[[^\]]*\]|（[^）]*）|\([^)]*\)", "", text).strip()
    if text.replace(" ", "") in (HINT, HINT.rstrip("。")):
        text = ""                 # silence sometimes comes back as the hint itself
    return text


BRIDGE = os.environ.get("MUSE_BRIDGE", "http://127.0.0.1:8766")   # gadget/muse_watch_bridge.py


def ask_muse(mp3_bytes, stamp):
    """The real Muse, through the Muse Gadget bridge: Muse hears the recording
    itself and answers in its own voice. Returns None when it can't be reached."""
    try:
        req = urllib.request.Request(BRIDGE + "/ask", data=mp3_bytes, headers={"Content-Type": "audio/mpeg"})
        with urllib.request.urlopen(req, timeout=100) as r:
            res = json.loads(r.read().decode())
        if not res.get("ok"):
            raise RuntimeError(res.get("error", "bridge error"))
        with urllib.request.urlopen(BRIDGE + res["audio"], timeout=30) as r:
            audio = r.read()
        with open(os.path.join(OUT, stamp + ".mp3"), "wb") as f:
            f.write(audio)
        log(f"Muse: heard={res.get('heard')!r} -> {res.get('text')!r}")
        return {"ok": True, "heard": res.get("heard", ""), "text": res.get("text", ""),
                "audio": f"/audio/{stamp}.mp3", "ms": int(res.get("ms") or 0), "brain": "muse"}
    except Exception as e:
        log(f"Muse not reachable ({e}); answering with the stand-in")
        return None


def ask(mp3_bytes):
    os.makedirs(OUT, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    q = os.path.join(REC, stamp + "_q.mp3")
    with open(q, "wb") as f:
        f.write(mp3_bytes)
    if os.environ.get("MUSE_BRAIN") == "gadget":
        res = ask_muse(mp3_bytes, stamp)
        if res:
            tidy()
            return res
    t0 = time.time()
    with tempfile.TemporaryDirectory() as d:
        wav = os.path.join(d, "q.wav")
        to_wav(q, wav)
        heard = hear(wav)
    t1 = time.time()
    text = brain.answer(heard)
    aid = stamp
    ms = voicekit.say_mp3(text, os.path.join(OUT, aid + ".mp3"))
    t2 = time.time()
    log(f"heard={heard!r} -> {text!r}  (stt {t1 - t0:.1f}s, voice {t2 - t1:.1f}s)")
    tidy()
    return {"ok": True, "heard": heard, "text": text, "audio": f"/audio/{aid}.mp3", "ms": ms, "brain": "local"}


def tidy():
    files = sorted(f for f in os.listdir(OUT) if f.endswith(".mp3"))
    for f in files[:-KEEP_ANSWERS]:
        os.remove(os.path.join(OUT, f))


class Handler(BaseHTTPRequestHandler):
    def send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def reply(self, code, obj):
        self.send(code, json.dumps(obj, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0 or n > MAX_BODY:
            return None
        return self.rfile.read(n)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/ping":
            return self.reply(200, {"ok": True, "time": now()})
        m = re.fullmatch(r"/audio/(\d{8}_\d{6})\.mp3", path)
        if m:
            p = os.path.join(OUT, m.group(1) + ".mp3")
            if os.path.exists(p):
                with open(p, "rb") as f:
                    return self.send(200, f.read(), "audio/mpeg")
        self.reply(404, {"ok": False})

    def do_POST(self):
        path = self.path.split("?")[0]
        data = self.body()
        if data is None:
            return self.reply(400, {"ok": False, "error": "size"})
        if path == "/voice":
            os.makedirs(REC, exist_ok=True)
            name = datetime.datetime.now().strftime("%Y%m%d_%H%M%S") + ".mp3"
            with open(os.path.join(REC, name), "wb") as f:
                f.write(data)
            return self.reply(200, {"ok": True, "bytes": len(data), "file": name})
        if path == "/ask":
            try:
                with LOCK:
                    return self.reply(200, ask(data))
            except Exception as e:      # tell the watch, keep serving
                log(f"ask failed: {e}")
                return self.reply(500, {"ok": False, "error": str(e)[:80]})
        self.reply(404, {"ok": False})

    def log_message(self, fmt, *args):
        log(f"{self.client_address[0]} {fmt % args}")


if __name__ == "__main__":
    log(f"Muse relay on port {PORT}; model {os.path.basename(MODEL)}; brain {os.environ.get('MUSE_BRAIN', 'local')}")
    start_stt_server()
    try:
        ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
    finally:
        if STT["proc"]:
            STT["proc"].terminate()
