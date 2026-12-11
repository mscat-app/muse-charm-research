"""Shared test helpers. Every fixture is generated at test time in a temporary directory."""
import hashlib
import os
import shutil
import tempfile
import unittest

from .. import cli
from ..fakeimage import build_fake_loader, build_image
from ..mock import MockDevice, MockTransport
from .. import safety
from .. import session as S
from ..dumper import Dumper


class TempDirCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="adfu_ro_test_")
        self.loader_blob = build_fake_loader()
        self.loader_path = os.path.join(self.tmp, "loader.bin")
        with open(self.loader_path, "wb") as f:
            f.write(self.loader_blob)
        self.loader_sha = hashlib.sha256(self.loader_blob).hexdigest()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def path(self, name):
        return os.path.join(self.tmp, name)

    def run_cli(self, argv):
        lines = []
        rc = cli.main(argv, log=lambda m: lines.append(str(m)))
        return rc, "\n".join(lines)

    def mock_args(self, out, extra=()):
        return ["dump", "--loader", self.loader_path, "--mock-loader-sha256", self.loader_sha,
                "--out", out] + list(extra)


def run_mock_session(device, start, length, loader_blob=None, max_retries=8, decoy_scope="G5"):
    """API-level mock dump. Returns (data, dumper, ended). decoy_scope "G5"/"G4" = that step's scope (what the
    matching real run would allow), None = the dump range itself, or an explicit (lo, hi)."""
    if isinstance(decoy_scope, str):
        decoy_scope = safety.STEP_SCOPES[decoy_scope]
    t = MockTransport(device)
    rom, loader = S.RomClient(t, lambda m: None), S.LoaderClient(t, lambda m: None)
    blob = loader_blob or build_fake_loader()
    chunks = []
    dumper = None
    S.start_loader(rom, blob, sleep=lambda s: None, log=lambda m: None)
    try:
        loader.connect()
        loader.storage_init_card()
        dumper = Dumper(loader, start, length, max_retries=max_retries, log=lambda m: None,
                        decoy_scope=decoy_scope)
        dumper.run(lambda a, d: chunks.append(d))
    finally:
        ended = S.safe_end(loader, lambda m: None)
    return b"".join(chunks), dumper, ended


def image():
    return build_image()


def device(img=None, **kw):
    return MockDevice(img if img is not None else build_image(), **kw)
