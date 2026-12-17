"""Transport interface and the real-USB implementation.

A Transport moves raw bulk transfers. `read()` performs one bulk IN transfer and may return fewer bytes than
asked (a short packet ends a transfer); callers use `read_exact()` to accumulate.

UsbTransport imports pyusb lazily, only inside its constructor, and only accepts VID:PID 10d6:10d6.
It can only be constructed with a RealDeviceApproval, which only cli.py creates after checking --real and
the exact approval flag. Tests never construct it.
"""
import time

from . import constants as C


class TransportError(IOError):
    """Any transport failure."""


class TransportTimeout(TransportError):
    """No data within the timeout."""


class DeviceGone(TransportError):
    """The device stopped responding at the USB level (reset, unplugged)."""


class PartialRead(TransportError):
    """read_exact() timed out after receiving `data` (fewer than wanted bytes)."""

    def __init__(self, wanted, data):
        super().__init__("timeout after %d of %d bytes" % (len(data), wanted))
        self.wanted = wanted
        self.data = bytes(data)


class Transport:
    """Base class. write() passes every byte string through wire.OutboundGuard before the subclass's _write():
    nothing outside the read-only whitelist can be sent, whatever code calls write()."""

    kind = "abstract"

    def __init__(self, guard_stage="rom", allow_storage=True, profile="loader", romstub_policy=None,
                 write_policy=None):
        from .wire import OutboundGuard           # local import: wire imports nothing from here
        self.guard = OutboundGuard(guard_stage, allow_storage=allow_storage, profile=profile,
                                   romstub_policy=romstub_policy, write_policy=write_policy)

    def write(self, data, timeout_ms=5000):
        guard = getattr(self, "guard", None)
        if guard is None:
            raise PermissionError("transport has no outbound guard; refusing to send")
        guard.check(data)                          # raises wire.ForbiddenOpcode; nothing is sent
        self._write(bytes(data), timeout_ms)

    def _write(self, data, timeout_ms):
        raise NotImplementedError

    def read(self, max_len, timeout_ms=5000):
        raise NotImplementedError

    def close(self):
        pass

    def wait_gone(self, timeout_s):
        """After a reset command: True once the device has left the bus. Unknown here: None."""
        return None


def read_exact(transport, n, timeout_ms=5000, max_xfer=C.RS_MAX, max_empty=3):
    """Accumulate bulk reads until exactly n bytes arrived. Raises PartialRead on timeout."""
    buf = bytearray()
    empty = 0
    while len(buf) < n:
        try:
            chunk = transport.read(min(n - len(buf), max_xfer), timeout_ms)
        except TransportTimeout:
            raise PartialRead(n, buf)
        if not chunk:
            empty += 1
            if empty >= max_empty:
                raise PartialRead(n, buf)
            continue
        empty = 0
        if len(buf) + len(chunk) > n:
            raise TransportError("device sent %d bytes more than expected" % (len(buf) + len(chunk) - n))
        buf += chunk
    return bytes(buf)


def drain(transport, quiet_reads=2, timeout_ms=200, limit=4096):
    """Read and discard until `quiet_reads` consecutive timeouts. Returns the number of bytes dropped."""
    dropped, quiet, n = 0, 0, 0
    while quiet < quiet_reads and n < limit:
        n += 1
        try:
            dropped += len(transport.read(C.RS_MAX, timeout_ms))
            quiet = 0
        except TransportTimeout:
            quiet += 1
    return dropped


# ------------------------------------------------------------------ approval token
_APPROVAL_KEY = object()


class RealDeviceApproval:
    """Proof that the CLI saw --real and an exact approval flag for one plan step (G3/G4/G5/G4R/G6/G8A/G8/G10)."""

    def __init__(self, step, key):
        if key is not _APPROVAL_KEY:
            raise PermissionError("RealDeviceApproval can only be created by safety.approve_real()")
        if step not in ("G3", "G4", "G5", "G4R", "G6", "G8A", "G8", "G10"):
            raise PermissionError("unknown approval step %r" % (step,))
        self.step = step


def _make_approval(step):
    """Internal: used by safety.approve_real() only."""
    return RealDeviceApproval(step, _APPROVAL_KEY)


# ------------------------------------------------------------------ real USB
class UsbTransport(Transport):
    kind = "usb"

    def __init__(self, approval, wait_s=0.0, log=print, guard_stage="rom", romstub_policy=None, write_policy=None):
        if not isinstance(approval, RealDeviceApproval):
            raise PermissionError("UsbTransport needs a RealDeviceApproval (--real plus the approval flag)")
        # G4R (ROM-only stub) and only G4R uses the romstub guard profile, which needs the payload policy
        g4r = approval.step == "G4R"
        if g4r != (romstub_policy is not None) or (g4r and guard_stage != "rom"):
            raise PermissionError("step G4R needs the romstub policy in the ROM stage; other steps may not use it")
        # G6 (write-path canary) and only G6 uses the g6 guard profile with its write policy
        g6 = approval.step in ("G6", "G8A", "G8", "G10")   # every step that writes uses the g6 guard profile
        if g6 != (write_policy is not None) or (g6 and guard_stage != "rom"):
            raise PermissionError("step G6 needs the canary write policy from the ROM stage on; other steps may "
                                  "not use it")
        try:
            import usb.core  # noqa: F401  (lazy: only on the approved real-device path)
            import usb.util  # noqa: F401
        except ImportError:
            raise RuntimeError("pyusb is not installed. This tool never installs anything; install pyusb and "
                               "libusb yourself before an approved real-device step.")
        self._usb = __import__("usb.core").core
        dev = self._find(wait_s, log)
        if dev.idVendor != C.VID or dev.idProduct != C.PID_ROM_ADFU:     # belt and braces
            raise PermissionError("refusing device %04x:%04x" % (dev.idVendor, dev.idProduct))
        # G3 (enter/leave only): the guard refuses every storage command for the whole session.
        # G4R: ROM stage only, stub windows/entry only, RAM writes limited to the stub image and parameter blocks.
        if approval.step == "G4R":
            Transport.__init__(self, "rom", allow_storage=False, profile="romstub", romstub_policy=romstub_policy)
        elif g6:
            Transport.__init__(self, "rom", allow_storage=True, profile="g6", write_policy=write_policy)
        else:
            Transport.__init__(self, guard_stage, allow_storage=approval.step != "G3")
        try:
            dev.set_configuration()
        except self._usb.USBError as e:
            # macOS may already have configured it (configuration 1); that is all we need
            try:
                cfg = dev.get_active_configuration().bConfigurationValue
            except self._usb.USBError:
                cfg = None
            if cfg != 1:
                raise TransportError("set_configuration failed (%s) and the device is not configured" % e)
            log("set_configuration: %s; device already in configuration 1, continuing" % e)
        self.dev = dev
        self.approval = approval

    def _find(self, wait_s, log):
        end = time.time() + max(0.0, wait_s)
        while True:
            devs = list(self._usb.find(find_all=True, idVendor=C.VID, idProduct=C.PID_ROM_ADFU))
            if len(devs) == 1:
                return devs[0]
            if len(devs) > 1:
                raise PermissionError("more than one 10d6:10d6 device attached; refusing to guess")
            if time.time() >= end:
                raise TransportError("no device in ROM ADFU mode (10d6:10d6) found")
            time.sleep(0.02)

    def _write(self, data, timeout_ms=5000):
        try:
            n = self.dev.write(C.EP_OUT, data, timeout=timeout_ms)
        except self._usb.USBTimeoutError:
            raise TransportTimeout("bulk OUT timeout")
        except self._usb.USBError as e:
            raise DeviceGone("bulk OUT failed: %s" % e)
        if n != len(data):
            raise TransportError("bulk OUT wrote %d of %d bytes" % (n, len(data)))

    def read(self, max_len, timeout_ms=5000):
        try:
            return bytes(self.dev.read(C.EP_IN, max_len, timeout=timeout_ms))
        except self._usb.USBTimeoutError:
            raise TransportTimeout("bulk IN timeout")
        except self._usb.USBError as e:
            raise DeviceGone("bulk IN failed: %s" % e)

    def close(self):
        try:
            __import__("usb.util").util.dispose_resources(self.dev)
        except Exception:
            pass

    def wait_gone(self, timeout_s):
        """Poll the bus (enumeration only, nothing is sent) until no 10d6:10d6 is listed. True if it left."""
        end = time.time() + max(0.0, timeout_s)
        while True:
            try:
                n = len(list(self._usb.find(find_all=True, idVendor=C.VID, idProduct=C.PID_ROM_ADFU)))
            except Exception:
                n = -1
            if n == 0:
                return True
            if time.time() >= end:
                return False
            time.sleep(0.1)
