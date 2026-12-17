"""Step G6: write-path canary. The ONLY module of the package that can build a storage-write command.

Static basis: private_notes (leopard loader, VA = 0x2ff70000 + off):
  * write handler 0x2ff74e18: [4:8] length, [8:12] BYTE address (same unit as `rs`, the card write 0x2ff72f60 uses
    addr>>9 exactly like the card read 0x2ff72e24); the data phase is received into the SAME 0x4000-byte buffer
    0x2ff7e510 that `rs` reads into, in chunks of min(length, 0x4000); a short receive -> status 3 and no write for
    that chunk; otherwise ONE status `AA 00 00 00` after the last chunk. The driver's return value is discarded
    (0x2ff74eba), so the status says nothing about the card: every write is verified by a witnessed read-back.
  * card write 0x2ff72e48: CMD25 + DMA, then CMD12; no CMD23, no erase, no CMD13 busy poll afterwards.
  * the erase command is never needed (the eMMC needs no erase before a write) and stays forbidden.

Session (cmd_canary): ROM -> loader (dt-emmc patch) -> handshake -> `is` sub=1 -> witnessed read of the ONE
allow-listed block constants.G6_TARGET -> original bytes + manifest saved (mode 600, exclusive) BEFORE any write
-> the SAME bytes written to the SAME address -> settle -> witnessed read-back (fresh buffer model: after a write the
loader buffer already holds exactly those bytes, so a failed read would look like success) -> compare; on a
verified mismatch up to G6_MAX_REWRITES rewrites of the original -> `af` sub=1 in a finally path.

Guards: transport guard profile "g6" (wire.OutboundGuard) with CanaryWritePolicy: one target, a write budget, the
exact 16-byte command, and a data phase byte-identical to the bytes this session read twice from that block.
"""
import datetime
import hashlib
import json
import os
import struct
import time
import zlib

from . import __version__
from . import constants as C
from . import safety
from . import session as S
from . import wire as W
from .dumper import DumpError, Dumper
from .transport import PartialRead, TransportError, read_exact

WRITE_OPCODE = b"ws"            # the only occurrence in the package (tests/test_source_scan.py checks this)

EXIT_OK, EXIT_REFUSED, EXIT_NOT_WRITTEN, EXIT_SESSION_NOT_ENDED, EXIT_WRITE_UNVERIFIED = 0, 2, 3, 4, 6
EXIT_NOT_PERSISTED = 7          # G6b: the proof pattern did not stick; the block still holds its original bytes


def proof_pattern(n):
    """G6b proof pattern (2026-12-12): every byte has bit 7 set (never an ASCII loader command code) and depends on
    its offset and sector, so a lost, shifted or partial write is visible in the witnessed read-back."""
    return bytes(0x80 | ((k * 31 + (k >> 9) * 97 + 0x5A) & 0x7F) for k in range(n))

RESTORE_TEXT = (
    "\n*** G6: the canary block 0x%x+0x%x may NOT hold its original bytes. ***\n"
    "  * Do NOT unplug USB while the loader may still run (see any 'session not ended' text above).\n"
    "  * The block is in runtimelog (a runtime log area); nothing else was addressed by this session.\n"
    "  * Restore sources: %s (the witnessed original of this block, sha256 %s, saved before the write)\n"
    "    and the G5 dump (0x0..0x480000) for everything it covers, if any other damage is ever suspected.\n"
    "  * Writing it back needs a separate, approved restore step (not part of this tool yet).\n")


class CanaryError(Exception):
    pass


class _ProofDone(Exception):
    """Internal: G6b ended early because the proof write did not stick (nothing to restore)."""


def encode_canary_write(address, length, targets=C.G6_TARGETS):
    """The 16-byte storage-write command, only for an allow-listed (address, length). `targets` must be one of the
    two fixed allow-lists in constants (G6_TARGETS, G8_TARGETS); nothing else is accepted."""
    if targets is not C.G6_TARGETS and targets is not C.G8_TARGETS:
        raise W.ForbiddenOpcode("unknown write allow-list")
    if type(address) is not int or type(length) is not int or (address, length) not in targets:
        raise W.ForbiddenOpcode("storage write 0x%r+0x%r is not on the allow-list" % (address, length))
    return WRITE_OPCODE + struct.pack("<HIII", 0, length, address, 0)


class DataPhaseStalled(Exception):
    """The host stopped feeding a write's data phase (pacer limit); nothing more was sent."""


class DataPhasePacer:
    """Host-side watchdog for a write's data phase (steps G8a/G8).

    The loader receives in LOADER_RX_SUBCHUNK pieces with a cumulative idle budget per piece; if it runs out, the
    loader returns status 3 and parses the host's LATER bytes as commands. The pacer is consulted before every
    transfer: if the gap since the previous transfer, or the idle time summed over the current piece, exceeds its
    limits, it raises DataPhaseStalled and the caller sends nothing more. The limits are a fraction of the budget
    measured in G8a, so the loader cannot time out while the host is still sending."""

    def __init__(self, max_gap_s, max_idle_s, clock=time.monotonic, piece=C.LOADER_RX_SUBCHUNK):
        if not (0 < max_gap_s <= max_idle_s):
            raise ValueError("pacer limits must satisfy 0 < max_gap <= max_idle")
        self.max_gap_s, self.max_idle_s, self.clock, self.piece = max_gap_s, max_idle_s, clock, piece
        self.last = None
        self.pos = 0
        self.idle = 0.0
        self.max_seen_gap = 0.0
        self.max_seen_idle = 0.0

    @classmethod
    def from_budget_ms(cls, budget_ms, clock=time.monotonic, fraction=C.G8_PACER_FRACTION):
        lim = budget_ms * fraction / 1000.0
        return cls(lim, lim, clock)

    def start(self):
        self.last, self.pos, self.idle = self.clock(), 0, 0.0

    def before(self):
        now = self.clock()
        gap = now - self.last
        if self.pos % self.piece == 0:
            self.idle = 0.0
        self.idle += gap
        self.max_seen_gap = max(self.max_seen_gap, gap)
        self.max_seen_idle = max(self.max_seen_idle, self.idle)
        if gap > self.max_gap_s or self.idle > self.max_idle_s:
            raise DataPhaseStalled("gap %.3f s / idle %.3f s in this piece at +0x%x (limits %.3f / %.3f s)"
                                   % (gap, self.idle, self.pos, self.max_gap_s, self.max_idle_s))

    def after(self, n):
        self.last = self.clock()
        self.pos += n


def send_paced_write(loader, policy, address, data, pacer=None, stop_after=None, status_timeout_ms=None,
                     clock=time.monotonic, log=print):
    """One storage write with a pacer (G8) or a deliberate early stop (G8a measurement).

    Returns a dict: status (int or None), sent (bytes sent), stopped ("pacer" | "deliberate" | "transport" | None),
    wait_s (time from the last transfer to the status). After a deliberate stop with no status the data phase stays
    open in the guard, so the caller may still finish it (G8a fallback, finish_data_phase)."""
    if getattr(policy, "pacer_required", False) and pacer is None:
        raise W.ForbiddenOpcode("this write policy only allows paced writes")
    policy.precheck(address, data)
    t = loader.t
    t.write(encode_canary_write(address, len(data), policy.targets))
    res = {"status": None, "sent": 0, "stopped": None, "wait_s": None}
    if pacer is not None:
        pacer.start()
    last = clock()
    try:
        for off in range(0, len(data), C.G6_WRITE_XFER):
            if stop_after is not None and off >= stop_after:
                res["stopped"] = "deliberate"
                break
            if pacer is not None:
                pacer.before()
            t.write(data[off:off + C.G6_WRITE_XFER], C.G8_XFER_TIMEOUT_MS)
            if pacer is not None:
                pacer.after(C.G6_WRITE_XFER)
            last = clock()
            res["sent"] = off + C.G6_WRITE_XFER
    except DataPhaseStalled as e:
        res["stopped"] = "pacer"
        log("data phase STOPPED by the pacer after %d of %d bytes: %s" % (res["sent"], len(data), e))
    except TransportError as e:
        res["stopped"] = "transport"
        log("data phase interrupted after %d of %d bytes: %s" % (res["sent"], len(data), e))
    timeout = status_timeout_ms or C.G6_WRITE_STATUS_TIMEOUT_MS
    try:
        res["status"] = W.loader_status(read_exact(t, 4, timeout))
        res["wait_s"] = clock() - last
    except (PartialRead, IOError) as e:
        log("no write status within %d ms: %s" % (timeout, e))
    if res["stopped"] and (res["status"] is not None or res["stopped"] != "deliberate"):
        t.guard.abandon_write()
    return res


def finish_data_phase(loader, data, sent, log=print):
    """G8a fallback: the loader did not time out after a deliberate stop; send the rest of the SAME payload (the
    guard still checks every transfer) so the phase ends normally, and return the status."""
    t = loader.t
    for off in range(sent, len(data), C.G6_WRITE_XFER):
        t.write(data[off:off + C.G6_WRITE_XFER])
    try:
        return W.loader_status(read_exact(t, 4, C.G6_WRITE_STATUS_TIMEOUT_MS))
    except (PartialRead, IOError) as e:
        log("no write status after finishing the data phase: %s" % e)
        return None


def dispatcher_codes(loader_blob):
    """The loader's own 16 command codes (dispatch table 0x2ff70c44), read from the verified loader image."""
    off = C.LOADER_DISPATCH_TABLE_OFF
    codes = [bytes(loader_blob[off + 2 * i:off + 2 * i + 2]) for i in range(16)]
    for need in (b"is", b"rs", b"af", WRITE_OPCODE):
        if need not in codes:
            raise safety.Refused("loader dispatch table at 0x%x does not list %r: wrong loader image" % (off, need))
    return frozenset(codes)


def command_hazards(data, codes):
    """16-aligned offsets whose first two bytes are a loader command code. If the loader ever ended the data phase
    early (receive timeout, status 3), the rest of the host's data would be parsed as 16-byte commands
    (private notes section 1.4): such payloads are refused."""
    return [o for o in range(0, len(data) - 1, 16) if bytes(data[o:o + 2]) in codes]


class CanaryWritePolicy:
    """Write policy for wire.OutboundGuard profile "g6". Holds the reference bytes; refuses everything else.

    * observe_command(): called by the guard for every accepted is/rs/af; records `is` sub=1 (storage bound).
    * observe_reply(): called by the session for every rs reply; keeps the replies for the target block.
    * set_reference(): once per session; only the allow-listed target, only after `is` sub=1, only if at least two
      replies for the target were byte-identical to the given bytes, and only if they hold no command code at a
      16-aligned offset.
    * precheck(): whole-payload comparison BEFORE the command is sent.
    * check_command() / check_data(): the guard's checks of the 16 bytes and of every data-phase transfer
      (exactly G6_WRITE_XFER bytes each, byte-identical to the reference at the running offset)."""

    def __init__(self, codes, target=C.G6_TARGET, max_writes=None, prove=False):
        if target not in C.G6_TARGETS:
            raise W.ForbiddenOpcode("G6 target 0x%x+0x%x is not on the allow-list" % target)
        self.codes = frozenset(codes)
        self.target = target
        self.targets = C.G6_TARGETS
        # G6b (prove=True): exactly ONE write of proof_pattern() first, then only the original bytes
        self.prove = bool(prove)
        self.pattern = None
        self.pattern_sent = False
        self._payload = None
        if max_writes is None:
            max_writes = 1 + C.G6_MAX_REWRITES + (1 if self.prove else 0)
        self.max_writes = max_writes
        self.reference = None
        self.storage_bound = False
        self.target_replies = []
        self.write_count = 0
        self._cursor = None

    # -------------------------------------------------------------- observation
    def observe_command(self, op, sub, length, address):
        if op == b"is" and sub == C.STORAGE_SUB_CARD:
            self.storage_bound = True

    def observe_reply(self, address, length, data):
        if (address, length) == self.target and len(data) == length:
            self.target_replies.append(bytes(data))

    # -------------------------------------------------------------- reference
    def set_reference(self, address, data):
        data = bytes(data)
        if self.reference is not None:
            raise W.ForbiddenOpcode("G6 reference bytes are set once per session")
        if (address, len(data)) != self.target:
            raise W.ForbiddenOpcode("G6 reference 0x%x+0x%x is not the target 0x%x+0x%x"
                                    % ((address, len(data)) + self.target))
        if not self.storage_bound:
            raise W.ForbiddenOpcode("G6 reference refused: no 'is' sub=1 in this session")
        if sum(1 for r in self.target_replies if r == data) < 2:
            raise W.ForbiddenOpcode("G6 reference refused: these bytes were not read twice from the target in this "
                                    "session")
        haz = command_hazards(data, self.codes)
        if haz:
            raise W.ForbiddenOpcode("G6 reference refused: %d 16-aligned slot(s) start with a loader command code "
                                    "(first at +0x%x); a cut-short data phase could run them" % (len(haz), haz[0]))
        if self.prove:
            pat = proof_pattern(len(data))
            if command_hazards(pat, self.codes):
                raise W.ForbiddenOpcode("G6b proof pattern holds a loader command code (internal error)")
            if len(_differing_sectors(pat, data)) != len(data) // C.SECTOR:
                raise W.ForbiddenOpcode("G6b refused: the original already equals the proof pattern in some sector")
            self.pattern = pat
        self.reference = data

    def expected_payload(self):
        """What the next write may carry: the proof pattern once (G6b), otherwise the original bytes."""
        if self.prove and not self.pattern_sent:
            return self.pattern
        return self.reference

    def precheck(self, address, data):
        if self.reference is None:
            raise W.ForbiddenOpcode("G6 write refused: no reference bytes")
        if (address, len(data)) != self.target or bytes(data) != self.expected_payload():
            raise W.ForbiddenOpcode("G6 write refused: payload/address differ from the allowed bytes (%s)"
                                    % ("proof pattern" if self.prove and not self.pattern_sent else "original"))
        if len(data) % C.G6_WRITE_XFER:
            raise W.ForbiddenOpcode("G6 write length not a multiple of the transfer size")
        if self.write_count >= self.max_writes:
            raise W.ForbiddenOpcode("G6 write budget (%d) used up" % self.max_writes)

    # -------------------------------------------------------------- guard interface
    def check_command(self, pkt):
        if self.reference is None:
            raise W.ForbiddenOpcode("G6 guard: storage write before the reference bytes were set")
        if self._cursor is not None:
            raise W.ForbiddenOpcode("G6 guard: storage write inside a data phase")
        if bytes(pkt) != encode_canary_write(self.target[0], self.target[1], self.targets):
            raise W.ForbiddenOpcode("G6 guard: storage write does not match the pinned command")
        if self.write_count >= self.max_writes:
            raise W.ForbiddenOpcode("G6 guard: write budget (%d) used up" % self.max_writes)
        self.write_count += 1
        self._payload = self.expected_payload()
        if self.prove and not self.pattern_sent:
            self.pattern_sent = True              # from now on only the original bytes may be written
        self._cursor = 0
        return len(self._payload)

    def check_data(self, chunk):
        if self._cursor is None or self._payload is None:
            raise W.ForbiddenOpcode("G6 guard: data outside a write data phase")
        chunk = bytes(chunk)
        o = self._cursor
        if len(chunk) != C.G6_WRITE_XFER or chunk != self._payload[o:o + len(chunk)]:
            raise W.ForbiddenOpcode("G6 guard: data at +0x%x differs from the allowed bytes" % o)
        self._cursor = o + len(chunk)
        if self._cursor == len(self._payload):
            self._cursor = None

    def abort_data(self):
        self._cursor = None


class _ObservedLoader(S.LoaderClient):
    """LoaderClient that reports every rs reply to the write policy."""

    def __init__(self, transport, log, policy):
        S.LoaderClient.__init__(self, transport, log)
        self.policy = policy

    def storage_read(self, address, length, timeout_ms=5000):
        data = S.LoaderClient.storage_read(self, address, length, timeout_ms)
        self.policy.observe_reply(address, length, data)
        return data


def send_canary_write(loader, policy, address, data, log=print):
    """One storage write of `data` (the reference bytes). Returns the loader status, or None if it never came.
    The whole payload is checked before the first byte is sent; the guard checks every transfer again."""
    policy.precheck(address, data)
    t = loader.t
    t.write(encode_canary_write(address, len(data)))
    sent = 0
    try:
        for off in range(0, len(data), C.G6_WRITE_XFER):
            t.write(data[off:off + C.G6_WRITE_XFER])
            sent = off + C.G6_WRITE_XFER
    except TransportError as e:
        t.guard.abandon_write()
        log("data phase interrupted after %d of %d bytes: %s" % (sent, len(data), e))
    try:
        return W.loader_status(read_exact(t, 4, C.G6_WRITE_STATUS_TIMEOUT_MS))
    except (PartialRead, IOError) as e:
        log("no write status: %s" % e)
        return None


def witnessed_read(loader, log, max_retries, block=None):
    """A block (default: the G6 target), accepted only if two reads agree and EVERY sector was witnessed (dumper
    rules), with a fresh buffer model. Raises CanaryError otherwise."""
    addr, n = block or C.G6_TARGET
    d = Dumper(loader, addr, n, max_retries=max_retries, log=log, progress_every=0, decoy_scope=C.G6_READ_SCOPE)
    out = []
    try:
        d.run(lambda a, b: out.append(b))
    except DumpError as e:
        raise CanaryError("block 0x%x+0x%x not accepted: %s" % (addr, n, e))
    if d.unwitnessed or len(out) != 1 or len(out[0]) != n:
        raise CanaryError("block 0x%x+0x%x: %d sector(s) could not be witnessed" % (addr, n, len(d.unwitnessed)))
    return out[0], d


def _excl_write(path, data, mode="wb"):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, mode) as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def _fsync_dir(path):
    try:
        fd = os.open(os.path.dirname(path) or ".", os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _json(obj):
    return json.dumps(obj, indent=1, sort_keys=True) + "\n"


def result_path(out):
    return out + ".result.json"


def _differing_sectors(a, b):
    return [i for i in range(0, len(a), C.SECTOR) if a[i:i + C.SECTOR] != b[i:i + C.SECTOR]]


def run_session(t, blob, policy, out, meta, log=print, sleep=time.sleep, max_read_retries=8):
    """The G6 session on transport t (guard profile g6 with `policy`). Returns (exit code, result dict)."""
    if getattr(t, "guard", None) is None or t.guard.write_policy is not policy:
        raise PermissionError("the canary needs a transport whose guard holds this session's write policy")
    addr, n = C.G6_TARGET
    rom, loader = S.RomClient(t, log), _ObservedLoader(t, log, policy)
    state = {"started": False}
    res = {"outcome": "NOT_WRITTEN", "writes": [], "readbacks": [], "original_saved": False}
    original = None
    last_write = None
    ended = False
    try:
        try:
            S.start_loader(rom, blob, sleep=sleep, log=log, on_run=lambda: state.update(started=True))
            log("loader connected, info %s" % loader.connect().hex(" "))
            loader.storage_init_card()
            log("'is' sub=1: card/eMMC bound (status 0xAA)")
            original, d = witnessed_read(loader, log, max_read_retries)
            res["original_read"] = {"stats": d.stats, "decoys": ["0x%x" % a for a in sorted(d.decoys_used)]}
            log("original block 0x%x+0x%x read and fully witnessed (%d rs commands)" % (addr, n, d.stats["rs_commands"]))
            # ---- save BEFORE any write
            sha = hashlib.sha256(original).hexdigest()
            _excl_write(out, original)
            manifest = dict(meta, status="ORIGINAL_SAVED_BEFORE_WRITE", file=os.path.basename(out),
                            target={"address": "0x%x" % addr, "length": "0x%x" % n}, size=n, sha256=sha,
                            crc32="0x%08x" % (zlib.crc32(original) & 0xFFFFFFFF),
                            fully_witnessed=True, read=res["original_read"],
                            created_utc=datetime.datetime.utcnow().replace(microsecond=0).isoformat() + "Z")
            _excl_write(out + ".manifest.json", _json(manifest), "w")
            _fsync_dir(out)
            res["original_saved"], res["original_sha256"] = True, sha
            log("original saved: %s (sha256 %s) + manifest, before any write" % (out, sha))
            policy.set_reference(addr, original)          # one-shot; refuses command-code payloads
            if policy.prove:
                # ---- G6b: write the proof pattern once, check that it stuck, then restore the original below
                pat = policy.pattern
                log("G6b proof write: 0x%x+0x%x, proof pattern sha256 %s" % (addr, n, hashlib.sha256(pat).hexdigest()))
                st = send_canary_write(loader, policy, addr, pat, log)
                last_write = time.monotonic()
                res["outcome"] = "UNVERIFIED"
                res["proof_write"] = {"status": None if st is None else "0x%08x" % st}
                sleep(C.G6_SETTLE_S)
                if st != C.LOADER_STATUS_OK:
                    loader.resync()
                back = None
                for rb in range(2):
                    try:
                        back, _d = witnessed_read(loader, log, max_read_retries)
                        break
                    except CanaryError as e:
                        log("proof read-back %d failed: %s" % (rb + 1, e))
                        sleep(2 * C.G6_SETTLE_S)
                if back == pat:
                    res["persisted"] = True
                    log("proof read-back (witnessed) == proof pattern: the write REACHED the card")
                elif back == original:
                    res["persisted"] = False
                    res["outcome"] = "NOT_PERSISTED"
                    log("proof read-back == original: the write did NOT reach the card (block intact, no restore needed)")
                else:
                    res["persisted"] = None if back is None else "partial"
                    log("proof read-back %s: restoring the original" % ("failed" if back is None else
                        "matches neither (%d sector(s) differ from the pattern)" % len(_differing_sectors(back, pat))))
                if res["outcome"] == "NOT_PERSISTED":
                    raise _ProofDone()
            # ---- write the SAME bytes, verify, rewrite on a verified mismatch
            for attempt in range(1 + C.G6_MAX_REWRITES):
                log(("restore " if policy.prove else "") + "write %d: 0x%x+0x%x, the original bytes (%d transfers of %d bytes)"
                    % (attempt + 1, addr, n, n // C.G6_WRITE_XFER, C.G6_WRITE_XFER))
                st = send_canary_write(loader, policy, addr, original, log)
                last_write = time.monotonic()
                res["writes"].append({"attempt": attempt + 1, "status": None if st is None else "0x%08x" % st})
                if res["outcome"] == "NOT_WRITTEN":
                    res["outcome"] = "UNVERIFIED"
                sleep(C.G6_SETTLE_S)
                if st != C.LOADER_STATUS_OK:
                    log("write status %s (0xAA expected): no further writes; checking the block"
                        % ("missing" if st is None else "0x%08x" % st))
                    loader.resync()
                back = None
                for rb in range(2):
                    try:
                        back, d = witnessed_read(loader, log, max_read_retries)
                        break
                    except CanaryError as e:
                        log("read-back %d failed: %s" % (rb + 1, e))
                        res["readbacks"].append({"after_write": attempt + 1, "accepted": False, "error": str(e)})
                        sleep(2 * C.G6_SETTLE_S)
                if back is None:
                    log("block state unknown after write %d: no further writes" % (attempt + 1))
                    break
                diff = _differing_sectors(back, original)
                res["readbacks"].append({"after_write": attempt + 1, "accepted": True,
                                         "sha256": hashlib.sha256(back).hexdigest(),
                                         "differing_sectors": ["0x%x" % (addr + o) for o in diff]})
                if not diff:
                    if st == C.LOADER_STATUS_OK:
                        res["outcome"] = "VERIFIED"
                        log("read-back (witnessed) == original: write path OK, block unchanged")
                    else:
                        res["outcome"] = "WRITE_FAILED_BLOCK_INTACT"
                        log("read-back (witnessed) == original, but the write status was not 0xAA")
                    break
                log("read-back differs from the original in %d sector(s) (first 0x%x)" % (len(diff), addr + diff[0]))
                if st != C.LOADER_STATUS_OK:
                    break
        except _ProofDone:
            pass
        finally:
            if last_write is not None:
                left = C.G6_SETTLE_S - (time.monotonic() - last_write)
                if left > 0:
                    sleep(left)
            ended = S.safe_end(loader, log) if state["started"] else False
    except (CanaryError, DumpError, S.SessionError, IOError, ValueError) as e:   # ValueError: ForbiddenOpcode
        log("G6 STOPPED: %s" % e)
        res["error"] = str(e)
    res["session_ended_with_af1"] = ended
    res["write_count"] = policy.write_count
    if res["original_saved"]:
        _excl_write(result_path(out), _json(dict(meta, **res)), "w")
        log("result: %s" % result_path(out))
    if policy.prove and res["outcome"] == "VERIFIED" and res.get("persisted") is not True:
        res["outcome"] = "RESTORED_PERSISTENCE_UNPROVEN"
    if res["outcome"] not in ("NOT_WRITTEN", "VERIFIED", "NOT_PERSISTED", "RESTORED_PERSISTENCE_UNPROVEN"):
        log(RESTORE_TEXT % (addr, n, out if res["original_saved"] else "(not saved)",
                            res.get("original_sha256", "-")))
    if state["started"] and not ended:
        return EXIT_SESSION_NOT_ENDED, res
    if res["outcome"] == "VERIFIED":
        return EXIT_OK, res
    if res["outcome"] == "NOT_PERSISTED":
        return EXIT_NOT_PERSISTED, res
    return (EXIT_NOT_WRITTEN if res["outcome"] == "NOT_WRITTEN" else EXIT_WRITE_UNVERIFIED), res


def _mock_transport(policy, log):
    """Offline rehearsal: synthetic image, the target block seeded with pseudo-random bytes free of command codes."""
    import random
    from .fakeimage import build_image
    from .mock import MockDevice, MockTransport
    dev = MockDevice(build_image())
    rnd = random.Random(6)
    blk = bytearray(rnd.randbytes(C.G6_TARGET[1]))
    for o in command_hazards(blk, policy.codes):
        blk[o] = 0xFF
    dev.seed(C.G6_TARGET[0], bytes(blk))
    log("mock: synthetic eMMC, target block 0x%x+0x%x seeded with pseudo-random bytes" % C.G6_TARGET)
    return dev, MockTransport(dev, profile="g6", write_policy=policy)


def cmd_canary(args, log=print, transport_factory=None, sleep=None):
    """CLI entry. transport_factory(policy) -> transport is for tests only (mock); never with --real."""
    # 1. pure checks: nothing touches a device before all of these pass
    mock_opts = bool(args.mock_loader_sha256)
    if args.real and (mock_opts or transport_factory is not None):
        raise safety.Refused("--mock-* options and test transports cannot be combined with --real")
    if args.loader_patch != "dt-emmc":
        raise safety.Refused("the canary needs --loader-patch dt-emmc (the loader patch PROVEN in G4/G5)")
    out = safety.check_output_path(args.out)
    if os.path.lexists(result_path(out)):
        raise safety.Refused("refusing to overwrite existing path %s" % result_path(out))
    if not 0 <= args.max_retries <= 16:
        raise safety.Refused("--max-retries must be 0..16")
    expected = args.mock_loader_sha256.lower() if mock_opts else C.LEOPARD_LOADER_SHA256
    blob = safety.check_loader(args.loader, expected)
    if hashlib.sha256(blob).hexdigest() == C.LEOPARD_LOADER_SHA256:
        blob = safety.patch_loader(blob, args.loader_patch)
        patch = args.loader_patch
    else:                                               # mock-only test loader (refused with --real above)
        patch = None
        log("mock: test loader, the dt-emmc patch only applies to the stock leopard loader")
    codes = dispatcher_codes(blob)
    g6b = bool(getattr(args, "i_have_user_approval_for_G6b", False))
    if g6b and args.i_have_user_approval_for_G6:
        raise safety.Refused("give either --i-have-user-approval-for-G6 or -G6b, not both")
    if args.real and getattr(args, "prove_persistence", False) and not g6b:
        raise safety.Refused("on hardware the proof write needs --i-have-user-approval-for-G6b")
    prove = g6b or bool(getattr(args, "prove_persistence", False))
    approval = safety.approve_g6(args.real, args.i_have_user_approval_for_G6 or g6b)
    policy = CanaryWritePolicy(codes, prove=prove)
    meta = {"tool": "adfu_ro", "version": __version__, "step": "G6b" if prove else "G6",
            "approval_step": approval.step if approval else None,
            "loader": {"file": os.path.basename(args.loader), "sha256": expected, "patch": patch},
            "write_xfer": C.G6_WRITE_XFER, "max_rewrites": C.G6_MAX_REWRITES, "settle_s": C.G6_SETTLE_S}
    log("adfu_ro %s canary (G6): block 0x%x+0x%x -> %s (%s)" % ((__version__,) + C.G6_TARGET + (
        out, "REAL USB, approval G6" if approval else "mock")))
    # 2. transport
    if approval is not None:
        from .transport import UsbTransport
        t = UsbTransport(approval, wait_s=args.wait, log=log, write_policy=policy)
        sleep = time.sleep
    elif transport_factory is not None:
        t = transport_factory(policy)
    else:
        _dev, t = _mock_transport(policy, log)
    meta["transport"] = t.kind
    try:
        rc, _res = run_session(t, blob, policy, out, meta, log=log, sleep=sleep or (lambda s: None),
                               max_read_retries=args.max_retries)
    finally:
        t.close()
    return rc


# ====================================================================== step G8a: loader receive-timeout measurement
class MeasureWritePolicy(CanaryWritePolicy):
    """G8a: the G6 canary block, the G6b proof pattern (no command code at any offset: every byte has bit 7 set).
    Up to `trials` writes of the pattern (each normally cut short on purpose, which writes nothing); after
    start_restoring() only the witnessed original may be written (G6 rewrite rules)."""

    def __init__(self, codes, trials):
        CanaryWritePolicy.__init__(self, codes, prove=True, max_writes=trials + 1 + C.G6_MAX_REWRITES)
        self.trials_left = trials
        self.restoring = False

    def expected_payload(self):
        if self.restoring or self.trials_left <= 0:
            return self.reference
        return self.pattern

    def check_command(self, pkt):
        trial = not self.restoring and self.trials_left > 0
        n = CanaryWritePolicy.check_command(self, pkt)
        if trial:
            self.trials_left -= 1
        return n

    def start_restoring(self):
        self.restoring = True


def run_measure_session(t, blob, policy, out, meta, log=print, sleep=time.sleep, clock=time.monotonic,
                        max_read_retries=8, stop_points=C.G8A_STOP_POINTS, repeats=C.G8A_REPEATS):
    """G8a on transport t (guard profile g6 with a MeasureWritePolicy). Returns (exit code, result dict)."""
    if getattr(t, "guard", None) is None or t.guard.write_policy is not policy:
        raise PermissionError("G8a needs a transport whose guard holds this session's write policy")
    addr, n = C.G6_TARGET
    rom, loader = S.RomClient(t, log), _ObservedLoader(t, log, policy)
    state = {"started": False}
    res = {"outcome": "NOT_MEASURED", "trials": [], "original_saved": False, "writes": [], "readbacks": []}
    ended = False
    need_restore = False
    try:
        try:
            S.start_loader(rom, blob, sleep=sleep, log=log, on_run=lambda: state.update(started=True))
            log("loader connected, info %s" % loader.connect().hex(" "))
            loader.storage_init_card()
            original, d = witnessed_read(loader, log, max_read_retries)
            sha = hashlib.sha256(original).hexdigest()
            _excl_write(out, original)
            manifest = dict(meta, status="ORIGINAL_SAVED_BEFORE_WRITE", file=os.path.basename(out),
                            target={"address": "0x%x" % addr, "length": "0x%x" % n}, size=n, sha256=sha,
                            fully_witnessed=True,
                            created_utc=datetime.datetime.utcnow().replace(microsecond=0).isoformat() + "Z")
            _excl_write(out + ".manifest.json", _json(manifest), "w")
            _fsync_dir(out)
            res["original_saved"], res["original_sha256"] = True, sha
            log("original saved before any write: %s (sha256 %s)" % (out, sha))
            policy.set_reference(addr, original)
            pat = policy.pattern
            for stop in stop_points:
                for rep in range(repeats):
                    log("G8a trial: stop after %d bytes (repeat %d), waiting up to %.0f s for status 3"
                        % (stop, rep + 1, C.G8A_MAX_WAIT_S))
                    meter = DataPhasePacer(60.0, 60.0, clock)     # records the host's normal gaps only
                    r = send_paced_write(loader, policy, addr, pat, pacer=meter, stop_after=stop,
                                         status_timeout_ms=int(C.G8A_MAX_WAIT_S * 1000), clock=clock, log=log)
                    trial = {"stop_after": stop, "repeat": rep + 1, "sent": r["sent"],
                             "host_max_gap_ms": round(meter.max_seen_gap * 1000, 3),
                             "host_max_piece_idle_ms": round(meter.max_seen_idle * 1000, 3),
                             "status": None if r["status"] is None else "0x%08x" % r["status"],
                             "wait_s": None if r["wait_s"] is None else round(r["wait_s"], 4)}
                    res["trials"].append(trial)
                    if r["status"] is None:
                        # the loader is still receiving: finish with the SAME pattern, then restore the original
                        log("no status 3 within %.0f s: the loader waits indefinitely; finishing the data phase"
                            % C.G8A_MAX_WAIT_S)
                        st = finish_data_phase(loader, pat, r["sent"], log)
                        trial["finished_status"] = None if st is None else "0x%08x" % st
                        res["outcome"] = "NO_TIMEOUT"
                        need_restore = True
                        break
                    if r["status"] != C.LOADER_STATUS_SHORT_RECEIVE:
                        log("unexpected status 0x%08x after a cut-short data phase: stopping" % r["status"])
                        res["outcome"] = "UNEXPECTED_STATUS"
                        need_restore = True
                        break
                    log("status 3 after %.3f s idle (sent %d bytes)" % (r["wait_s"], r["sent"]))
                    sleep(C.G6_SETTLE_S)
                    back, _d = witnessed_read(loader, log, max_read_retries)
                    trial["block_unchanged"] = back == original
                    if back != original:
                        log("the block CHANGED after a cut-short phase (%d sector(s)): restoring"
                            % len(_differing_sectors(back, original)))
                        res["outcome"] = "BLOCK_CHANGED"
                        need_restore = True
                        break
                if need_restore:
                    break
            if not need_restore:
                waits = [tr["wait_s"] for tr in res["trials"]]
                res["budget_ms"] = {"min": round(min(waits) * 1000, 1), "max": round(max(waits) * 1000, 1)}
                res["outcome"] = "MEASURED"
                log("G8a: receive idle budget %.1f .. %.1f ms over %d trials; the block was never changed"
                    % (res["budget_ms"]["min"], res["budget_ms"]["max"], len(waits)))
            else:
                policy.start_restoring()
                sleep(C.G6_SETTLE_S)
                for attempt in range(1 + C.G6_MAX_REWRITES):
                    log("restore write %d: the original bytes" % (attempt + 1))
                    st = send_canary_write(loader, policy, addr, original, log)
                    res["writes"].append({"attempt": attempt + 1, "status": None if st is None else "0x%08x" % st})
                    sleep(C.G6_SETTLE_S)
                    if st != C.LOADER_STATUS_OK:
                        loader.resync()
                    try:
                        back, _d = witnessed_read(loader, log, max_read_retries)
                    except CanaryError as e:
                        res["readbacks"].append({"accepted": False, "error": str(e)})
                        break
                    ok = back == original
                    res["readbacks"].append({"accepted": True, "equal_original": ok})
                    if ok:
                        res["restored"] = True
                        log("read-back (witnessed) == original: block restored")
                        break
        finally:
            sleep(C.G6_SETTLE_S)
            ended = S.safe_end(loader, log) if state["started"] else False
    except (CanaryError, DumpError, S.SessionError, IOError, ValueError) as e:
        log("G8a STOPPED: %s" % e)
        res["error"] = str(e)
    res["session_ended_with_af1"] = ended
    res["write_count"] = policy.write_count
    if res["original_saved"]:
        _excl_write(result_path(out), _json(dict(meta, **res)), "w")
        log("result: %s" % result_path(out))
    if need_restore and not res.get("restored"):
        log(RESTORE_TEXT % (addr, n, out if res["original_saved"] else "(not saved)", res.get("original_sha256", "-")))
    if state["started"] and not ended:
        return EXIT_SESSION_NOT_ENDED, res
    if res["outcome"] == "MEASURED":
        return EXIT_OK, res
    if need_restore and res.get("restored"):
        return EXIT_NOT_PERSISTED if res["outcome"] == "NO_TIMEOUT" else EXIT_WRITE_UNVERIFIED, res
    return EXIT_WRITE_UNVERIFIED if need_restore else EXIT_NOT_WRITTEN, res


def cmd_measure(args, log=print, transport_factory=None, sleep=None, clock=None):
    """CLI entry for G8a. transport_factory(policy) -> transport is for tests only (mock); never with --real."""
    mock_opts = bool(args.mock_loader_sha256)
    if args.real and (mock_opts or transport_factory is not None):
        raise safety.Refused("--mock-* options and test transports cannot be combined with --real")
    if args.loader_patch != "dt-emmc":
        raise safety.Refused("G8a needs --loader-patch dt-emmc")
    out = safety.check_output_path(args.out)
    if os.path.lexists(result_path(out)):
        raise safety.Refused("refusing to overwrite existing path %s" % result_path(out))
    expected = args.mock_loader_sha256.lower() if mock_opts else C.LEOPARD_LOADER_SHA256
    blob = safety.check_loader(args.loader, expected)
    if hashlib.sha256(blob).hexdigest() == C.LEOPARD_LOADER_SHA256:
        blob = safety.patch_loader(blob, args.loader_patch)
    codes = dispatcher_codes(blob)
    approval = safety.approve_g8a(args.real, args.i_have_user_approval_for_G8a)
    trials = len(C.G8A_STOP_POINTS) * C.G8A_REPEATS
    policy = MeasureWritePolicy(codes, trials)
    meta = {"tool": "adfu_ro", "version": __version__, "step": "G8a",
            "approval_step": approval.step if approval else None,
            "stop_points": list(C.G8A_STOP_POINTS), "repeats": C.G8A_REPEATS, "max_wait_s": C.G8A_MAX_WAIT_S}
    log("adfu_ro %s measure (G8a): block 0x%x+0x%x, %d cut-short trials -> %s (%s)"
        % ((__version__,) + C.G6_TARGET + (trials, out, "REAL USB, approval G8a" if approval else "mock")))
    if approval is not None:
        from .transport import UsbTransport
        t = UsbTransport(approval, wait_s=args.wait, log=log, write_policy=policy)
        sleep = time.sleep
    elif transport_factory is not None:
        t = transport_factory(policy)
    else:
        _dev, t = _mock_transport(policy, log)
    meta["transport"] = t.kind
    try:
        rc, _res = run_measure_session(t, blob, policy, out, meta, log=log, sleep=sleep or (lambda s: None),
                                       clock=clock or time.monotonic, max_read_retries=args.max_retries)
    finally:
        t.close()
    return rc
