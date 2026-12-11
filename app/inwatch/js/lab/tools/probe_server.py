"""Probe server for the emulator API probe: HTTP /hello, /tone.mp3 and a WS echo that logs the upgrade headers."""
import argparse, asyncio, threading, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from websockets.asyncio.server import serve

MP3 = b""

class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, *a):
        print("http", self.command, self.path, dict(self.headers), flush=True)
    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0); b = self.rfile.read(n)
        print("http POST body", b, flush=True)
        body = b'{"error":"unauthorized"}'
        self.send_response(401); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    def do_GET(self):
        body = MP3 if self.path == "/tone.mp3" else b"hello-from-probe"
        self.send_response(200)
        self.send_header("Content-Type", "audio/mpeg" if self.path == "/tone.mp3" else "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

async def ws_main(host, port):
    def pr(conn, req):
        print("ws upgrade", req.path, dict(req.headers), flush=True)
    async def handler(ws):
        async for m in ws:
            print("ws recv", type(m).__name__, len(m), (m[:16].hex() if isinstance(m, bytes) else m[:40]), flush=True)
            await ws.send(m)
            if isinstance(m, bytes):
                await ws.send(bytes(range(256)) * 300)  # 76800-byte binary
    async with serve(handler, host, port, process_request=pr, compression=None, max_size=None):
        print("probe ws ready", flush=True)
        await asyncio.Future()

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1"); ap.add_argument("--http", type=int); ap.add_argument("--ws", type=int); ap.add_argument("--mp3")
    a = ap.parse_args()
    MP3 = open(a.mp3, "rb").read()
    srv = ThreadingHTTPServer((a.host, a.http), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    asyncio.run(ws_main(a.host, a.ws))
