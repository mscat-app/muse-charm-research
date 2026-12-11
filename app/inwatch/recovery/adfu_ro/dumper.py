"""Witnessed double-read dump.

Why: the loader's `rs` discards the card driver's return value (0x2ff74f18) and sends its single 0x4000-byte
buffer (0x2ff7e510) as it is, so a failed read silently repeats the previous buffer content. Reading every
block twice is not enough on its own: two failed reads in a row return the same stale bytes.

Model (PROVEN in static2/loader_af.md section 6): the bytes received for an `rs` chunk ARE the buffer
content after that read. So the host always knows what the buffer held before the next read. A failed read
(per sector) leaves the old content in place. Therefore a received sector that DIFFERS from what the buffer
held before the read cannot be stale: it is "witnessed".

A block is accepted when at least two reads returned identical bytes and every 512-byte sector was
witnessed in at least one of those reads. Blocks are read in an interleaved order (A1 B1 A2 C1 B2 ...) so
that the neighbouring block normally acts as the decoy; where neighbours are identical (erased areas) an
extra decoy read with differing content is inserted. Mismatches are re-read up to max_retries times, then the
dump aborts.
"""
import hashlib
import json
import os
import time
import zlib

from . import constants as C
from .transport import PartialRead


class DumpError(Exception):
    pass


class BufferModel:
    """Host-side model of the loader rs buffer, per sector (None = unknown)."""

    def __init__(self, nsec=C.RS_MAX // C.SECTOR):
        self.sec = [None] * nsec

    def invalidate(self):
        self.sec = [None] * len(self.sec)

    def apply(self, data):
        n = len(data) // C.SECTOR
        prev = self.sec[:n]
        new = [data[i * C.SECTOR:(i + 1) * C.SECTOR] for i in range(n)]
        self.sec[:n] = new
        return [p is not None and p != s for p, s in zip(prev, new)]


def _sectors(data):
    return [data[i:i + C.SECTOR] for i in range(0, len(data), C.SECTOR)]


class Dumper:
    """Witnessed double-read dumper.

    decoy_scope (lo, hi): EVERY rs command this object sends (target, decoy, probe) lies inside [lo, hi). The
    CLI passes the approved plan step's scope (G4 0x10000..0x18000, G5 0x0..0xd500000); the default is the dump
    range itself. Where no in-scope decoy can make a sector differ (for example a uniform G4 range), the block
    is accepted only if at least two reads agree, and the sector is recorded in `unwitnessed` (manifest and
    verifier report it; such a dump must not be used as a restore source for those sectors).
    """

    MAX_EXPLORE = 16                          # extra in-scope decoy reads per unresolved block

    def __init__(self, loader, start, length, block=C.BLOCK, max_retries=8, max_transport_retries=3,
                 decoy_seeds=C.DEFAULT_DECOY_SEEDS, log=print, progress_every=32, decoy_scope=None):
        if block % C.SECTOR or not (0 < block <= C.RS_MAX):
            raise ValueError("block must be a multiple of 512 up to 0x4000")
        if type(start) is not int or type(length) is not int:
            raise ValueError("start and length must be integers")
        if start < 0 or start % C.SECTOR or length % C.SECTOR or length <= 0:
            raise ValueError("start and length must be 512-aligned, start >= 0, length > 0")
        if start + length > C.U32_LIMIT:
            raise ValueError("range exceeds 32-bit addresses")
        lo, hi = decoy_scope if decoy_scope is not None else (start, start + length)
        if not (0 <= lo <= start and start + length <= hi <= C.U32_LIMIT):
            raise ValueError("dump range 0x%x+0x%x is not inside the read scope 0x%x..0x%x" % (start, length, lo, hi))
        self.scope = (lo, hi)
        self.loader, self.start, self.length, self.block = loader, start, length, block
        self.max_retries, self.max_transport_retries = max_retries, max_transport_retries
        self.decoy_seeds = [a for a in decoy_seeds if a % C.SECTOR == 0 and lo <= a and a + block <= hi]
        self.log, self.progress_every = log, progress_every
        self.buf = BufferModel()
        self.cache = {}                       # address -> last received bytes (any length)
        self.stats = {"rs_commands": 0, "decoy_reads": 0, "retries": 0, "transport_resyncs": 0,
                      "mismatches": 0, "unwitnessed_rounds": 0, "sync_probes": 0, "unwitnessed_sectors": 0}
        self.blocks = []
        self.decoys_used = set()
        self.unwitnessed = []                 # storage addresses of accepted-but-unwitnessed sectors
        self.probe_pool = []                  # (address, sector bytes) of accepted sectors, distinct contents

    # ---------------------------------------------------------------- one rs command
    def _check_scope(self, addr, n):
        lo, hi = self.scope
        if not (lo <= addr and addr + n <= hi):
            raise DumpError("internal: read 0x%x+0x%x outside the read scope 0x%x..0x%x" % (addr, n, lo, hi))

    def _rs(self, addr, n):
        self._check_scope(addr, n)
        for attempt in range(self.max_transport_retries + 1):
            try:
                data = self.loader.storage_read(addr, n)
            except PartialRead as e:
                self.stats["transport_resyncs"] += 1
                self.log("  transport: %s at 0x%08x; resyncing" % (e, addr))
                self._recover()
                continue
            self.stats["rs_commands"] += 1
            wit = self.buf.apply(data)
            self.cache[addr] = data
            return data, wit
        raise DumpError("transport failed %d times at 0x%08x" % (self.max_transport_retries + 1, addr))

    # ---------------------------------------------------------------- stream re-synchronisation
    def _recover(self):
        """After an interrupted transfer: drain, forget the buffer model, and prove the byte stream is aligned
        again before any further data is trusted. A late remainder of the interrupted reply would otherwise be
        prepended to the next reply and shift every following read (which repeated identical decoy/target
        pairs could make look consistent)."""
        for _ in range(self.max_transport_retries + 1):
            self.loader.resync()
            self.buf.invalidate()
            try:
                if self._sync_probe():
                    return
            except PartialRead as e:
                self.stats["transport_resyncs"] += 1
                self.log("  transport: %s during the re-sync probe" % e)
                continue
            self.log("  re-sync probe inconclusive or mismatching; draining again")
        raise DumpError("USB stream could not be re-synchronised after a transfer error")

    def _probe_read(self, addr):
        self._check_scope(addr, C.SECTOR)
        data = self.loader.storage_read(addr, C.SECTOR)        # may raise PartialRead
        self.stats["rs_commands"] += 1
        self.stats["sync_probes"] += 1
        self.buf.apply(data)
        return data

    def _sync_probe(self):
        # 1. with two accepted sectors of different content: both must come back exactly
        if len(self.probe_pool) >= 2:
            (pa, pd), (qa, qd) = self.probe_pool[0], self.probe_pool[1]
            return self._probe_read(pa) == pd and self._probe_read(qa) == qd
        # 2. nothing accepted yet: X Y X Y over two in-scope sectors must repeat and differ
        lo, hi = self.scope
        a = self.start
        cands = [b for b in [self.start + k * self.block for k in range(1, 9)] + self.decoy_seeds
                 if b != a and lo <= b and b + C.SECTOR <= hi]
        for b in cands[:8]:
            x, y = self._probe_read(a), self._probe_read(b)
            if x == y:
                continue
            return self._probe_read(a) == x and self._probe_read(b) == y
        return False

    def _remember_for_probe(self, addr, data):
        if len(self.probe_pool) >= 2:
            return
        for i, sec in enumerate(_sectors(data)):
            if all(sec != d for _, d in self.probe_pool):
                self.probe_pool.append((addr + i * C.SECTOR, sec))
                if len(self.probe_pool) >= 2:
                    return

    # ---------------------------------------------------------------- acceptance
    @staticmethod
    def _accept(reads):
        groups = {}
        for data, wit in reads:
            g = groups.setdefault(data, [0, [False] * len(wit)])
            g[0] += 1
            g[1] = [a or b for a, b in zip(g[1], wit)]
        for data, (cnt, wit) in groups.items():
            if cnt >= 2 and all(wit):
                return data
        return None

    @staticmethod
    def _best(reads):
        groups = {}
        for data, wit in reads:
            g = groups.setdefault(data, [0, [False] * len(wit)])
            g[0] += 1
            g[1] = [a or b for a, b in zip(g[1], wit)]
        data, (cnt, wit) = max(groups.items(), key=lambda kv: (kv[1][0], sum(kv[1][1])))
        return data, [i for i, w in enumerate(wit) if not w], len(groups) > 1, cnt

    def _pick_decoy(self, target, n, ref, need):
        """Pick an in-scope address to read before the next target read, so that as many `need` sectors as
        possible differ from ref in the buffer. Returns (address, buffer_already_holds_it) or (None, False)
        when no in-scope address is known or found to differ in any needed sector.

        Cached contents may themselves be stale reads, so in-scope block addresses (cached or not, never the
        target) are also re-read, at most MAX_EXPLORE per call."""
        refs = _sectors(ref)
        lo, hi = self.scope

        def score(data):
            ds = _sectors(data[:n])
            if len(ds) != len(refs):
                return 0
            return sum(1 for i in need if ds[i] != refs[i])

        full = len(need)
        best, best_score = None, 0
        for a in sorted(self.cache, key=lambda x: abs(x - target)):
            if a == target or len(self.cache[a]) < n or a + n > hi:
                continue
            sc = score(self.cache[a])
            if sc == full:
                return a, False
            if sc > best_score:
                best, best_score = a, sc
        if best is not None:
            return best, False
        near = sorted(range(self.start, self.start + self.length, self.block), key=lambda x: abs(x - target))
        stride = list(range(lo - lo % 0x40000, hi, 0x40000))
        order, seen = [], set()
        for a in self.decoy_seeds + stride + near:
            if a in seen or a == target or a < lo or a + n > hi or a % C.SECTOR:
                continue
            seen.add(a)
            order.append(a)
        order.sort(key=lambda a: a in self.cache)          # never-read addresses first (stable sort)
        last = None
        for a in order[:self.MAX_EXPLORE]:
            data, _ = self._rs(a, n)
            self.stats["decoy_reads"] += 1
            self.decoys_used.add(a)
            last = a
            sc = score(data)
            if sc == full:
                return a, True                   # the buffer already holds this decoy
            if sc > best_score:
                best, best_score = a, sc
        if best is None:
            return None, False
        return best, best == last

    def _resolve(self, addr, n, reads):
        acc = self._accept(reads)
        tries = 0
        while acc is None:
            ref, unw, mism, cnt = self._best(reads)
            if tries >= self.max_retries:
                raise DumpError("block 0x%08x not accepted after %d extra reads (mismatch=%s, unwitnessed "
                                "sectors=%s)" % (addr, tries, mism, unw[:8]))
            tries += 1
            self.stats["retries"] += 1
            if mism:
                self.stats["mismatches"] += 1
            if unw:
                self.stats["unwitnessed_rounds"] += 1
            need = unw if unw else list(range(n // C.SECTOR))
            d, already = self._pick_decoy(addr, n, ref, need)
            if d is None and unw and cnt >= 2 and len(unw) < n // C.SECTOR:
                # No in-scope address can make these sectors differ: re-reading cannot witness them. Accept the
                # agreeing reads and record the sectors as UNWITNESSED (never silently). Only if at least one
                # sector of this block WAS witnessed, i.e. the card demonstrably delivered fresh data for this
                # command; a block with no witnessed sector at all (driver failing every read) aborts.
                ref, unw, mism, cnt = self._best(reads)
                self.unwitnessed.extend(addr + i * C.SECTOR for i in unw)
                self.stats["unwitnessed_sectors"] += len(unw)
                self.log("  block 0x%08x: %d sector(s) could not be witnessed inside the read scope 0x%x..0x%x "
                         "(recorded as unwitnessed)" % (addr, len(unw), self.scope[0], self.scope[1]))
                return ref, len(reads), len(unw)
            if d is not None and not already:
                self._rs(d, n)
                self.stats["decoy_reads"] += 1
                self.decoys_used.add(d)
            reads.append(self._rs(addr, n))
            acc = self._accept(reads)
        return acc, len(reads), 0

    # ---------------------------------------------------------------- main loop
    def run(self, sink):
        """Read the whole range; calls sink(address, bytes) in address order."""
        addrs = [(a, min(self.block, self.start + self.length - a))
                 for a in range(self.start, self.start + self.length, self.block)]
        pending = None
        t0 = time.time()
        for idx, (a, n) in enumerate(addrs):
            first = self._rs(a, n)
            if pending:
                self._finish(pending, sink)
            pending = (a, n, [first])
            if self.progress_every and idx and idx % self.progress_every == 0:
                done = idx * self.block
                self.log("  0x%08x  %5.1f%%  %.0f s" % (a, 100.0 * done / self.length, time.time() - t0))
        if pending:
            self._finish(pending, sink)
        return self.blocks

    def _finish(self, pending, sink):
        a, n, reads = pending
        reads.append(self._rs(a, n))
        data, nreads, nunw = self._resolve(a, n, reads)
        self.blocks.append({"address": a, "length": n, "crc32": zlib.crc32(data) & 0xFFFFFFFF,
                            "reads": nreads, "unwitnessed_sectors": nunw})
        if not nunw:
            self._remember_for_probe(a, data)
        sink(a, data)


# -------------------------------------------------------------------- output files
class DumpOutput:
    """Writes <out>.partial (exclusive create), then links it to <out> only on success (no clobber)."""

    def __init__(self, out_path, start):
        self.out = out_path
        self.partial = out_path + ".partial"
        self.manifest_path = out_path + ".manifest.json"
        self.start = start
        self.sha = hashlib.sha256()
        self.crc = 0
        self.size = 0
        fd = os.open(self.partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        self.f = os.fdopen(fd, "wb")

    def sink(self, address, data):
        if address != self.start + self.size:
            raise DumpError("out-of-order block 0x%x" % address)
        self.f.write(data)
        self.sha.update(data)
        self.crc = zlib.crc32(data, self.crc)
        self.size += len(data)

    def finish(self, manifest):
        self.f.flush()
        os.fsync(self.f.fileno())
        self.f.close()
        os.link(self.partial, self.out)          # fails if <out> appeared meanwhile
        os.unlink(self.partial)
        manifest = dict(manifest, file=os.path.basename(self.out), size=self.size,
                        sha256=self.sha.hexdigest(), crc32="0x%08x" % (self.crc & 0xFFFFFFFF), status="COMPLETE")
        manifest.update(self._planner_v1(manifest))
        fd = os.open(self.manifest_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(manifest, f, indent=1, sort_keys=True)
            f.write("\n")
        return manifest

    def _planner_v1(self, manifest):
        """Fields of the restore planner's "muse-emmc-dump-manifest" v1 (restore_plan/manifest.py), so the
        planner can consume this manifest directly. Block CRCs are recomputed from the final file."""
        crcs = []
        with open(self.out, "rb") as f:
            while True:
                chunk = f.read(C.BLOCK)
                if not chunk:
                    break
                crcs.append("%08x" % (zlib.crc32(chunk) & 0xFFFFFFFF))
        reads = [b.get("reads", 0) for b in manifest.get("blocks", [])]
        return {
            "format": "muse-emmc-dump-manifest", "format_version": 1,
            "image_file": os.path.basename(self.out), "image_size": self.size,
            "image_sha256": manifest["sha256"], "block_size": C.BLOCK,
            "ranges": [{"emmc_address": self.start, "length": self.size, "file_offset": 0,
                        "read_passes": min(reads) if reads else 0,
                        # every accepted block had >= 2 agreeing reads (dumper rule); unwitnessed sectors are
                        # listed separately in "unwitnessed_sectors" and the planner refuses to use them
                        "passes_identical": bool(reads) and min(reads) >= 2,
                        "block_crc32": crcs}],
        }

    def abort(self, reason):
        try:
            self.f.close()
        except Exception:
            pass
        # keep the partial file for diagnosis but never under the final name
        return self.partial
