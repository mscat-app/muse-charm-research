"""Static scans of the package source (tests/ excluded): no write/erase opcode can be built, no AT command,
no serial port, pyusb only imported lazily inside UsbTransport, no personal paths or IP addresses.

Single exception (step G6): the storage-write opcode literal may appear exactly once, in canary.py
(canary.WRITE_OPCODE). Every other opcode, the erase opcode included, stays forbidden everywhere."""
import ast
import io
import os
import re
import tokenize
import unittest

PKG = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# loader opcodes other than the whitelisted is/rs/af (all of them, read or write, are unused)
OTHER_LOADER_OPS = {"ws", "es", "wm", "cf", "sf", "rx", "rr", "ic", "si", "gf", "ri", "rm", "rc"}
FORBIDDEN_NAME_PARTS = ("erase", "flash", "swrite", "clear_history", "storage_write", "write_storage",
                        "serase", "ws_", "es_")
FORBIDDEN_TEXT_PARTS = ("swrite", "clear_history", "serase")
FORBIDDEN_NUMBERS = {0x7377, 0x7773, 0x7365, 0x6573}        # 'ws' / 'es' as LE or BE u16
CANARY_FILE, CANARY_OP = "canary.py", "ws"                    # the one allowed occurrence (step G6)


def package_sources():
    for root, dirs, files in os.walk(PKG):
        dirs[:] = [d for d in dirs if d not in ("tests", "__pycache__")]
        for f in files:
            if f.endswith(".py"):
                yield os.path.join(root, f)


class TestSourceScan(unittest.TestCase):
    def test_sources_found(self):
        names = {os.path.basename(p) for p in package_sources()}
        for n in ("wire.py", "session.py", "transport.py", "mock.py", "dumper.py", "cli.py", "verify.py"):
            self.assertIn(n, names)

    def test_no_write_or_erase_opcode_constants(self):
        canary_hits = []
        for path in package_sources():
            with open(path, "rb") as f:
                toks = list(tokenize.tokenize(io.BytesIO(f.read()).readline))
            for tok in toks:
                where = "%s:%d" % (os.path.basename(path), tok.start[0])
                if tok.type == tokenize.STRING:
                    try:
                        val = ast.literal_eval(tok.string)
                    except Exception:
                        continue
                    if isinstance(val, bytes):
                        val = val.decode("latin1")
                    if isinstance(val, str):
                        if val == CANARY_OP and os.path.basename(path) == CANARY_FILE:
                            canary_hits.append(where)
                            continue
                        self.assertNotIn(val, OTHER_LOADER_OPS, "opcode literal %r at %s" % (val, where))
                        low = val.lower()
                        for part in FORBIDDEN_TEXT_PARTS:
                            self.assertNotIn(part, low, "%r at %s" % (part, where))
                elif tok.type == tokenize.NAME:
                    low = tok.string.lower()
                    for part in FORBIDDEN_NAME_PARTS:
                        self.assertNotIn(part, low, "name %r at %s" % (tok.string, where))
                elif tok.type == tokenize.NUMBER:
                    try:
                        num = int(tok.string, 0)
                    except ValueError:
                        continue
                    self.assertNotIn(num, FORBIDDEN_NUMBERS, "number %s at %s" % (tok.string, where))
        self.assertEqual(len(canary_hits), 1, "the G6 write opcode must appear exactly once: %s" % canary_hits)

    def test_write_opcode_only_from_canary(self):
        from .. import canary
        self.assertEqual(canary.WRITE_OPCODE, b"ws")
        for path in package_sources():
            if os.path.basename(path) in (CANARY_FILE,):
                continue
            with open(path) as f:
                src = f.read()
            if "WRITE_OPCODE" in src:          # only the mock may name it (to model the loader), never encode it
                self.assertEqual(os.path.basename(path), "mock.py", path)
                self.assertNotIn("encode_canary_write", src, path)

    def test_no_byte_escapes_for_forbidden_opcodes(self):
        pat = re.compile(r"\\x77\\x73|\\x65\\x73|\\x73\\x77|\\x73\\x65", re.I)
        for path in package_sources():
            with open(path) as f:
                self.assertIsNone(pat.search(f.read()), path)

    def test_no_at_commands_no_serial(self):
        for path in package_sources():
            with open(path) as f:
                src = f.read()
            self.assertNotIn("AT+", src, path)
            self.assertNotIn("WRX", src, path)
            self.assertNotRegex(src, r"\bimport\s+serial\b|\bfrom\s+serial\b", path)
            self.assertNotIn("/dev/cu", src, path)
            self.assertNotIn("/dev/tty", src, path)
            self.assertNotIn("diskutil", src, path)

    def test_usb_imported_only_lazily_in_usbtransport(self):
        for path in package_sources():
            with open(path) as f:
                tree = ast.parse(f.read())
            for node in ast.walk(tree):
                mods = []
                if isinstance(node, ast.Import):
                    mods = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom):
                    mods = [node.module or ""]
                for m in mods:
                    if m == "usb" or m.startswith("usb."):
                        self.assertEqual(os.path.basename(path), "transport.py", path)
            if os.path.basename(path) != "transport.py":
                continue
            # every usb import must sit inside UsbTransport methods
            for cls in [n for n in tree.body if isinstance(n, ast.ClassDef)]:
                for node in ast.walk(cls):
                    if isinstance(node, ast.Import) and any(a.name.startswith("usb") for a in node.names):
                        self.assertEqual(cls.name, "UsbTransport")
            for node in tree.body:
                if isinstance(node, (ast.Import, ast.ImportFrom)):
                    names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module]
                    self.assertFalse(any(n and n.startswith("usb") for n in names), "top-level usb import")

    def test_no_personal_paths_or_ips(self):
        ip = re.compile(r"\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b")
        for path in list(package_sources()) + [os.path.join(PKG, "README.md")]:
            if not os.path.exists(path):
                continue
            with open(path) as f:
                src = f.read()
            self.assertNotIn("/Us" "ers/", src, path)
            self.assertNotIn("/home/", src, path)
            self.assertIsNone(ip.search(src), path)

    def test_tests_never_import_usb(self):
        tdir = os.path.join(PKG, "tests")
        for f in os.listdir(tdir):
            if f.endswith(".py"):
                with open(os.path.join(tdir, f)) as fh:
                    tree = ast.parse(fh.read())
                for node in ast.walk(tree):
                    if isinstance(node, ast.Import):
                        self.assertFalse(any(a.name.split(".")[0] == "usb" for a in node.names), f)
                    if isinstance(node, ast.ImportFrom) and node.module:
                        self.assertNotEqual(node.module.split(".")[0], "usb", f)


if __name__ == "__main__":
    unittest.main()
