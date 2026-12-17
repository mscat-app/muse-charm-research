#!/usr/bin/env python3
"""LAN relay for the watch's Muse Noise WebSocket (2026-12-13).

Through WearPro, wss:// messages from the Muse VM reach the watch cut to their first 32 bytes, while
plain ws:// messages of any size arrive whole. So the watch opens plain ws:// to this relay on the
home Wi-Fi, and the relay opens the real wss://hatch.metaaivm.com/v1/noise with the same headers
and passes every WebSocket message across whole, as one frame, both ways.

The Noise session stays end to end between the watch and the Muse: the relay sees only ciphertext.
The VM bearer (Authorization) passes through and is never logged or stored.

    ws://<mac>:PORT/<secret>/v1/noise?vm_id=...   ->   wss://hatch.metaaivm.com/v1/noise?vm_id=...

usage: noise_relay.py PORT SECRET_FILE LOGFILE
  SECRET_FILE holds a random path secret (the watch build carries the same one); anything else is 404.
Run with the SDK on PYTHONPATH (musegadget.tls / link_client: same TLS trust and redirect rules).
"""
import asyncio, hmac, http, os, sys, time

from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed, InvalidStatus

from musegadget import tls
from musegadget.link_client import _connect_within_origin, HANDSHAKE_TIMEOUT_S, PING_INTERVAL_S

UPSTREAM = os.environ.get("NOISE_RELAY_TEST_UPSTREAM") or "wss://hatch.metaaivm.com"  # override: local tests only
NOISE_PATH = "/v1/noise"
MAX_MSG = 8 * 1024 * 1024
FORWARD_HEADERS = ("Authorization", "User-Agent")

PORT, SECRET_FILE, LOG = int(sys.argv[1]), sys.argv[2], sys.argv[3]
SECRET = open(SECRET_FILE).read().strip()
assert len(SECRET) >= 16, "secret too short"
PREFIX = "/" + SECRET


def log(*parts):
    line = time.strftime("%H:%M:%S") + " " + " ".join(str(p) for p in parts)
    print(line, flush=True)
    fd = os.open(LOG, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    with os.fdopen(fd, "a") as f:
        f.write(line + "\n")


def upstream_url(path):
    """the hatch URL for a relay path, or None when the path is not ours"""
    if not hmac.compare_digest(path[:len(PREFIX)].encode(), PREFIX.encode()):
        return None
    rest = path[len(PREFIX):]
    if not (rest == NOISE_PATH or rest.startswith(NOISE_PATH + "?")):
        return None
    return UPSTREAM + rest


async def process_request(conn, request):
    url = upstream_url(request.path)
    if url is None:
        log("refused", conn.remote_address[0], "(wrong path)")
        return conn.respond(http.HTTPStatus.NOT_FOUND, "not found\n")
    headers = {k: request.headers[k] for k in FORWARD_HEADERS if k in request.headers}
    ua = headers.pop("User-Agent", None)
    t0 = time.monotonic()
    try:
        up = await _connect_within_origin()(
            url, additional_headers=headers, user_agent_header=ua, compression=None,
            open_timeout=HANDSHAKE_TIMEOUT_S, ping_interval=PING_INTERVAL_S, ping_timeout=PING_INTERVAL_S,
            max_size=MAX_MSG, ssl=tls.client_context() if url.startswith("wss:") else None)
    except InvalidStatus as e:
        status = e.response.status_code
        log("upstream refused the upgrade: HTTP", status, f"({int((time.monotonic() - t0) * 1000)} ms)")
        return conn.respond(http.HTTPStatus(status) if status in http.HTTPStatus._value2member_map_ else 502,
                            f"upstream HTTP {status}\n")
    except Exception as e:
        log("upstream connect failed:", type(e).__name__)
        return conn.respond(http.HTTPStatus.BAD_GATEWAY, "upstream connect failed\n")
    log("upstream open", f"({int((time.monotonic() - t0) * 1000)} ms)", "watch", conn.remote_address[0])
    conn.relay_upstream = up
    return None


async def pump(src, dst, name, stats):
    n = 0
    try:
        async for msg in src:
            n += 1
            stats[name] += len(msg)
            # sizes only (Noise ciphertext, nothing readable). All of them since 2026-12-13, when the watch
            # app stopped while the Muse's reply was coming in.
            if n <= 400:
                kind = "text" if isinstance(msg, str) else "binary"
                log(f"{name} #{n}: {kind} {len(msg)} bytes")
            await dst.send(msg)
    except ConnectionClosed:
        pass
    finally:
        stats[name + "_n"] = n


async def handler(ws):
    up = getattr(ws, "relay_upstream", None)
    if up is None:
        await ws.close(1011, "no upstream")
        return
    stats = {"vm->watch": 0, "watch->vm": 0}
    a = asyncio.create_task(pump(up, ws, "vm->watch", stats))
    b = asyncio.create_task(pump(ws, up, "watch->vm", stats))
    done, pending = await asyncio.wait({a, b}, return_when=asyncio.FIRST_COMPLETED)
    for t in pending:
        t.cancel()
    await asyncio.gather(*pending, return_exceptions=True)
    await up.close()
    await ws.close()
    log("closed:", {k: v for k, v in stats.items()}, "up close", up.close_code, "watch close", ws.close_code)


async def main():
    async with serve(handler, "0.0.0.0", PORT, process_request=process_request, compression=None,
                     max_size=MAX_MSG, ping_interval=None, server_header=None):
        log(f"noise relay listening on :{PORT} -> {UPSTREAM}{NOISE_PATH}")
        await asyncio.Future()


if __name__ == "__main__":
    asyncio.run(main())
