"""Command line.

  dump         read a storage range (default 0x0+0x480000) through the leopard loader. Mock by default.
  verify       verify a dump file offline (no device).
  plan         print the exact command sequence a dump sends (runs against the mock).
  end-session  real device only: drain and send 'af' sub=1 to a loader left running by an aborted session.
  roundtrip    G3: enter/leave check (loader in RAM, 'af' sub=1), no storage access.
  romread      G4R: read 0x10000..0x18000 with the boot ROM's own card read through ../romstub (no loader),
               each block twice, then the stub's RESET (watchdog reset). Real USB only with --real AND
               --i-have-user-approval-for-G4R; offline it is rehearsed by the emulated-ROM tests.
  canary       G6: write-path canary on ONE fixed block (0xd480000+0x4000, runtimelog): witnessed read, save,
               write the SAME bytes back, witnessed read-back, 'af' sub=1. Mock by default; real USB only with
               --real AND --i-have-user-approval-for-G6 AND --loader-patch dt-emmc.

Real USB is used only with --real AND exactly one of --i-have-user-approval-for-G4 / -G5, and the range
must lie inside that step's scope (G4: 0x10000..0x18000, G5: 0x0..0xd500000). Decoy reads (read-only) may
also touch the fixed addresses in constants.DEFAULT_DECOY_SEEDS.
"""
import argparse
import datetime
import json
import os
import sys
import tempfile

from . import __version__
from . import constants as C
from . import safety
from . import session as S
from .dumper import DumpError, Dumper, DumpOutput
from .transport import DeviceGone, TransportError
from . import verify as V

EXIT_OK, EXIT_REFUSED, EXIT_DUMP_FAILED, EXIT_SESSION_NOT_ENDED, EXIT_VERIFY_FAILED = 0, 2, 3, 4, 5


def _int(s):
    return int(s, 0)


def _read_opt(path):
    if not path:
        return None
    with open(path, "rb") as f:
        return f.read()


def _mock_transport(args, log):
    from .fakeimage import build_image
    from .mock import MockDevice, MockTransport
    if args.mock_image:
        with open(args.mock_image, "rb") as f:
            image = bytearray(f.read())
        log("mock: eMMC image from %s (%d bytes)" % (args.mock_image, len(image)))
    else:
        image = build_image(size=args.mock_size)
        log("mock: synthetic eMMC image, %d bytes (DT partition layout, fake contents)" % len(image))
    dev = MockDevice(image, packet_limit=args.mock_packet_limit)
    for spec in args.mock_stale or []:
        a, n = spec.split(":")
        dev.fail_reads[int(a, 0)] = int(n, 0)
    return dev, MockTransport(dev)


def _verify_kwargs(args):
    exp = None if args.no_expect_acpt_crc else args.expect_acpt_crc
    return dict(expected_acpt_crc=exp, param_raw=_read_opt(args.param_raw), stock_app=_read_opt(args.stock_app),
                stock_mbrec=_read_opt(args.stock_mbrec))


# ------------------------------------------------------------------ dump
def cmd_dump(args, log=print):
    # 1. pure argument / file checks: nothing touches a device before all of these pass
    start, length = args.start, args.length
    if start < 0 or start % C.SECTOR or length % C.SECTOR or length <= 0 or start + length > C.U32_LIMIT:
        raise safety.Refused("start and length must be multiples of 512, start >= 0, inside 32 bits")
    if args.max_retries < 0:
        raise safety.Refused("--max-retries must be >= 0")
    if args.real and (args.mock_image or args.mock_stale or args.mock_loader_sha256 or args.mock_packet_limit):
        raise safety.Refused("--mock-* options cannot be combined with --real")
    out = safety.check_output_path(args.out)
    expected = C.LEOPARD_LOADER_SHA256
    if args.mock_loader_sha256:
        expected = args.mock_loader_sha256.lower()
    blob = safety.check_loader(args.loader, expected)
    if getattr(args, "loader_patch", None):
        blob = safety.patch_loader(blob, args.loader_patch)
    approval = safety.approve_real(args.real, args.i_have_user_approval_for_G4, args.i_have_user_approval_for_G5,
                                   start, length)
    vkw = _verify_kwargs(args)
    scope = safety.read_scope(approval, start, length)
    # build the dumper now: argument errors must surface before the loader runs
    dumper = Dumper(None, start, length, max_retries=args.max_retries, log=log, decoy_scope=scope)

    log("adfu_ro %s dump 0x%08x+0x%x -> %s (%s)" % (__version__, start, length, out,
                                                  "REAL USB, approval %s" % approval.step if approval else "mock"))
    log("every rs command (targets, decoys, probes) stays inside 0x%x..0x%x" % scope)
    # 2. transport
    if approval is None:
        dev, t = _mock_transport(args, log)
    else:
        from .transport import UsbTransport
        dev, t = None, UsbTransport(approval, wait_s=args.wait, log=log)

    output = DumpOutput(out, start)
    rom = S.RomClient(t, log)
    loader = S.LoaderClient(t, log)
    state = {"started": False}
    ok = False
    ended = False
    dumper.loader = loader

    def _mark_started():
        state["started"] = True                 # from the run CBW on, the loader may be running

    try:
        try:
            S.start_loader(rom, blob, sleep=(lambda s: None) if approval is None else __import__("time").sleep,
                           log=log, on_run=_mark_started)
            info = loader.connect()
            log("loader connected, info %s" % info.hex(" "))
            loader.storage_init_card()
            log("'is' sub=1: card/eMMC bound (status 0xAA)")
            dumper.run(output.sink)
            ok = True
        finally:
            ended = S.safe_end(loader, log) if state["started"] else False
    except (DumpError, S.SessionError, IOError, ValueError) as e:   # IOError: transport, bad CSW/frames
        partial = output.abort(str(e))
        log("DUMP FAILED: %s\n(partial data kept in %s; it is NOT a valid dump)" % (e, partial))
        if state["started"] and not ended:
            return EXIT_SESSION_NOT_ENDED
        return EXIT_DUMP_FAILED
    finally:
        t.close()
    if not ok:
        return EXIT_DUMP_FAILED
    manifest = {
        "tool": "adfu_ro", "version": __version__,
        "created_utc": datetime.datetime.utcnow().replace(microsecond=0).isoformat() + "Z",
        "transport": t.kind, "approval_step": approval.step if approval else None,
        "loader": {"file": os.path.basename(args.loader), "sha256": expected},
        "range": {"start": "0x%x" % start, "length": "0x%x" % length},
        "block_size": C.BLOCK, "sector_size": C.SECTOR, "session_ended_with_af1": ended,
        "read_scope": {"start": "0x%x" % scope[0], "end": "0x%x" % scope[1]},
        "stats": dumper.stats, "decoy_addresses": ["0x%x" % a for a in sorted(dumper.decoys_used)],
        "fully_witnessed": not dumper.unwitnessed,
        "unwitnessed_sectors": ["0x%x" % a for a in dumper.unwitnessed],
        "blocks": [{"address": "0x%08x" % b["address"], "length": b["length"], "crc32": "0x%08x" % b["crc32"],
                    "reads": b["reads"], "unwitnessed_sectors": b["unwitnessed_sectors"]} for b in dumper.blocks],
    }
    with open(output.partial, "rb") as f:
        data = f.read()
    rep = V.verify(data, base=start, unwitnessed=dumper.unwitnessed, **vkw)
    manifest["verify"] = rep.as_dict()
    manifest = output.finish(manifest)
    log(rep.text())
    log("dump written: %s (sha256 %s)\nmanifest: %s" % (out, manifest["sha256"], output.manifest_path))
    log("stats: %s" % json.dumps(dumper.stats, sort_keys=True))
    if not ended:
        return EXIT_SESSION_NOT_ENDED
    return EXIT_VERIFY_FAILED if rep.failed else EXIT_OK


# ------------------------------------------------------------------ verify
def cmd_verify(args, log=print):
    with open(args.file, "rb") as f:
        data = f.read()
    manifest = V.load_manifest(args.manifest) if args.manifest else None
    base = args.base
    if manifest and base is None:
        base = int(manifest["range"]["start"], 0)
    rep = V.verify(data, base=base or 0, manifest=manifest, **_verify_kwargs(args))
    log(json.dumps(rep.as_dict(), indent=1) if args.json else rep.text())
    return EXIT_VERIFY_FAILED if rep.failed else EXIT_OK


# ------------------------------------------------------------------ plan
def cmd_plan(args, log=print):
    """Run a mock dump of a small range and print the recorded command sequence."""
    from .fakeimage import build_fake_loader, build_image
    from .mock import MockDevice, MockTransport
    with tempfile.TemporaryDirectory() as d:
        lp = os.path.join(d, "loader.bin")
        blob = build_fake_loader()
        with open(lp, "wb") as f:
            f.write(blob)
        dev = MockDevice(build_image())
        t = MockTransport(dev)
        rom, loader = S.RomClient(t, lambda m: None), S.LoaderClient(t, lambda m: None)
        S.start_loader(rom, blob, sleep=lambda s: None, log=lambda m: None)
        loader.connect()
        loader.storage_init_card()
        Dumper(loader, args.start, args.length, log=lambda m: None,
               decoy_scope=safety.read_scope(None, args.start, args.length)).run(lambda a, b: None)
        S.safe_end(loader, lambda m: None)
    log("Command sequence for a dump of 0x%x+0x%x (mock run, fake loader of %d bytes):" %
        (args.start, args.length, len(blob)))
    prev, count = None, 0
    for r in dev.log:
        key = (r["stage"], r["op"], r.get("sub"))
        if key == prev:
            count += 1
            continue
        if prev:
            log("  %-6s %-9s %s x%d" % (prev[0], prev[1], "" if prev[2] is None else "sub=%d" % prev[2], count))
        prev, count = key, 1
    if prev:
        log("  %-6s %-9s %s x%d" % (prev[0], prev[1], "" if prev[2] is None else "sub=%d" % prev[2], count))
    ops = sorted({r["op"] for r in dev.log if r["stage"] == "loader"})
    log("loader opcodes used: %s; device end state: %s" % (", ".join(ops), dev.state))
    return EXIT_OK


# ------------------------------------------------------------------ end-session
def cmd_end_session(args, log=print):
    if not args.real:
        raise safety.Refused("end-session only makes sense with --real (and an approval flag)")
    approval = safety.approve_real(True, args.i_have_user_approval_for_G4, args.i_have_user_approval_for_G5)
    from .transport import UsbTransport
    # the guard starts in the loader stage: only the handshake frames, is/rs/af can be sent
    t = UsbTransport(approval, wait_s=args.wait, log=log, guard_stage="loader")
    try:
        loader = S.LoaderClient(t, log)
        loader.connected = True                    # assume the earlier session completed the handshake
        return EXIT_OK if S.safe_end(loader, log) else EXIT_SESSION_NOT_ENDED
    except DeviceGone as e:
        log("device gone: %s" % e)
        return EXIT_SESSION_NOT_ENDED
    finally:
        t.close()


# ------------------------------------------------------------------ G3 round trip
def cmd_roundtrip(args, log=print, transport=None):
    """PLAN step G3 on a Mac: the ROM's own 11 s timeout is disabled once the host configures the device
    (SET_CONFIGURATION writes [0x2ff60aa8], ROM 0x5a90; timeout check 0x1814), so the session is ended
    explicitly: load the leopard loader into RAM, handshake, 'af' sub=1 (watchdog reset). No 'is', no 'rs':
    the outbound guard refuses them for this session. `transport` is for tests only."""
    blob = safety.check_loader(args.loader, args.mock_loader_sha256.lower() if args.mock_loader_sha256
                               else C.LEOPARD_LOADER_SHA256)
    if getattr(args, "loader_patch", None):
        blob = safety.patch_loader(blob, args.loader_patch)
    if transport is None:
        approval = safety.approve_g3(args.real, args.i_have_user_approval_for_G3)
        from .transport import UsbTransport
        t = UsbTransport(approval, wait_s=args.wait, log=log)
    else:
        if args.real:
            raise safety.Refused("test transport cannot be combined with --real")
        t = transport
    rom = S.RomClient(t, log)
    loader = S.LoaderClient(t, log)
    state = {"started": False}
    try:
        try:
            S.start_loader(rom, blob, sleep=__import__("time").sleep if transport is None else (lambda s: None),
                           log=log, on_run=lambda: state.update(started=True))
            info = loader.connect()
            log("loader connected, info %s" % info.hex(" "))
        except (S.SessionError, IOError, ValueError) as e:
            log("round trip problem: %s" % e)
            if not state["started"]:
                log("loader NOT started: the watch is still in ROM ADFU (no timeout once configured). "
                    "Exit: power-key long press or battery drain; or retry this command.")
                return EXIT_SESSION_NOT_ENDED
        ended = S.safe_end(loader, log)
        return EXIT_OK if ended else EXIT_SESSION_NOT_ENDED
    finally:
        t.close()


# ------------------------------------------------------------------ G4R ROM-only stub read
def cmd_romread(args, log=print, transport=None, sleep=None):
    from . import romread
    if args.stub is None:
        args.stub = romread.default_stub_path()
    return romread.cmd_romread(args, log=log, transport=transport, sleep=sleep)


# ------------------------------------------------------------------ G6 write-path canary
def cmd_canary(args, log=print, transport_factory=None, sleep=None):
    from . import canary
    return canary.cmd_canary(args, log=log, transport_factory=transport_factory, sleep=sleep)


# ------------------------------------------------------------------ G8a / G8
def cmd_measure(args, log=print, transport_factory=None, sleep=None, clock=None):
    from . import canary
    return canary.cmd_measure(args, log=log, transport_factory=transport_factory, sleep=sleep, clock=clock)


def cmd_restore(args, log=print, transport_factory=None, sleep=None, clock=None):
    from . import restore
    return restore.cmd_restore(args, log=log, transport_factory=transport_factory, sleep=sleep, clock=clock)


def cmd_patch(args, log=print, transport_factory=None, sleep=None, clock=None):
    from . import patchwrite
    return patchwrite.cmd_patch(args, log=log, transport_factory=transport_factory, sleep=sleep, clock=clock)


# ------------------------------------------------------------------ parser
def _add_real(p):
    p.add_argument("--real", action="store_true", help="use real USB (10d6:10d6 only). Default: mock")
    p.add_argument("--i-have-user-approval-for-G4", dest="i_have_user_approval_for_G4", action="store_true",
                   help="PLAN step G4 approved by the owner (range 0x10000..0x18000)")
    p.add_argument("--i-have-user-approval-for-G5", dest="i_have_user_approval_for_G5", action="store_true",
                   help="PLAN step G5 approved by the owner (range inside 0x0..0xd500000)")
    p.add_argument("--wait", type=float, default=0.0, help="real only: seconds to poll for 10d6:10d6")


def _add_verify_opts(p):
    p.add_argument("--expect-acpt-crc", type=_int, default=C.ACPT_EXPECTED_CRC)
    p.add_argument("--no-expect-acpt-crc", action="store_true", help="only check internal ACPT consistency")
    p.add_argument("--param-raw", help="compare 0x10000.. with this param_raw.bin (G4)")
    p.add_argument("--stock-app", help="compare fw0_sys with this stock app.bin")
    p.add_argument("--stock-mbrec", help="compare fw0_boot with this decompressed stock mbrec")


def build_parser():
    ap = argparse.ArgumentParser(prog="python3 -m adfu_ro", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd")
    sub.required = True
    p = sub.add_parser("dump")
    p.add_argument("--loader", required=True, help="leopard adfus_u.bin (checked by sha256)")
    p.add_argument("--loader-patch", choices=sorted(C.LOADER_PATCHES),
                   help="apply a named in-memory patch to the verified loader (dt-emmc: DT's eMMC pins)")
    p.add_argument("--out", required=True, help="new regular file (must not exist)")
    p.add_argument("--start", type=_int, default=C.DEFAULT_START)
    p.add_argument("--length", type=_int, default=C.DEFAULT_LENGTH)
    p.add_argument("--max-retries", type=int, default=8)
    _add_real(p)
    _add_verify_opts(p)
    p.add_argument("--mock-image", help="mock only: use this file as the fake eMMC")
    p.add_argument("--mock-size", type=_int, default=0x500000, help="mock only: synthetic image size")
    p.add_argument("--mock-stale", action="append", metavar="ADDR:COUNT",
                   help="mock only: the card read at ADDR fails COUNT times (stale buffer)")
    p.add_argument("--mock-packet-limit", type=int, help="mock only: max bytes per IN transfer (e.g. 64)")
    p.add_argument("--mock-loader-sha256", help="mock only: accept a test loader with this sha256")
    p.set_defaults(f=cmd_dump)
    p = sub.add_parser("verify")
    p.add_argument("file")
    p.add_argument("--base", type=_int, default=None, help="storage address of the first byte (default 0 or "
                                                           "the manifest's start)")
    p.add_argument("--manifest")
    p.add_argument("--json", action="store_true")
    _add_verify_opts(p)
    p.set_defaults(f=cmd_verify)
    p = sub.add_parser("plan")
    p.add_argument("--start", type=_int, default=C.G4_START)
    p.add_argument("--length", type=_int, default=C.G4_LENGTH)
    p.set_defaults(f=cmd_plan)
    p = sub.add_parser("roundtrip", help="G3: enter/leave check, loader in RAM + 'af' sub=1, no storage access")
    p.add_argument("--loader", required=True, help="leopard adfus_u.bin (checked by sha256)")
    p.add_argument("--loader-patch", choices=sorted(C.LOADER_PATCHES))
    p.add_argument("--real", action="store_true")
    p.add_argument("--i-have-user-approval-for-G3", dest="i_have_user_approval_for_G3", action="store_true")
    p.add_argument("--wait", type=float, default=0.0, help="seconds to poll for 10d6:10d6")
    p.add_argument("--mock-loader-sha256", help=argparse.SUPPRESS)
    p.set_defaults(f=cmd_roundtrip)
    p = sub.add_parser("end-session")
    _add_real(p)
    p.set_defaults(f=cmd_end_session)
    p = sub.add_parser("romread", help="G4R: read fw0_para via the ROM-only stub (no loader), then stub RESET")
    p.add_argument("--stub", default=None, help="romstub/build/romstub.bin (checked by sha256; default: that path)")
    p.add_argument("--out", required=True, help="new regular file (must not exist), written mode 600")
    p.add_argument("--start", type=_int, default=C.G4_START, help="hard limit: inside 0x10000..0x18000")
    p.add_argument("--length", type=_int, default=C.G4_LENGTH)
    p.add_argument("--retries", type=int, default=2, help="extra double reads after a mismatch (0..4)")
    p.add_argument("--real", action="store_true", help="use real USB (10d6:10d6 only)")
    p.add_argument("--i-have-user-approval-for-G4R", dest="i_have_user_approval_for_G4R", action="store_true",
                   help="PLAN step G4R (ROM-only stub read of 0x10000..0x18000) approved by the owner")
    p.add_argument("--wait", type=float, default=0.0, help="seconds to poll for 10d6:10d6")
    _add_verify_opts(p)
    p.set_defaults(f=cmd_romread)
    p = sub.add_parser("canary", help="G6: read 0xd480000+0x4000 (witnessed), save it, write the SAME bytes back, "
                                      "verify by witnessed read-back, 'af' sub=1. No address options exist.")
    p.add_argument("--loader", required=True, help="leopard adfus_u.bin (checked by sha256)")
    p.add_argument("--loader-patch", choices=sorted(C.LOADER_PATCHES), help="required: dt-emmc")
    p.add_argument("--out", required=True, help="new file for the original block (mode 600); also writes "
                                                "<out>.manifest.json before the write and <out>.result.json")
    p.add_argument("--max-retries", type=int, default=8, help="extra reads per witnessed block read (0..16)")
    p.add_argument("--real", action="store_true", help="use real USB (10d6:10d6 only). Default: mock")
    p.add_argument("--i-have-user-approval-for-G6", dest="i_have_user_approval_for_G6", action="store_true",
                   help="PLAN step G6 (write-path canary on 0xd480000+0x4000) approved by the owner")
    p.add_argument("--i-have-user-approval-for-G6b", dest="i_have_user_approval_for_G6b", action="store_true",
                   help="PLAN step G6b approved: write the proof pattern once, verify, restore the original")
    p.add_argument("--prove-persistence", action="store_true",
                   help="mock rehearsal of G6b (on hardware use --i-have-user-approval-for-G6b)")
    p.add_argument("--wait", type=float, default=0.0, help="real only: seconds to poll for 10d6:10d6")
    p.add_argument("--mock-loader-sha256", help=argparse.SUPPRESS)
    p.set_defaults(f=cmd_canary)

    p = sub.add_parser("measure", help="G8a: on 0xd480000+0x4000 (the G6 block) send the proof pattern but stop "
                                       "part-way and time the loader's status 3 (nothing is written); restores the "
                                       "witnessed original if anything unexpected happens. No address options.")
    p.add_argument("--loader", required=True, help="leopard adfus_u.bin (checked by sha256)")
    p.add_argument("--loader-patch", choices=sorted(C.LOADER_PATCHES), help="required: dt-emmc")
    p.add_argument("--out", required=True, help="new file for the original block (mode 600) + manifest + result")
    p.add_argument("--max-retries", type=int, default=8, help="extra reads per witnessed block read (0..16)")
    p.add_argument("--real", action="store_true", help="use real USB (10d6:10d6 only). Default: mock")
    p.add_argument("--i-have-user-approval-for-G8a", dest="i_have_user_approval_for_G8a", action="store_true",
                   help="PLAN step G8a (receive-timeout measurement) approved by the owner")
    p.add_argument("--wait", type=float, default=0.0, help="real only: seconds to poll for 10d6:10d6")
    p.add_argument("--mock-loader-sha256", help=argparse.SUPPRESS)
    p.set_defaults(f=cmd_measure)

    p = sub.add_parser("restore", help="G8 rehearsal: write fw0_sys back from the G5 backup, block by block, "
                                       "paced, only where the card already holds the backup's bytes; verify each "
                                       "block (witnessed); 'af' sub=1.")
    p.add_argument("--loader", required=True, help="leopard adfus_u.bin (checked by sha256)")
    p.add_argument("--loader-patch", choices=sorted(C.LOADER_PATCHES), help="required: dt-emmc")
    p.add_argument("--source", required=True, help="the G5 dump (0x0..0x480000); fw0_sys is checked by sha256")
    p.add_argument("--out", required=True, help="new file for the result (JSON, mode 600)")
    p.add_argument("--limit-blocks", type=int, help="only the first N blocks of the order (trial runs)")
    p.add_argument("--max-retries", type=int, default=8, help="extra reads per witnessed block read (0..16)")
    p.add_argument("--real", action="store_true", help="use real USB (10d6:10d6 only). Default: mock")
    p.add_argument("--i-have-user-approval-for-G8", dest="i_have_user_approval_for_G8", action="store_true",
                   help="PLAN step G8 (fw0_sys rehearsal write) approved by the owner")
    p.add_argument("--wait", type=float, default=0.0, help="real only: seconds to poll for 10d6:10d6")
    p.add_argument("--mock-loader-sha256", help=argparse.SUPPRESS)
    p.add_argument("--mock-budget-ms", type=float, help=argparse.SUPPRESS)
    p.set_defaults(f=cmd_restore)

    p = sub.add_parser("patch", help="G10: write the patched fw0_sys blocks (--direction apply) or the backup's bytes "
                                     "back (--direction revert), only the pinned blocks, paced, verified (witnessed); "
                                     "a failed run puts touched blocks back; 'af' sub=1.")
    p.add_argument("--direction", required=True, choices=["apply", "revert"])
    p.add_argument("--loader", required=True, help="leopard adfus_u.bin (checked by sha256)")
    p.add_argument("--loader-patch", choices=sorted(C.LOADER_PATCHES), help="required: dt-emmc")
    p.add_argument("--source", required=True, help="the G5 dump (0x0..0x480000); fw0_sys is checked by sha256")
    p.add_argument("--image", required=True, help="the patched fw0_sys image (checked by sha256)")
    p.add_argument("--out", required=True, help="new file for the result (JSON, mode 600)")
    p.add_argument("--max-retries", type=int, default=8, help="extra reads per witnessed block read (0..16)")
    p.add_argument("--real", action="store_true", help="use real USB (10d6:10d6 only). Default: mock")
    p.add_argument("--i-have-user-approval-for-G10", dest="i_have_user_approval_for_G10", action="store_true",
                   help="PLAN step G10 (patched fw0_sys write, or its revert) approved by the owner")
    p.add_argument("--wait", type=float, default=0.0, help="real only: seconds to poll for 10d6:10d6")
    p.add_argument("--mock-loader-sha256", help=argparse.SUPPRESS)
    p.add_argument("--mock-budget-ms", type=float, help=argparse.SUPPRESS)
    p.set_defaults(f=cmd_patch)
    return ap


def main(argv=None, log=print):
    args = build_parser().parse_args(argv)
    try:
        return args.f(args, log=log)
    except safety.Refused as e:
        log("REFUSED: %s" % e)
        return EXIT_REFUSED
    except (RuntimeError, PermissionError, TransportError) as e:   # pyusb missing, no/several devices
        log("ERROR before any loader traffic: %s" % e)
        return EXIT_REFUSED
    except ValueError as e:                                         # includes wire.ForbiddenOpcode
        log("REFUSED (internal check): %s" % e)
        return EXIT_REFUSED


if __name__ == "__main__":
    sys.exit(main())
