"""Watch <-> Muse bridge on the Mac, prototype, NOT run against Muse.

Runs a paired musegadget device (sdk/linux, pure Python: cryptography +
websockets) with NO commands registered (so Muse gets no shell on the Mac),
and serves the same HTTP contract as muse-app/tools/relay_server.py, so the
watch only has to change the port (or run this on 8765 instead):

  GET  /ping                -> {"ok": true}
  POST /ask    body = mp3   -> {"ok": true, "heard": "", "text": "...",
                                "audio": "/audio/<id>.mp3", "ms": 4200}
  POST /ask_text  body = UTF-8 text -> same shape
  GET  /audio/<id>.mp3      Muse's own TTS of the answer (MP3)

/ask: mp3 -(lame --decode)-> 16 kHz WAV -> LinkSession.send_voice(
      output_modality="voice", device="mcu-wearable") -> MuseTurn follows the
      reply on the chat stream -> text -> LinkSession.stream_tts(message_id)
      -> MP3 (optionally re-encoded by lame to 16 kHz mono for the watch).

  export MUSEGADGET_STATE_DIR=~/.musegadget   # paired with mac_setup/mac_pair.py
  PYTHONPATH=sdk/linux/src python3 muse_watch_bridge.py [port]   (default 8766)

Uses two private helpers of musegadget.service (_ReplyReader, _follow), the
same ones its send_and_wait() uses; pin the SDK revision.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from musegadget import __version__, config, identity, service as svc
from musegadget.executor import Account, Executor
from musegadget.link_client import DeviceDescription, acknowledgement
from musegadget.muse_turn import MuseTurn

log = logging.getLogger("watch-bridge")
PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8766
OUT = os.path.expanduser(os.environ.get("BRIDGE_AUDIO_DIR", "~/.musegadget-bridge/answers"))
SESSION_ID = os.environ.get("BRIDGE_SESSION_ID") or None   # None: the main Muse chat
REENCODE = os.environ.get("BRIDGE_REENCODE", "1") == "1"   # lame -> 16 kHz mono 32 kb/s
WAIT_S = 90.0
MAX_BODY = 4 * 1024 * 1024


class WatchBridgeService(svc.Service):
    """A gadget that only talks; Muse can invoke nothing on this Mac."""

    def describe(self) -> DeviceDescription:
        return DeviceDescription(node_id=self.identity.node_id, display_name=self.display_name,
                                 version=__version__, commands={}, model_id=self.model_id,
                                 model_name=self.model_name, guide=None)

    def run_command(self, name, params, timeout_ms=None) -> dict:
        return {"ok": False, "error": {"code": "unsupported", "message": "no commands"}}

    def session(self):
        s = self._current
        if s is None or s.registered_at is None:
            raise ConnectionError("not connected to Muse")
        return s


async def ask(service: WatchBridgeService, *, wav: bytes | None = None, text: str | None = None) -> dict:
    """Send one spoken (WAV) or typed question; return the answer text and TTS MP3."""
    session = service.session()
    loop = asyncio.get_running_loop()
    deadline = loop.time() + WAIT_S
    reader = svc._ReplyReader(MuseTurn(SESSION_ID))
    opened = asyncio.Event()
    follower = asyncio.ensure_future(svc._follow(session, SESSION_ID, opened, reader))
    try:
        await asyncio.wait_for(opened.wait(), 15)      # subscribe before sending
        if wav is not None:
            result = await session.send_voice(wav, SESSION_ID, output_modality="voice",
                                              device="mcu-wearable")
        else:
            result = await session.send_chat(text, SESSION_ID, output_modality="voice",
                                             device="mcu-wearable")
        if not result.get("ok"):
            raise RuntimeError(f"Muse refused the request ({result.get('status')})")
        reader.acknowledge(acknowledgement(result), fresh=False)
        turn = reader.turn
        while True:
            now = time.monotonic()
            if turn.settled(now) or (svc._reply_text(turn) and turn.complete(now)):
                break
            if follower.done() or loop.time() >= deadline:
                break
            reader.changed.clear()
            try:
                await asyncio.wait_for(reader.changed.wait(), 0.5)
            except asyncio.TimeoutError:
                pass
    finally:
        follower.cancel()
    answer = svc._reply_text(turn)
    mp3 = bytearray()
    for reply in turn.replies.values():
        if reply.text.strip():
            try:
                async for chunk in session.stream_tts(reply.message_id):
                    mp3 += chunk
            except Exception as exc:   # text still goes back; the watch can show it
                log.warning("TTS failed for one reply: %s", type(exc).__name__)
    return {"text": answer, "mp3": bytes(mp3)}


def mp3_to_wav(mp3: bytes) -> bytes:
    with tempfile.TemporaryDirectory() as d:
        src, dst = os.path.join(d, "q.mp3"), os.path.join(d, "q.wav")
        open(src, "wb").write(mp3)
        subprocess.run(["lame", "--quiet", "--decode", src, dst], check=True, timeout=30)
        wav = open(dst, "rb").read()
    if len(wav) > 2 * 1024 * 1024:
        raise ValueError("question longer than ~60 s (send_voice takes 2 MiB of WAV)")
    return wav


def save_answer(mp3: bytes) -> str | None:
    if not mp3:
        return None
    os.makedirs(OUT, mode=0o700, exist_ok=True)
    aid = time.strftime("%Y%m%d_%H%M%S")
    path = os.path.join(OUT, aid + ".mp3")
    if REENCODE:
        with tempfile.NamedTemporaryFile(suffix=".mp3") as tmp:
            tmp.write(mp3)
            tmp.flush()
            subprocess.run(["lame", "--quiet", "--mp3input", "-m", "m", "--resample", "16",
                            "-b", "32", tmp.name, path], check=True, timeout=60)
    else:
        open(path, "wb").write(mp3)
    return f"/audio/{aid}.mp3"


def make_handler(service: WatchBridgeService, loop: asyncio.AbstractEventLoop):
    one_at_a_time = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def reply(self, code: int, obj: dict) -> None:
            body = json.dumps(obj, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = self.path.split("?")[0]
            if path == "/ping":
                return self.reply(200, {"ok": True, "muse": service._current is not None})
            m = re.fullmatch(r"/audio/(\d{8}_\d{6})\.mp3", path)
            p = m and os.path.join(OUT, m.group(1) + ".mp3")
            if p and os.path.exists(p):
                data = open(p, "rb").read()
                self.send_response(200)
                self.send_header("Content-Type", "audio/mpeg")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                return self.wfile.write(data)
            self.reply(404, {"ok": False})

        def do_POST(self):
            path = self.path.split("?")[0]
            n = int(self.headers.get("Content-Length") or 0)
            if not 0 < n <= MAX_BODY or path not in ("/ask", "/ask_text"):
                return self.reply(400, {"ok": False, "error": "bad request"})
            data = self.rfile.read(n)
            t0 = time.time()
            try:
                with one_at_a_time:
                    kw = {"wav": mp3_to_wav(data)} if path == "/ask" else {"text": data.decode()}
                    fut = asyncio.run_coroutine_threadsafe(ask(service, **kw), loop)
                    res = fut.result(WAIT_S + 60)
                    audio = save_answer(res["mp3"])
            except Exception as exc:
                log.warning("ask failed: %s", type(exc).__name__)
                return self.reply(500, {"ok": False, "error": type(exc).__name__})
            self.reply(200, {"ok": True, "heard": "", "text": res["text"], "audio": audio,
                             "ms": int((time.time() - t0) * 1000)})

    return Handler


async def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    if not config.load_json(config.PAIRING_FILE):
        print("not paired: run mac_setup/mac_pair.py first (same MUSEGADGET_STATE_DIR)")
        return 2
    try:
        sdk_token = config.sdk_token()
    except ValueError:
        sdk_token = None
    service = WatchBridgeService(identity=identity.load_or_create(),
                                 executor=Executor(Account.current()), sdk_token=sdk_token,
                                 display_name="Watch bridge", model_id="watch-bridge-mac",
                                 model_name="Mac watch bridge", guide=None)
    loop = asyncio.get_running_loop()
    for s in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(s, service.stop)
    httpd = ThreadingHTTPServer(("0.0.0.0", PORT), make_handler(service, loop))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    log.info("watch bridge on :%d (node %s)", PORT, service.identity.node_id)
    try:
        await service.run()
    finally:
        httpd.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
