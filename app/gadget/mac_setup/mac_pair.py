# Copyright (c) Meta Platforms, Inc. and affiliates.
# Licensed under the Apache License, Version 2.0 (LICENSE-APACHE-2.0 at the top of the repository).
# Modified: main() is adapted from the Muse Gadgets SDK (linux/src/musegadget/pair.py) for this project (see THIRD_PARTY_NOTICES.md).
"""One-time Muse pairing for a Mac, prototype, NOT tested against the Muse app.

Same as linux/src/musegadget/pair.py:pair() but with the BlueZ BleServer
replaced by MuseSetupPeripheral.swift (CoreBluetooth) as a child process.
All protocol and crypto (pairing v5, P-256 ECDH, HKDF-SHA256, AES-GCM,
confirm_app policy) stays in the SDK's own Python code.

  export MUSEGADGET_STATE_DIR=~/.musegadget        # 0700, holds identity + pairing
  export MUSEGADGET_SDK_TOKEN=...                  # your mgst_ token; never on argv
  PYTHONPATH=../sdk/linux/src python3 mac_pair.py ./muse-setup-peripheral

Alternative without this helper: pair once on any Linux box with BlueZ (a
Raspberry Pi), then copy identity.json + pairing.json into the state dir, as
sdk/linux/docs/raspberry-pi-2-headless.md does.
"""
from __future__ import annotations

import logging
import subprocess
import sys
import threading
import time

from musegadget import __version__, config, identity, network, tls
from musegadget.ble_framing import CHUNK_STAGGER_S, MAX_PACKET_BYTES
from musegadget.ble_setup import SetupController
from musegadget.pair import BLE_SHUTDOWN_DELAY_S, SETUP_WINDOW_S, _verify_and_save
from musegadget.pairing import PairingSession

log = logging.getLogger("mac_pair")


class SwiftTransport:
    """ble_setup.Transport backed by the CoreBluetooth helper."""

    def __init__(self, helper: str, name: str, on_write, on_disconnect) -> None:
        self._helper, self._name = helper, name
        self._on_write, self._on_disconnect = on_write, on_disconnect
        self._mtu = MAX_PACKET_BYTES + 3
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._done = threading.Event()

    def mtu(self) -> int:
        with self._lock:
            return self._mtu

    def send_packets(self, packets: list[bytes]) -> None:
        for i, packet in enumerate(packets):
            if i:
                time.sleep(CHUNK_STAGGER_S)
            self._proc.stdin.write(f"N {packet.hex()}\n")
            self._proc.stdin.flush()

    def disconnect(self, delay: float) -> None:
        # CoreBluetooth has no peripheral-side disconnect; the phone drops the link itself.
        log.info("disconnect requested (not possible from CBPeripheralManager)")

    def run(self) -> None:
        self._proc = subprocess.Popen([self._helper, self._name], stdin=subprocess.PIPE,
                                      stdout=subprocess.PIPE, text=True, bufsize=1)
        for line in self._proc.stdout:
            kind, _, rest = line.strip().partition(" ")
            if kind == "W":
                self._on_write(bytes.fromhex(rest))
            elif kind == "SUB":
                with self._lock:
                    self._mtu = max(23, int(rest))
                log.info("phone subscribed, ATT MTU %s", rest)
            elif kind == "UNSUB":
                with self._lock:
                    self._mtu = MAX_PACKET_BYTES + 3
                self._on_disconnect()
            else:
                log.info("helper: %s", line.strip())
            if self._done.is_set():
                break
        self.stop()

    def stop(self) -> None:
        self._done.set()
        if self._proc and self._proc.poll() is None:
            try:
                self._proc.stdin.write("Q\n")
                self._proc.stdin.flush()
            except OSError:
                pass
            self._proc.terminate()


class MacNetwork:
    """The Mac is already online; offer one open 'current connection' entry."""
    is_online = staticmethod(network.is_online)

    @staticmethod
    def current_connection_entry() -> dict:
        return {"ssid": network.CURRENT_CONNECTION_LABEL, "rssi": -40, "secure": False}


def main(helper: str) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    tls.client_context()   # raises if Python's OpenSSL trust store is unusable (set SSL_CERT_FILE)
    if config.load_json(config.PAIRING_FILE):
        print("already paired; delete pairing.json in the state dir to pair again")
        return 0
    sdk_token = config.sdk_token()
    ident = identity.load_or_create()
    pairing = PairingSession(node_id=ident.setup_node_id, device_id=ident.device_id,
                             mac=ident.mac, firmware_version=__version__, sdk_token=sdk_token)
    completed = threading.Event()
    controller: SetupController | None = None
    transport = SwiftTransport(helper, ident.ble_name,
                               on_write=lambda p: controller.on_write(p),
                               on_disconnect=lambda: controller.on_disconnect())

    def finish() -> None:
        completed.set()
        threading.Timer(BLE_SHUTDOWN_DELAY_S, transport.stop).start()

    controller = SetupController(
        pairing=pairing, identity=ident, version=__version__, transport=transport,
        network=MacNetwork(),
        provision=lambda creds, commit: _verify_and_save(creds, commit, ident.setup_node_id, sdk_token),
        on_complete=finish)
    window = threading.Timer(SETUP_WINDOW_S, transport.stop)
    window.daemon = True
    print(f"Pairing open for {SETUP_WINDOW_S // 60} min. In the Muse app: Settings > Devices > "
          f"Developer mode > Allow community devices, then Add Device > {ident.ble_name}")
    controller.start()
    window.start()
    try:
        transport.run()
    except KeyboardInterrupt:
        pass
    finally:
        window.cancel()
        controller.stop()
        transport.stop()
    print("paired" if completed.is_set() else "window closed without pairing")
    return 0 if completed.is_set() else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "./muse-setup-peripheral"))
