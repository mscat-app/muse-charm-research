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
usage: watch_log_server.py PORT LOGFILE
"""
import json, os, subprocess, sys, tempfile, threading, time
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


class H(BaseHTTPRequestHandler):
    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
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
        if u.path == "/cue":
            qid = (parse_qs(u.query).get("id") or ["?"])[0][:24]
            threading.Thread(target=cue, args=(qid,), daemon=True).start()
            return self.reply(200, b"ok")
        self.reply(404)

    def log_message(self, *a):
        pass


ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
