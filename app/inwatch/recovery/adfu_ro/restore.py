"""Step G8 (ADFU variant): rehearse writing fw0_sys back from the backup, block by block, paced.

Basis: private_notes

* Source: the G5 dump (0x0..0x480000). Only fw0_sys (constants.G8_REGION) is used, and only if its sha256 equals
  constants.G8_SOURCE_SHA256 (the fw0_sys of the verified G5 dump = stock 1.77.1 app.bin).
* Rehearsal only: before a block is written it is read (witnessed) and must already equal the backup, so a clean
  run changes no byte. A block that differs stops the session (a real restore is a separate, later decision).
* Every write is paced (canary.DataPhasePacer, limits = G8_PACER_FRACTION of the G8a budget): if the host could
  not keep feeding the data phase it stops sending, so the loader can never parse payload bytes as commands even
  though fw0_sys holds loader command codes (447 16-aligned slots in 41 blocks).
* Blocks without command codes go first, then the others. One block per write, settle, witnessed read-back,
  up to G8_MAX_REWRITES rewrites, stop at the first problem, 'af' sub=1 in a finally path.

The write command itself is built only by canary.encode_canary_write (the one place allowed to).
"""
import hashlib
import json
import os
import time

from . import __version__
from . import canary as K
from . import constants as C
from . import safety
from . import session as S
from . import wire as W
from .dumper import DumpError

EXIT_OK, EXIT_REFUSED, EXIT_NOT_WRITTEN, EXIT_SESSION_NOT_ENDED, EXIT_STOPPED = 0, 2, 3, 4, 6
EXIT_CARD_DIFFERS = 8            # rehearsal precondition failed: the card does not hold the backup's bytes


def region_from_dump(dump):
    """fw0_sys bytes from a 0x0-based dump, checked against the pinned sha256."""
    a, n = C.G8_REGION
    if len(dump) < a + n:
        raise safety.Refused("the source dump is %d bytes; it must cover 0x0..0x%x" % (len(dump), a + n))
    src = bytes(dump[a:a + n])
    if hashlib.sha256(src).hexdigest() != C.G8_SOURCE_SHA256:
        raise safety.Refused("fw0_sys in the source dump does not match the pinned sha256 (not the G5 backup)")
    return src


def block_order(src, codes):
    """Targets without loader command codes first, then the others (stable order inside each group)."""
    base = C.G8_REGION[0]
    plain, risky = [], []
    for (a, n) in C.G8_TARGETS:
        (risky if K.command_hazards(src[a - base:a - base + n], codes) else plain).append((a, n))
    return plain, risky


class RestoreWritePolicy:
    """Write policy for the g6 guard profile in step G8: only G8_TARGETS, only the backup's bytes for that block,
    only after `is` sub=1, only paced, within a write budget."""

    pacer_required = True

    def __init__(self, codes, src, max_writes):
        if len(src) != C.G8_REGION[1] or hashlib.sha256(src).hexdigest() != C.G8_SOURCE_SHA256:
            raise W.ForbiddenOpcode("G8 source bytes are not the pinned fw0_sys")
        self.codes = frozenset(codes)
        self.src = bytes(src)
        self.targets = C.G8_TARGETS
        self.max_writes = max_writes
        self.storage_bound = False
        self.write_count = 0
        self._armed = None
        self._payload = None
        self._cursor = None

    def part(self, address, length):
        o = address - C.G8_REGION[0]
        return self.src[o:o + length]

    # observation (guard / session interface)
    def observe_command(self, op, sub, length, address):
        if op == b"is" and sub == C.STORAGE_SUB_CARD:
            self.storage_bound = True

    def observe_reply(self, address, length, data):
        pass

    def precheck(self, address, data):
        data = bytes(data)
        if (address, len(data)) not in self.targets:
            raise W.ForbiddenOpcode("G8 write 0x%x+0x%x is not a fw0_sys block" % (address, len(data)))
        if not self.storage_bound:
            raise W.ForbiddenOpcode("G8 write refused: no 'is' sub=1 in this session")
        if data != self.part(address, len(data)):
            raise W.ForbiddenOpcode("G8 write refused: payload differs from the backup at 0x%x" % address)
        if len(data) % C.G6_WRITE_XFER:
            raise W.ForbiddenOpcode("G8 write length not a multiple of the transfer size")
        if self.write_count >= self.max_writes:
            raise W.ForbiddenOpcode("G8 write budget (%d) used up" % self.max_writes)
        self._armed = (address, len(data))

    def check_command(self, pkt):
        if self._armed is None:
            raise W.ForbiddenOpcode("G8 guard: storage write without a precheck")
        if self._cursor is not None:
            raise W.ForbiddenOpcode("G8 guard: storage write inside a data phase")
        if bytes(pkt) != K.encode_canary_write(self._armed[0], self._armed[1], self.targets):
            raise W.ForbiddenOpcode("G8 guard: storage write does not match the checked block")
        if self.write_count >= self.max_writes:
            raise W.ForbiddenOpcode("G8 guard: write budget (%d) used up" % self.max_writes)
        self.write_count += 1
        self._payload = self.part(*self._armed)
        self._armed = None
        self._cursor = 0
        return len(self._payload)

    def check_data(self, chunk):
        if self._cursor is None or self._payload is None:
            raise W.ForbiddenOpcode("G8 guard: data outside a write data phase")
        chunk = bytes(chunk)
        o = self._cursor
        if len(chunk) != C.G6_WRITE_XFER or chunk != self._payload[o:o + len(chunk)]:
            raise W.ForbiddenOpcode("G8 guard: data at +0x%x differs from the backup" % o)
        self._cursor = o + len(chunk)
        if self._cursor == len(self._payload):
            self._cursor = None

    def abort_data(self):
        self._cursor = None


def run_restore_session(t, blob, policy, make_pacer, result_out, meta, log=print, sleep=time.sleep,
                        clock=time.monotonic, max_read_retries=8, limit_blocks=None):
    """G8 rehearsal on transport t (guard profile g6 holding `policy`). Returns (exit code, result dict)."""
    if getattr(t, "guard", None) is None or t.guard.write_policy is not policy:
        raise PermissionError("G8 needs a transport whose guard holds this session's write policy")
    rom, loader = S.RomClient(t, log), K._ObservedLoader(t, log, policy)
    plain, risky = block_order(policy.src, policy.codes)
    order = (plain + risky)[:limit_blocks] if limit_blocks else plain + risky
    state = {"started": False}
    res = {"outcome": "NOT_WRITTEN", "blocks_total": len(order), "blocks_done": 0,
           "blocks_with_command_codes": len(risky), "log": []}
    ended = False
    exit_code = None
    try:
        try:
            S.start_loader(rom, blob, sleep=sleep, log=log, on_run=lambda: state.update(started=True))
            log("loader connected, info %s" % loader.connect().hex(" "))
            loader.storage_init_card()
            log("'is' sub=1: card bound. %d blocks to rehearse (%d without command codes first, then %d with)"
                % (len(order), len(plain), len(risky)))
            for i, blk in enumerate(order):
                a, n = blk
                want = policy.part(a, n)
                rec = {"block": "0x%x" % a, "length": n, "command_codes": bool(K.command_hazards(want, policy.codes))}
                res["log"].append(rec)
                before, _d = K.witnessed_read(loader, log, max_read_retries, block=blk)
                if before != want:
                    rec["before"] = "DIFFERS"
                    res["outcome"] = "CARD_DIFFERS_FROM_BACKUP"
                    exit_code = EXIT_CARD_DIFFERS
                    log("block 0x%x on the card differs from the backup: rehearsal stops before writing it" % a)
                    break
                ok = False
                for attempt in range(1 + C.G8_MAX_REWRITES):
                    pacer = make_pacer()
                    r = K.send_paced_write(loader, policy, a, want, pacer=pacer, clock=clock, log=log)
                    rec.setdefault("writes", []).append(
                        {"status": None if r["status"] is None else "0x%08x" % r["status"], "stopped": r["stopped"],
                         "sent": r["sent"], "max_gap_ms": round(pacer.max_seen_gap * 1000, 2),
                         "max_piece_idle_ms": round(pacer.max_seen_idle * 1000, 2)})
                    if res["outcome"] == "NOT_WRITTEN":
                        res["outcome"] = "IN_PROGRESS"
                    sleep(C.G6_SETTLE_S)
                    if r["status"] != C.LOADER_STATUS_OK:
                        loader.resync()
                    back, _d = K.witnessed_read(loader, log, max_read_retries, block=blk)
                    same = back == want
                    rec["writes"][-1]["readback_equal"] = same
                    if r["stopped"] or r["status"] != C.LOADER_STATUS_OK:
                        log("block 0x%x: write %s (status %s); block %s the backup: stopping"
                            % (a, r["stopped"] or "not acknowledged",
                               "none" if r["status"] is None else "0x%08x" % r["status"],
                               "still equals" if same else "DIFFERS FROM"))
                        break
                    if same:
                        ok = True
                        break
                    log("block 0x%x: read-back differs from the backup after write %d" % (a, attempt + 1))
                if not ok:
                    res["outcome"] = "STOPPED"
                    exit_code = EXIT_STOPPED
                    break
                res["blocks_done"] = i + 1
                if (i + 1) % 16 == 0 or i + 1 == len(order):
                    log("G8: %d / %d blocks written and verified" % (i + 1, len(order)))
            else:
                res["outcome"] = "VERIFIED"
        finally:
            sleep(C.G6_SETTLE_S)
            ended = S.safe_end(loader, log) if state["started"] else False
    except (K.CanaryError, DumpError, S.SessionError, IOError, ValueError) as e:
        log("G8 STOPPED: %s" % e)
        res["error"] = str(e)
        if res["outcome"] in ("IN_PROGRESS", "VERIFIED"):
            res["outcome"] = "STOPPED"
    res["session_ended_with_af1"] = ended
    res["write_count"] = policy.write_count
    K._excl_write(result_out, K._json(dict(meta, **res)), "w")
    log("result: %s" % result_out)
    if res["outcome"] not in ("VERIFIED", "NOT_WRITTEN"):
        log("\n*** G8: stopped after %d of %d blocks. The backup (G5 dump) holds every byte of fw0_sys; do NOT "
            "unplug USB if the session did not end. Re-read 0x0..0x480000 before anything else. ***\n"
            % (res["blocks_done"], len(order)))
    if state["started"] and not ended:
        return EXIT_SESSION_NOT_ENDED, res
    if res["outcome"] == "VERIFIED":
        return EXIT_OK, res
    if exit_code is not None:
        return exit_code, res
    return (EXIT_NOT_WRITTEN if res["outcome"] == "NOT_WRITTEN" else EXIT_STOPPED), res


def cmd_restore(args, log=print, transport_factory=None, sleep=None, clock=None):
    """CLI entry (G8 rehearsal). transport_factory(policy) is for tests only (mock); never with --real."""
    mock_opts = bool(args.mock_loader_sha256)
    if args.real and (mock_opts or transport_factory is not None or args.mock_budget_ms is not None):
        raise safety.Refused("--mock-* options and test transports cannot be combined with --real")
    if args.loader_patch != "dt-emmc":
        raise safety.Refused("G8 needs --loader-patch dt-emmc")
    result_out = safety.check_output_path(args.out)
    if args.real:
        if C.G8_IDLE_BUDGET_MS is None:
            raise safety.Refused("G8 on hardware needs the G8a measurement (constants.G8_IDLE_BUDGET_MS is unset)")
        budget = C.G8_IDLE_BUDGET_MS
    else:
        budget = args.mock_budget_ms if args.mock_budget_ms is not None else 200.0
    if args.limit_blocks is not None and not 1 <= args.limit_blocks <= len(C.G8_TARGETS):
        raise safety.Refused("--limit-blocks must be 1..%d" % len(C.G8_TARGETS))
    with open(args.source, "rb") as f:
        src = region_from_dump(f.read())
    expected = args.mock_loader_sha256.lower() if mock_opts else C.LEOPARD_LOADER_SHA256
    blob = safety.check_loader(args.loader, expected)
    if hashlib.sha256(blob).hexdigest() == C.LEOPARD_LOADER_SHA256:
        blob = safety.patch_loader(blob, args.loader_patch)
    codes = K.dispatcher_codes(blob)
    approval = safety.approve_g8(args.real, args.i_have_user_approval_for_G8)
    n_blocks = args.limit_blocks or len(C.G8_TARGETS)
    policy = RestoreWritePolicy(codes, src, max_writes=n_blocks * (1 + C.G8_MAX_REWRITES))
    clock = clock or time.monotonic
    make_pacer = lambda: K.DataPhasePacer.from_budget_ms(budget, clock)       # noqa: E731
    meta = {"tool": "adfu_ro", "version": __version__, "step": "G8", "mode": "rehearsal",
            "approval_step": approval.step if approval else None, "region": ["0x%x" % v for v in C.G8_REGION],
            "source_sha256": C.G8_SOURCE_SHA256, "idle_budget_ms": budget, "pacer_fraction": C.G8_PACER_FRACTION}
    log("adfu_ro %s restore (G8 rehearsal): fw0_sys 0x%x+0x%x from %s -> %s (%s)"
        % (__version__, C.G8_REGION[0], C.G8_REGION[1], os.path.basename(args.source), result_out,
           "REAL USB, approval G8" if approval else "mock"))
    if approval is not None:
        from .transport import UsbTransport
        t = UsbTransport(approval, wait_s=args.wait, log=log, write_policy=policy)
        sleep = time.sleep
    elif transport_factory is not None:
        t = transport_factory(policy)
    else:
        from .mock import MockDevice, MockTransport
        img = bytearray(C.G8_REGION[0] + C.G8_REGION[1])
        img[C.G8_REGION[0]:] = src
        t = MockTransport(MockDevice(bytes(img)), profile="g6", write_policy=policy)
        log("mock: synthetic eMMC holding the backup's fw0_sys")
    meta["transport"] = t.kind
    try:
        rc, _res = run_restore_session(t, blob, policy, make_pacer, result_out, meta, log=log,
                                       sleep=sleep or (lambda s: None), clock=clock,
                                       max_read_retries=args.max_retries, limit_blocks=args.limit_blocks)
    finally:
        t.close()
    return rc
