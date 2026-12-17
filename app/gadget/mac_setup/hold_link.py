"""Test: does a link that stays up keep the Muse VM awake?

Reads a pairing file (never writes it, never refreshes or rotates tokens). Tries to link every 15 s
until the VM accepts (up to --wait-min minutes; wake it from the Muse app meanwhile), then keeps the
link up for --hold-min minutes, logging once a minute. If the link drops it tries again every 30 s
and logs what the VM answers. Prints only times, statuses and outcomes: no token, no VM id.

  SSL_CERT_FILE=~/.musegadget/ca.pem PYTHONPATH=<sdk>/linux/src python hold_link.py PAIRING.json [--wait-min 10] [--hold-min 60]
"""
import asyncio
import json
import logging
import sys
import time

from musegadget import __version__
from musegadget.link_client import DeviceDescription, LinkSession
from musegadget.muse_api import api_root, fetch_vms_with_status
from musegadget.service import select_vm


def say(msg: str) -> None:
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def arg(name: str, default: float) -> float:
    a = sys.argv[2:]
    return float(a[a.index(name) + 1]) if name in a else default


async def link_once(p: dict):
    """Open one link. Returns (session, stop, run) once registered, or None after logging why not."""
    vms, status = fetch_vms_with_status(p["access_token"], api_root(p.get("api_url_v2") or ""))
    vm = select_vm(vms, p.get("preferred_vm_id"))
    if vm is None:
        say(f"fetch_vms: HTTP {status}, no VM")
        return None
    session = LinkSession(
        noise_host=p.get("noise_host") or "hatch.metaaivm.com",
        vm_id=vm["vm_id"] or vm["vm_name"], vm_auth_token=vm["vm_auth_token"],
        device=DeviceDescription(p["node_id"], "Muse watch keep-awake test", __version__, {}),
        run_command=lambda *unused: {"ok": False, "error": "unsupported command"},
    )
    stop = asyncio.Event()
    run = asyncio.create_task(session.run(stop))
    reg = asyncio.create_task(session.registered.wait())
    done, _ = await asyncio.wait({run, reg}, timeout=30, return_when=asyncio.FIRST_COMPLETED)
    reg.cancel()
    if reg in done:
        return session, stop, run
    stop.set()
    why = "no answer in 30 s"
    if run in done:
        e = run.exception()
        why = f"{type(e).__name__}: {str(e)[:80]}" if e else f"ended: {run.result()}"
    else:
        try:
            await asyncio.wait_for(run, 10)
        except Exception:  # noqa: BLE001
            pass
    say(f"not linked ({why})")
    return None


async def main(path: str) -> int:
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    with open(path) as f:
        p = json.load(f)
    wait_s, hold_s = arg("--wait-min", 10) * 60, arg("--hold-min", 60) * 60
    t0 = time.monotonic()
    say(f"waiting up to {wait_s / 60:.0f} min for the VM to accept a link")
    cur = None
    while cur is None:
        cur = await link_once(p)
        if cur is None:
            if time.monotonic() - t0 > wait_s:
                say("VM never accepted: stop")
                return 1
            await asyncio.sleep(15)
    say("LINKED: holding the link")
    h0 = time.monotonic()
    last_note = h0
    while time.monotonic() - h0 < hold_s:
        _, stop, run = cur
        await asyncio.wait({run}, timeout=5)
        now = time.monotonic()
        if run.done():
            e = run.exception()
            say(f"link dropped after {(now - h0) / 60:.1f} min ({type(e).__name__ if e else run.result()})")
            cur = None
            while cur is None and time.monotonic() - h0 < hold_s:
                await asyncio.sleep(30)
                cur = await link_once(p)
            if cur:
                say("LINKED again")
            continue
        if now - last_note >= 60:
            say(f"still linked, {(now - h0) / 60:.0f} min")
            last_note = now
    if cur:
        _, stop, run = cur
        stop.set()
        try:
            await asyncio.wait_for(run, 10)
        except Exception:  # noqa: BLE001
            pass
    say("hold finished")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1])))
