"""Offline verification of a dump file (also run automatically after a dump).

Checks (PLAN section 4, criterion 3):
  * ACPT at 0x10000: magic, CRC (zlib.crc32(tbl[0:table_size-4])), expected CRC (0x6250FCAA for this unit);
    mirror at 0x18000; table printed.
  * ACTH header and data sums for fw0_boot (0x8000), fw1_boot (0x20000, informational), fw0_rec (0x28000),
    fw0_sys (0xd2000). Offsets come from the dumped table when its CRC is valid, else from the PLAN table.
  * NVRS segment/item CRC-8 in nvram_factory / nvram_factory_rw / nvram_user. Values are never printed;
    a fixed list of key names is reported as present/absent only.
  * Optional byte comparisons: fw0_para vs param_raw.bin, fw0_boot vs a stock mbrec, fw0_sys vs stock app.bin.
"""
import hashlib
import json
import struct
import zlib

from . import constants as C
from . import formats as F

PASS, FAIL, WARN, INFO, SKIP = "PASS", "FAIL", "WARN", "INFO", "SKIP"


class Report:
    def __init__(self):
        self.items = []
        self.tables = []

    def add(self, status, name, detail=""):
        self.items.append({"status": status, "check": name, "detail": detail})

    @property
    def failed(self):
        return any(i["status"] == FAIL for i in self.items)

    def text(self):
        lines = []
        for t in self.tables:
            lines.extend(t)
        for i in self.items:
            lines.append("%-4s %s%s" % (i["status"], i["check"], ("  [" + i["detail"] + "]") if i["detail"] else ""))
        lines.append("RESULT: %s (%d checks, %d failed)" % ("FAIL" if self.failed else "PASS", len(self.items),
                                                        sum(1 for i in self.items if i["status"] == FAIL)))
        return "\n".join(lines)

    def as_dict(self):
        return {"result": "FAIL" if self.failed else "PASS", "checks": self.items}


class DumpView:
    """Byte access by storage address into a dump that starts at `base`."""

    def __init__(self, data, base=0):
        self.data, self.base = data, base

    def covers(self, addr, length):
        return self.base <= addr and addr + length <= self.base + len(self.data)

    def get(self, addr, length):
        o = addr - self.base
        return self.data[o:o + length]


def _layout(table):
    """Map label -> (offset, size) from a valid table, by type/file_id/mirror."""
    out = {}
    for e in table["entries"]:
        key = None
        if e["type"] == 1:
            key = "fw0_boot" if e["mirror"] == 0 else "fw1_boot"
        elif e["type"] == 3 and e["mirror"] == 0:
            key = "fw0_rec"
        elif e["type"] == 2 and e["mirror"] == 0:
            key = "fw0_sys"
        elif e["file_id"] in C.NVRAM_FILE_IDS:
            key = "nvram%d" % e["file_id"]
        if key and key not in out:
            out[key] = (e["offset"], e["size"])
    return out


def _fallback_layout():
    out = {label: (off, size) for label, off, size in C.ACTH_TARGETS}
    for fid, off, size in C.NVRAM_FALLBACK:
        out["nvram%d" % fid] = (off, size)
    return out


def verify(data, base=0, expected_acpt_crc=C.ACPT_EXPECTED_CRC, param_raw=None, stock_app=None,
           stock_mbrec=None, manifest=None, unwitnessed=None):
    rep = Report()
    v = DumpView(data, base)
    rep.add(INFO, "dump covers 0x%08x..0x%08x (%d bytes), sha256 %s" %
            (base, base + len(data), len(data), hashlib.sha256(data).hexdigest()))
    if manifest is not None:
        ok = manifest.get("sha256") == hashlib.sha256(data).hexdigest() and manifest.get("size") == len(data)
        rep.add(PASS if ok else FAIL, "manifest sha256/size match the file")
        if unwitnessed is None and "unwitnessed_sectors" in manifest:
            unwitnessed = [int(x, 0) for x in manifest["unwitnessed_sectors"]]
        if manifest.get("status") != "COMPLETE":
            rep.add(FAIL, "manifest status is COMPLETE", str(manifest.get("status")))
    _witness_check(rep, v, unwitnessed)

    # ---------------------------------------------------------------- ACPT
    layout, table = None, None
    if v.covers(C.ACPT_OFFSET, 0x400):
        try:
            table = F.parse_acpt(v.get(C.ACPT_OFFSET, 0x400))
        except F.AcptError as e:
            rep.add(FAIL, "ACPT at 0x10000 parses", str(e))
        if table:
            crc_ok = table["crc_calc"] == table["crc_stored"]
            rep.add(PASS if crc_ok else FAIL, "ACPT CRC zlib.crc32(tbl[0:0x%x])" % (table["table_size"] - 4),
                    "stored 0x%08x calc 0x%08x" % (table["crc_stored"], table["crc_calc"]))
            if expected_acpt_crc is not None:
                rep.add(PASS if table["crc_stored"] == expected_acpt_crc else FAIL,
                        "ACPT CRC equals expected 0x%08x" % expected_acpt_crc)
            rep.tables.append(_table_lines(table))
            if crc_ok:
                layout = _layout(table)
        if v.covers(C.ACPT_MIRROR_OFFSET, 0x400):
            mirror = v.get(C.ACPT_MIRROR_OFFSET, 0x400)
            if table:
                same = mirror[:table["table_size"]] == v.get(C.ACPT_OFFSET, table["table_size"])
                if same:
                    rep.add(PASS, "fw1_para table identical to fw0_para table")
                elif set(mirror) == {0xFF}:
                    rep.add(WARN, "fw1_para (mirror table) is erased (all 0xff): no second copy of the table")
                else:
                    rep.add(WARN, "fw1_para table DIFFERS from fw0_para table")
        if param_raw is not None:
            # G4 criterion (revised 2026-12-12 after the first real read): the partition table part must be
            # byte-identical; the FVER record after it holds the build stamp of whoever wrote fw0_para (the
            # factory, 2025-09-15 on this unit; the OTA package carries 2026-02-28 and the OTA does not rewrite
            # fw0_para), so it may differ but must be self-consistent (crc32 of 0x2e8..0x364 at 0x364).
            n = len(param_raw)
            got = v.get(C.ACPT_OFFSET, n)
            if got == param_raw:
                rep.add(PASS, "0x10000+0x%x byte-identical to param_raw.bin (G4 criterion)" % n)
            else:
                t_end, f_end = C.FVER_OFFSET, C.FVER_CRC_OFFSET
                table_same = got[:t_end] == param_raw[:t_end] and got[f_end + 4:] == param_raw[f_end + 4:]
                fver_ok = (got[t_end:t_end + 4] == b"FVER" and
                           zlib.crc32(got[t_end:f_end]) == struct.unpack_from("<I", got, f_end)[0])
                stamp = got[t_end + 0x10:t_end + 0x30].split(b"\0")[0].decode("ascii", "replace")
                rep.add(PASS if table_same else FAIL,
                        "0x10000+0x%x: partition table and padding byte-identical to param_raw.bin" % t_end)
                rep.add(PASS if fver_ok else FAIL,
                        "FVER record differs from param_raw.bin but is self-consistent (crc32 0x%x..0x%x), "
                        "stamp %s" % (t_end, f_end, stamp))
    else:
        rep.add(SKIP, "ACPT at 0x10000 not inside the dump")
    if layout is None:
        layout = _fallback_layout()
        rep.add(INFO, "using the PLAN partition layout for the remaining checks")

    # ---------------------------------------------------------------- ACTH
    for label, _off, _size in C.ACTH_TARGETS:
        off, size = layout.get(label, (None, None))
        if off is None:
            rep.add(WARN, "%s: not in the partition table" % label)
            continue
        if not v.covers(off, size):
            rep.add(SKIP, "%s @0x%x not inside the dump" % (label, off))
            continue
        r = F.check_acth(v.get(off, size))
        if not r["present"]:
            st = WARN if label in ("fw1_boot", "fw0_rec") else FAIL
            note = " (fw0_rec empty changes the class-B analysis, PLAN 0.2)" if label == "fw0_rec" else ""
            rep.add(st, "%s @0x%x: no ACTH image (%s)%s" % (label, off, r["state"], note))
            continue
        detail = "name=%s load=0x%08x run=0x%08x hs=0x%x img_size=0x%x" % (
            r["name"], r["load"], r["run"], r["header_size"], r["img_size"])
        st = PASS if r["ok"] else (WARN if label == "fw1_boot" else FAIL)
        rep.add(st, "%s @0x%x: ACTH header sum %s, data sum %s%s" % (
            label, off, "ok" if r.get("hdr_sum_ok") else "BAD", "ok" if r.get("data_sum_ok") else "BAD",
            "" if r.get("data_checked", True) else " (img_size 0: mbrec would skip the data check)"), detail)

    # ---------------------------------------------------------------- comparisons with stock files
    if stock_mbrec is not None:
        off = layout.get("fw0_boot", (0x8000, 0))[0]
        if v.covers(off, len(stock_mbrec)):
            rep.add(PASS if v.get(off, len(stock_mbrec)) == stock_mbrec else FAIL,
                    "fw0_boot @0x%x starts with the stock mbrec (%d bytes)" % (off, len(stock_mbrec)))
        else:
            rep.add(SKIP, "fw0_boot not inside the dump for the mbrec comparison")
    if stock_app is not None:
        off, size = layout.get("fw0_sys", (0xD2000, 0x2EE000))
        if v.covers(off, len(stock_app)):
            got = v.get(off, len(stock_app))
            if got == stock_app:
                rest = v.get(off + len(stock_app), size - len(stock_app)) if v.covers(off, size) else b""
                rep.add(PASS, "fw0_sys @0x%x contains the stock app.bin (%d bytes)" % (off, len(stock_app)),
                        "rest of partition: %s" % _fill_desc(rest))
            else:
                first = next(i for i in range(len(got)) if got[i] != stock_app[i])
                pages = sum(1 for p in range(0, len(got), 4096) if got[p:p + 4096] != stock_app[p:p + 4096])
                rep.add(FAIL, "fw0_sys @0x%x differs from stock app.bin" % off,
                        "first difference at +0x%x, %d differing 4 KiB pages" % (first, pages))
        else:
            rep.add(SKIP, "fw0_sys not inside the dump for the app.bin comparison")

    # ---------------------------------------------------------------- nvram
    present = {k: False for k in C.NVRAM_WATCH_KEYS}
    covered = 0
    for fid, label in sorted(C.NVRAM_FILE_IDS.items()):
        off, size = layout.get("nvram%d" % fid, (None, None))
        if off is None or not v.covers(off, size):
            rep.add(SKIP, "%s not inside the dump" % label)
            continue
        covered += 1
        segs = F.parse_nvram_region(v.get(off, size))
        if not segs:
            region = v.get(off, size)
            rep.add(WARN, "%s @0x%x: no NVRS segment found (%s)" % (label, off, _fill_desc(region)))
            continue
        hdr_bad = sum(1 for s in segs if not s["hdr_crc_ok"])
        valid_segs = [s for s in segs if s["hdr_crc_ok"] and s["state"] == 0xFF]
        items = [it for s in valid_segs for it in s["items"]]
        bad = [it for it in items if it["status"] == "INVALID" or
               (it["status"] == "VALID" and not (it.get("crc_ok") and it.get("hash_ok")))]
        nvalid = sum(1 for it in items if it["status"] == "VALID")
        nobs = sum(1 for it in items if it["status"] == "OBSOLETE")
        rep.add(PASS if not hdr_bad and not bad and valid_segs else FAIL,
                "%s @0x%x: NVRS CRC-8" % (label, off),
                "%d segments (%d header CRC bad, %d valid), %d valid items, %d obsolete, %d bad items"
                % (len(segs), hdr_bad, len(valid_segs), nvalid, nobs, len(bad)))
        for it in items:
            if it["status"] == "VALID" and it.get("name") in present and it.get("crc_ok"):
                present[it["name"]] = True
    if covered:
        rep.add(INFO, "nvram keys in %d covered region(s) (values never printed): " % covered +
                ", ".join("%s=%s" % (k, "present" if v_ else "absent") for k, v_ in present.items()))
    return rep


def _witness_check(rep, v, unwitnessed):
    """Sectors the dumper could not witness (no in-scope decoy could differ) may be a stale loader buffer.
    Uniform filler (all 0x00 / all 0xFF) is a WARN, anything else a FAIL. Neither may serve as a restore
    source without a fully witnessed re-dump."""
    if unwitnessed is None:
        rep.add(SKIP, "sector witness status unknown (no manifest)")
        return
    if not unwitnessed:
        rep.add(PASS, "every sector witnessed (differed from the prior loader buffer in an agreeing read)")
        return
    uniform = all(_fill_desc(v.get(a, C.SECTOR)) in ("all 0x00", "all 0xFF") for a in unwitnessed
                  if v.covers(a, C.SECTOR))
    rng = "0x%x..0x%x" % (min(unwitnessed), max(unwitnessed) + C.SECTOR)
    rep.add(WARN if uniform else FAIL,
            "%d sector(s) NOT witnessed in %s (%s); could be a stale loader buffer, not a restore source"
            % (len(unwitnessed), rng, "uniform filler" if uniform else "non-uniform content"))


def _fill_desc(b):
    if not b:
        return "n/a"
    if b.count(0) == len(b):
        return "all 0x00"
    if b.count(0xFF) == len(b):
        return "all 0xFF"
    return "data"


def _table_lines(t):
    lines = ["ACPT version 0x%x, table_size 0x%x, %d entries, crc 0x%08x" %
             (t["version"], t["table_size"], t["count"], t["crc_stored"]),
             "  id name     type     fid mir sto flag offset     size       end"]
    for e in t["entries"]:
        lines.append("  %2d %-8s %-8s %3d %3s %3d 0x%02x 0x%08x 0x%08x 0x%08x" % (
            e["index"], e["name"], e["type_name"], e["file_id"], "INV" if e["mirror"] == 0xF else e["mirror"],
            e["storage"], e["flag"], e["offset"], e["size"], e["offset"] + e["size"]))
    return lines


def load_manifest(path):
    with open(path) as f:
        return json.load(f)
