"""Step G4R: read fw0_para (storage 0x10000..0x18000) through the ROM-only read stub, without the vendor loader.

Why: in G4 the public leopard loader's card init ('is' sub=1) failed on this unit. The boot ROM booted from this
eMMC, so its own p_brom_card_read is the better reader. ../romstub holds the stub (C, 636 bytes), its emulation
against the public BROM and the host protocol (host_session.RomStubReader). This module only connects that host
protocol to adfu_ro's transport, so the real path gets the same protections as the loader path:

  * UsbTransport accepts only 10d6:10d6 and only with a RealDeviceApproval for step G4R (--real plus
    --i-have-user-approval-for-G4R);
  * every byte passes wire.OutboundGuard in profile "romstub": ROM CBWs only (inquiry, RAM write in the stub
    code/parameter window, RAM read in that window or the sector buffer, run at 0x2ff72001 only); RAM-write data
    must be the pinned stub image or a parameter block whose READ stays inside the requested sectors;
  * the stub image is checked against constants.ROMSTUB_SHA256 before the device is opened.

Session: inquiry (must be this unit's ROM string; nothing is written otherwise) -> stub upload + read-back ->
PING (public-ROM signature, else no READ) -> READ of every block twice in separate runs (the stub poisons its
buffer with a per-run pattern first, so the two reads cannot agree on stale bytes) -> RESET (stub writes
WD_CTL = 0x5f: watchdog reset, normal boot). RESET is sent from a finally block whenever the verified stub is in
RAM, whatever happened before.
"""
import datetime
import importlib.util
import os
import sys
import zlib

from . import __version__
from . import constants as C
from . import safety
from . import session as S
from . import verify as V
from . import wire as W
from .dumper import DumpOutput
from .transport import read_exact

RUN_IO_TIMEOUT_MS = 10000
GONE_TIMEOUT_S = 8.0

STUCK_TEXT = (
    "\n*** The watch may still be in ROM ADFU (10d6:10d6) or inside the stub. ***\n"
    "  * Do NOT unplug USB.\n"
    "  * If 10d6:10d6 is still listed and answers, end it with the exit PROVEN in G3 (loader in RAM, 'af' sub=1):\n"
    "      ../.venv/bin/python -E -s -m adfu_ro roundtrip --loader <adfus_u.bin> --real --i-have-user-approval-for-G3\n"
    "    (a real step: ask the owner first).\n"
    "  * If it does not answer (stub stuck with interrupts masked): power-key long press (8/12 s, UNPROVEN on\n"
    "    this unit) or let the battery drain. The stub has no storage write path.\n")


class RomReadError(Exception):
    pass


def romstub_dir():
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "romstub")


def default_stub_path():
    return os.path.join(romstub_dir(), "build", "romstub.bin")


def load_host_session():
    """Import ../romstub/host_session.py (offline host protocol, emulator-tested) under a private name."""
    name = "adfu_ro_romstub_host_session"
    if name in sys.modules:
        return sys.modules[name]
    path = os.path.join(romstub_dir(), "host_session.py")
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    sys.modules[name] = mod
    return mod


class TransportLink:
    """host_session's Link interface (write(bytes), read(n, timeout_ms)) on top of an adfu_ro Transport.
    Every write still goes through the transport's OutboundGuard."""

    def __init__(self, transport):
        self.t = transport

    def write(self, data):
        self.t.write(data, RUN_IO_TIMEOUT_MS)

    def read(self, n, timeout_ms=5000):
        return read_exact(self.t, n, timeout_ms)


def check_transport(t):
    g = getattr(t, "guard", None)
    if g is None or g.profile != "romstub" or g.stage != "rom" or g.allow_storage or g.policy is None:
        raise PermissionError("romread needs a transport whose outbound guard is in the romstub profile")


def run_session(t, stub, start, length, log=print, sleep=None, retries=2):
    """Talk to the ROM through transport t. Returns (data or None, info dict). Never raises for device errors:
    they are reported in info["error"]. The session is always ended (stub RESET) once the verified stub is in RAM.
    """
    check_transport(t)
    H = load_host_session()
    lba, count = start // C.SECTOR, length // C.SECTOR
    if (lba, lba + count) != t.guard.policy.sector_range:
        raise PermissionError("guard policy sector range does not match the requested range")
    kw = {} if sleep is None else {"sleep": sleep}
    reader = H.RomStubReader(TransportLink(t), stub, **kw)
    rom = S.RomClient(t, log)
    info = {"stub_written": False, "stub_verified": False, "reset_sent": False, "left_adfu": None,
            "error": None, "inquiry": None, "ping": None, "reads": []}
    data = None
    try:
        try:
            inq = rom.inquiry()
            info["inquiry"] = inq.hex()
            log("ROM inquiry: %r" % (inq,))
            if inq != C.ROM_INQUIRY_EXPECTED:
                raise RomReadError("ROM inquiry %r is not this unit's ROM %r; nothing written"
                                   % (inq, C.ROM_INQUIRY_EXPECTED))
            info["stub_written"] = True
            reader.upload()
            info["stub_verified"] = True
            log("stub written to 0x%08x (%d bytes), read back and verified" % (C.ROMSTUB_BASE, len(stub)))
            p = reader.ping()
            info["ping"] = {k: "0x%x" % p[k] for k in ("status", "entry_lr", "api_ptr", "flags", "run_flag_seen",
                                                       "version")}
            log("PING: entry_lr 0x%x api_ptr 0x%x flags 0x%x run_flag_seen 0x%x"
                % (p["entry_lr"], p["api_ptr"], p["flags"], p["run_flag_seen"]))
            if not reader.rom_ok:
                raise RomReadError("PING does not show the public-ROM signature (entry_lr 0x19f3, api_ptr 0x1a91, "
                                   "run flag 0xff cleared); READ refused")
            log("reading sectors 0x%x..0x%x (storage 0x%x..0x%x), every block twice"
                % (lba, lba + count, start, start + length))
            data = reader.read_range(lba, count, retries=retries,
                                     progress=lambda d, n: log("  %d/%d sectors agreed" % (d, n)))
        finally:
            _end(reader, t, info, log)
    except (H.RomStubError, RomReadError, S.SessionError, IOError, ValueError) as e:
        info["error"] = str(e)
        log("ROMREAD FAILED: %s" % e)
        data = None
    info["log"] = [list(map(lambda x: "0x%x" % x if isinstance(x, int) else str(x), e)) for e in reader.log]
    info["polls"] = sum(1 for e in reader.log if e[0] == "poll")
    info["mismatches"] = sum(1 for e in reader.log if e[0] == "mismatch")
    return data, info


def _end(reader, t, info, log):
    if not info["stub_verified"]:
        if info["stub_written"]:
            log("stub upload NOT verified: it is never run. The ROM stays in ADFU (no timeout once configured).")
        else:
            log("nothing was written. The ROM stays in ADFU (no timeout once configured).")
        log(STUCK_TEXT)
        return
    try:
        reader.leave()
        info["reset_sent"] = True
        log("RESET sent: the stub writes WD_CTL = 0x5f (watchdog reset, normal boot in ~10 s)")
    except Exception as e:                        # report, then the guidance below
        log("RESET could not be sent: %s" % e)
        log(STUCK_TEXT)
        return
    gone = t.wait_gone(GONE_TIMEOUT_S)
    info["left_adfu"] = gone
    if gone is False:
        log("10d6:10d6 is still listed %.0f s after RESET." % GONE_TIMEOUT_S)
        log(STUCK_TEXT)
    elif gone:
        log("10d6:10d6 left the bus after RESET")


def write_result(output, start, data, info, stub, verify_kwargs, log=print):
    """Finish <out> (mode 600, exclusive create, no clobber) and <out>.manifest.json (mode 600); return the
    verify report."""
    out = output.out
    output.sink(start, data)
    rep = V.verify(data, base=start, unwitnessed=[], **verify_kwargs)
    pr = verify_kwargs.get("param_raw")
    manifest = {
        "tool": "adfu_ro romread", "version": __version__, "step": "G4R",
        "created_utc": datetime.datetime.utcnow().replace(microsecond=0).isoformat() + "Z",
        "reader": "boot ROM p_brom_card_read via romstub (no vendor loader)",
        "stub": {"sha256": C.ROMSTUB_SHA256, "size": len(stub), "base": "0x%x" % C.ROMSTUB_BASE},
        "range": {"start": "0x%x" % start, "length": "0x%x" % len(data)},
        "sector_size": C.SECTOR, "session_ended_with_stub_reset": info["reset_sent"],
        "left_adfu_after_reset": info["left_adfu"], "rom_inquiry": info["inquiry"], "ping": info["ping"],
        "read_polls": info["polls"], "double_read_mismatches": info["mismatches"],
        "fully_witnessed": True, "unwitnessed_sectors": [],
        "witness": "each block read twice in separate stub runs; the stub fills its buffer with 0x5afe0000^seq "
                   "before each READ and the host rejects any sector still holding it",
        "param_raw_match": None if pr is None else data[:len(pr)] == pr and start == C.G4_START,
        "blocks": [{"address": "0x%08x" % start, "length": len(data), "crc32": "0x%08x" % zlib.crc32(data),
                    "reads": 2}],
        "verify": rep.as_dict(),
    }
    manifest = output.finish(manifest)
    log(rep.text())
    log("written: %s (sha256 %s)\nmanifest: %s" % (out, manifest["sha256"], output.manifest_path))
    return rep


def cmd_romread(args, log=print, transport=None, sleep=None):
    """CLI entry (cli.py). `transport` is for tests only (emulated ROM); it cannot be combined with --real."""
    from .cli import EXIT_OK, EXIT_DUMP_FAILED, EXIT_SESSION_NOT_ENDED, EXIT_VERIFY_FAILED, _verify_kwargs
    start, length = args.start, args.length
    approval = None
    if args.retries < 0 or args.retries > 4:
        raise safety.Refused("--retries must be 0..4")
    # 1. every check that needs no device; the approval comes last so a refusal never depends on hardware
    if transport is not None:
        if args.real or args.i_have_user_approval_for_G4R:
            raise safety.Refused("a test transport cannot be combined with --real or the approval flag")
        approval = None
        lo, hi = safety.G4R_SCOPE
        if start % C.SECTOR or length % C.SECTOR or length <= 0 or start < lo or start + length > hi:
            raise safety.Refused("romread range 0x%x+0x%x outside 0x%x..0x%x" % (start, length, lo, hi))
    out = safety.check_output_path(args.out)
    stub = safety.check_stub(args.stub)
    vkw = _verify_kwargs(args)
    if transport is None:
        approval = safety.approve_g4r(args.real, args.i_have_user_approval_for_G4R, start, length)
    policy = W.RomStubPolicy(stub, (start // C.SECTOR, (start + length) // C.SECTOR))
    log("adfu_ro %s romread 0x%08x+0x%x -> %s (%s)" % (__version__, start, length, out,
                                                    "REAL USB, approval G4R" if approval else "test transport"))
    log("guard: ROM CBWs only; RAM write 0x%x..0x%x (stub image / parameter blocks), RAM read also 0x%x..0x%x, "
        "run 0x%x only; READ sectors 0x%x..0x%x only" % (C.ROMSTUB_WRITE_WINDOW + C.ROMSTUB_READ_WINDOWS[1] +
                                                       (C.ROMSTUB_ENTRY,) + policy.sector_range))
    # 2. the output file (exclusive create, mode 600), then the transport
    output = DumpOutput(out, start)
    try:
        if transport is None:
            from .transport import UsbTransport
            t = UsbTransport(approval, wait_s=args.wait, log=log, romstub_policy=policy)
        else:
            t = transport
    except BaseException:
        os.unlink(output.abort("no device"))      # nothing was sent: drop the empty partial file
        raise
    try:
        data, info = run_session(t, stub, start, length, log=log, sleep=sleep, retries=args.retries)
    finally:
        t.close()
    ended = info["reset_sent"] and info["left_adfu"] is not False
    if data is None:
        log("(empty partial file kept: %s; it is NOT a valid read)" % output.abort(info["error"]))
        return EXIT_DUMP_FAILED if ended else EXIT_SESSION_NOT_ENDED
    rep = write_result(output, start, data, info, stub, vkw, log=log)
    if not ended:
        return EXIT_SESSION_NOT_ENDED
    return EXIT_VERIFY_FAILED if rep.failed else EXIT_OK
