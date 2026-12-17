// Copyright (c) Meta Platforms, Inc. and affiliates.
// Licensed under the Apache License, Version 2.0 (LICENSE-APACHE-2.0 at the top of the repository).
// Modified: ported from the Muse Gadgets SDK to JavaScript for this project (see THIRD_PARTY_NOTICES.md).
// Muse device API from the watch: leased VM lookup and device-token rotation,
// as linux/src/musegadget/muse_api.py and service.py do it (via the cloud
// relay's muse_api.js / net.js), over Glyphix @system.fetch.
//
// @system.fetch differences handled here (seen in the emulator):
//   - a non-2xx response REJECTS with { code: <HTTP status>, message: <reason+body> };
//   - transport failures reject with Glyphix codes (1002 "connect ECONNREFUSED", 5000..5002);
//   - redirects cannot be controlled from JS (the SDK follows them only within
//     the origin); on the watch the phone performs the request.

export const API_BASE = "https://api.muse.ai";
export const API_URLS = ["https://api.muse.ai", "https://hatch-api.meta.ai"];
export const NOISE_HOST = "hatch.metaaivm.com";
export const FETCH_PATH = "/fetch_vms";
export const REFRESH_PATH = "/device_token/refresh";
// 9.1.25: the SDK's POST <api>/vm/wake (commit 7817857, 2026-12-16; linux muse_api.py wake_vm). The commit
// says the server does not accept device tokens there yet (401/403), so today this only logs a refusal.
export const WAKE_PATH = "/vm/wake";
export const WAKE_TIMEOUT_MS = 10000;             // WAKE_TIMEOUT_S
export const WAKE_INTERVAL_MS = 30000;            // WAKE_INTERVAL_S: the floor between two wakes
export const WAKE_REFUSED_MS = 600000;            // WAKE_REFUSED_INTERVAL_S: after 401/403/404, per VM
export const WAKE_LIMITED_MAX_MS = 3600000;       // WAKE_LIMITED_MAX_S: 429 backoff cap
export const TOKEN_REFRESH_AGE_S = 3 * 3600; // service.py: rotate tokens older than this first
// The SDK sends "musegadget/<__version__> (<model>; <system> <machine>) Python/<x.y.z>" on REST and on
// the WebSocket upgrade, and its __version__ in link.register. We send the same product token and
// version, with the watch in the comment and the JS engine instead of Python. Whether the real
// backend looks at either is unknown (the fake does not).
export const SDK_VERSION = "0.1.0"; // musegadget.__version__ of the SDK this port follows
export const USER_AGENT = `musegadget/${SDK_VERSION} (DT Ultra 4 Pro; Glyphix armv8m) QuickJS/2021-03-27`;

/** {scheme, host, port} of an absolute URL, or null. */
export function parseUrl(url) {
  const m = /^([a-z][a-z0-9+.-]*):\/\/(\[[0-9a-fA-F:.]+\]|[^/?#:@]+)(?::(\d+))?(?:[/?#]|$)/i.exec(String(url || ""));
  if (!m) return null;
  return { scheme: m[1].toLowerCase(), host: m[2].toLowerCase(), port: m[3] || "" };
}

/**
 * Test-only API/Noise overrides are honoured only for plain http/ws URLs to a
 * loopback or private-LAN address (the emulator may reach the dev Mac by its
 * LAN IP). Never a public host, never TLS: production always uses Muse's hosts.
 */
export function isTestUrl(url) {
  const u = parseUrl(url);
  if (!u || (u.scheme !== "http" && u.scheme !== "ws")) return false;
  const h = u.host;
  if (h === "localhost" || h === "[::1]" || /^127\./.test(h)) return true;
  const m = /^(\d+)\.(\d+)\.(\d+)\.(\d+)$/.exec(h);
  if (!m) return false;
  const a = Number(m[1]), b = Number(m[2]);
  return a === 10 || (a === 172 && b >= 16 && b <= 31) || (a === 192 && b === 168);
}

/** Where API paths go: the test override, else the pairing's api_url_v2 if allowed, else api.muse.ai. */
export function apiRoot(apiUrlV2, test = {}) {
  if (test && test.apiBase) {
    if (!isTestUrl(test.apiBase)) throw new Error("test.apiBase is for local tests only (http to loopback/LAN)");
    return test.apiBase.replace(/\/+$/, "");
  }
  const v = typeof apiUrlV2 === "string" && API_URLS.indexOf(apiUrlV2) >= 0 ? apiUrlV2 : "";
  return (v || API_BASE).replace(/\/+$/, "");
}

/**
 * The Noise WebSocket base URL (scheme://host[:port]).
 * relay: "ws://<LAN IP>:<port>/<secret>" of tools/noise_relay.py, which opens the real wss:// to the
 * Muse and passes each message across whole (through WearPro, wss:// messages arrive cut to 32 bytes;
 * plain ws:// arrives whole: watch, 2026-12-13). Noise stays end to end. LAN ws:// only.
 */
export function noiseBase(savedHost, test = {}, relay = null) {
  if (relay) {
    if (!isTestUrl(relay)) throw new Error("noiseRelay must be ws:// to a LAN or loopback address");
    return String(relay).replace(/\/+$/, "");
  }
  if (test && test.noiseBase) {
    if (!isTestUrl(test.noiseBase)) throw new Error("test.noiseBase is for local tests only (ws to loopback/LAN)");
    return test.noiseBase.replace(/\/+$/, "");
  }
  return `wss://${NOISE_HOST}`;
}

/**
 * One HTTP exchange through a @system.fetch-shaped function.
 * -> { status: number|null, data: any|null }   (status null = transport failure)
 */
export async function httpJson(fetchFn, { url, method = "GET", headers = {}, body = undefined, timeoutMs = 15000 }) {
  let r;
  try {
    const opts = { url, method, header: headers, responseType: "text", timeout: timeoutMs };
    if (body !== undefined) opts.data = body;
    r = await fetchFn(opts);
  } catch (e) {
    const code = e && typeof e.code === "number" ? e.code : null;
    if (code !== null && code >= 100 && code <= 599) return { status: code, data: null };
    return { status: null, data: null };
  }
  const status = r && typeof r.code === "number" ? r.code : null;
  if (status === null || status < 100 || status > 599) return { status: null, data: null };
  let data = null;
  const raw = r.data;
  if (typeof raw === "string") { try { data = JSON.parse(raw); } catch (e) { data = null; } }
  else if (raw && typeof raw === "object") data = raw;
  return { status, data };
}

/** fetch_vms_with_status -> { vms, status } (status null for a transport failure). */
export async function fetchVms(fetchFn, accessToken, root, timeoutMs = 15000) {
  const { status, data } = await httpJson(fetchFn, {
    url: root + FETCH_PATH, method: "GET",
    headers: { Authorization: `Bearer ${accessToken}`, "X-API-Version": "1.0.0", "User-Agent": USER_AGENT },
    timeoutMs,
  });
  if (status === null || status < 200 || status >= 300) return { vms: [], status };
  if (!data || typeof data !== "object" || Array.isArray(data)) return { vms: [], status };
  if (data.error_title || data.backend_error_code) return { vms: [], status };
  if (!Array.isArray(data.vm_list)) return { vms: [], status };
  const vms = [];
  for (const e of data.vm_list) {
    if (!e || typeof e !== "object") continue;
    const url = e.vm_ws_url || e.vm_url, token = e.vm_auth_token;
    if (url && token) vms.push({ vm_url: url, vm_auth_token: token, vm_name: e.vm_name || "", vm_id: e.vm_id || "", is_default: !!e.default });
  }
  return { vms, status };
}

/** service.select_vm: the VM setup named, else the default, else the first. */
export function selectVm(vms, preferred) {
  if (typeof preferred === "string" && preferred) {
    const vm = vms.find((v) => (v.vm_id || v.vm_name) === preferred);
    if (vm) return vm;
  }
  return vms.find((v) => v.is_default) || vms[0] || null;
}

/**
 * refresh_device_token -> { tokens, status }. Presents only the refresh token
 * (as "Bearer hatch_refresh:<raw>"), never the access token.
 */
export async function refreshDeviceToken(fetchFn, refreshToken, deviceId, root, sdkToken, timeoutMs = 15000) {
  const raw = refreshToken.split(":").pop(); // rsplit(":", 1)[-1]
  const body = { device_id: deviceId };
  if (sdkToken) body.sdk_token = sdkToken;
  const { status, data } = await httpJson(fetchFn, {
    url: root + REFRESH_PATH, method: "POST",
    headers: { Authorization: `Bearer hatch_refresh:${raw}`, "Content-Type": "application/json", "User-Agent": USER_AGENT },
    body: JSON.stringify(body),
    timeoutMs,
  });
  if (status === null || status < 200 || status >= 300) return { tokens: null, status };
  let d = data;
  if (d && typeof d === "object" && d.payload && typeof d.payload === "object") d = d.payload;
  if (d && typeof d.access_token === "string" && d.access_token && typeof d.refresh_token === "string" && d.refresh_token) {
    return { tokens: { access_token: d.access_token, refresh_token: d.refresh_token }, status: 200 };
  }
  return { tokens: null, status: null };
}

/**
 * wake_vm -> { status } (status null for a transport failure). Never throws. Only the device access
 * token and {"vm_id"} go out, as the SDK sends them. No answer is taken to say the token is bad.
 */
export async function wakeVm(fetchFn, accessToken, root, vmId, timeoutMs = WAKE_TIMEOUT_MS) {
  try {
    const { status } = await httpJson(fetchFn, {
      url: root + WAKE_PATH, method: "POST",
      headers: { Authorization: `Bearer ${accessToken}`, "X-API-Version": "1.0.0", "Content-Type": "application/json", "User-Agent": USER_AGENT },
      body: JSON.stringify({ vm_id: vmId }),
      timeoutMs,
    });
    return { status };
  } catch (e) { return { status: null }; }
}

/** service.py _jittered: ms made 0-25 % longer (random() in [0, 1)). */
export function jittered(ms, random = Math.random) { return ms + (ms / 4) * random(); }

/** FNV-1a 32-bit of a string, as hex: the wake waits are kept per VM under this, not under the id. */
export function fnv1a(str) {
  let h = 0x811c9dc5;
  const s = String(str || "");
  for (let i = 0; i < s.length; i++) { h ^= s.charCodeAt(i) & 0xff; h = Math.imul(h, 0x01000193) >>> 0; }
  return ("0000000" + h.toString(16)).slice(-8);
}

/**
 * The SDK's answer rules for one wake (service.py, commit 7817857), on a wait record
 * { floor, vms: { <fnv1a>: { until, limited } } } (ms epoch). Returns the new record; does not mutate.
 *   2xx: the VM's wait goes back to 0.  401/403/404: refused, this VM waits 600 s.
 *   429: limited, 60 s doubling to 3600 s (@system.fetch cannot read Retry-After).  null: the VM's wait is
 *   cleared.  Anything else: only the 30 s floor.  Every wait is made 0-25 % longer.
 */
export function wakeAnswer(rec, key, status, t, random = Math.random) {
  const out = { floor: t + jittered(WAKE_INTERVAL_MS, random), vms: Object.assign({}, (rec && rec.vms) || {}) };
  const prev = out.vms[key] || null;
  if (status === null || (status >= 200 && status < 300)) delete out.vms[key];
  else if (status === 401 || status === 403 || status === 404) out.vms[key] = { until: t + jittered(WAKE_REFUSED_MS, random), limited: 0 };
  else if (status === 429) {
    const lim = Math.min(WAKE_LIMITED_MAX_MS, prev && prev.limited ? prev.limited * 2 : 60000);
    out.vms[key] = { until: t + jittered(lim, random), limited: lim };
  }
  const keys = Object.keys(out.vms);
  if (keys.length > 8) for (const k of keys.slice(0, keys.length - 8)) delete out.vms[k]; // ESP32 keeps 8
  return out;
}
