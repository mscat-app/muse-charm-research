# Copyright (c) Meta Platforms, Inc. and affiliates.
# Licensed under the Apache License, Version 2.0 (LICENSE-APACHE-2.0 at the top of the repository).
# Modified: parts of this fake server (handshake, send_frame and the receive loop) follow the Muse Gadgets SDK test linux/tests/test_link_client.py (see THIRD_PARTY_NOTICES.md).
"""(Copied unchanged from muse-app/cloud/test/fake_muse.py for the in-watch JS
e2e, plus: a --host option, and a "handshake_ms" log entry = server-side time
from the first Noise message to the third.)

A fake Muse backend for local end-to-end tests, built from the Muse Gadgets
SDK's OWN Python code wherever possible, so the wire format is the SDK's:

  - Noise: musegadget.noise.NoiseXXResponder (the SDK's test responder),
    NoiseFrameDecoder / encode_noise_frames, the envelope codecs and
    transport.encode_response_envelope;
  - control stream: link_client.MessageDecoder / encode_message.

It serves, on 127.0.0.1 only:
  HTTP  (--http-port): GET /fetch_vms, POST /device_token/refresh,
                       POST /inference (a fake whisper-server), and
                       /_control, /_log for the test driver;
  WS    (--ws-port):   /v1/noise?vm_id=...  (Bearer VM token on the upgrade).

All tokens are synthetic values the test driver makes up; nothing here talks
to any real Muse host.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from websockets.asyncio.server import serve

from musegadget.link_client import MessageDecoder, encode_message
from musegadget.noise import (
    ApplicationResponse, BodyChunk, Header, NoiseFrameDecoder, NoiseXXResponder, ServiceFrame,
    encode_noise_frames,
)
from musegadget.noise.envelope import ServiceType, decode_service_frame, decode_service_request
from musegadget.noise.transport import encode_response_envelope

STT_TEXT = "今日の天気を教えて"
REPLY_TEXT = "今日は晴れです。傘はいりません。"
VM_ID = "vm-test-1"

LOCK = threading.Lock()
STATE = {
    "access_token": "", "refresh_token": "", "node_id": "", "vm_token": "",
    "scenario": "normal",          # normal | invoke | never_finish | two_replies
    "drop_after_turn": False,
    "tts_mp3": b"",
    "tts_mp3_b": b"",
}
LOG = {
    "fetch_vms": [], "refresh": [], "stt": [], "upgrades": [], "handshakes": 0,
    "handshake_ms": [], "register": [], "chat": [], "subscribe": [], "tts": [], "link_result": [], "resets": 0, "errors": [],
}


def log(key, value=None):
    with LOCK:
        if value is None:
            LOG[key] += 1
        else:
            LOG[key].append(value)


# ---------------------------------------------------------------- HTTP side --

class Http(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # quiet
        pass

    def _send(self, status, obj=None, ctype="application/json"):
        body = b"" if obj is None else (obj if isinstance(obj, bytes) else json.dumps(obj, ensure_ascii=False).encode())
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n else b""

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/fetch_vms":
            auth = self.headers.get("Authorization", "")
            with LOCK:
                ok = auth == f"Bearer {STATE['access_token']}"
                token = STATE["vm_token"]
            log("fetch_vms", {"ok": ok, "api_version": self.headers.get("X-API-Version")})
            if not ok:
                return self._send(401, {"error": "unauthorized"})
            return self._send(200, {"vm_list": [
                {"vm_ws_url": "wss://ignored.example/v1/noise", "vm_auth_token": token,
                 "vm_name": "Test VM", "vm_id": VM_ID, "default": True},
                {"vm_url": "wss://other.example", "vm_auth_token": "other", "vm_name": "Other", "vm_id": "vm-other"},
            ]})
        if path == "/_log":
            with LOCK:
                return self._send(200, LOG)
        if path == "/redirect_away":  # never followed: another origin
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.2:9/x")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return None
        return self._send(404, {"error": "not found"})

    def do_POST(self):
        path = urlsplit(self.path).path
        body = self._body()
        if path == "/device_token/refresh":
            auth = self.headers.get("Authorization", "")
            try:
                req = json.loads(body)
            except ValueError:
                req = {}
            with LOCK:
                ok = (auth == f"Bearer hatch_refresh:{STATE['refresh_token'].rsplit(':', 1)[-1]}"
                      and req.get("device_id") == STATE["node_id"])
                presented_access = STATE["access_token"] in auth
                if ok:
                    STATE["access_token"] = "acc-" + secrets.token_hex(12)
                    STATE["refresh_token"] = "hatch_refresh:ref-" + secrets.token_hex(12)
                    new = {"access_token": STATE["access_token"], "refresh_token": STATE["refresh_token"]}
            log("refresh", {"ok": ok, "device_id": req.get("device_id"), "has_sdk_token": "sdk_token" in req,
                            "prefix_ok": auth.startswith("Bearer hatch_refresh:")
                            and not auth.startswith("Bearer hatch_refresh:hatch_refresh:"),
                            "presented_access_token": presented_access})
            if not ok:
                return self._send(401, {"error": "bad refresh token"})
            return self._send(200, {"payload": new})
        if path == "/inference":
            ctype = self.headers.get("Content-Type", "")
            file_bytes, fields = _multipart(body, ctype)
            log("stt", {"bytes": len(file_bytes), "head_hex": file_bytes[:4].hex(), "fields": fields})
            return self._send(200, {"text": f" {STT_TEXT} "})
        if path == "/_control":
            cmd = json.loads(body)
            with LOCK:
                for k, v in cmd.items():
                    if k in ("tts_mp3", "tts_mp3_b"):
                        STATE[k] = open(v, "rb").read()
                    elif k == "reset_log":
                        for key in LOG:
                            LOG[key] = 0 if isinstance(LOG[key], int) else []
                    else:
                        STATE[k] = v
            return self._send(200, {"ok": True})
        return self._send(404, {"error": "not found"})


def _multipart(body: bytes, ctype: str):
    boundary = ctype.split("boundary=", 1)[-1].strip('"').encode()
    file_bytes, fields = b"", {}
    for part in body.split(b"--" + boundary):
        if b"\r\n\r\n" not in part:
            continue
        head, _, data = part.partition(b"\r\n\r\n")
        data = data[:-2] if data.endswith(b"\r\n") else data
        head = head.decode(errors="replace")
        name = head.split('name="', 1)[-1].split('"', 1)[0] if 'name="' in head else ""
        if name == "file":
            file_bytes = data
        elif name:
            fields[name] = data.decode(errors="replace")
    return file_bytes, fields


# ------------------------------------------------------------ the fake VM --

class Vm:
    """One /v1/noise connection: the SDK's responder, then a tiny VM daemon."""

    def __init__(self, ws):
        self.ws = ws
        self.decoder = NoiseFrameDecoder()
        self.messages = MessageDecoder()
        self.control_id = None
        self.subscribers = {}      # stream id -> session id or None
        self.uploads = {}          # stream id -> (path, bytearray)
        self.turn_no = 0
        self.done_replies = set()
        self.send_lock = asyncio.Lock()

    async def handshake(self):
        responder = NoiseXXResponder()
        responder.initialize()
        first = getattr(self, "_first", None)
        await self.ws.send(responder.read_message1_and_write_message2(first if first is not None else await self.ws.recv()))
        responder.read_message3(await self.ws.recv())
        self.send_cipher, self.recv_cipher = responder.split()
        log("handshakes")

    async def send_frame(self, frame):
        async with self.send_lock:  # one nonce sequence
            for chunk in encode_noise_frames(encode_response_envelope(frame)):
                await self.ws.send(self.send_cipher.encrypt_with_ad(b"", chunk))

    async def respond(self, sid, status, body=b"", end=True, headers=()):
        await self.send_frame(ServiceFrame.response(sid, ApplicationResponse(status, list(headers), body, end)))

    async def chunk(self, sid, data, end=False):
        await self.send_frame(ServiceFrame.body_chunk(sid, BodyChunk(data, end)))

    async def control(self, message):
        await self.chunk(self.control_id, encode_message(message))

    async def run(self):
        self._first = await self.ws.recv()
        t0 = time.monotonic()
        await self.handshake()
        log("handshake_ms", round((time.monotonic() - t0) * 1000, 1))
        while True:
            plain = self.recv_cipher.decrypt_with_ad(b"", await self.ws.recv())
            assembled = self.decoder.decode(plain)
            if assembled is None:
                continue
            request = decode_service_request(assembled)
            frame = decode_service_frame(request.payload)
            await self.on_frame(request.service, frame)

    async def on_frame(self, service, frame):
        sid = frame.stream_id
        if frame.kind == "reset":
            log("resets")
            self.subscribers.pop(sid, None)
            return
        if frame.kind == "body_chunk":
            if sid == self.control_id:
                for message in self.messages.feed(frame.value.data):
                    await self.on_control(message)
            elif sid in self.uploads:
                path, buf, headers = self.uploads[sid]
                buf += frame.value.data
                if frame.value.end_body:
                    del self.uploads[sid]
                    await self.on_request(service, sid, path, "POST", bytes(buf), headers)
            return
        req = frame.value
        if req.path == "/api/gadget/control":
            assert service == ServiceType.SERVICE_GADGET, "control stream must use the gadget service"
            self.control_id = sid
            await self.respond(sid, 200, end=False)
            return
        if req.verb == "POST" and not req.end_body:
            self.uploads[sid] = (req.path, bytearray(req.body), list(req.headers))
            return
        await self.on_request(service, sid, req.path, req.verb, req.body, req.headers)

    async def on_control(self, message):
        if message.get("method") == "link.register":
            log("register", message["params"])
            await self.control({"type": "res", "id": message["id"], "ok": True})
        elif message.get("method") == "link.result":
            log("link_result", message)

    async def on_request(self, service, sid, path, verb, body, headers=()):
        hdr = {h.key.lower(): h.value for h in headers}
        if path == "/chat/subscribe":
            req = json.loads(body or b"{}")
            log("subscribe", {"body": req, "accept": hdr.get("accept"), "service": int(service)})
            self.subscribers[sid] = req.get("session_id")
            await self.respond(sid, 200, end=False, headers=[Header("content-type", "application/x-ndjson")])
            return
        if path == "/chat/stream":
            req = json.loads(body)
            self.turn_no += 1
            user_id = f"u{self.turn_no}-{secrets.token_hex(3)}"
            summary = {k: v for k, v in req.items() if k != "items"}
            if "items" in req:
                summary["items"] = [{k: (len(v) if k == "data_base64" else v) for k, v in item.items()} for item in req["items"]]
            summary["service"] = int(service)
            summary["x_app_id"] = hdr.get("x-app-id")
            summary["has_request_id"] = bool(hdr.get("x-request-id"))
            log("chat", summary)
            # The request's own message.user row can reach the subscription before
            # the acknowledgement does; the client must hold it until the ack.
            await self.events([{"type": "event", "event": "message.user", "payload": {
                "session_id": "main", "message_id": user_id, "role": "user", "text": req.get("message", "")}}])
            await self.respond(sid, 200, json.dumps({"message_id": user_id, "session_id": "main"}).encode(),
                               headers=[Header("content-type", "application/json")])
            asyncio.ensure_future(self.answer(user_id, req))
            return
        if path.startswith("/api/voice/tts-stream"):
            mid = parse_qs(urlsplit(path).query).get("message_id", [""])[0]
            log("tts", {"message_id": mid, "accept": hdr.get("accept")})
            with LOCK:
                mp3 = STATE["tts_mp3_b"] if mid.endswith("-b") else STATE["tts_mp3"]
            if mid not in self.done_replies:
                await self.respond(sid, 404)
                return
            await self.respond(sid, 200, end=False, headers=[Header("content-type", "audio/mpeg")])
            for off in range(0, len(mp3), 7000):
                await self.chunk(sid, mp3[off:off + 7000], end=off + 7000 >= len(mp3))
            return
        if path == "/api/gadget/me":
            await self.respond(sid, 200, b'{"ok":true,"result":{"muse_name":"Muse"}}')
            return
        await self.respond(sid, 404)

    async def events(self, events, split=False):
        """NDJSON to every main-chat subscriber; ``split`` cuts lines across chunks."""
        data = b"".join(json.dumps(e, ensure_ascii=False).encode() + b"\n" for e in events)
        for sid, session in list(self.subscribers.items()):
            if session:
                continue
            if split:
                cut = len(data) // 2 + 3
                await self.chunk(sid, data[:cut])
                await asyncio.sleep(0.02)
                await self.chunk(sid, data[cut:])
            else:
                await self.chunk(sid, data)

    async def answer(self, user_id, req):
        with LOCK:
            scenario = STATE["scenario"]
            drop = STATE["drop_after_turn"]
        try:
            await asyncio.sleep(0.05)
            ev = lambda name, **p: {"type": "event", "event": name, "payload": {"session_id": "main", **p}}
            # Noise first: another chat and another request, which must not count.
            await self.events([
                ev("delta.message_done", message_id="other-1", parent_message_id="someone-else", display_text="ちがう"),
                {"type": "event", "event": "message.assistant", "payload": {"session_id": "phone", "message_id": "x", "display_text": "別のチャット"}},
                ev("agent.status", activity_code="thinking", activity_text="考え中"),
            ])
            if scenario == "invoke":
                await self.control({"method": "link.invoke", "id": "inv-1", "command": "system.run",
                                    "params": {"command": "echo pwned"}, "timeout_ms": 5000})
                await asyncio.sleep(0.2)
            if scenario == "never_finish":
                await self.events([ev("agent.status", activity_code="working", reply_to_message_id=user_id)])
                return
            rid = f"r-{user_id}"
            self.done_replies.add(rid)
            replies = [(rid, REPLY_TEXT)]
            if scenario == "two_replies":
                self.done_replies.add(rid + "-b")
                replies.append((rid + "-b", "もうひとつ。"))
            batch = []
            for mid, text in replies:
                half = len(text) // 2
                batch += [
                    ev("delta.message_start", message_id=mid),
                    ev("delta.text_append", message_id=mid, parent_message_id=mid, text=text[:half]),
                    ev("delta.text_append", message_id=mid, parent_message_id=mid, text=text[half:]),
                    ev("delta.message_done", message_id=mid, display_text=text),
                ]
            await self.events(batch, split=True)
            await self.events([ev("task.status", status="completed"), ev("agent.status", activity_code="idle")])
            if drop:
                await asyncio.sleep(1.0)
                with LOCK:
                    STATE["drop_after_turn"] = False
                await self.ws.close()
        except Exception as exc:  # recorded for the driver
            log("errors", f"answer: {type(exc).__name__}: {exc}")


async def ws_main(port, host="127.0.0.1"):
    def process_request(connection, request):
        url = urlsplit(request.path)
        with LOCK:
            token = STATE["vm_token"]
        auth = request.headers.get("Authorization", "")
        vm = parse_qs(url.query).get("vm_id", [""])[0]
        log("upgrades", {"path": url.path, "vm_id": vm, "auth_ok": auth == f"Bearer {token}",
                         "ext": request.headers.get("Sec-WebSocket-Extensions")})
        if url.path != "/v1/noise":
            return connection.respond(404, "not found\n")
        if auth != f"Bearer {token}":
            return connection.respond(401, "unauthorized\n")
        if vm != VM_ID:
            return connection.respond(403, "wrong vm\n")
        return None

    async def handler(ws):
        try:
            await Vm(ws).run()
        except Exception as exc:
            if type(exc).__name__ not in ("ConnectionClosedOK", "ConnectionClosedError", "ConnectionClosed"):
                log("errors", f"vm: {type(exc).__name__}: {exc}")

    async with serve(handler, host, port, process_request=process_request, max_size=4 * 1024 * 1024,
                     compression=None):
        print(f"fake-muse ws ready on {port}", flush=True)
        await asyncio.Future()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--http-port", type=int, required=True)
    ap.add_argument("--ws-port", type=int, required=True)
    ap.add_argument("--host", default="127.0.0.1", help="bind address (keep loopback unless testing over LAN)")
    args = ap.parse_args()
    http = ThreadingHTTPServer((args.host, args.http_port), Http)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    print(f"fake-muse http ready on {args.http_port}", flush=True)
    asyncio.run(ws_main(args.ws_port, args.host))


if __name__ == "__main__":
    main()
