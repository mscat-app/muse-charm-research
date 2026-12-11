"""Test package. Installs an import blocker so that no test can ever import pyusb ("usb")."""
import sys


class _BlockUsb:
    """Meta path finder that refuses `usb` and `usb.*`. Tests must never reach a real-device code path."""

    blocked = []

    def find_spec(self, name, path=None, target=None):
        if name == "usb" or name.startswith("usb."):
            _BlockUsb.blocked.append(name)
            raise ImportError("adfu_ro tests must never import pyusb (%s)" % name)
        return None


if not any(isinstance(f, _BlockUsb) for f in sys.meta_path):
    sys.meta_path.insert(0, _BlockUsb())
