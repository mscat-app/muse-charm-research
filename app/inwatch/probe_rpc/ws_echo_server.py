#!/usr/bin/env python3
"""Receiving end for the WebSocket reach test (probe_rpc, stage 2).

Listens on 0.0.0.0:8767 and logs:
  * every TCP connection and HTTP upgrade (path, headers; Authorization values hidden),
  * every frame the phone forwards (text or binary, length, first bytes in hex),
and answers each connection with one text frame and one binary frame, then echoes
whatever arrives. That lets the watch side see whether the phone pushes events back.

Needs the `websockets` package (the Muse Gadgets SDK venv has it).
  python ws_echo_server.py [--port 8767] [--log FILE]
"""
import argparse
import os


def full_range_note(msg):
    """send-variant probe (2026-12-13): the watch sends a marker byte + bytes 0..255; are they exact?"""
    if len(msg) >= 2 and msg[0] in (0xB6, 0xB7):
        return "full-range exact" if msg[1:] == bytes(range(256)) else "full-range CHANGED (%d bytes)" % (len(msg) - 1)
    return ""
import asyncio
import datetime
import json

import websockets


def now():
    return datetime.datetime.now().strftime("%H:%M:%S.%f")[:-3]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8767)
    ap.add_argument("--log")
    a = ap.parse_args()
    out = open(a.log, "a") if a.log else None

    def log(*parts):
        line = now() + " " + " ".join(str(p) for p in parts)
        print(line, flush=True)
        if out:
            out.write(line + "\n"); out.flush()

    async def handler(ws):
        req = ws.request
        hdrs = {k: (f"<hidden, {len(v)} chars>" if k.lower() == "authorization" else v) for k, v in req.headers.raw_items()}
        log("UPGRADE", ws.remote_address, req.path, json.dumps(hdrs, ensure_ascii=False))
        try:
            await ws.send("hello-from-mac")
            await ws.send(bytes([0x00, 0x01, 0x02, 0xFF, 0x80, 0x7F]) + b"binary-from-mac")
            log("SENT text + binary greeting")
            # size probe (2026-12-13): Noise message 2 reached the watch as 32 bytes; which sizes pass the phone?
            for i, n in enumerate((32, 33, 48, 64, 96, 128, 300, 1000, 4000)):
                await ws.send(bytes([0xB0 + i]) + bytes((k * 7 + 1) % 256 for k in range(n - 1)))
            await ws.send("T1000:" + "x" * 994)
            log("SENT size probe: binary 32..4000, text 1000")
            # fragment probe: one binary message in 3 WebSocket fragments (32 + 48 + 16 bytes, the
            # shape of a Noise message 2 written piece by piece), then one in 2 fragments
            await ws.send([bytes([0xC1]) + bytes(31), bytes([0xC2]) + bytes(47), bytes([0xC3]) + bytes(15)])
            await ws.send([bytes([0xD1]) + bytes(31), bytes([0xD2]) + bytes(63)])
            await ws.send(bytes([0xE0]) + bytes(9))
            log("SENT fragment probe: [32,48,16] and [32,64], then 10 bytes")
            replied = False
            async for msg in ws:
                if isinstance(msg, bytes):
                    log("RECV binary", len(msg), msg[:40].hex(), full_range_note(msg))
                else:
                    log("RECV text", len(msg), "chars", len(msg.encode()), "utf8 bytes", repr(msg[:80]))
                await ws.send(msg)
                # reply-longer probe (2026-12-13): is a message received AFTER the client's send cut to the
                # length of that send? (Noise: the watch sent 32 bytes and got 32 of >= 96.) Random bytes,
                # each longer than what the client sent.
                if isinstance(msg, bytes) and not replied:
                    replied = True
                    for n in (96, 352, 33):
                        await ws.send(bytes([0xF0]) + os.urandom(n - 1))
                    log("SENT reply-longer probe after the client's", len(msg), "bytes: 96, 352, 33 random bytes")
        except websockets.ConnectionClosed as e:
            log("CLOSED", e.code, e.reason)
        log("END", ws.remote_address)

    async def run():
        async def on_tcp(conn):
            return None
        async with websockets.serve(handler, "0.0.0.0", a.port, max_size=2**20,
                                    process_request=lambda c, r: log("HTTP", c.remote_address, r.path) or None):
            log(f"listening on 0.0.0.0:{a.port}")
            await asyncio.Future()

    asyncio.run(run())


if __name__ == "__main__":
    main()
