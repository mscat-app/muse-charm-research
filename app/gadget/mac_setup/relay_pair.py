# Copyright (c) Meta Platforms, Inc. and affiliates.
# Licensed under the Apache License, Version 2.0 (LICENSE-APACHE-2.0 at the top of the repository).
# Modified: main() is adapted from the Muse Gadgets SDK (linux/src/musegadget/pair.py) for this project (see THIRD_PARTY_NOTICES.md).
"""One-time Muse pairing for this Mac, with an Android tablet doing the Bluetooth part.

macOS cannot put the manufacturer data the Muse app looks for into a Bluetooth
advertisement, so the Mac helper (MuseSetupPeripheral.swift) is never listed in the app.
Here the tablet app gadget/android_relay (Muse Gadget Relay) advertises and hosts the
setup service, and relays the bytes over one TCP connection on the home network.
All protocol and crypto (pairing v5, P-256 ECDH, HKDF-SHA256, AES-GCM) stays in the
SDK's own Python code on this Mac, as in mac_pair.py; the SDK token never leaves it.

  export MUSEGADGET_STATE_DIR=~/.musegadget        # 0700, holds identity + pairing
  export MUSEGADGET_SDK_TOKEN=...                  # your mgst_ token; never on argv
  PYTHONPATH=<sdk>/linux/src python3 relay_pair.py [--port 8769]

Use pair_android.sh, which sets all of that and asks for the token without echoing it.
"""
from __future__ import annotations

import argparse
import ipaddress
import logging
import socket
import sys
import threading
import time

from musegadget import __version__, config, identity
from musegadget.ble_framing import CHUNK_STAGGER_S, MAX_PACKET_BYTES
from musegadget.ble_setup import SetupController
from musegadget.pair import BLE_SHUTDOWN_DELAY_S, SETUP_WINDOW_S, _verify_and_save
from musegadget.pairing import PairingSession

from mac_pair import MacNetwork

log = logging.getLogger("relay_pair")
PORT = 8769


def private(addr: str) -> bool:
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return False
    cgnat = ip.version == 4 and ip.packed[0] == 100 and 64 <= ip.packed[1] < 128   # Tailscale
    return ip.is_private or cgnat


class RelayTransport:
    """ble_setup.Transport backed by the tablet relay over TCP."""

    def __init__(self, port: int, name: str, on_write, on_disconnect, on_ready=None) -> None:
        self._port, self._name = port, name
        self._on_write, self._on_disconnect = on_write, on_disconnect
        self._on_ready = on_ready or (lambda: None)
        self._mtu = MAX_PACKET_BYTES + 3
        self._lock = threading.Lock()
        self._send_lock = threading.Lock()
        self._conn: socket.socket | None = None
        self._listener: socket.socket | None = None
        self._done = threading.Event()
        self.subscribed = False

    def mtu(self) -> int:
        with self._lock:
            return self._mtu

    def _line(self, text: str) -> None:
        conn = self._conn
        if conn is None:
            raise ConnectionError("the tablet is not connected")
        with self._send_lock:
            conn.sendall((text + "\n").encode())

    def send_packets(self, packets: list[bytes]) -> None:
        for i, packet in enumerate(packets):
            if i:
                time.sleep(CHUNK_STAGGER_S)
            self._line(f"N {packet.hex()}")

    def disconnect(self, delay: float) -> None:
        try:
            self._line(f"D {int(max(0.0, delay) * 1000)}")
        except OSError:
            pass

    def accept(self, timeout: float) -> str:
        """Wait for the tablet; returns its HELLO line."""
        ls = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        ls.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        ls.bind(("0.0.0.0", self._port))
        ls.listen(1)
        ls.settimeout(timeout)
        self._listener = ls
        deadline = time.monotonic() + timeout
        try:
            while True:
                ls.settimeout(max(0.1, deadline - time.monotonic()))
                conn, (addr, _) = ls.accept()
                if not private(addr):
                    log.warning("refused a connection from a public address")
                    conn.close()
                    continue
                conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                self._conn = conn
                self._file = conn.makefile("r", encoding="utf-8", newline="\n")
                hello = self._file.readline().strip()
                if not hello.startswith("HELLO relay-1"):
                    log.warning("not the relay app: %r", hello[:40])
                    conn.close()
                    self._conn = None
                    continue
                self._line(f"NAME {self._name}")
                return hello
        finally:
            ls.close()
            self._listener = None

    def run(self) -> None:
        for line in self._file:
            kind, _, rest = line.strip().partition(" ")
            if kind == "W":
                self._on_write(bytes.fromhex(rest))
            elif kind == "SUB":
                with self._lock:
                    self._mtu = max(23, int(rest))
                self.subscribed = True
                log.info("phone subscribed, ATT MTU %s", rest)
            elif kind == "MTU":
                with self._lock:
                    self._mtu = max(23, int(rest))
                log.info("ATT MTU now %s", rest)
            elif kind == "UNSUB":
                with self._lock:
                    self._mtu = MAX_PACKET_BYTES + 3
                self.subscribed = False
                self._on_disconnect()
            elif kind == "ADV" and rest == "ok":
                log.info("tablet: advertising")
                self._on_ready()
            else:
                log.info("tablet: %s", line.strip())
            if self._done.is_set():
                break
        self.stop()

    def stop(self) -> None:
        if self._done.is_set():
            return
        self._done.set()
        try:
            self._line("Q")
        except OSError:
            pass
        if self._conn is not None:
            try:
                self._conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            self._conn.close()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--wait", type=int, default=300, help="seconds to wait for the tablet")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    from musegadget import tls
    tls.client_context()   # raises if the trust store is unusable (SSL_CERT_FILE)
    if config.load_json(config.PAIRING_FILE):
        print("already paired; delete pairing.json in the state dir to pair again")
        return 0
    sdk_token = config.sdk_token()
    ident = identity.load_or_create()
    pairing = PairingSession(node_id=ident.setup_node_id, device_id=ident.device_id,
                             mac=ident.mac, firmware_version=__version__, sdk_token=sdk_token)
    completed = threading.Event()
    controller: SetupController | None = None

    def ready() -> None:
        print(f"\n>>> iPhone の Muse アプリ: 設定 > デバイス > デバイスを追加 > {ident.ble_name}\n", flush=True)

    transport = RelayTransport(a.port, ident.ble_name,
                               on_write=lambda p: controller.on_write(p),
                               on_disconnect=lambda: controller.on_disconnect(),
                               on_ready=ready)
    print(f"タブレットの「Muse Gadget Relay」で「開始」を押してください（{a.wait // 60} 分以内）。"
          f" 待ち受け: ポート {a.port}", flush=True)
    try:
        hello = transport.accept(a.wait)
    except socket.timeout:
        print("タブレットから接続がありませんでした")
        return 1
    print("タブレットがつながりました: " + hello.replace("HELLO relay-1 ", ""), flush=True)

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
    sys.exit(main())
