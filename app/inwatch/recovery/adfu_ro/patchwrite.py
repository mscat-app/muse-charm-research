"""Step G10 (ADFU route): write the patched fw0_sys blocks, or write the backup's bytes back, paced, block by block.

Basis: private_notes (a private note, a private note).

* Two pinned images: the backup's fw0_sys (constants.G8_SOURCE_SHA256, from the G5 dump) and the patched image
  (constants.G10_IMAGE_SHA256). They must differ in exactly constants.G10_BLOCKS; nothing else is ever written.
* direction "apply": backup -> patched, in G10_BLOCKS order (blob, version, header, require pointer last).
  direction "revert": patched -> backup, in the reverse order.
* Before a block is written it is read (witnessed). It must hold the "from" bytes (then it is written) or already
  the "to" bytes (then it is skipped, so an interrupted run can be repeated). Anything else stops the session
  before that block is touched.
* Every write is paced (canary.DataPhasePacer, the G8 limits), checked by a witnessed read-back and retried up to
  G8_MAX_REWRITES times.
* If a block cannot be completed, every block touched in this session is put back to its "from" bytes (reverse
  order, same checks), so the card ends either fully in the "to" state or fully in the "from" state.
* 'af' sub=1 in a finally path.

The write command itself is built only by canary.encode_canary_write (the one place allowed to).
"""
import hashlib
import os
import time

from . import __version__
from . import canary as K
from . import constants as C
from . import safety
from . import session as S
from . import wire as W
from .dumper import DumpError
from .restore import region_from_dump

EXIT_OK, EXIT_REFUSED, EXIT_NOT_WRITTEN, EXIT_SESSION_NOT_ENDED, EXIT_STOPPED = 0, 2, 3, 4, 6
EXIT_CARD_DIFFERS = 8            # a block holds neither the "from" nor the "to" bytes: nothing was written to it
EXIT_ROLLBACK_FAILED = 9         # stopped AND a touched block could not be put back: restore from the backup (G8)

DIRECTIONS = ("apply", "revert")


def load_image(raw):
    """The patched fw0_sys image, checked against the pinned sha256."""
    img = bytes(raw)
    if len(img) != C.G8_REGION[1] or hashlib.sha256(img).hexdigest() != C.G10_IMAGE_SHA256:
        raise safety.Refused("the patched image is not the pinned fw0_sys image (G10_IMAGE_SHA256)")
    return img


def changed_blocks(src, img):
    base = C.G8_REGION[0]
    return [(a, n) for (a, n) in C.G8_TARGETS if src[a - base:a - base + n] != img[a - base:a - base + n]]


class PatchWritePolicy:
    """Write policy for the g6 guard profile in step G10: only the pinned changed blocks, only the backup's or the
    patched image's bytes for that block, only after `is` sub=1, only paced, within a write budget."""

    pacer_required = True

    def __init__(self, codes, src, img, max_writes):
        if len(src) != C.G8_REGION[1] or hashlib.sha256(src).hexdigest() != C.G8_SOURCE_SHA256:
            raise W.ForbiddenOpcode("G10: backup bytes are not the pinned fw0_sys")
        if len(img) != C.G8_REGION[1] or hashlib.sha256(img).hexdigest() != C.G10_IMAGE_SHA256:
            raise W.ForbiddenOpcode("G10: patched bytes are not the pinned image")
        blocks = tuple(a for (a, n) in changed_blocks(src, img))
        if sorted(blocks) != sorted(C.G10_BLOCKS) or len(set(C.G10_BLOCKS)) != len(C.G10_BLOCKS):
            raise W.ForbiddenOpcode("G10: the images differ in %s, not in the pinned blocks"
                                    % ", ".join("0x%x" % a for a in blocks))
        self.codes = frozenset(codes)
        self.src, self.img = bytes(src), bytes(img)
        self.targets = C.G8_TARGETS
        self.allowed = {a: n for (a, n) in C.G8_TARGETS if a in C.G10_BLOCKS}
        self.max_writes = max_writes
        self.storage_bound = False
        self.write_count = 0
        self._armed = None
        self._payload = None
        self._cursor = None

    def part(self, which, address):
        n = self.allowed[address]
        o = address - C.G8_REGION[0]
        return (self.src if which == "backup" else self.img)[o:o + n]

    # observation (guard / session interface)
    def observe_command(self, op, sub, length, address):
        if op == b"is" and sub == C.STORAGE_SUB_CARD:
            self.storage_bound = True

    def observe_reply(self, address, length, data):
        pass

    def precheck(self, address, data):
        data = bytes(data)
        if address not in self.allowed or self.allowed[address] != len(data) or (address, len(data)) not in self.targets:
            raise W.ForbiddenOpcode("G10 write 0x%x+0x%x is not one of the pinned blocks" % (address, len(data)))
        if not self.storage_bound:
            raise W.ForbiddenOpcode("G10 write refused: no 'is' sub=1 in this session")
        if data != self.part("backup", address) and data != self.part("patched", address):
            raise W.ForbiddenOpcode("G10 write refused: payload is neither the backup nor the patched image at 0x%x"
                                    % address)
        if len(data) % C.G6_WRITE_XFER:
            raise W.ForbiddenOpcode("G10 write length not a multiple of the transfer size")
        if self.write_count >= self.max_writes:
            raise W.ForbiddenOpcode("G10 write budget (%d) used up" % self.max_writes)
        self._armed = (address, len(data), data)

    def check_command(self, pkt):
        if self._armed is None:
            raise W.ForbiddenOpcode("G10 guard: storage write without a precheck")
        if self._cursor is not None:
            raise W.ForbiddenOpcode("G10 guard: storage write inside a data phase")
        if bytes(pkt) != K.encode_canary_write(self._armed[0], self._armed[1], self.targets):
            raise W.ForbiddenOpcode("G10 guard: storage write does not match the checked block")
        if self.write_count >= self.max_writes:
            raise W.ForbiddenOpcode("G10 guard: write budget (%d) used up" % self.max_writes)
        self.write_count += 1
        self._payload = self._armed[2]
        self._armed = None
        self._cursor = 0
        return len(self._payload)

    def check_data(self, chunk):
        if self._cursor is None or self._payload is None:
            raise W.ForbiddenOpcode("G10 guard: data outside a write data phase")
        chunk = bytes(chunk)
        o = self._cursor
        if len(chunk) != C.G6_WRITE_XFER or chunk != self._payload[o:o + len(chunk)]:
            raise W.ForbiddenOpcode("G10 guard: data at +0x%x differs from the checked payload" % o)
        self._cursor = o + len(chunk)
        if self._cursor == len(self._payload):
            self._cursor = None

    def abort_data(self):
        self._cursor = None


def _write_block(loader, policy, a, want, make_pacer, clock, log, sleep, max_read_retries, rec):
    """Write `want` to block a with read-back and rewrites. True when the card holds `want`."""
    n = len(want)
    for attempt in range(1 + C.G8_MAX_REWRITES):
        pacer = make_pacer()
        r = K.send_paced_write(loader, policy, a, want, pacer=pacer, clock=clock, log=log)
        w = {"status": None if r["status"] is None else "0x%08x" % r["status"], "stopped": r["stopped"],
             "sent": r["sent"], "max_gap_ms": round(pacer.max_seen_gap * 1000, 2),
             "max_piece_idle_ms": round(pacer.max_seen_idle * 1000, 2)}
        rec.setdefault("writes", []).append(w)
        sleep(C.G6_SETTLE_S)
        if r["status"] != C.LOADER_STATUS_OK:
            loader.resync()
        back, _d = K.witnessed_read(loader, log, max_read_retries, block=(a, n))
        w["readback_equal"] = back == want
        if r["stopped"] or r["status"] != C.LOADER_STATUS_OK:
            log("block 0x%x: write %s (status %s)" % (a, r["stopped"] or "not acknowledged",
                                                     "none" if r["status"] is None else "0x%08x" % r["status"]))
            return False
        if back == want:
            return True
        log("block 0x%x: read-back differs after write %d" % (a, attempt + 1))
    return False


def run_patch_session(t, blob, policy, direction, make_pacer, result_out, meta, log=print, sleep=time.sleep,
                      clock=time.monotonic, max_read_retries=8):
    """G10 on transport t (guard profile g6 holding `policy`). Returns (exit code, result dict)."""
    if direction not in DIRECTIONS:
        raise ValueError("direction must be one of %s" % (DIRECTIONS,))
    if getattr(t, "guard", None) is None or t.guard.write_policy is not policy:
        raise PermissionError("G10 needs a transport whose guard holds this session's write policy")
    frm, to = ("backup", "patched") if direction == "apply" else ("patched", "backup")
    order = list(C.G10_BLOCKS) if direction == "apply" else list(reversed(C.G10_BLOCKS))
    rom, loader = S.RomClient(t, log), K._ObservedLoader(t, log, policy)
    state = {"started": False}
    res = {"outcome": "NOT_WRITTEN", "direction": direction, "blocks_total": len(order), "blocks_done": 0,
           "log": [], "rollback": None}
    touched = []                 # blocks this session attempted to write, in order
    ended = False
    exit_code = None
    try:
        try:
            S.start_loader(rom, blob, sleep=sleep, log=log, on_run=lambda: state.update(started=True))
            log("loader connected, info %s" % loader.connect().hex(" "))
            loader.storage_init_card()
            log("'is' sub=1: card bound. G10 %s: %d blocks (%s -> %s)" % (direction, len(order), frm, to))
            failed = False
            for i, a in enumerate(order):
                want, old = policy.part(to, a), policy.part(frm, a)
                rec = {"block": "0x%x" % a, "command_codes": bool(K.command_hazards(want, policy.codes))}
                res["log"].append(rec)
                before, _d = K.witnessed_read(loader, log, max_read_retries, block=(a, len(want)))
                if before == want:
                    rec["before"] = "ALREADY_TARGET"
                    res["blocks_done"] = i + 1
                    log("block 0x%x already holds the %s bytes: skipped" % (a, to))
                    continue
                if before != old:
                    rec["before"] = "DIFFERS"
                    log("block 0x%x holds neither the %s nor the %s bytes: stopping before writing it" % (a, frm, to))
                    res["outcome"] = "CARD_DIFFERS"
                    exit_code = EXIT_CARD_DIFFERS
                    failed = True
                    break
                rec["before"] = frm.upper()
                if res["outcome"] == "NOT_WRITTEN":
                    res["outcome"] = "IN_PROGRESS"
                touched.append(a)
                if not _write_block(loader, policy, a, want, make_pacer, clock, log, sleep, max_read_retries, rec):
                    res["outcome"] = "STOPPED"
                    exit_code = EXIT_STOPPED
                    failed = True
                    break
                res["blocks_done"] = i + 1
                log("G10: block 0x%x written and verified (%d / %d)" % (a, i + 1, len(order)))
            if not failed:
                final = []
                for a in order:
                    back, _d = K.witnessed_read(loader, log, max_read_retries, block=(a, policy.allowed[a]))
                    final.append(back == policy.part(to, a))
                res["final_check"] = all(final)
                res["outcome"] = "DONE" if all(final) else "FINAL_CHECK_FAILED"
                if not all(final):
                    exit_code = EXIT_STOPPED
                    failed = True
            if failed and touched:
                rb = {"blocks": [], "ok": True}
                res["rollback"] = rb
                log("G10: putting the %d touched block(s) back to the %s bytes" % (len(touched), frm))
                for a in reversed(touched):
                    old = policy.part(frm, a)
                    r2 = {"block": "0x%x" % a}
                    rb["blocks"].append(r2)
                    now, _d = K.witnessed_read(loader, log, max_read_retries, block=(a, len(old)))
                    if now == old:
                        r2["result"] = "UNCHANGED"
                        continue
                    ok = _write_block(loader, policy, a, old, make_pacer, clock, log, sleep, max_read_retries, r2)
                    r2["result"] = "RESTORED" if ok else "FAILED"
                    rb["ok"] = rb["ok"] and ok
                if not rb["ok"]:
                    exit_code = EXIT_ROLLBACK_FAILED
                    res["outcome"] = "ROLLBACK_FAILED"
        finally:
            sleep(C.G6_SETTLE_S)
            ended = S.safe_end(loader, log) if state["started"] else False
    except (K.CanaryError, DumpError, S.SessionError, IOError, ValueError) as e:
        log("G10 STOPPED: %s" % e)
        res["error"] = str(e)
        if res["outcome"] in ("IN_PROGRESS", "DONE"):
            res["outcome"] = "STOPPED"
    res["session_ended_with_af1"] = ended
    res["write_count"] = policy.write_count
    K._excl_write(result_out, K._json(dict(meta, **res)), "w")
    log("result: %s" % result_out)
    if res["outcome"] not in ("DONE", "NOT_WRITTEN"):
        log("\n*** G10 %s: %s. The G5 backup holds every byte of fw0_sys (adfu_ro restore / patch --direction revert). "
            "Do NOT unplug USB if the session did not end. Re-read 0x0..0x480000 before anything else. ***\n"
            % (direction, res["outcome"]))
    if state["started"] and not ended:
        return EXIT_SESSION_NOT_ENDED, res
    if res["outcome"] == "DONE":
        return EXIT_OK, res
    if exit_code is not None:
        return exit_code, res
    return (EXIT_NOT_WRITTEN if res["outcome"] == "NOT_WRITTEN" else EXIT_STOPPED), res


def cmd_patch(args, log=print, transport_factory=None, sleep=None, clock=None):
    """CLI entry (G10). transport_factory(policy) is for tests only (mock); never with --real."""
    mock_opts = bool(args.mock_loader_sha256)
    if args.real and (mock_opts or transport_factory is not None or args.mock_budget_ms is not None):
        raise safety.Refused("--mock-* options and test transports cannot be combined with --real")
    if args.loader_patch != "dt-emmc":
        raise safety.Refused("G10 needs --loader-patch dt-emmc")
    if args.direction not in DIRECTIONS:
        raise safety.Refused("--direction must be apply or revert")
    result_out = safety.check_output_path(args.out)
    if args.real:
        if C.G8_IDLE_BUDGET_MS is None:
            raise safety.Refused("G10 on hardware needs the G8a measurement (constants.G8_IDLE_BUDGET_MS is unset)")
        budget = C.G8_IDLE_BUDGET_MS
    else:
        budget = args.mock_budget_ms if args.mock_budget_ms is not None else 200.0
    with open(args.source, "rb") as f:
        src = region_from_dump(f.read())
    with open(args.image, "rb") as f:
        img = load_image(f.read())
    expected = args.mock_loader_sha256.lower() if mock_opts else C.LEOPARD_LOADER_SHA256
    blob = safety.check_loader(args.loader, expected)
    if hashlib.sha256(blob).hexdigest() == C.LEOPARD_LOADER_SHA256:
        blob = safety.patch_loader(blob, args.loader_patch)
    codes = K.dispatcher_codes(blob)
    approval = safety.approve_g10(args.real, args.i_have_user_approval_for_G10)
    n = len(C.G10_BLOCKS)
    policy = PatchWritePolicy(codes, src, img, max_writes=2 * n * (1 + C.G8_MAX_REWRITES))
    clock = clock or time.monotonic
    make_pacer = lambda: K.DataPhasePacer.from_budget_ms(budget, clock)       # noqa: E731
    meta = {"tool": "adfu_ro", "version": __version__, "step": "G10", "direction": args.direction,
            "approval_step": approval.step if approval else None, "region": ["0x%x" % v for v in C.G8_REGION],
            "source_sha256": C.G8_SOURCE_SHA256, "image_sha256": C.G10_IMAGE_SHA256,
            "blocks": ["0x%x" % a for a in C.G10_BLOCKS], "idle_budget_ms": budget,
            "pacer_fraction": C.G8_PACER_FRACTION}
    log("adfu_ro %s patch (G10 %s): fw0_sys blocks %s -> %s (%s)"
        % (__version__, args.direction, ", ".join(meta["blocks"]), result_out,
           "REAL USB, approval G10" if approval else "mock"))
    if approval is not None:
        from .transport import UsbTransport
        t = UsbTransport(approval, wait_s=args.wait, log=log, write_policy=policy)
        sleep = time.sleep
    elif transport_factory is not None:
        t = transport_factory(policy)
    else:
        from .mock import MockDevice, MockTransport
        start = src if args.direction == "apply" else img
        disk = bytearray(C.G8_REGION[0] + C.G8_REGION[1])
        disk[C.G8_REGION[0]:] = start
        t = MockTransport(MockDevice(bytes(disk)), profile="g6", write_policy=policy)
        log("mock: synthetic eMMC holding the %s fw0_sys" % ("backup's" if args.direction == "apply" else "patched"))
    meta["transport"] = t.kind
    try:
        rc, _res = run_patch_session(t, blob, policy, args.direction, make_pacer, result_out, meta, log=log,
                                     sleep=sleep or (lambda s: None), clock=clock, max_read_retries=args.max_retries)
    finally:
        t.close()
    return rc
