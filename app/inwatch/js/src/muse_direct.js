// Copyright (c) Meta Platforms, Inc. and affiliates.
// Licensed under the Apache License, Version 2.0 (LICENSE-APACHE-2.0 at the top of the repository).
// Modified: parts of this file are ported from the Muse Gadgets SDK to JavaScript for this project (see THIRD_PARTY_NOTICES.md).
// museDirect: the Muse relay running INSIDE the watch. The watch itself holds
// the paired identity (rotating device tokens), looks up its Muse VM over
// HTTPS (@system.fetch), opens the Noise WebSocket, speaks the Muse Gadgets SDK
// internet-gadget protocol and gets the reply text and TTS MP3. No Mac, no
// cloud relay. Logic ported from the cloud relay's muselink.js (runTurn,
// _connect, refresh) and the SDK's service.py.
//
//   const md = createMuseDirect({ platform, config })
//   md.setup(identity)            -> { ok, paired, node_id }
//   md.status()                   -> { paired, revoked, node_id, session_open, ... }
//   await md.ask({ text })        -> { heard, text, mp3: ArrayBuffer|null, ms, timing }
//   await md.ask({ wav })         (wav: ArrayBuffer | Uint8Array RIFF/WAVE, <= 2 MiB)
//   await md.call(wav, opts)      one realtime voice call with that question (voice_call.js): a second,
//                                 voice-only Noise session (app_id=hatch-web, no link.register) ->
//                                 { live, reason, audioMs, text, heard, endConfirmed, timing, ... };
//                                 opts.onEvent(type), opts.onAudio(Int16Array 24 kHz), opts.onText(text, {role, final});
//                                 rejects before live with { status, asleep, beforeLive: true }
//   await md.play(mp3)            -> playback handle (tts.js playFile)
//   md.close(); md.unpair()
//   9.1.25 keep awake (the SDK's BLE keepalive, zephyr mg_vm_link.c / esp32 noise_control):
//   md.hold(untilMs)              "there is a task until then" (never shortens; noise_ctrl_task_hold)
//   md.tick()                     every ~5 s: with a task, an empty BodyChunk 15 s after the last send,
//                                 GET /api/gadget/me after 60 s without a word, close after 150 s;
//                                 20 s after the task ended the session is closed (once)
//   await md.wakeVm()             POST /vm/wake with the SDK's waits (>= 30 s apart, 600 s per VM after a
//                                 refusal, 429 doubling to 3600 s, +0-25 %); waits kept in storage
//
// platform = {
//   fetch:            @system.fetch module (or a function with its fetch(opts) shape)
//   storage:          @system.storage (sync get/set/delete)
//   file, media:      @system.file, @system.media (only for play())
//   websocketfactory: @system.websocketfactory (emulator / newer runtimes)
//   gxws:             require('@system.test') on the patched firmware (gxws binding + native crypto)
//   loadNative:       optional () => require('@system.test'): PREFERRED on the watch. museDirect calls it
//                     lazily, only while the native kill switch allows it (see "native kill switch")
//   nativeCrypto:     optional native crypto module (default: gxws). Each primitive is used only
//                     after a known-answer self-test; otherwise the pure-JS code runs
//   cryptoProvider:   optional ready-made provider (tests)
//   log:              optional (line) => void; never receives tokens
//   onIdentityUnsaved: optional (identity) => void; called with the rotated identity when
//                     @system.storage could not persist it (the old refresh token is already dead):
//                     show it in a recovery UI. It is never logged.
// }
//
// Native kill switch (config.nativeGuard, default on): before each native stage ("load" =
// loadNative(), "crypto" = the known-answer self-test, "gxws" = the first socket until link.open
// settles) a per-stage counter in storage (config.guardKey) is incremented and persisted; it goes
// back to 0 when the stage returns, with or without a JS error. A crash or reboot inside native code
// leaves the counter up. After config.maxNativeFailures (2) such stages, that stage is skipped for good:
// pure-JS crypto and @system.websocketfactory (or no socket) only, until resetNativeGuard().

import { LinkSession, noiseUrl, MAX_VOICE_BYTES, HttpStreamError } from "./link.js";
import { fetchVms, refreshDeviceToken, selectVm, apiRoot, noiseBase, TOKEN_REFRESH_AGE_S, USER_AGENT, SDK_VERSION, wakeVm as wakeVmApi, wakeAnswer, jittered, fnv1a, WAKE_INTERVAL_MS, WAKE_LIMITED_MAX_MS } from "./muse_api.js";
import { sendAndWait } from "./converse.js";
import { safeError } from "./redact.js";
import { mp3DurationMs, isWav } from "./audio.js";
import { pickConnector } from "./ws_adapters.js";
import { createAutoCryptoProvider, unwrapNativeModule } from "./crypto_provider.js";
import { concatList, toU8 } from "./bytes.js";
import { playMp3 } from "./tts.js";
import { runVoiceCall, parseWav, CallError, CALL_APP_ID, ASLEEP_RE as CALL_ASLEEP_RE } from "./voice_call.js";

export const VERSION = "0.2.0"; // museDirect itself; link.register carries the SDK version (SDK_VERSION)
const NODE_ID_RE = /^[a-z]+-[0-9a-f]{6}$/;
const SDK_TOKEN_RE = /^mgst_[A-Za-z0-9_-]{42}[AEIMQUYcgkosw048]$/;
const SESSION_ID_RE = /^[A-Za-z0-9-]{1,128}$/;
const now = () => Date.now();

const DEFAULTS = {
  transport: "auto",               // "auto" | "gxws" | "websocketfactory"
  storageKey: "museDirect.identity",
  turnTimeoutMs: 60000,
  handshakeTimeoutMs: 30000,
  openTimeoutMs: 20000,            // WebSocket open cap (each connect stage is also cut to the turn deadline)
  linkIdleMs: 120000,
  probeIdleMs: 20000,              // a session idle this long is probed before reuse (SDK: WS ping every 20 s)
  probeTimeoutMs: 5000,
  keepaliveMs: 15000,              // 9.1.25: NOISE_CTRL_KEEPALIVE_MS / MG_VM_KEEPALIVE_MS: keeps the VM and the socket alive; 0: none.
                                   // It goes from the phone to the cloud, not over Bluetooth, so it does not keep WearPro awake
                                   // (the watch's nudge does); the SDK's "keep the iOS app awake" is its BLE route (zephyr mg_vm_link.c 350-352)
  rxCheckMs: 60000,                // with a task, probe after this long without a word (esp32 KEEPALIVE_INTERVAL_MS)
  rxDeadMs: 150000,                // with a task, close after this long without a word (esp32 RX_IDLE_TIMEOUT_MS)
  idleCloseMs: 20000,              // close this long after the task ended (NOISE_CTRL_IDLE_CLOSE_MS)
  wakeKey: "museDirect.wakeHold",  // storage key of the /vm/wake waits ({floor, node, vms: {fnv1a(vm): {until, limited}}})
  allowWeakRng: false,             // true: allow Noise keys from the fallback-weak RNG with the real Muse (development only)
  upgradeUserAgent: USER_AGENT,    // User-Agent on the WebSocket upgrade, as the SDK sends one; null: none
  native: "auto",                  // "auto" | "off": "off" never touches system.test natives
  nativeGuard: true,               // the native kill switch (see above)
  maxNativeFailures: 2,
  guardKey: "museDirect.nativeGuard",
  sessionId: null,                 // Muse side chat id, or null for the main chat
  outputModality: "voice",         // "voice" gets TTS MP3; "text" does not
  device: "mcu-wearable",
  displayName: "Muse Watch",
  modelId: "dtno1-watch-inwatch",
  modelName: "DT Ultra 4 Pro watch (in-watch relay)",
  maxMp3Bytes: 2 * 1024 * 1024,
  x25519Slice: 16,
  pinRemoteStatic: null,           // optional hex of the VM's Noise static key (the SDK does not pin)
  test: null,                      // { apiBase, noiseBase }: loopback/LAN http/ws only, for local tests
  noiseRelay: null,                // "ws://<LAN IP>:<port>/<secret>": the Mac's tools/noise_relay.py (muse_api.noiseBase)
  gxwsOptions: {},
  wsfOptions: {},
};

function fetchFunction(f) {
  if (typeof f === "function") return f;
  if (f && typeof f.fetch === "function") return (opts) => f.fetch(opts);
  return null;
}

/**
 * The native kill switch: per-stage crash counters persisted in @system.storage. enter() must be
 * persisted BEFORE the native call; if storage cannot be written, the stage is not run at all.
 */
function createNativeGuard(storage, key, max) {
  const read = () => {
    try { const g = storage.get(key); return g && typeof g === "object" ? Object.assign({}, g) : {}; } catch (e) { return {}; }
  };
  const write = (g) => { try { storage.set(key, g); return true; } catch (e) { return false; } };
  return {
    tripped: (stage) => (read()[stage] || 0) >= max,
    enter(stage) { const g = read(); g[stage] = (g[stage] || 0) + 1; return write(g); },
    leave(stage) { const g = read(); if (g[stage]) { g[stage] = 0; write(g); } },
    state: () => read(),
    reset: () => write({}),
  };
}

export function createMuseDirect({ platform = {}, config = {} } = {}) {
  const c = Object.assign({}, DEFAULTS, config);
  if (c.sessionId && !SESSION_ID_RE.test(c.sessionId)) throw new Error("sessionId must be 1 to 128 letters, digits or '-'");
  const log = (m) => { try { (platform.log || ((x) => console.log(x)))(`[museDirect] ${m}`); } catch (e) { /* ignore */ } };
  const fetchFn = fetchFunction(platform.fetch);
  const storage = platform.storage;
  const guard = c.nativeGuard && storage && typeof storage.get === "function" && typeof storage.set === "function"
    ? createNativeGuard(storage, c.guardKey, c.maxNativeFailures) : null;
  const notes = []; // why native stages were skipped (status().native_notes)
  // Runs fn as a guarded native stage; returns fn's value, or `skipped` when the kill switch is up.
  const stage = (name, fn, skipped) => {
    if (guard && guard.tripped(name)) { notes.push(`${name}: disabled by the kill switch`); return skipped; }
    if (guard && !guard.enter(name)) { notes.push(`${name}: storage not writable, not run`); return skipped; }
    try { return fn(); } finally { if (guard) guard.leave(name); }
  };

  // Native module: platform.gxws / nativeCrypto as given, or loaded lazily (and guarded) via loadNative().
  let nativeMod = null, gxwsMod = null;
  if (c.native !== "off") {
    nativeMod = unwrapNativeModule(platform.nativeCrypto || platform.gxws || null);
    gxwsMod = unwrapNativeModule(platform.gxws || null);
    if (!platform.gxws && typeof platform.loadNative === "function") {
      const m = stage("load", () => { try { return unwrapNativeModule(platform.loadNative()) || null; } catch (e) { notes.push("load: " + safeError(e)); return null; } }, null);
      gxwsMod = m;
      if (!nativeMod) nativeMod = m;
    }
  }
  // Native crypto when the (patched) system.test module has x25519/aesgcmSeal/aesgcmOpen/random that
  // pass their known-answer tests; pure JS for anything missing or failing (stock firmware: all JS).
  const provider = platform.cryptoProvider || (nativeMod
    ? stage("crypto", () => createAutoCryptoProvider(nativeMod, { x25519Slice: c.x25519Slice }), null)
    : null) || createAutoCryptoProvider(null, { x25519Slice: c.x25519Slice });
  const weakRng = provider.rngSource !== "trng";
  const testMode = !!(c.test && (c.test.apiBase || c.test.noiseBase));
  if (weakRng) {
    log("WARNING: no hardware RNG (rng=" + provider.rngSource + "). Noise keys from this source are guessable; " +
      (testMode || c.allowWeakRng ? "allowed for local tests / by allowWeakRng." : "connections to the real Muse are refused."));
  }
  let transport = null; // resolved lazily so status() works without a socket module
  const getTransport = () => {
    if (!transport) {
      let gx = gxwsMod;
      if (gx && guard && guard.tripped("gxws")) { gx = null; if (notes.indexOf("gxws: disabled by the kill switch") < 0) notes.push("gxws: disabled by the kill switch"); }
      transport = pickConnector({ gxws: gx, websocketfactory: platform.websocketfactory, prefer: c.transport, gxwsOptions: c.gxwsOptions, wsfOptions: c.wsfOptions });
    }
    return transport;
  };

  const st = { link: null, connecting: null, refreshing: null, chain: Promise.resolve(), idleTimer: null, connects: 0, invokesRefused: 0, turns: 0, last: null, unsaved: null, probes: 0, probeFailures: 0,
    taskUntil: 0, inTurn: false, probing: false, keepalives: 0, lastVm: null, waking: null, wakes: 0, lastWake: null };
  const random = typeof platform.random === "function" ? platform.random : Math.random; // only for the wake jitter

  // ---- identity (persisted with @system.storage) ------------------------------

  const identity = () => {
    if (st.unsaved) return st.unsaved; // rotated tokens that storage did not keep: memory is the truth
    try { return (storage && storage.get(c.storageKey)) || null; } catch (e) { return null; }
  };
  const saveIdentity = (id) => { storage.set(c.storageKey, id); };
  /**
   * Persist a rotated identity and read it back. On failure keep it in memory (identity() returns
   * it), hand it to platform.onIdentityUnsaved for a recovery UI, and retry on the next connect.
   */
  const persistRotated = (id) => {
    let ok = false;
    try {
      saveIdentity(id);
      const back = storage.get(c.storageKey);
      ok = !!(back && back.refresh_token === id.refresh_token && back.access_token === id.access_token);
    } catch (e) { ok = false; }
    if (ok) { st.unsaved = null; return true; }
    const first = !st.unsaved || st.unsaved.refresh_token !== id.refresh_token;
    st.unsaved = id;
    log("could not persist the rotated device tokens; keeping them in memory" + (platform.onIdentityUnsaved ? " and handing them to the recovery UI" : ""));
    if (first && typeof platform.onIdentityUnsaved === "function") { try { platform.onIdentityUnsaved(Object.assign({}, id)); } catch (e) { /* ignore */ } }
    return false;
  };
  const paired = () => { const id = identity(); return !!(id && !id.revoked && id.access_token && id.refresh_token); };
  const sdkToken = (id) => {
    const t = String((id && id.sdk_token) || "").trim();
    if (t && !SDK_TOKEN_RE.test(t)) { log("SDK token is not valid; not sent"); return null; }
    return t || null;
  };

  function setup(body) {
    if (!body || typeof body !== "object") return { ok: false, error: "identity must be an object" };
    const str = (k) => (typeof body[k] === "string" ? body[k].trim() : "");
    const problem =
      !str("access_token") || !str("refresh_token") ? "pairing lacks device tokens" :
      !NODE_ID_RE.test(str("node_id")) ? "pairing has no valid node_id (pair again with a current SDK)" :
      body.access_token_saved_at !== undefined && !(typeof body.access_token_saved_at === "number" && body.access_token_saved_at >= 0) ? "invalid access_token_saved_at" :
      str("sdk_token") && !SDK_TOKEN_RE.test(str("sdk_token")) ? "sdk_token is not a valid gadgets.muse.ai token" : null;
    if (problem) return { ok: false, error: problem };
    const id = {
      access_token: str("access_token"),
      refresh_token: str("refresh_token"),
      node_id: str("node_id"),
      api_url_v2: str("api_url_v2"),
      noise_host: str("noise_host"),
      preferred_vm_id: str("preferred_vm_id"),
      access_token_saved_at: typeof body.access_token_saved_at === "number" ? body.access_token_saved_at : 0,
      sdk_token: str("sdk_token"),
      loaded_at: Math.floor(now() / 1000),
    };
    closeLink();
    st.unsaved = null;
    saveIdentity(id);
    log(`identity loaded for ${id.node_id}`);
    return { ok: true, paired: true, node_id: id.node_id };
  }

  /**
   * Rotate the device tokens (service.py _maybe_refresh). The rotated pair is
   * written to storage BEFORE it is used: refresh tokens rotate, and a lost
   * pair would unpair the watch.
   */
  async function refresh(id, force, timeoutMs = 15000) {
    if (!force && (id.access_token_saved_at || 0) > now() / 1000 - TOKEN_REFRESH_AGE_S) return id;
    if (st.refreshing) return st.refreshing;
    st.refreshing = (async () => {
      const root = apiRoot(id.api_url_v2, c.test);
      const { tokens, status } = await refreshDeviceToken(fetchFn, id.refresh_token, id.node_id, root, sdkToken(id), timeoutMs);
      const current = identity();
      if (!current || current.refresh_token !== id.refresh_token) {
        if (current && !current.revoked) return current; // a new identity was loaded meanwhile
        throw new Error("pairing changed while its token rotated");
      }
      if (tokens) {
        const rotated = Object.assign({}, current, { access_token: tokens.access_token, refresh_token: tokens.refresh_token, access_token_saved_at: Math.floor(now() / 1000) });
        persistRotated(rotated);
        log("device token rotated");
        return rotated;
      }
      if (status === 401) {
        st.unsaved = null;
        try { saveIdentity({ node_id: current.node_id, revoked: true, revoked_at: Math.floor(now() / 1000) }); } catch (e) { /* revoked either way */ }
        log("pairing revoked by Muse");
        throw new Error("pairing revoked: pair again and run setup() with the new identity");
      }
      if (force) throw new Error(`token refresh failed (${status === null ? "network" : "HTTP " + status})`);
      return current; // transient: keep using the current token while it works
    })();
    try { return await st.refreshing; } finally { st.refreshing = null; }
  }

  // ---- the Muse session --------------------------------------------------------

  function closeLink() {
    if (st.idleTimer) { clearTimeout(st.idleTimer); st.idleTimer = null; }
    if (st.link) { st.link.close(); st.link = null; }
  }

  function armIdle() {
    if (st.idleTimer) clearTimeout(st.idleTimer);
    st.idleTimer = null;
    if (!st.link || st.taskUntil > now()) return; // keep awake: tick() closes it 20 s after the task
    st.idleTimer = setTimeout(() => {
      st.idleTimer = null;
      if (st.link) { log("closing idle Muse session"); closeLink(); }
    }, c.linkIdleMs);
  }

  /**
   * The live session, or a new one. A session that has been quiet for probeIdleMs is probed first
   * (GET /api/gadget/me, probeTimeoutMs): a half-open link (the phone's BT or network dropped and no
   * close came) is then replaced instead of failing every later turn.
   */
  async function ensureLink(deadline = Infinity) {
    if (st.link && st.link.alive) {
      const link = st.link;
      if (now() - link.lastActivityAt < c.probeIdleMs) return link;
      st.probes++;
      try {
        await link.probe(Math.max(1, Math.min(c.probeTimeoutMs, deadline - now())));
        if (link.alive) return link;
      } catch (e) {
        st.probeFailures++;
        log(`idle Muse session did not answer (${safeError(e)}); reconnecting`);
      }
      if (st.link === link) closeLink();
    }
    if (st.connecting) return st.connecting;
    st.connecting = connect(deadline);
    try { return await st.connecting; } finally { st.connecting = null; }
  }

  /** Token refresh, fetch_vms, the VM choice (connect() and call()): -> { id, vm, left(cap) }. */
  async function pickVm(deadline = Infinity) {
    if (!fetchFn) throw new Error("platform.fetch is missing");
    if (weakRng && !testMode && !c.allowWeakRng) {
      throw new Error("no hardware RNG: refusing to make Noise keys for the real Muse from the fallback-weak RNG (needs the patched firmware's TRNG; config.allowWeakRng is for development only)");
    }
    const left = (cap) => {
      const l = deadline - now();
      if (l <= 0) throw new Error("turn deadline reached while connecting");
      return Math.min(cap, l);
    };
    let id = identity();
    if (!id || id.revoked || !id.access_token) throw new Error("not paired: run setup() with the identity first");
    if (st.unsaved) persistRotated(st.unsaved); // retry a failed save
    id = await refresh(id, false, left(15000));
    const root = apiRoot(id.api_url_v2, c.test);
    let { vms, status } = await fetchVms(fetchFn, id.access_token, root, left(15000));
    if (status === 401) {
      log("device token rejected by the API; refreshing");
      id = await refresh(id, true, left(15000));
      ({ vms, status } = await fetchVms(fetchFn, id.access_token, root, left(15000)));
      if (status === 401) throw new Error("device token rejected after refresh");
    }
    const vm = selectVm(vms, id.preferred_vm_id);
    if (!vm) throw new Error(`no Muse VM available (${status === null ? "network" : "HTTP " + status})`);
    st.lastVm = vm.vm_id || vm.vm_name || null; // for wakeVm(); never logged
    // what the API says about the VM (state words only; ids masked) — 2026-12-16: every socket open was
    // refused with "error 13: Permission denied" while the API calls worked
    try {
      const words = {};
      for (const k of Object.keys(vm)) { const v = vm[k]; if (/token|auth|secret|key|id$|_id|url|host|name/i.test(k)) continue; if (typeof v === "boolean" || typeof v === "number" || (typeof v === "string" && v.length <= 24 && !/^[A-Za-z0-9_-]{16,}$/.test(v))) words[k] = v; }
      log(`VM picked (${(vms || []).length} listed): ${JSON.stringify(words).slice(0, 240)}`);
    } catch (e) { /* only a log line */ }
    return { id, vm, left };
  }

  async function connect(deadline = Infinity) {
    if (st.link) { st.link.close(); st.link = null; }
    const { id, vm } = await pickVm(deadline);
    const t = getTransport();
    const link = new LinkSession({
      url: noiseUrl(noiseBase(id.noise_host, c.test, c.noiseRelay), vm.vm_id || vm.vm_name),
      vmToken: vm.vm_auth_token,
      device: { nodeId: id.node_id, displayName: c.displayName, version: SDK_VERSION, modelId: c.modelId, modelName: c.modelName },
      connect: t.connect,
      provider,
      log,
      handshakeTimeoutMs: c.handshakeTimeoutMs,
      openTimeoutMs: c.openTimeoutMs,
      userAgent: c.upgradeUserAgent || null,
      onInvokeRefused: () => { st.invokesRefused++; },
    });
    // The first native sockets are a guarded stage: a crash in gxws/MAS code counts towards the kill switch.
    const guardGx = t.kind === "gxws" && guard;
    if (guardGx && !guard.enter("gxws")) throw new Error("native socket not started: storage is not writable for the kill switch");
    const wsUrl = noiseUrl(noiseBase(id.noise_host, c.test, c.noiseRelay), vm.vm_id || vm.vm_name);
    try {
      // A pinned VM key is checked inside the handshake, before message 3 and link.register.
      await link.open({ deadline, pinRemoteStatic: c.pinRemoteStatic });
    } catch (e) {
      // 2026-12-16: every socket open got "error 13: Permission denied" while the API calls worked. The
      // same address over plain HTTPS says whether the server refuses us (401/403) or the socket never
      // left the phone. Only the status and the host's shape are logged (ids masked, no tokens).
      if (/error 13|Permission denied/i.test(safeError(e)) && !st.diag13) {
        st.diag13 = true;
        const host = String(wsUrl).replace(/^wss?:\/\//, "").replace(/[/?].*$/, "").replace(/[A-Za-z0-9]{8,}/g, "•");
        try {
          const r = await fetchFn({ url: String(wsUrl).replace(/^ws/, "http"), method: "GET", header: { Authorization: `Bearer ${vm.vm_auth_token}` }, responseType: "text", timeout: 8000 });
          log(`socket refused; the same address over HTTPS (${host}) answers ${r && r.code}`);
        } catch (x) {
          const code = x && typeof x.code === "number" ? x.code : null;
          log(`socket refused; the same address over HTTPS (${host}) ${code !== null ? "answers " + code : "fails too"}`);
        }
      }
      throw e;
    } finally { if (guardGx) guard.leave("gxws"); }
    const nodeId = id.node_id;
    link.ended.promise.then((outcome) => {
      if (st.link === link) st.link = null;
      if (outcome === "unpaired") {
        const cur = identity();
        st.unsaved = null;
        if (cur && cur.node_id === nodeId) { try { saveIdentity({ node_id: cur.node_id, revoked: true, revoked_at: Math.floor(now() / 1000) }); } catch (e) { /* ignore */ } }
      }
    });
    st.link = link;
    st.connects++;
    return link;
  }

  // ---- turns --------------------------------------------------------------------

  async function runTurn(input, opts) {
    st.inTurn = true;
    try { return await runTurn1(input, opts); } finally { st.inTurn = false; }
  }
  async function runTurn1(input, opts) {
    const t0 = now();
    const deadline = t0 + (opts.timeoutMs || c.turnTimeoutMs);
    const timing = {};
    const mark = (k, since) => { timing[k] = now() - since; };
    const heard = input.kind === "text" ? input.text : "";
    try {
      const tc = now();
      const connects0 = st.connects;
      const link = await ensureLink(deadline);
      const reused = st.connects === connects0;
      mark("connect_ms", tc);
      timing.reused_session = reused;
      if (!reused) Object.assign(timing, link.timing);
      if (st.idleTimer) { clearTimeout(st.idleTimer); st.idleTimer = null; }
      const outputModality = opts.outputModality || c.outputModality;
      const sendOpts = { sessionId: c.sessionId, outputModality, device: c.device };
      if (input.kind === "wav" && typeof opts.message === "string" && opts.message.trim()) sendOpts.message = opts.message; // a note sent with the voice
      const send = input.kind === "wav" ? () => link.sendVoice(input.wav, sendOpts) : () => link.sendChat(heard, sendOpts);
      const tw = now();
      log(`turn: sending ${input.kind === "wav" ? "voice (" + input.wav.byteLength + " bytes)" : "text"}`);
      const result = await sendAndWait(link, send, c.sessionId, deadline, timing, t0);
      mark("reply_ms", tw);
      const text = result.reply || "";
      log(`turn: reply ${text.length} chars after ${timing.reply_ms} ms`);
      if (result.reply === null || result.partial) throw new Error(result.detail || "no answer");
      // the text is known now; the voice takes ~10 s more. onText lets the caller show it at once.
      if (typeof opts.onText === "function") { try { opts.onText({ heard, text, timing: Object.assign({}, timing) }); } catch (e) { log(`onText threw: ${safeError(e)}`); } }
      let mp3 = null, ms = 0;
      const ids = [...result.turn.replies.values()].filter((r) => r.text.trim()).map((r) => r.message_id);
      if (ids.length && outputModality === "voice" && opts.tts !== false) {
        const tt = now();
        const parts = [];
        for (const mid of ids) {
          const left = deadline - now();
          if (left <= 0) throw new Error("timed out before the reply audio");
          try { parts.push(await link.fetchTts(mid, { timeoutMs: left, maxBytes: c.maxMp3Bytes, onChunk: opts.onAudio || null })); }
          catch (e) { if (!(e instanceof HttpStreamError)) throw e; log(`TTS for one reply failed: HTTP ${e.status}`); }
        }
        mark("tts_ms", tt);
        log(`turn: tts ${parts.map((p) => p.length).join("+")} bytes after ${timing.tts_ms} ms`);
        const audio = concatList(parts);
        if (audio.length) { mp3 = audio.buffer.byteLength === audio.length ? audio.buffer : audio.slice().buffer; ms = mp3DurationMs(audio).ms; }
      }
      timing.total_ms = now() - t0;
      st.last = { ok: true, at: now(), timing };
      return { heard, text, mp3, ms, timing, ids };
    } catch (e) {
      const err = new Error(safeError(e));
      timing.total_ms = now() - t0;
      st.last = { ok: false, at: now(), error: err.message, timing };
      log(`turn failed: ${err.message}`);
      // A failed or timed-out turn may have left a dead (half-open) session: never reuse it.
      if (st.link) { log("closing the Muse session after a failed turn"); closeLink(); }
      throw err;
    } finally {
      armIdle();
    }
  }

  /** ask({text}) or ask({wav}) -> { heard, text, mp3, ms, timing }. Turns run one at a time. */
  function ask(input, opts = {}) {
    let parsed;
    try {
      if (input && typeof input.text === "string") {
        const text = input.text.trim();
        if (!text || text.length > 2000) throw new Error("text must be 1 to 2000 characters");
        parsed = { kind: "text", text };
      } else if (input && input.wav) {
        const wav = toU8(input.wav);
        if (!isWav(wav) || wav.length > MAX_VOICE_BYTES) throw new Error("wav must be a RIFF/WAVE file of at most 2 MiB");
        parsed = { kind: "wav", wav };
      } else throw new Error("ask() needs {text} or {wav}");
      if (!paired()) throw new Error("not paired: run setup() first");
    } catch (e) { return Promise.reject(e); }
    st.turns++;
    const job = st.chain.then(() => runTurn(parsed, opts));
    st.chain = job.catch(() => {});
    return job;
  }

  // ---- the realtime voice call probe (voice_call.js) ------------------------------------------

  /**
   * call(wav, opts): one realtime voice call with this question, on a second Noise session of its own
   * (upgrade URL &app_id=hatch-web, no link.register: the linux SDK's voice-only LinkSession). The
   * control session (st.link) is not touched. Runs in the turn chain (one turn or call at a time).
   * opts: onEvent, onAudio, onText, connectTimeoutMs (30 s) and voice_call.js's limits (limitMs 25 s, ...).
   * Rejects before live with CallError { status, asleep, beforeLive: true }.
   */
  async function runCall(wav, opts) {
    const t0 = now();
    const deadline = t0 + (opts.connectTimeoutMs || 30000);
    let link = null;   // st.inTurn stays as it is: the control session keeps its keepalive during a call
    try {
      let picked;
      try { picked = await pickVm(deadline); }
      catch (e) { const m = safeError(e); throw new CallError(`the call could not start: ${m}`, { asleep: CALL_ASLEEP_RE.test(m) }); }
      const { id, vm } = picked;
      const t = getTransport();
      link = new LinkSession({
        url: noiseUrl(noiseBase(id.noise_host, c.test, c.noiseRelay), vm.vm_id || vm.vm_name, CALL_APP_ID),
        vmToken: vm.vm_auth_token,
        device: { nodeId: id.node_id, displayName: c.displayName, version: SDK_VERSION, modelId: c.modelId, modelName: c.modelName },
        connect: t.connect,
        provider,
        log: (l) => log(`call link: ${l}`),
        handshakeTimeoutMs: c.handshakeTimeoutMs,
        openTimeoutMs: c.openTimeoutMs,
        userAgent: c.upgradeUserAgent || null,
        register: false,
        appId: CALL_APP_ID,
      });
      const guardGx = t.kind === "gxws" && guard;
      if (guardGx && !guard.enter("gxws")) throw new CallError("native socket not started: storage is not writable for the kill switch");
      const to = now();
      try {
        await link.open({ deadline, pinRemoteStatic: c.pinRemoteStatic });
      } catch (e) {
        const m = safeError(e);
        const hs = /HTTP (\d{3})|error (\d{3})\b|status (\d{3})/.exec(m);
        throw new CallError(`the call's connection did not open: ${m}`, { asleep: CALL_ASLEEP_RE.test(m), status: hs ? Number(hs[1] || hs[2] || hs[3]) : null });
      } finally { if (guardGx) guard.leave("gxws"); }
      const openMs = now() - to;
      log(`call: voice-only session open in ${openMs} ms (app_id ${CALL_APP_ID}, no link.register)`);
      const callOpts = Object.assign({}, opts, { link, wav, deviceId: id.node_id, rng: provider, log });
      delete callOpts.connectTimeoutMs;
      const r = await runVoiceCall(callOpts);
      r.timing.open_ms = openMs;
      r.timing.connect_ms = to - t0;
      st.last = { ok: true, at: now(), call: true, timing: r.timing };
      return r;
    } catch (e) {
      const err = e instanceof CallError ? e : new CallError(safeError(e));
      st.last = { ok: false, at: now(), call: true, error: err.message, timing: err.timing || {} };
      throw err;
    } finally {
      if (link) link.close();   // a probe: the call's connection never outlives the call
    }
  }

  /** call(wav, opts) -> the call's result; rejects with CallError. Runs after the turn before it. */
  function call(wav, opts = {}) {
    let u8;
    try {
      u8 = toU8(wav);
      if (!isWav(u8) || u8.length > MAX_VOICE_BYTES) throw new CallError("wav must be a RIFF/WAVE file of at most 2 MiB");
      parseWav(u8);
      if (!paired()) throw new CallError("not paired: run setup() first");
    } catch (e) { return Promise.reject(e instanceof CallError ? e : new CallError(safeError(e))); }
    st.turns++;
    const job = st.chain.then(() => runCall(u8, opts));
    st.chain = job.catch(() => {});
    return job;
  }

  // ---- 9.1.25: keep awake while there is a task, and the SDK's /vm/wake -------------------

  function hold(untilMs) {
    if (typeof untilMs === "number" && untilMs > st.taskUntil) st.taskUntil = untilMs;
    if (st.taskUntil > now() && st.idleTimer) { clearTimeout(st.idleTimer); st.idleTimer = null; }
    return st.taskUntil;
  }

  /** One look (every ~5 s). -> { task, open, sent, probe, closed } for the caller's log. */
  function tick() {
    const t = now();
    const link = st.link && st.link.alive ? st.link : null;
    const r = { task: st.taskUntil > t, open: !!link, sent: false, probe: false, closed: null };
    if (!r.task && st.taskUntil && t - st.taskUntil >= c.idleCloseMs) {
      st.taskUntil = 0;
      if (link && !st.inTurn) {
        log(`keepawake: no task for ${Math.round(c.idleCloseMs / 1000)} s: closing the session`);
        closeLink(); r.open = false; r.closed = "idle";
      }
      return r;
    }
    if (!link || !r.task || st.inTurn) return r;   // a turn has its own traffic and deadline
    if (st.idleTimer) { clearTimeout(st.idleTimer); st.idleTimer = null; }
    const rxIdle = t - link.lastActivityAt;
    if (rxIdle >= c.rxDeadMs) {
      log(`keepawake: no word from Muse for ${Math.round(rxIdle / 1000)} s: closing the session`);
      closeLink(); r.open = false; r.closed = "silent";
      return r;
    }
    if (c.keepaliveMs > 0 && t - (link.lastTxAt || 0) >= c.keepaliveMs) {
      r.sent = link.keepalive();
      if (!r.sent) { if (st.link === link) st.link = null; r.open = false; r.closed = "send failed"; return r; }
      st.keepalives++;
    }
    if (rxIdle >= c.rxCheckMs && !st.probing) {
      st.probing = true; st.probes++; r.probe = true;
      link.probe(c.probeTimeoutMs).then(() => {}, (e) => {
        st.probeFailures++;
        // 9.1.25 review 2: a turn that started during the probe keeps its session (it has its own
        // deadline, and a failed turn closes the session itself)
        if (st.inTurn) { log(`keepawake: the session did not answer (${safeError(e)}); a turn is running, so it is left to the turn`); return; }
        log(`keepawake: the session did not answer (${safeError(e)}): closing it`);
        if (st.link === link) closeLink();
      }).then(() => { st.probing = false; });
    }
    return r;
  }

  const saveWake = (w) => { try { storage.set(c.wakeKey, w); } catch (e) { /* the waits are kept in memory only */ } st.wakeRec = w; };
  // 9.1.25 review: a stored wait is capped when read (a clock set back or a damaged record must not stop
  // /vm/wake for hours): the floor at most WAKE_INTERVAL_MS x1.25 ahead, a VM's wait at most 3600 s x1.25.
  // A record that was cut is saved again, so the cut wait counts down from then (not from every read).
  const WAKE_FLOOR_CAP_MS = WAKE_INTERVAL_MS * 1.25, WAKE_UNTIL_CAP_MS = WAKE_LIMITED_MAX_MS * 1.25;
  function capWake(w, t) {
    let cut = false;
    const vms = {};
    const src = w.vms && typeof w.vms === "object" ? w.vms : {};
    for (const k of Object.keys(src)) {
      const e = src[k];
      if (!e || typeof e !== "object") { cut = true; continue; }
      const u0 = Number(e.until) || 0, l0 = Number(e.limited) || 0;
      const until = Math.min(u0, t + WAKE_UNTIL_CAP_MS), limited = Math.max(0, Math.min(WAKE_LIMITED_MAX_MS, l0));
      if (until !== e.until || limited !== (e.limited || 0)) cut = true;
      vms[k] = { until, limited };
    }
    const f0 = Number(w.floor) || 0, floor = Math.min(f0, t + WAKE_FLOOR_CAP_MS);
    if (floor !== (w.floor || 0)) cut = true;
    const out = { floor, node: w.node, vms };
    if (cut) { log("vm wake: a saved wait was too long or damaged: cut to the SDK's longest"); saveWake(out); }
    return out;
  }
  const readWake = () => {
    let w;
    try { w = storage && storage.get(c.wakeKey); } catch (e) { return null; }
    return w && typeof w === "object" ? capWake(w, now()) : null;
  };

  /**
   * POST /vm/wake once, if the SDK's waits allow it. -> { sent, status, why?, waitS?, nextS? }. Never
   * throws, never refreshes the token because of an answer, never logs a token or the VM id.
   */
  function wakeVm() {
    if (st.waking) return st.waking;
    const run = (async () => {
      const t = now();
      const id0 = identity();
      if (!fetchFn || !id0 || id0.revoked || !id0.access_token) return { sent: false, status: null, why: "not paired" };
      let rec = readWake() || st.wakeRec || null;
      if (!rec || (rec.node && rec.node !== id0.node_id)) rec = { floor: 0, vms: {} }; // a new pairing: all waits go
      if (t < (rec.floor || 0)) return { sent: false, status: null, why: "floor", waitS: Math.ceil((rec.floor - t) / 1000) };
      let id;
      try { id = await refresh(id0, false, 15000); } catch (e) { return { sent: false, status: null, why: "token" }; }
      const root = apiRoot(id.api_url_v2, c.test);
      let vmId = st.lastVm, listFailed = false;
      if (!vmId) {
        try {
          const { vms } = await fetchVms(fetchFn, id.access_token, root, 15000);
          const vm = selectVm(vms, id.preferred_vm_id);
          vmId = vm ? vm.vm_id || vm.vm_name || null : null;
        } catch (e) { vmId = null; listFailed = true; }
        if (vmId) st.lastVm = vmId;
      }
      // 9.1.25 review 2: no VM (or the list failed): the floor is kept too, so the next look does not ask
      // for the VM list again at once (wakeStep looks every 4-20 s)
      if (!vmId) { saveWake({ floor: now() + jittered(WAKE_INTERVAL_MS, random), node: id.node_id, vms: Object.assign({}, rec.vms || {}) }); return { sent: false, status: null, why: listFailed ? "vm list failed" : "no vm" }; }
      const key = fnv1a(vmId);
      const e = rec.vms && rec.vms[key];
      if (e && now() < e.until) return { sent: false, status: null, why: e.limited ? "limited" : "refused", waitS: Math.ceil((e.until - now()) / 1000) };
      // the floor is kept before the request: a restart in the middle still waits
      saveWake({ floor: now() + jittered(WAKE_INTERVAL_MS, random), node: id.node_id, vms: Object.assign({}, rec.vms || {}) });
      const { status } = await wakeVmApi(fetchFn, id.access_token, root, vmId);
      const out = wakeAnswer(rec, key, status, now(), random);
      out.node = id.node_id;
      saveWake(out);
      st.wakes++; st.lastWake = { status, at: now() };
      const e2 = out.vms[key];
      const nextS = Math.round((Math.max(out.floor, e2 ? e2.until : 0) - now()) / 1000);
      const words = status === null ? "no answer" : String(status);
      const note = status === 401 || status === 403 ? " (refused: the server does not take device tokens for wake yet)" : status === 404 ? " (this Muse has no wake)" : "";
      log(`vm wake: ${words}${note}, next not before +${nextS} s`);
      return { sent: true, status, nextS };
    })();
    // every caller (also one that comes while this runs) gets the promise that never rejects
    const p = run.catch(() => ({ sent: false, status: null, why: "error" }));
    st.waking = p;
    p.then(() => { if (st.waking === p) st.waking = null; });
    return p;
  }

  function status() {
    const id = identity();
    let kind = null;
    try { kind = getTransport().kind; } catch (e) { kind = null; }
    return {
      ok: true,
      version: VERSION,
      paired: paired(),
      revoked: !!(id && id.revoked),
      node_id: id ? id.node_id || null : null,
      token_age_s: id && id.access_token_saved_at ? Math.floor(now() / 1000 - id.access_token_saved_at) : null,
      session_open: !!(st.link && st.link.alive),
      connects: st.connects,
      turns: st.turns,
      invokes_refused: st.invokesRefused,
      transport: kind,
      crypto: provider.name,
      crypto_native: provider.native || null,
      rng: provider.rngSource,
      rng_weak_refused: weakRng && !testMode && !c.allowWeakRng,
      native_guard: guard ? guard.state() : null,
      native_notes: notes.slice(),
      identity_unsaved: !!st.unsaved,
      probes: st.probes,
      probe_failures: st.probeFailures,
      keepawake: st.taskUntil > now(),
      keepalives: st.keepalives,
      wakes: st.wakes,
      last_wake: st.lastWake,
      last: st.last,
    };
  }

  /**
   * 2026-12-18: one request to the VM's daemon on the Muse session (the routes a gadget may use:
   * GET /chat/history, GET /fs/raw/<path> with a Range header). raw: the body as bytes, else JSON/text.
   */
  async function daemon(method, path, { headers = [], timeoutMs = 20000, raw = false } = {}) {
    const link = await ensureLink(now() + timeoutMs);
    if (!raw) return link.request(method, path, { headers: link.headers(headers), timeoutMs });
    const chunks = [];
    const { stream, sid } = await link._start(method, path, { headers: link.headers(headers), onData: (d) => chunks.push(d) });
    let timer = null;
    try {
      await Promise.race([stream.done.promise, new Promise((_, no) => { timer = setTimeout(() => no(new Error(`${method} ${path.split("?")[0]} timed out`)), timeoutMs); })]);
    } catch (e) { await link.reset(sid, "daemon", "request ended"); throw e; }
    finally { if (timer) clearTimeout(timer); }
    return { ok: stream.status >= 200 && stream.status < 300, status: stream.status, bytes: concatList(chunks) };
  }

  function unpair() {
    closeLink();
    st.unsaved = null;
    try { storage.delete(c.storageKey); } catch (e) { /* ignore */ }
    return { ok: true, paired: false };
  }

  return {
    setup, status, ask, call, unpair, daemon,
    close: closeLink,
    hold, tick, wakeVm,
    /** Open (or check) the Muse session ahead of a turn, so the turn does not wait for the handshake. */
    warm: (ms = 20000) => {
      if (!paired()) return Promise.resolve(false);
      return ensureLink(now() + ms).then(() => { armIdle(); return true; }, (e) => { log(`warm-up failed: ${safeError(e)}`); return false; });
    },
    /** Re-enable native stages after the kill switch tripped (a settings action, after a firmware fix). */
    resetNativeGuard: () => (guard ? guard.reset() : false),
    play: (mp3, o) => playMp3(platform, mp3, o),
    addEntropy: (bytes) => { if (provider.addEntropy) provider.addEntropy(toU8(bytes)); },
    get provider() { return provider; },
    get link() { return st.link; },
  };
}

/** Convenience singleton: museDirect.init({platform, config}) then museDirect.ask(...). */
let instance = null;
export const museDirect = {
  init(opts) { instance = createMuseDirect(opts); return instance; },
  setup: (id) => need().setup(id),
  status: () => need().status(),
  ask: (input, opts) => need().ask(input, opts),
  call: (wav, opts) => need().call(wav, opts),
  play: (mp3, opts) => need().play(mp3, opts),
  close: () => need().close(),
  unpair: () => need().unpair(),
  resetNativeGuard: () => need().resetNativeGuard(),
  addEntropy: (b) => need().addEntropy(b),
};
function need() { if (!instance) throw new Error("museDirect.init({platform, config}) first"); return instance; }

export default museDirect;
