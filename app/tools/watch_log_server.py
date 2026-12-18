#!/usr/bin/env python3
"""Receive the watch app's log lines over Wi-Fi (POST /log, text) and append them to a file.

The watch's console.log lines (logic/life.js LOGSHIP) reach the Mac through the phone, so the
logs can be read without switching the watch to USB-disk mode.

Test bench (2026-12-16, unattended tests):
  GET /autotest       -> the JSON in AUTOTEST (next to LOGFILE, autotest.json), or {"on": false}
  GET /cue?id=ID      -> the Mac speaks the next test question (Kyoko, played louder with afplay so the
                         system volume is not touched) and records its own microphone for LISTEN_S
                         seconds; the loudness of each second goes into the log as a "mac-mic" line,
                         so the log shows whether the watch spoke its answer.
Muse's answers in the sheep's voice (2026-12-18, in Kyoko):
  POST /speak         -> body: the answer text (UTF-8). The Mac makes it in the sheep's voice
                         (voicekit: Kyoko, candidate B) and answers {"b64": MP3 in base64, "ms": length}.
                         The text is never written to the log (only its length).
Stress run (2026-12-18):
  GET /stress         -> {"b64": the MP3 in STRESS_MP3}, a quiet test reply the phone pushes to the watch
usage: watch_log_server.py PORT LOGFILE
"""
import base64, json, os, subprocess, sys, tempfile, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

PORT, PATH = int(sys.argv[1]), sys.argv[2]
MAX_BODY = 64 * 1024
AUTOTEST = os.path.join(os.path.dirname(os.path.abspath(PATH)), "autotest.json")
HERE = os.path.dirname(os.path.abspath(__file__))
LISTEN = os.path.join(HERE, "mac_listen", "mac_listen")
LISTEN_S = int(os.environ.get("LISTEN_S", "100"))
QUESTIONS = [
    "空はどうして青いの？",
    "明日の天気を教えて。",
    "簡単な朝ごはんのアイデアを一つ教えて。",
    "猫が喜ぶ遊びを教えて。",
    "今日は何の日か教えて。",
    "おすすめの本を一冊教えて。",
]
state = {"n": 0, "busy": False}
sys.path.insert(0, HERE)
try:
    import voicekit
except Exception as e:          # the log still works without the voice
    voicekit = None
    VOICE_ERR = repr(e)[:120]
SPEAK_MAX = 2000                # characters
lock = threading.Lock()


def write_lines(lines):
    stamp = time.strftime("%H:%M:%S")
    fd = os.open(PATH, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    with os.fdopen(fd, "a") as f:
        for line in lines:
            f.write(f"{stamp} {line}\n")


def cue(qid):
    with lock:
        if state["busy"]:
            write_lines([f"mac-cue {qid}: still busy with the last one, skipped"]); return
        state["busy"] = True
        q = QUESTIONS[state["n"] % len(QUESTIONS)]; state["n"] += 1
    try:
        tmp = tempfile.mkdtemp()
        aiff, wav = os.path.join(tmp, "q.aiff"), os.path.join(tmp, "mic.wav")
        subprocess.run(["say", "-v", "Kyoko", "-o", aiff, q], check=True, timeout=30)
        mic = subprocess.Popen([LISTEN, str(LISTEN_S), wav], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) if os.access(LISTEN, os.X_OK) else None
        time.sleep(0.4)
        t = time.strftime("%H:%M:%S")
        subprocess.run(["afplay", "-v", "6", aiff], timeout=30)
        write_lines([f"mac-cue {qid}: the Mac asked at {t}: {q}"])
        if mic:
            out, _ = mic.communicate(timeout=LISTEN_S + 30)
            write_lines([f"mac-mic {qid}: {out.strip()[-700:]}"])
        for p in (aiff, wav):
            try: os.remove(p)
            except OSError: pass
        try: os.rmdir(tmp)
        except OSError: pass
    except Exception as e:
        write_lines([f"mac-cue {qid}: failed {e!r}"[:300]])
    finally:
        state["busy"] = False


def speak(text):
    t0 = time.time()
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "a.mp3")
        ms = voicekit.say_mp3(text, p)
        with open(p, "rb") as f: b = f.read()
    write_lines([f"mac-speak: {len(text)} chars -> {len(b)} bytes, {ms} ms of voice, made in {round((time.time() - t0) * 1000)} ms"])
    return {"b64": base64.b64encode(b).decode(), "ms": ms}


class H(BaseHTTPRequestHandler):
    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        if self.path.startswith("/voicecopy"):
            # test only: a copy of an audio file the phone fetched from Muse, to measure its pitch;
            # written only when VOICECOPY_DIR is set (a scratch folder), never into the project
            d = os.environ.get("VOICECOPY_DIR")
            if not d or n <= 0 or n > 8 * 1024 * 1024: return self.reply(404 if not d else 413)
            name = (parse_qs(urlparse(self.path).query).get("n") or ["voice.bin"])[0]
            name = "".join(ch for ch in name if ch.isalnum() or ch in "._-")[:40] or "voice.bin"
            try: b = base64.b64decode(self.rfile.read(n))
            except Exception: return self.reply(400)
            fd = os.open(os.path.join(d, name), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as f: f.write(b)
            write_lines([f"mac-voicecopy: {name} {len(b)} bytes"])
            return self.reply(200, b"ok")
        if self.path == "/speak":
            if not voicekit: return self.reply(503, VOICE_ERR.encode())
            if n <= 0 or n > SPEAK_MAX * 4: return self.reply(413)
            text = self.rfile.read(n).decode("utf-8", "replace").strip()[:SPEAK_MAX]
            if not text: return self.reply(400)
            try: out = speak(text)
            except Exception as e:
                write_lines([f"mac-speak: failed {type(e).__name__}"]); return self.reply(500)
            return self.reply(200, json.dumps(out).encode(), "application/json")
        if self.path != "/log" or n > MAX_BODY:
            self.send_response(404 if self.path != "/log" else 413); self.end_headers(); return
        body = self.rfile.read(n).decode("utf-8", "replace")
        write_lines(body.splitlines())
        self.send_response(200); self.send_header("Content-Length", "2"); self.end_headers(); self.wfile.write(b"ok")

    def reply(self, code, body=b"", ctype="text/plain"):
        self.send_response(code); self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(body))); self.end_headers()
        if body: self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/ping": return self.reply(200)
        if u.path == "/autotest":
            try:
                with open(AUTOTEST) as f: cfg = json.load(f)
            except (OSError, ValueError): cfg = {"on": False}
            return self.reply(200, json.dumps(cfg).encode(), "application/json")
        if u.path == "/stress":
            # 2026-12-18 (case B, the app vanished mid-reply): a quiet test reply for the phone's stress run,
            # the file in STRESS_MP3 (a scratch folder); {"b64": ...} like /speak
            sp = os.environ.get("STRESS_MP3")
            if not sp or not os.path.isfile(sp): return self.reply(404)
            with open(sp, "rb") as f: b = f.read()
            return self.reply(200, json.dumps({"b64": base64.b64encode(b).decode()}).encode(), "application/json")
        if u.path == "/cue":
            qid = (parse_qs(u.query).get("id") or ["?"])[0][:24]
            threading.Thread(target=cue, args=(qid,), daemon=True).start()
            return self.reply(200, b"ok")
        self.reply(404)

    def log_message(self, *a):
        pass


ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
