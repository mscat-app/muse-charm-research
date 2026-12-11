#!/usr/bin/env python3
"""Hand the Muse Gadgets SDK pairing made on this Mac over to the watch, once.

The in-watch Muse (museDirect, patched firmware) needs the device identity that
`musegadget pair` saved on the Mac (pairing.json, plus the optional sdk_token).
The watch app asks for it on its first call (life.js claimIdentity) at
  http://<a RELAYS host>:8766/muse-identity
This tool answers that request exactly once, then stops and renames the Mac's
pairing.json to pairing.handed-to-watch.json.

Why only once: the device tokens rotate on every refresh. Two owners would
invalidate each other's refresh token, so after the hand-over only the watch
may use this pairing (stop any `musegadget run`, Mac bridge or cloud relay that
uses the same state directory first).

Safety:
  * it serves for at most --window seconds (default 120) and to one request;
  * only to private-LAN / Tailscale addresses (the watch's requests arrive from
    the phone);
  * it never prints a token.

  python3 hand_identity_to_watch.py [--state-dir DIR] [--window 120] [--keep]
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PORT = 8766
FIELDS = ("access_token", "refresh_token", "node_id", "api_url_v2", "noise_host",
          "preferred_vm_id", "access_token_saved_at")


def state_dir(arg):
    if arg:
        return Path(arg).expanduser()
    if os.environ.get("MUSEGADGET_STATE_DIR"):
        return Path(os.environ["MUSEGADGET_STATE_DIR"]).expanduser()
    home = Path("~/.musegadget").expanduser()
    return home if (home / "pairing.json").exists() else Path("/var/lib/musegadget")


def private(addr: str) -> bool:
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return False
    cgnat = ip.version == 4 and ip.packed[0] == 100 and 64 <= ip.packed[1] < 128   # Tailscale range
    return ip.is_private or cgnat


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--state-dir")
    ap.add_argument("--window", type=int, default=120, help="seconds to wait for the watch")
    ap.add_argument("--keep", action="store_true", help="do not retire the Mac's pairing.json (testing only)")
    a = ap.parse_args()

    sd = state_dir(a.state_dir)
    pf = sd / "pairing.json"
    if not pf.exists():
        sys.exit(f"hand_identity: no pairing.json in {sd} (run `musegadget pair` first)")
    pairing = json.loads(pf.read_text())
    body = {k: pairing[k] for k in FIELDS if k in pairing}
    tok = os.environ.get("MUSEGADGET_SDK_TOKEN") or ((sd / "sdk_token").read_text().strip() if (sd / "sdk_token").exists() else "")
    if tok:
        body["sdk_token"] = tok
    if not body.get("access_token") or not body.get("refresh_token") or not body.get("node_id"):
        sys.exit("hand_identity: pairing.json lacks access_token / refresh_token / node_id")
    payload = json.dumps(body).encode()
    done = threading.Event()

    class H(BaseHTTPRequestHandler):
        def log_message(self, *args):  # no request logging (would show nothing secret, but keep it quiet)
            pass

        def do_GET(self):
            if self.path != "/muse-identity" or done.is_set() or not private(self.client_address[0]):
                self.send_response(404); self.end_headers(); return
            done.set()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            print(f"hand_identity: handed node {body['node_id']} to {self.client_address[0]}")

    srv = ThreadingHTTPServer(("0.0.0.0", PORT), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    print(f"hand_identity: waiting {a.window} s on port {PORT}. Call Muse on the watch now (button or crown).")
    ok = done.wait(a.window)
    srv.shutdown()
    if not ok:
        sys.exit("hand_identity: the watch did not ask in time; nothing was handed over")
    if not a.keep:
        pf.rename(sd / "pairing.handed-to-watch.json")
        print("hand_identity: the Mac's pairing.json is retired (pairing.handed-to-watch.json). Only the watch uses it now.")


if __name__ == "__main__":
    main()
