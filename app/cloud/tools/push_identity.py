#!/usr/bin/env python3
"""Push the Muse Gadgets SDK pairing made on this Mac into the cloud relay.

Reads what `musegadget pair` (or mac_setup/mac_pair.py) saved in the SDK state
directory and POSTs it to  <relay URL>/k/<ADMIN_KEY>/setup.

  state dir : --state-dir, else $MUSEGADGET_STATE_DIR, else ~/.musegadget,
              else /var/lib/musegadget (the SDK's default)
  files     : pairing.json  (access_token, refresh_token, node_id, api_url_v2,
                             noise_host, preferred_vm_id, access_token_saved_at, ...)
              sdk_token     (optional; or $MUSEGADGET_SDK_TOKEN)
  admin key : $MUSE_RELAY_ADMIN_KEY, else asked for without echo

Plain Python 3, no extra packages. It never prints a token or the admin key.

IMPORTANT: the device tokens rotate. After pushing, only the relay may use
this pairing: stop any Mac bridge / `musegadget run` that uses the same state
directory, or the two will invalidate each other's refresh token.
"""

from __future__ import annotations

import argparse
import getpass
import ipaddress
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

PAIRING_FILE = "pairing.json"
SDK_TOKEN_FILE = "sdk_token"
SDK_TOKEN_ENV = "MUSEGADGET_SDK_TOKEN"
STATE_DIR_ENV = "MUSEGADGET_STATE_DIR"
SDK_TOKEN_RE = re.compile(r"mgst_[A-Za-z0-9_-]{42}[AEIMQUYcgkosw048]")
NODE_ID_RE = re.compile(r"[a-z]+-[0-9a-f]{6}")
# The fields the SDK stores in pairing.json (pair.py _verify_and_save) that the relay uses.
FIELDS = ("access_token", "refresh_token", "node_id", "api_url", "api_url_v2", "noise_host",
          "preferred_vm_id", "access_token_saved_at")


def state_dir(arg: str | None) -> Path:
    if arg:
        return Path(arg).expanduser()
    if os.environ.get(STATE_DIR_ENV):
        return Path(os.environ[STATE_DIR_ENV]).expanduser()
    home = Path("~/.musegadget").expanduser()
    return home if (home / PAIRING_FILE).exists() else Path("/var/lib/musegadget")


def die(msg: str) -> None:
    print(f"push_identity: {msg}", file=sys.stderr)
    sys.exit(1)


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", required=True, help="relay base URL, e.g. https://muse-cloud-relay.<you>.workers.dev")
    ap.add_argument("--state-dir", help="SDK state directory (default: see above)")
    ap.add_argument("--no-sdk-token", action="store_true", help="do not send the SDK token (mgst_...) even if present")
    ap.add_argument("--allow-http", action="store_true", help="allow http:// for a local test relay on 127.0.0.1 only")
    args = ap.parse_args()

    url = urllib.parse.urlsplit(args.url.rstrip("/"))
    if url.scheme != "https" and not (args.allow_http and url.scheme == "http" and is_loopback(url.hostname or "")):
        die("the relay URL must be https:// (http:// only for a local test relay with --allow-http)")

    directory = state_dir(args.state_dir)
    try:
        saved = json.loads((directory / PAIRING_FILE).read_text(encoding="utf-8"))
    except PermissionError:
        die(f"cannot read {directory / PAIRING_FILE} (try: sudo -E python3 {sys.argv[0]} ...)")
    except (OSError, ValueError):
        die(f"no pairing found in {directory} (pair first, or pass --state-dir)")
    if not isinstance(saved, dict) or not all(isinstance(saved.get(k), str) and saved[k].strip()
                                              for k in ("access_token", "refresh_token")):
        die("the saved pairing lacks device tokens; pair again")
    if not isinstance(saved.get("node_id"), str) or not NODE_ID_RE.fullmatch(saved["node_id"]):
        die("the saved pairing has no node id (made by an older SDK); pair again")

    body = {k: saved[k] for k in FIELDS if k in saved}
    sdk_token = None
    if not args.no_sdk_token:
        sdk_token = os.environ.get(SDK_TOKEN_ENV)
        if not sdk_token:
            try:
                sdk_token = (directory / SDK_TOKEN_FILE).read_text(encoding="utf-8")
            except OSError:
                sdk_token = None
        sdk_token = (sdk_token or "").strip() or None
        if sdk_token and not SDK_TOKEN_RE.fullmatch(sdk_token):
            die("the SDK token is not valid; copy it again from gadgets.muse.ai (or use --no-sdk-token)")
        if sdk_token:
            body["sdk_token"] = sdk_token

    admin = os.environ.get("MUSE_RELAY_ADMIN_KEY") or getpass.getpass("relay ADMIN_KEY: ")
    admin = admin.strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", admin):
        die("the admin key must be 16 to 128 letters, digits, '-' or '_'")

    target = f"{url.scheme}://{url.netloc}{url.path}/k/{admin}/setup"
    req = urllib.request.Request(target, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": "muse-push-identity/1"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            reply = json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        hint = " (wrong URL or admin key?)" if exc.code == 404 else ""
        try:
            detail = json.loads(exc.read()).get("error", "")
        except Exception:
            detail = ""
        die(f"the relay refused: HTTP {exc.code}{hint} {detail}".strip())
    except (urllib.error.URLError, OSError, ValueError) as exc:
        die(f"could not reach the relay: {type(exc).__name__}")

    print(f"state dir : {directory}")
    print(f"node id   : {saved['node_id']}")
    print(f"sdk token : {'sent' if sdk_token else 'none'}")
    print("reminder  : stop any Mac bridge using this pairing; the relay now rotates its tokens.")
    print("paired" if reply.get("paired") else f"unexpected reply: {sorted(reply)}")


if __name__ == "__main__":
    main()
