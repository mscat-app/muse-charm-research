#!/usr/bin/env python3
"""Write a CA bundle for musegadget on macOS, without the roots it refuses.

musegadget (tls.client_context) refuses to run while the trust store still trusts
the compromised eMudhra-linked roots. Python on macOS reads OpenSSL's bundle, which
can still hold them. This copies the macOS system roots and drops every root that
the SDK's own list (tls.DISTRUSTED_ROOTS) names. Then point musegadget at it:

  PYTHONPATH=<sdk>/linux/src python3 make_ca_bundle.py ~/.musegadget/ca.pem
  export SSL_CERT_FILE=~/.musegadget/ca.pem

It reads only public certificates and writes one file (mode 0644).
"""
from __future__ import annotations

import os
import ssl
import subprocess
import sys

from musegadget import tls

SYSTEM_ROOTS = "/System/Library/Keychains/SystemRootCertificates.keychain"


def main(out: str) -> int:
    pem = subprocess.run(["security", "find-certificate", "-a", "-p", SYSTEM_ROOTS],
                         check=True, capture_output=True, text=True).stdout
    kept, dropped = [], []
    for block in pem.split("-----END CERTIFICATE-----"):
        if "-----BEGIN CERTIFICATE-----" not in block:
            continue
        cert = block[block.index("-----BEGIN CERTIFICATE-----"):] + "-----END CERTIFICATE-----\n"
        name = tls.distrusted_name(ssl.PEM_cert_to_DER_cert(cert))
        (dropped if name else kept).append(name or cert)
    out = os.path.expanduser(out)
    with open(out, "w") as f:
        f.writelines(kept)
    os.chmod(out, 0o644)
    print(f"wrote {len(kept)} roots to {out}; dropped {len(dropped)}: {', '.join(dropped) or '-'}")
    return 0 if kept else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "~/.musegadget/ca.pem"))
