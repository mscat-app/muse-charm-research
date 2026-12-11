"""Static checks over the host tool sources (tests/ and README excluded)."""
from __future__ import annotations

import ast
import io
import re
import tokenize
import unittest

from fakes import HOST

import at_safe

SOURCES = sorted(list(HOST.glob("*.py")) + list(HOST.glob("*.sh")))

# Substrings that must not appear in any string literal or comment of the tools.
FORBIDDEN_SUBSTR = ("partupan", "mergeupan", "nvram", "dump", "jtag", "testwrite", "testreplacedata",
                    "delclock", "clearinfo", "ramdump", "clear_history", "swrite", "flash")
FORBIDDEN_WORD = re.compile(r"(?i)(?<![a-z])ota(?![a-z])")
WRX_RE = re.compile(r"WRX=([A-Za-z0-9_]*)")


def literals_and_comments(path):
    src = path.read_text(encoding="utf-8")
    out = []
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            out.append(node.value)
        elif isinstance(node, ast.Constant) and isinstance(node.value, bytes):
            out.append(node.value.decode("latin-1"))
    for tok in tokenize.generate_tokens(io.StringIO(src).readline):
        if tok.type == tokenize.COMMENT:
            out.append(tok.string)
    return out


class TestStaticSafety(unittest.TestCase):
    def test_sources_present(self):
        names = {p.name for p in SOURCES}
        for n in ("adfu_wait.py", "at_safe.py", "adfu_on_cdc.py", "g3_roundtrip.sh", "usb_ioreg.py",
                  "serial_io.py"):
            self.assertIn(n, names)

    def test_no_forbidden_words(self):
        for p in SOURCES:
            texts = literals_and_comments(p) if p.suffix == ".py" else [p.read_text()]
            for t in texts:
                low = t.lower()
                for w in FORBIDDEN_SUBSTR:
                    self.assertNotIn(w, low, "%s contains %r in %r" % (p.name, w, t[:80]))
                self.assertIsNone(FORBIDDEN_WORD.search(t), "%s: %r" % (p.name, t[:80]))

    def test_every_wrx_mention_is_allow_listed(self):
        names = {c[len("AT+WRX="):] for c in at_safe.ALLOWED}
        for p in SOURCES:
            for m in WRX_RE.finditer(p.read_text()):
                self.assertIn(m.group(1), names, "%s mentions WRX=%s" % (p.name, m.group(1)))

    def test_no_usb_stack_or_raw_disk_access(self):
        bad = re.compile(r"(?m)^\s*(import|from)\s+(usb|pyusb|libusb|ctypes|ctypes\.util)\b")
        for p in SOURCES:
            text = p.read_text()
            self.assertIsNone(bad.search(text), p.name)
            for word in ("libusb", "usb.core", "/Volumes", "diskutil", "/dev/disk", "/dev/rdisk",
                         "dd if=", "dd of="):
                self.assertFalse(word in text, "%s mentions %s" % (p.name, word))

    def test_no_personal_paths_or_addresses(self):
        for p in SOURCES:
            text = p.read_text()
            self.assertNotIn("/Us" "ers/", text, p.name)
            self.assertIsNone(re.search(r"\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b", text), p.name)

    def test_only_guarded_write_writes_to_ports(self):
        for name in ("at_safe.py", "adfu_on_cdc.py"):
            tree = ast.parse((HOST / name).read_text())
            for fn in ast.walk(tree):
                if not isinstance(fn, ast.FunctionDef):
                    continue
                for node in ast.walk(fn):
                    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                            and node.func.attr == "write"):
                        self.assertEqual((name, fn.name), ("at_safe.py", "guarded_write"),
                                         "%s:%s calls .write()" % (name, fn.name))


if __name__ == "__main__":
    unittest.main()
