// Copyright (c) Meta Platforms, Inc. and affiliates.
// Licensed under the Apache License, Version 2.0 (LICENSE-APACHE-2.0 at the top of the repository).
// Modified: ported from the Muse Gadgets SDK to JavaScript for this project (see THIRD_PARTY_NOTICES.md).
// HTTP and WebSocket plumbing with the SDK's rules for token-carrying requests
// (linux/src/musegadget/muse_api.py, server_hosts.py, link_client.py):
//   - redirects are followed only within the origin (scheme, host, port), at
//     most 5; a POST only on 307/308;
//   - only the hosts pairing may name are used (server_hosts.py allowlist);
//   - test overrides are honoured only for loopback hosts.

export const API_BASE = "https://api.muse.ai";
export const API_URLS = ["https://api.muse.ai", "https://hatch-api.meta.ai"];
export const NOISE_HOST = "hatch.metaaivm.com";
export const MAX_REDIRECTS = 5;
const DEFAULT_PORTS = { "http:": "80", "ws:": "80", "https:": "443", "wss:": "443" };

export function origin(url) {
  let u;
  try { u = new URL(url); } catch { return null; }
  if (!(u.protocol in DEFAULT_PORTS) || !u.hostname || u.username || u.password) return null;
  return `${u.protocol}//${u.hostname.toLowerCase()}:${u.port || DEFAULT_PORTS[u.protocol]}`;
}

export function sameOrigin(a, b) {
  const x = origin(a);
  return x !== null && x === origin(b);
}

export function isLoopbackUrl(url) {
  try {
    const u = new URL(url);
    return ["http:", "ws:"].includes(u.protocol) && ["127.0.0.1", "localhost", "[::1]"].includes(u.hostname);
  } catch { return false; }
}

/**
 * Where API paths go: the test override (loopback only), else the pairing's
 * api_url_v2 if it is one the SDK allows, else https://api.muse.ai.
 */
export function apiRoot(apiUrlV2, env = {}) {
  if (env.MUSE_API_BASE) {
    if (!isLoopbackUrl(env.MUSE_API_BASE)) throw new Error("MUSE_API_BASE is for local tests only (loopback URLs)");
    return env.MUSE_API_BASE.replace(/\/+$/, "");
  }
  const v = typeof apiUrlV2 === "string" && API_URLS.includes(apiUrlV2) ? apiUrlV2 : "";
  return (v || API_BASE).replace(/\/+$/, "");
}

/** The Noise WebSocket base URL (scheme://host[:port]). */
export function noiseBase(savedHost, env = {}) {
  if (env.MUSE_NOISE_BASE) {
    if (!isLoopbackUrl(env.MUSE_NOISE_BASE)) throw new Error("MUSE_NOISE_BASE is for local tests only (loopback URLs)");
    return env.MUSE_NOISE_BASE.replace(/\/+$/, "");
  }
  const host = typeof savedHost === "string" && savedHost === NOISE_HOST ? savedHost : NOISE_HOST;
  return `wss://${host}`;
}

/** fetch() following redirects only within the origin (muse_api._RedirectWithinOrigin). */
export async function fetchWithinOrigin(url, init = {}, fetchImpl = fetch) {
  const method = (init.method || "GET").toUpperCase();
  let current = url;
  for (let followed = 0; ; followed++) {
    const resp = await fetchImpl(current, { ...init, redirect: "manual" });
    if (![301, 302, 303, 307, 308].includes(resp.status)) return resp;
    const loc = resp.headers.get("location");
    let target = null;
    try { target = loc ? new URL(loc, current).toString() : null; } catch { target = null; }
    const ok = target && sameOrigin(current, target) && (method === "GET" || [307, 308].includes(resp.status)) && followed < MAX_REDIRECTS;
    if (!ok) return resp; // a 3xx status: a failure worth retrying, never a rejected token
    current = target;
  }
}

export class UpgradeRejected extends Error {
  constructor(status) { super(`VM refused connection: HTTP ${status}`); this.status = status; }
}

/**
 * Open a client WebSocket with headers, the Workers way (fetch + Upgrade).
 * Returns { send, close, onmessage, onclose } with binary data as Uint8Array.
 */
export async function connectWebSocket(url, headers, fetchImpl = fetch) {
  // Workers' fetch speaks http(s) and upgrades; map ws(s) -> http(s).
  let current = url.replace(/^ws(s?):/, "http$1:");
  let resp;
  for (let followed = 0; ; followed++) {
    resp = await fetchImpl(current, { headers: { ...headers, Upgrade: "websocket" }, redirect: "manual" });
    if (![301, 302, 303, 307, 308].includes(resp.status)) break;
    const loc = resp.headers.get("location");
    let target = null;
    try { target = loc ? new URL(loc, current).toString().replace(/^ws(s?):/, "http$1:") : null; } catch { target = null; }
    if (!target || !sameOrigin(current, target) || followed >= MAX_REDIRECTS) throw new Error(`HTTP ${resp.status}: redirect not followed`);
    current = target;
  }
  if (resp.status === 401 || resp.status === 403) throw new UpgradeRejected(resp.status);
  const ws = resp.webSocket;
  if (!ws) throw new Error(`WebSocket upgrade failed: HTTP ${resp.status}`);
  ws.accept();
  // Newer compatibility dates deliver binary messages as Blob by default.
  try { ws.binaryType = "arraybuffer"; } catch { /* older runtime: ArrayBuffer already */ }
  const adapter = {
    onmessage: null, onclose: null,
    send: (bytes) => ws.send(bytes),
    close: () => { try { ws.close(1000, "bye"); } catch { /* closed */ } },
  };
  // Messages are handed on strictly in arrival order, even if one is a Blob.
  let order = Promise.resolve();
  const deliver = (d) => { if (adapter.onmessage) adapter.onmessage(d); };
  ws.addEventListener("message", (ev) => {
    const data = ev.data;
    if (typeof data === "string") order = order.then(() => deliver(data));
    else if (data instanceof ArrayBuffer) order = order.then(() => deliver(new Uint8Array(data)));
    else if (data && typeof data.arrayBuffer === "function") {
      const bytes = data.arrayBuffer();
      order = order.then(async () => deliver(new Uint8Array(await bytes)));
    } else order = order.then(() => deliver(new Uint8Array(data)));
    order = order.catch(() => {});
  });
  const closed = (why) => {
    order = order.then(() => { if (adapter.onclose) { const f = adapter.onclose; adapter.onclose = null; f(why); } });
  };
  ws.addEventListener("close", (ev) => closed(`code ${ev.code}`));
  ws.addEventListener("error", () => closed("error"));
  return adapter;
}
