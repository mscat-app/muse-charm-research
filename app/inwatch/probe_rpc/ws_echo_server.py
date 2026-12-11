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
        hdrs = {k: ("<hidden>" if k.lower() == "authorization" else v) for k, v in req.headers.raw_items()}
        log("UPGRADE", ws.remote_address, req.path, json.dumps(hdrs, ensure_ascii=False))
        try:
            await ws.send("hello-from-mac")
            await ws.send(bytes([0x00, 0x01, 0x02, 0xFF, 0x80, 0x7F]) + b"binary-from-mac")
            log("SENT text + binary greeting")
            async for msg in ws:
                if isinstance(msg, bytes):
                    log("RECV binary", len(msg), msg[:32].hex())
                else:
                    log("RECV text", len(msg), repr(msg[:80]))
                await ws.send(msg)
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
