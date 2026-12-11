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
//   await md.play(mp3)            -> playback handle (tts.js playFile)
//   md.close(); md.unpair()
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
import { fetchVms, refreshDeviceToken, selectVm, apiRoot, noiseBase, TOKEN_REFRESH_AGE_S, USER_AGENT, SDK_VERSION } from "./muse_api.js";
import { sendAndWait } from "./converse.js";
import { safeError } from "./redact.js";
import { mp3DurationMs, isWav } from "./audio.js";
import { pickConnector } from "./ws_adapters.js";
import { createAutoCryptoProvider } from "./crypto_provider.js";
import { concatList, toU8 } from "./bytes.js";
import { playMp3 } from "./tts.js";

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
    nativeMod = platform.nativeCrypto || platform.gxws || null;
    gxwsMod = platform.gxws || null;
    if (!platform.gxws && typeof platform.loadNative === "function") {
      const m = stage("load", () => { try { return platform.loadNative() || null; } catch (e) { notes.push("load: " + safeError(e)); return null; } }, null);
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

  const st = { link: null, connecting: null, refreshing: null, chain: Promise.resolve(), idleTimer: null, connects: 0, invokesRefused: 0, turns: 0, last: null, unsaved: null, probes: 0, probeFailures: 0 };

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
    if (!st.link) return;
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

  async function connect(deadline = Infinity) {
    if (!fetchFn) throw new Error("platform.fetch is missing");
    if (weakRng && !testMode && !c.allowWeakRng) {
      throw new Error("no hardware RNG: refusing to make Noise keys for the real Muse from the fallback-weak RNG (needs the patched firmware's TRNG; config.allowWeakRng is for development only)");
    }
    if (st.link) { st.link.close(); st.link = null; }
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
    const t = getTransport();
    const link = new LinkSession({
      url: noiseUrl(noiseBase(id.noise_host, c.test), vm.vm_id || vm.vm_name),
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
    try {
      // A pinned VM key is checked inside the handshake, before message 3 and link.register.
      await link.open({ deadline, pinRemoteStatic: c.pinRemoteStatic });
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
      const send = input.kind === "wav" ? () => link.sendVoice(input.wav, sendOpts) : () => link.sendChat(heard, sendOpts);
      const tw = now();
      const result = await sendAndWait(link, send, c.sessionId, deadline, timing, t0);
      mark("reply_ms", tw);
      const text = result.reply || "";
      if (result.reply === null || result.partial) throw new Error(result.detail || "no answer");
      let mp3 = null, ms = 0;
      const ids = [...result.turn.replies.values()].filter((r) => r.text.trim()).map((r) => r.message_id);
      if (ids.length && outputModality === "voice" && opts.tts !== false) {
        const tt = now();
        const parts = [];
        for (const mid of ids) {
          const left = deadline - now();
          if (left <= 0) throw new Error("timed out before the reply audio");
          try { parts.push(await link.fetchTts(mid, { timeoutMs: left, maxBytes: c.maxMp3Bytes })); }
          catch (e) { if (!(e instanceof HttpStreamError)) throw e; log(`TTS for one reply failed: HTTP ${e.status}`); }
        }
        mark("tts_ms", tt);
        const audio = concatList(parts);
        if (audio.length) { mp3 = audio.buffer.byteLength === audio.length ? audio.buffer : audio.slice().buffer; ms = mp3DurationMs(audio).ms; }
      }
      timing.total_ms = now() - t0;
      st.last = { ok: true, at: now(), timing };
      return { heard, text, mp3, ms, timing };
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
      last: st.last,
    };
  }

  function unpair() {
    closeLink();
    st.unsaved = null;
    try { storage.delete(c.storageKey); } catch (e) { /* ignore */ }
    return { ok: true, paired: false };
  }

  return {
    setup, status, ask, unpair,
    close: closeLink,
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
  play: (mp3, opts) => need().play(mp3, opts),
  close: () => need().close(),
  unpair: () => need().unpair(),
  resetNativeGuard: () => need().resetNativeGuard(),
  addEntropy: (b) => need().addEntropy(b),
};
function need() { if (!instance) throw new Error("museDirect.init({platform, config}) first"); return instance; }

export default museDirect;
