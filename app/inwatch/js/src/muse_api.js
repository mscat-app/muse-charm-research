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

/** The Noise WebSocket base URL (scheme://host[:port]). */
export function noiseBase(savedHost, test = {}) {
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
