"""One read-only check: does the Muse VM accept a link from the OFFICIAL SDK with this pairing?

Reads a pairing file (never writes it, never refreshes or rotates tokens), asks the API for the VM list,
opens the Noise link once like the SDK does, waits until the session registers (or fails), and stops.
Prints only statuses and outcomes: no token, no VM id.

  SSL_CERT_FILE=~/.musegadget/ca.pem PYTHONPATH=<sdk>/linux/src python check_link_once.py PAIRING.json [--watch-ua]

--watch-ua sends the watch's User-Agent on the upgrade instead of the SDK's.
"""
import asyncio
import json
import logging
import sys

from musegadget import __version__
from musegadget import link_client
from musegadget.link_client import DeviceDescription, LinkSession
from musegadget.muse_api import api_root, fetch_vms_with_status
from musegadget.service import select_vm

WATCH_UA = "musegadget/0.1.0 (DT Ultra 4 Pro; Glyphix armv8m) QuickJS/2021-03-27"


async def main(path: str, watch_ua: bool) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    for name in ("websockets", "websockets.client"):
        logging.getLogger(name).setLevel(logging.WARNING)
    with open(path) as f:
        p = json.load(f)
    vms, status = fetch_vms_with_status(p["access_token"], api_root(p.get("api_url_v2") or ""))
    print(f"fetch_vms: HTTP {status}, {len(vms)} VM(s)")
    vm = select_vm(vms, p.get("preferred_vm_id"))
    if vm is None:
        print("no VM: stop")
        return 1
    if watch_ua:
        link_client.user_agent = lambda: WATCH_UA
    session = LinkSession(
        noise_host=p.get("noise_host") or "hatch.metaaivm.com",
        vm_id=vm["vm_id"] or vm["vm_name"], vm_auth_token=vm["vm_auth_token"],
        device=DeviceDescription(p["node_id"], "Muse watch check", __version__, {}),
        run_command=lambda *unused: {"ok": False, "error": "unsupported command"},
    )
    stop = asyncio.Event()
    run = asyncio.create_task(session.run(stop))
    reg = asyncio.create_task(session.registered.wait())
    done, _ = await asyncio.wait({run, reg}, timeout=30, return_when=asyncio.FIRST_COMPLETED)
    if reg in done:
        print("link: REGISTERED (the VM accepted the SDK link)")
    elif run in done:
        print(f"link: ended before registering: {run.result()}")
    else:
        print("link: no answer in 30 s")
    stop.set()
    try:
        outcome = await asyncio.wait_for(run, 10)
        print(f"outcome: {outcome}")
    except Exception as e:  # noqa: BLE001
        print(f"outcome: {type(e).__name__}")
    reg.cancel()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1], "--watch-ua" in sys.argv[2:])))
