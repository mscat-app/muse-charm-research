"""End-to-end check of relay_pair.RelayTransport without Bluetooth, a tablet or the network.

A fake tablet connects over TCP like the Android relay app, and a fake Muse app (the SDK's
own test Mobile, from linux/tests/test_pairing.py, with its pairing vector) talks through
it to the SDK's real SetupController: hello -> pairing_ready -> client_finished ->
pairing_confirmed -> wifi_scan -> provision_v2 -> auth_ok. Provisioning is stubbed (no
Muse API call, no file written).

  PYTHONPATH=<sdk>/linux/src:<sdk>/linux/tests:. python3 test_relay_pair.py
(pytest is not needed: a stub stands in for the decorators the SDK test modules use.)
"""
from __future__ import annotations

import json
import socket
import sys
import threading
import time
import types


def _stub_pytest() -> None:
    if "pytest" in sys.modules:
        return
    try:
        import pytest  # noqa: F401
        return
    except ImportError:
        pass
    m = types.ModuleType("pytest")
    m.mark = types.SimpleNamespace(parametrize=lambda *a, **k: (lambda f: f))
    m.raises = None
    m.fixture = lambda *a, **k: (lambda f: f)
    sys.modules["pytest"] = m


_stub_pytest()

from musegadget.ble_framing import ChunkAssembler, encode_chunks  # noqa: E402
from musegadget.ble_setup import ProvisionFailed, SetupController  # noqa: E402

import test_ble_setup as T  # noqa: E402
from relay_pair import RelayTransport  # noqa: E402

PORT = 18769
MTU = 185


class FakeTablet:
    """The Android relay's side of the TCP link, plus the phone behind it."""

    def __init__(self) -> None:
        self.mobile = T.Mobile(T.APP)
        self.messages: list = []
        self.assembler = ChunkAssembler()
        self.name = None
        self.lines: list[str] = []
        self.sock = socket.create_connection(("127.0.0.1", PORT), timeout=5)
        self.f = self.sock.makefile("r", encoding="utf-8", newline="\n")
        self.lock = threading.Lock()
        self.say("HELLO relay-1 sdk=34 model=Fake_Tablet")
        threading.Thread(target=self.read, daemon=True).start()

    def say(self, line: str) -> None:
        with self.lock:
            self.sock.sendall((line + "\n").encode())

    def read(self) -> None:
        for line in self.f:
            line = line.strip()
            self.lines.append(line)
            if line.startswith("NAME "):
                self.name = line[5:]
            elif line.startswith("N "):
                packet = bytes.fromhex(line[2:])
                assert len(packet) <= MTU - 3, len(packet)
                msg = self.assembler.feed(packet)
                if msg is not None:
                    self.messages.append(json.loads(msg) if packet[0] == 0xFE else msg.decode())
            elif line == "Q":
                return

    def phone_sends(self, obj: dict) -> None:
        for chunk in encode_chunks(json.dumps(obj).encode(), MTU):
            self.say("W " + chunk.hex())

    def opened(self) -> list:
        return [self.mobile.open(m) for m in self.messages
                if isinstance(m, dict) and m.get("type") == "pairing_encrypted"]

    def statuses(self) -> list[str]:
        return [m["status"] for m in self.opened() if m.get("type") == "status"]

    def wait(self, pred, what: str, timeout: float = 5.0) -> None:
        deadline = time.monotonic() + timeout
        while not pred():
            if time.monotonic() > deadline:
                raise AssertionError(f"timed out waiting for {what}; lines={self.lines[-5:]}")
            time.sleep(0.01)


def main() -> int:
    saved: list = []
    completed = threading.Event()
    ready = threading.Event()
    controller: SetupController | None = None
    transport = RelayTransport(PORT, "MuseGadgetTEST01",
                               on_write=lambda p: controller.on_write(p),
                               on_disconnect=lambda: controller.on_disconnect(),
                               on_ready=ready.set)

    def provision(credentials, commit):
        if not commit(lambda: saved.append(credentials) or True):
            raise ProvisionFailed("error_storage")

    controller = SetupController(pairing=T.make_device(), identity=T.IDENTITY,
                                 version=T.APP["firmware_version"], transport=transport,
                                 network=T.FakeNetwork(), provision=provision,
                                 on_complete=completed.set)
    box: dict = {}
    acc = threading.Thread(target=lambda: box.update(hello=transport.accept(5)))
    acc.start()
    time.sleep(0.2)
    tab = FakeTablet()
    acc.join()
    assert box["hello"].startswith("HELLO relay-1"), box
    tab.wait(lambda: tab.name == "MuseGadgetTEST01", "NAME")
    controller.start()
    runner = threading.Thread(target=transport.run, daemon=True)
    runner.start()
    tab.say("STATE 12")
    tab.say("ADV ok")
    tab.say(f"SUB {MTU}")
    assert ready.wait(2), "ADV ok did not reach on_ready"

    tab.phone_sends(T.hello())
    tab.wait(lambda: any(isinstance(m, dict) and m.get("type") == "pairing_ready" for m in tab.messages),
             "pairing_ready")
    tab.phone_sends(T.client_finished_record())
    tab.mobile.tx_counter = 1
    tab.wait(lambda: tab.statuses() == ["pairing_confirmed"], "pairing_confirmed")
    tab.phone_sends(tab.mobile.seal({"action": "wifi_scan"}))
    tab.wait(lambda: any(m.get("type") == "wifi_scan_result" for m in tab.opened()), "wifi_scan_result")
    tab.phone_sends(tab.mobile.seal(T.PROVISION))
    tab.wait(lambda: "auth_ok" in tab.statuses(), "auth_ok")
    assert completed.wait(2), "on_complete not called"
    assert saved and saved[0].refresh_token == "device-refresh"
    transport.disconnect(1.5)
    tab.wait(lambda: "D 1500" in tab.lines, "D 1500")
    transport.stop()
    tab.wait(lambda: "Q" in tab.lines, "Q")
    controller.stop()
    print("relay pairing loopback: PASS", tab.statuses())
    return 0


if __name__ == "__main__":
    sys.exit(main())
