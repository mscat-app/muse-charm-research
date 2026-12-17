"""G7: observe how WearPro (iOS) asks for firmware updates. Observation only.

mitmproxy addon. It never changes a request or a response.

    mitmdump -s g7_observe.py --set g7_out=DIR \
             --allow-hosts '(^|\\.)wanruxia\\.com(:[0-9]+)?$|^mitm\\.it(:[0-9]+)?$' --listen-port 8080

Only the vendor's update host is decrypted (--allow-hosts). Every other connection passes
through untouched, and only its host name is counted.

What is written to g7_out (all files mode 600):
  hosts.json         host names WearPro (and the phone) connected to, with counts. No content.
  check_update.json  for each /firmware/checkUpdate exchange: method, path, query parameter
                     NAMES with only the public ones' values kept, status, response JSON.
  tls_failures.json  hosts whose TLS handshake with the proxy failed (= certificate pinning
                     or a CA that is not trusted).
  summary.txt        one-line verdict.

Never stored: header values, cookies, tokens, bodies of other requests, the phone's address.
"""
from __future__ import annotations

import json
import os
import re
import time
from collections import Counter
from urllib.parse import parse_qsl, urlsplit

CHECK_RE = re.compile(r"/firmware/checkUpdate$")
# query values that are public product data and safe to keep (checked 2026-12-11: 88216 is the
# model number shared by every unit of this product, devicePlan is the product line).
PUBLIC_PARAMS = {"devicePlan", "number"}
# response fields we expect from the public GET made on 2026-12-11; anything else is kept only
# as a field name.
PUBLIC_FIELDS = {"name", "version", "versionNum", "fileSize", "originFileName", "forceUpdate",
                 "file", "md5", "content", "remark", "createTime", "updateTime", "id",
                 "devicePlan", "number"}


def redact_query(url: str) -> dict:
    q = parse_qsl(urlsplit(url).query, keep_blank_values=True)
    return {k: (v if k in PUBLIC_PARAMS else "<redacted>") for k, v in q}


def redact_json(obj, depth=0):
    """Keep public fields of the update answer, replace every other value with its type."""
    if depth > 6:
        return "<deep>"
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if isinstance(v, (dict, list)):
                out[k] = redact_json(v, depth + 1)
            elif k in PUBLIC_FIELDS:
                out[k] = v
            else:
                out[k] = f"<{type(v).__name__}>"
        return out
    if isinstance(obj, list):
        return [redact_json(v, depth + 1) for v in obj[:20]]
    return f"<{type(obj).__name__}>"


def _write(path: str, data) -> None:
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        if isinstance(data, str):
            f.write(data)
        else:
            json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


class G7Observe:
    def __init__(self):
        self.out = None
        self.hosts = Counter()
        self.checks = []
        self.tls_fail = Counter()

    # -- mitmproxy hooks ---------------------------------------------------------------
    def load(self, loader):
        loader.add_option("g7_out", str, "", "folder for the G7 observation files")

    def configure(self, updated):
        from mitmproxy import ctx
        if "g7_out" in updated and ctx.options.g7_out:
            self.out = ctx.options.g7_out
            os.makedirs(self.out, mode=0o700, exist_ok=True)

    def http_connect(self, flow):
        self.hosts[flow.request.host] += 1
        self._flush()

    def tls_failed_client(self, data):
        sni = getattr(data.context.client, "sni", None) or "?"
        self.tls_fail[sni] += 1
        self._flush()

    def response(self, flow):
        req = flow.request
        self.hosts[req.host] += 0  # make sure decrypted hosts are listed even without CONNECT
        if not CHECK_RE.search(req.path.split("?", 1)[0]):
            return
        rec = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "method": req.method,
               "host": req.host, "path": req.path.split("?", 1)[0],
               "query": redact_query(req.url), "status": flow.response.status_code,
               "header_names": sorted(req.headers.keys()),
               "response_content_type": flow.response.headers.get("content-type", "")}
        try:
            rec["response"] = redact_json(json.loads(flow.response.get_text(strict=False) or "null"))
        except ValueError:
            rec["response"] = f"<not json, {len(flow.response.content or b'')} bytes>"
        self.checks.append(rec)
        self._flush()

    # -- output --------------------------------------------------------------------------
    def verdict(self) -> str:
        if self.checks:
            return "OBSERVED: checkUpdate was decrypted and recorded (no certificate pinning on this request)"
        if any("wanruxia" in h for h in self.tls_fail):
            return "PINNED-OR-UNTRUSTED: TLS to the update host failed; stop G7 here (see tls_failures.json)"
        if any("wanruxia" in h for h in self.hosts):
            return "SEEN: the update host was contacted but no checkUpdate yet; open the firmware screen in WearPro"
        return "NOTHING-YET: the update host has not been contacted through the proxy"

    def _flush(self):
        if not self.out:
            return
        _write(os.path.join(self.out, "hosts.json"), dict(self.hosts.most_common()))
        _write(os.path.join(self.out, "check_update.json"), self.checks)
        _write(os.path.join(self.out, "tls_failures.json"), dict(self.tls_fail))
        _write(os.path.join(self.out, "summary.txt"), self.verdict() + "\n")


addons = [G7Observe()]
