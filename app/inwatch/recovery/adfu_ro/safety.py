"""Refusal rules: output paths, loader identity, real-device approval scope."""
import hashlib
import os
import struct

from . import constants as C
from .transport import _make_approval


class Refused(Exception):
    """A safety rule refused the request. Nothing was sent to any device."""


# ------------------------------------------------------------------ output paths
_FORBIDDEN_PREFIXES = ("/dev/", "/Volumes/", "/private/var/vm/")
_FORBIDDEN_EXACT = ("/dev", "/Volumes")
# Dumps are vendor-derived and contain secrets: never inside the source trees. Matched by directory name and,
# location-independently, by this package's own source tree (derived from __file__, no personal paths).
_FORBIDDEN_DIR_NAMES = ("muse-app", "muse-charm-research")
_SOURCE_TREE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))


def _forbidden(path):
    return path in _FORBIDDEN_EXACT or any(path.startswith(p) for p in _FORBIDDEN_PREFIXES)


def _inside_source_tree(path):
    parts = path.split(os.sep)
    if any(name in parts for name in _FORBIDDEN_DIR_NAMES):
        return True
    tree = _SOURCE_TREE.rstrip(os.sep) + os.sep
    return path == _SOURCE_TREE or path.startswith(tree)


def companion_paths(out):
    return out + ".partial", out + ".manifest.json"


def check_output_path(out):
    """Return the absolute output path, or raise Refused.

    Rules: a new regular file (must not exist, not even as a broken symlink); not under /dev or /Volumes
    (checked on the literal and the symlink-resolved path); parent directory exists; the companion
    .partial and .manifest.json files must not exist either.
    """
    if not out:
        raise Refused("no output path given")
    absp = os.path.abspath(out)
    realp = os.path.realpath(out)
    for p in (absp, realp):
        if _forbidden(p):
            raise Refused("refusing output path %s: device nodes and /Volumes are never written" % p)
        if _inside_source_tree(p):
            raise Refused("refusing output path %s: dumps are vendor data with secrets and never go inside the "
                          "source trees (muse-app / muse-charm-research); use private_notes" % p)
    for p in (absp,) + companion_paths(absp):
        if os.path.lexists(p):
            raise Refused("refusing to overwrite existing path %s" % p)
    parent = os.path.dirname(realp)
    if not os.path.isdir(parent):
        raise Refused("output directory %s does not exist" % parent)
    if _forbidden(parent + "/"):
        raise Refused("refusing output directory %s" % parent)
    return absp


# ------------------------------------------------------------------ loader identity
def patch_loader(blob, name):
    """Apply a named in-memory patch to the VERIFIED stock leopard loader. Every original byte is checked
    first and the result must hash to the recorded sha256; anything else is refused. Returns new bytes."""
    if name not in C.LOADER_PATCHES:
        raise Refused("unknown loader patch %r (known: %s)" % (name, ", ".join(sorted(C.LOADER_PATCHES))))
    if hashlib.sha256(blob).hexdigest() != C.LEOPARD_LOADER_SHA256:
        raise Refused("loader patch %r only applies to the stock leopard adfus_u.bin" % name)
    spec = C.LOADER_PATCHES[name]
    d = bytearray(blob)
    for off, old, new in spec["edits"]:
        old, new = bytes.fromhex(old), bytes.fromhex(new)
        if len(old) != len(new) or bytes(d[off:off + len(old)]) != old:
            raise Refused("loader patch %r: bytes at 0x%x are not as expected" % (name, off))
        d[off:off + len(new)] = new
    if hashlib.sha256(bytes(d)).hexdigest() != spec["sha256"]:
        raise Refused("loader patch %r: result sha256 mismatch" % name)
    return bytes(d)


def check_loader(path, expected_sha256=C.LEOPARD_LOADER_SHA256):
    """Read the loader file, check sha256 and the leopard entry literals. Returns the bytes."""
    try:
        with open(path, "rb") as f:
            blob = f.read()
    except OSError as e:
        raise Refused("cannot read loader %s: %s" % (path, e))
    digest = hashlib.sha256(blob).hexdigest()
    if digest in C.KNOWN_BAD_LOADERS:
        raise Refused("refusing loader: this is the %s, not the leopard loader" % C.KNOWN_BAD_LOADERS[digest])
    if digest != expected_sha256:
        raise Refused("refusing loader: sha256 %s is not the leopard adfus_u.bin %s" % (digest, expected_sha256))
    if len(blob) < C.LOADER_VTOR_LITERAL_OFF + 4:
        raise Refused("refusing loader: too short")
    sp, scb, vtor = struct.unpack_from("<III", blob, C.LOADER_SP_LITERAL_OFF)
    if sp == C.LARK_SP:
        raise Refused("refusing loader: initial SP 0x%08x is the lark memory map" % sp)
    if (sp, scb, vtor) != (C.LOADER_SP, C.SCB_VTOR, C.LOADER_VTOR):
        raise Refused("refusing loader: entry literals SP=0x%08x SCB=0x%08x VTOR=0x%08x do not match leopard "
                      "(0x%08x / 0x%08x / 0x%08x)" % (sp, scb, vtor, C.LOADER_SP, C.SCB_VTOR, C.LOADER_VTOR))
    if blob[:4] != bytes.fromhex("8f488546"):          # ldr r0,[pc,#0x23c]; mov sp,r0
        raise Refused("refusing loader: reset code does not load SP from the literal pool")
    hi = C.LOADER_RAM_WINDOW[1] - C.LOADER_RAM_WINDOW[0]
    if len(blob) > hi:
        raise Refused("refusing loader: larger than the RAM window")
    return blob


# ------------------------------------------------------------------ real-device approval
G4_SCOPE = (C.G4_START, C.G4_START + C.G4_LENGTH)
G5_SCOPE = (0, C.FAT_WINDOW_START)
STEP_SCOPES = {"G4": G4_SCOPE, "G5": G5_SCOPE}


def read_scope(approval, start, length):
    """The address window every rs command (targets, decoys, probes) must stay in.

    Real run: the approved step's scope. Mock: the narrowest step scope that contains the range (so the mock
    rehearses exactly what the matching real step would send), else the range itself."""
    if approval is not None:
        return STEP_SCOPES[approval.step]
    for lo, hi in (G4_SCOPE, G5_SCOPE):
        if lo <= start and start + length <= hi:
            return (lo, hi)
    return (start, start + length)


def approve_g3(real, g3_flag):
    """G3 round trip (enter ROM ADFU, load the loader into RAM, handshake, 'af' sub=1): no storage access."""
    if not real or not g3_flag:
        raise Refused("roundtrip needs --real AND --i-have-user-approval-for-G3 (PLAN step G3, owner go-ahead)")
    return _make_approval("G3")


def approve_real(real, g4_flag, g5_flag, start=None, length=None):
    """Return None for the mock, a RealDeviceApproval for an approved real run, or raise Refused."""
    if not real:
        if g4_flag or g5_flag:
            raise Refused("approval flags are only accepted together with --real")
        return None
    if g4_flag and g5_flag:
        raise Refused("give exactly one approval flag")
    if not (g4_flag or g5_flag):
        raise Refused("--real needs an explicit approval flag (--i-have-user-approval-for-G4 or -G5). "
                      "Each real step needs the owner's go-ahead (PLAN section 2).")
    step = "G4" if g4_flag else "G5"
    if start is not None:
        lo, hi = G4_SCOPE if step == "G4" else G5_SCOPE
        if start < lo or start + length > hi:
            raise Refused("range 0x%x+0x%x is outside the %s scope 0x%x..0x%x" % (start, length, step, lo, hi))
    return _make_approval(step)


# ------------------------------------------------------------------ ROM-only stub (step G4R)
G4R_SCOPE = (C.G4_START, C.G4_START + C.G4_LENGTH)       # storage bytes 0x10000..0x18000 (fw0_para), hard limit


def approve_g4r(real, g4r_flag, start, length):
    """G4R: read fw0_para through the ROM-only stub (../romstub). Range hard-limited to G4R_SCOPE."""
    lo, hi = G4R_SCOPE
    if type(start) is not int or type(length) is not int or start % C.SECTOR or length % C.SECTOR \
            or length <= 0 or start < lo or start + length > hi:
        raise Refused("romread range 0x%x+0x%x must be 512-aligned and inside 0x%x..0x%x (step G4R scope)"
                      % (start, length, lo, hi))
    if not real or not g4r_flag:
        raise Refused("romread on hardware needs --real AND --i-have-user-approval-for-G4R (PLAN step G4R, "
                      "owner go-ahead); offline rehearsal: romstub/tests and adfu_ro/tests (emulated ROM)")
    return _make_approval("G4R")


def check_stub(path, expected_sha256=C.ROMSTUB_SHA256):
    """Read the romstub image (romstub/build/romstub.bin), check size and the pinned sha256. Returns the bytes."""
    try:
        with open(path, "rb") as f:
            blob = f.read()
    except OSError as e:
        raise Refused("cannot read stub %s: %s (build it with romstub/build.sh)" % (path, e))
    if not 0 < len(blob) <= C.ROMSTUB_CODE_MAX:
        raise Refused("refusing stub: %d bytes, limit 0x%x" % (len(blob), C.ROMSTUB_CODE_MAX))
    digest = hashlib.sha256(blob).hexdigest()
    if digest != expected_sha256:
        raise Refused("refusing stub: sha256 %s is not the reviewed romstub build %s (rebuild with romstub/build.sh "
                      "and re-run its emulation before changing the pin)" % (digest, expected_sha256))
    return blob


# ------------------------------------------------------------------ write-path canary (step G6)
def approve_g6(real, g6_flag):
    """G6: one fixed block (constants.G6_TARGET) read, saved, written back unchanged, verified. Mock without --real."""
    if not real:
        if g6_flag:
            raise Refused("--i-have-user-approval-for-G6 is only accepted together with --real")
        return None
    if not g6_flag:
        raise Refused("canary on hardware needs --real AND --i-have-user-approval-for-G6 (PLAN step G6, user "
                      "go-ahead); without --real it runs against the mock")
    return _make_approval("G6")


def approve_g8a(real, flag):
    """G8a: loader receive-timeout measurement on the G6 canary block (cut-short writes of the proof pattern)."""
    if not real:
        if flag:
            raise Refused("--i-have-user-approval-for-G8a is only accepted together with --real")
        return None
    if not flag:
        raise Refused("measure on hardware needs --real AND --i-have-user-approval-for-G8a (owner go-ahead)")
    return _make_approval("G8A")


def approve_g8(real, flag):
    """G8: rehearsal write of fw0_sys from the backup (byte-identical to the card), paced, block by block."""
    if not real:
        if flag:
            raise Refused("--i-have-user-approval-for-G8 is only accepted together with --real")
        return None
    if not flag:
        raise Refused("restore on hardware needs --real AND --i-have-user-approval-for-G8 (owner go-ahead)")
    return _make_approval("G8")


def approve_g10(real, flag):
    """G10: write the patched fw0_sys blocks (or write the backup's bytes back), paced, block by block."""
    if not real:
        if flag:
            raise Refused("--i-have-user-approval-for-G10 is only accepted together with --real")
        return None
    if not flag:
        raise Refused("patch on hardware needs --real AND --i-have-user-approval-for-G10 (owner go-ahead)")
    return _make_approval("G10")
