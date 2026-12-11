// MuseLink Durable Object: the one place that holds the paired identity
// (rotating device tokens), talks to the Muse VM, runs turns and keeps the
// last few reply MP3s.

import { DurableObject } from "cloudflare:workers";
import { LinkSession, noiseUrl, MAX_VOICE_BYTES, HttpStreamError } from "./link.js";
import { fetchVms, refreshDeviceToken, selectVm, TOKEN_REFRESH_AGE_S } from "./muse_api.js";
import { apiRoot, noiseBase, connectWebSocket, UpgradeRejected } from "./net.js";
import { sendAndWait, safeError } from "./converse.js";
import { transcribe } from "./stt.js";
import { mp3DurationMs, isMp3, isWav, wavFromPcm, l16ToLittleEndian } from "./audio.js";

export const VERSION = "0.1.0";
const NODE_ID_RE = /^[a-z]+-[0-9a-f]{6}$/;
const SDK_TOKEN_RE = /^mgst_[A-Za-z0-9_-]{42}[AEIMQUYcgkosw048]$/;
const AUDIO_CHUNK = 1024 * 1024; // SQLite-backed DO values may be up to 2 MiB
const SESSION_ID_RE = /^[A-Za-z0-9-]{1,128}$/;

const json = (obj, status = 200) => new Response(JSON.stringify(obj), {
  status, headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" },
});
const num = (v, d) => (v !== undefined && v !== "" && Number.isFinite(Number(v)) ? Number(v) : d);
const now = () => Date.now();

export class MuseLink extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    this.ctx = ctx; this.env = env;
    this.link = null; this.connecting = null; this.refreshing = null;
    this.chain = Promise.resolve(); this.active = new Set();
    this.idleTimer = null;
    this.fetchImpl = (...a) => fetch(...a);
  }

  log(msg) { console.log(`[muselink] ${msg}`); }

  cfg() {
    const e = this.env;
    return {
      turnTimeoutMs: num(e.TURN_TIMEOUT_S, 60) * 1000,
      linkIdleMs: num(e.LINK_IDLE_S, 120) * 1000,
      keepTurns: Math.max(1, Math.min(20, num(e.KEEP_TURNS, 5))),
      maxMp3: num(e.MAX_MP3_BYTES, 256 * 1024),
      sessionId: e.SIDE_CHAT_ID && SESSION_ID_RE.test(e.SIDE_CHAT_ID) ? e.SIDE_CHAT_ID : null,
      outputModality: e.OUTPUT_MODALITY || "voice",
      device: e.CHAT_DEVICE === "" ? null : (e.CHAT_DEVICE || "mcu-wearable"),
      displayName: e.DISPLAY_NAME || "Muse Watch",
      modelId: e.MODEL_ID || "dtno1-watch-relay",
      modelName: e.MODEL_NAME || "DT Ultra 4 Pro watch relay",
    };
  }

  async fetch(request) {
    const url = new URL(request.url);
    const role = request.headers.get("x-role");
    const prefix = request.headers.get("x-prefix") || "";
    const origin = request.headers.get("x-origin") || "";
    const p = url.pathname;
    try {
      if (role === "watch") {
        if (p === "/ping" && request.method === "GET") return json({ ok: true, paired: await this.paired() });
        if (p === "/turn" && request.method === "POST") return await this.startTurn(request);
        let m = p.match(/^\/turn\/([a-z0-9]{8,32})$/);
        if (m && request.method === "GET") return await this.getTurn(m[1], prefix, origin);
        m = p.match(/^\/audio\/([a-z0-9]{8,32})\.mp3$/);
        if (m && (request.method === "GET" || request.method === "HEAD")) return await this.getAudio(m[1], request);
      } else if (role === "admin") {
        if (p === "/setup" && request.method === "POST") return await this.setup(request);
        if (p === "/status" && request.method === "GET") return json(await this.status());
        if (p === "/unpair" && request.method === "POST") {
          this.closeLink();
          await this.ctx.storage.delete("identity");
          return json({ ok: true, paired: false });
        }
      }
    } catch (e) {
      this.log(`request failed: ${safeError(e)}`);
      return json({ ok: false, error: "internal error" }, 500);
    }
    return new Response("not found", { status: 404 });
  }

  // ---- identity ------------------------------------------------------------

  async identity() { return (await this.ctx.storage.get("identity")) || null; }

  async paired() {
    const id = await this.identity();
    return !!(id && !id.revoked && id.access_token && id.refresh_token);
  }

  async setup(request) {
    let body;
    try { body = await request.json(); } catch { return json({ ok: false, error: "body must be JSON" }, 400); }
    if (!body || typeof body !== "object") return json({ ok: false, error: "body must be a JSON object" }, 400);
    const str = (k) => (typeof body[k] === "string" ? body[k].trim() : "");
    const problem =
      !str("access_token") || !str("refresh_token") ? "pairing lacks device tokens" :
      !NODE_ID_RE.test(str("node_id")) ? "pairing has no valid node_id (pair again with a current SDK)" :
      body.access_token_saved_at !== undefined && !(typeof body.access_token_saved_at === "number" && body.access_token_saved_at >= 0) ? "invalid access_token_saved_at" :
      str("sdk_token") && !SDK_TOKEN_RE.test(str("sdk_token")) ? "sdk_token is not a valid gadgets.muse.ai token" : null;
    if (problem) return json({ ok: false, error: problem }, 400);
    const identity = {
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
    this.closeLink();
    await this.ctx.storage.put("identity", identity);
    this.log(`identity loaded for ${identity.node_id}`);
    return json({ ok: true, paired: true, node_id: identity.node_id, has_sdk_token: !!(identity.sdk_token || this.env.SDK_TOKEN) });
  }

  sdkToken(identity) {
    const t = (this.env.SDK_TOKEN || identity.sdk_token || "").trim();
    if (t && !SDK_TOKEN_RE.test(t)) { this.log("SDK token is not valid; not sent"); return null; }
    return t || null;
  }

  /**
   * Rotate the device tokens (service.py _maybe_refresh). The rotated pair is
   * written to storage before it is used; only this object ever uses them.
   */
  async refresh(identity, force) {
    if (!force && (identity.access_token_saved_at || 0) > now() / 1000 - TOKEN_REFRESH_AGE_S) return identity;
    if (this.refreshing) return this.refreshing;
    this.refreshing = (async () => {
      const root = apiRoot(identity.api_url_v2, this.env);
      const { tokens, status } = await refreshDeviceToken(identity.refresh_token, identity.node_id, root, this.sdkToken(identity), this.fetchImpl);
      const current = await this.identity();
      if (!current || current.refresh_token !== identity.refresh_token) {
        // A new identity was loaded meanwhile: never overwrite it.
        if (current && !current.revoked) return current;
        throw new Error("pairing changed while its token rotated");
      }
      if (tokens) {
        const rotated = { ...current, access_token: tokens.access_token, refresh_token: tokens.refresh_token, access_token_saved_at: Math.floor(now() / 1000) };
        await this.ctx.storage.put("identity", rotated);
        this.log("device token rotated");
        return rotated;
      }
      if (status === 401) {
        await this.ctx.storage.put("identity", { node_id: current.node_id, revoked: true, revoked_at: Math.floor(now() / 1000) });
        this.log("pairing revoked by Muse");
        throw new Error("pairing revoked: pair again on the Mac and push the identity");
      }
      if (force) throw new Error(`token refresh failed (${status === null ? "network" : "HTTP " + status})`);
      return current; // transient: keep using the current token while it works
    })();
    try { return await this.refreshing; } finally { this.refreshing = null; }
  }

  // ---- the Muse session ------------------------------------------------------

  closeLink() {
    if (this.idleTimer) { clearTimeout(this.idleTimer); this.idleTimer = null; }
    if (this.link) { this.link.close(); this.link = null; }
  }

  armIdle() {
    if (this.idleTimer) clearTimeout(this.idleTimer);
    const ms = this.cfg().linkIdleMs;
    this.idleTimer = setTimeout(() => {
      this.idleTimer = null;
      if (!this.active.size && this.link) { this.log("closing idle Muse session"); this.closeLink(); }
    }, ms);
  }

  async ensureLink() {
    if (this.link && this.link.alive) return this.link;
    if (this.connecting) return this.connecting;
    this.connecting = this._connect();
    try { return await this.connecting; } finally { this.connecting = null; }
  }

  async _connect() {
    if (this.link) { this.link.close(); this.link = null; }
    let identity = await this.identity();
    if (!identity || identity.revoked || !identity.access_token) throw new Error("not paired: push the identity first");
    identity = await this.refresh(identity, false);
    const root = apiRoot(identity.api_url_v2, this.env);
    let { vms, status } = await fetchVms(identity.access_token, root, this.fetchImpl);
    if (status === 401) {
      this.log("device token rejected by the API; refreshing");
      identity = await this.refresh(identity, true);
      ({ vms, status } = await fetchVms(identity.access_token, root, this.fetchImpl));
      if (status === 401) throw new Error("device token rejected after refresh");
    }
    const vm = selectVm(vms, identity.preferred_vm_id);
    if (!vm) throw new Error(`no Muse VM available (${status === null ? "network" : "HTTP " + status})`);
    const c = this.cfg();
    const link = new LinkSession({
      url: noiseUrl(noiseBase(identity.noise_host, this.env), vm.vm_id || vm.vm_name),
      vmToken: vm.vm_auth_token,
      device: { nodeId: identity.node_id, displayName: c.displayName, version: VERSION, modelId: c.modelId, modelName: c.modelName },
      connect: (u, h) => connectWebSocket(u, h, this.fetchImpl),
      log: (m) => this.log(m),
      onInvokeRefused: () => { this.invokesRefused = (this.invokesRefused || 0) + 1; },
    });
    try {
      await link.open();
    } catch (e) {
      if (e instanceof UpgradeRejected) throw new Error(`VM refused the connection (HTTP ${e.status})`);
      throw e;
    }
    link.ended.promise.then(async (outcome) => {
      if (this.link === link) this.link = null;
      if (outcome === "unpaired") {
        const cur = await this.identity();
        if (cur && cur.node_id === identity.node_id) await this.ctx.storage.put("identity", { node_id: cur.node_id, revoked: true, revoked_at: Math.floor(now() / 1000) });
      }
    });
    this.link = link;
    this.connects = (this.connects || 0) + 1;
    return link;
  }

  // ---- turns -------------------------------------------------------------------

  async startTurn(request) {
    const c = this.cfg();
    const type = (request.headers.get("content-type") || "").toLowerCase();
    const bytes = new Uint8Array(await request.arrayBuffer());
    let input;
    if (type.startsWith("application/json")) {
      let body;
      try { body = JSON.parse(new TextDecoder().decode(bytes)); } catch { return json({ error: "bad JSON" }, 400); }
      const text = body && typeof body.text === "string" ? body.text.trim() : "";
      if (!text || text.length > 2000) return json({ error: "text must be 1 to 2000 characters" }, 400);
      input = { kind: "text", text };
    } else if (type.startsWith("audio/l16")) {
      const params = Object.fromEntries(type.split(";").slice(1).map((s) => s.trim().split("=")));
      const rate = num(params.rate, 16000), channels = num(params.channels, 1);
      const pcm = params.endian === "little" ? bytes : l16ToLittleEndian(bytes);
      const wav = wavFromPcm(pcm, { rate, channels });
      if (pcm.length < 3200 || wav.length > MAX_VOICE_BYTES) return json({ error: "PCM must be 0.1 s to 2 MiB" }, 400);
      input = { kind: "wav", wav };
    } else if (type.startsWith("audio/wav") || type.startsWith("audio/x-wav") || type.startsWith("audio/wave") || isWav(bytes)) {
      if (!isWav(bytes) || bytes.length > MAX_VOICE_BYTES) return json({ error: "WAV must be a RIFF/WAVE file of at most 2 MiB" }, 400);
      input = { kind: "wav", wav: bytes };
    } else if (type.startsWith("audio/mpeg") || type.startsWith("audio/mp3") || isMp3(bytes)) {
      if (!bytes.length || bytes.length > c.maxMp3) return json({ error: `MP3 must be 1 to ${c.maxMp3} bytes` }, 400);
      input = { kind: "mp3", mp3: bytes };
    } else {
      return json({ error: "send audio/mpeg, audio/wav, audio/L16 or JSON {text}" }, 415);
    }
    if (!(await this.paired())) return json({ error: "not paired" }, 409);
    const id = crypto.randomUUID().replace(/-/g, "").slice(0, 16);
    const turn = { id, state: "working", stage: "queued", heard: input.kind === "text" ? input.text : "", text: "", ms: 0, error: null, created: now(), audio_chunks: 0, timing: {} };
    await this.ctx.storage.put(`turn:${id}`, turn);
    const order = (await this.ctx.storage.get("turns")) || [];
    order.push(id);
    await this.ctx.storage.put("turns", order);
    this.active.add(id);
    const job = this.chain.then(() => this.runTurn(turn, input)).finally(() => { this.active.delete(id); this.prune(); });
    this.chain = job.catch(() => {});
    if (this.ctx.waitUntil) this.ctx.waitUntil(job);
    return json({ id });
  }

  async saveTurn(turn) { await this.ctx.storage.put(`turn:${turn.id}`, turn); }

  async runTurn(turn, input) {
    const c = this.cfg();
    const t0 = now();
    const deadline = t0 + c.turnTimeoutMs;
    const mark = (k, since) => { turn.timing[k] = now() - since; };
    try {
      let heard = input.kind === "text" ? input.text : "";
      if (input.kind === "mp3") {
        turn.stage = "stt"; await this.saveTurn(turn);
        const ts = now();
        heard = await transcribe(input.mp3, this.env, this.fetchImpl);
        mark("stt_ms", ts);
        if (!heard) throw new Error("nothing was heard");
        turn.heard = heard;
      }
      turn.stage = "connecting"; await this.saveTurn(turn);
      const tc = now();
      const reused = !!(this.link && this.link.alive);
      const link = await this.ensureLink();
      mark("connect_ms", tc); turn.timing.reused_session = reused;
      if (this.idleTimer) { clearTimeout(this.idleTimer); this.idleTimer = null; }
      turn.stage = "waiting"; await this.saveTurn(turn);
      const opts = { sessionId: c.sessionId, outputModality: c.outputModality, device: c.device };
      const send = input.kind === "wav" ? () => link.sendVoice(input.wav, opts) : () => link.sendChat(heard, opts);
      const tw = now();
      const result = await sendAndWait(link, send, c.sessionId, deadline, turn.timing, turn.created);
      mark("reply_ms", tw);
      turn.text = result.reply || "";
      if (result.reply === null || result.partial) {
        throw new Error(result.detail || "no answer");
      }
      const ids = [...result.turn.replies.values()].filter((r) => r.text.trim()).map((r) => r.message_id);
      if (ids.length && c.outputModality === "voice") {
        turn.stage = "tts"; await this.saveTurn(turn);
        const tt = now();
        const parts = [];
        for (const mid of ids) {
          const left = deadline - now();
          if (left <= 0) throw new Error("timed out before the reply audio");
          try { parts.push(await link.fetchTts(mid, { timeoutMs: left })); }
          catch (e) { if (!(e instanceof HttpStreamError)) throw e; this.log(`TTS for one reply failed: HTTP ${e.status}`); }
        }
        mark("tts_ms", tt);
        const audio = concatAll(parts);
        if (audio.length) {
          const chunks = Math.ceil(audio.length / AUDIO_CHUNK);
          const puts = {};
          for (let i = 0; i < chunks; i++) puts[`audio:${turn.id}:${i}`] = audio.slice(i * AUDIO_CHUNK, (i + 1) * AUDIO_CHUNK);
          await this.ctx.storage.put(puts);
          turn.audio_chunks = chunks; turn.audio_bytes = audio.length;
          turn.ms = mp3DurationMs(audio).ms;
        }
      }
      turn.state = "done"; turn.stage = "done";
    } catch (e) {
      turn.state = "error"; turn.stage = "error"; turn.error = safeError(e);
      this.log(`turn ${turn.id} failed: ${turn.error}`);
    } finally {
      turn.timing.total_ms = now() - t0;
      turn.finished = now();
      await this.saveTurn(turn);
      this.armIdle();
    }
  }

  async getTurn(id, prefix, origin) {
    const turn = await this.ctx.storage.get(`turn:${id}`);
    if (!turn) return json({ state: "error", error: "unknown turn" }, 404);
    if (turn.state === "working" && !this.active.has(id)) {
      // The object restarted mid-turn: that work is gone.
      turn.state = "error"; turn.error = "the relay restarted during this turn"; turn.stage = "error";
      await this.saveTurn(turn);
    }
    const out = { id, state: turn.state, stage: turn.stage, heard: turn.heard, text: turn.text, ms: turn.ms, error: turn.error };
    if (turn.audio_chunks) {
      out.audio = `${prefix}/audio/${id}.mp3`;
      if (origin) out.audio_url = origin + out.audio;
    }
    if (turn.state !== "working") out.timing = turn.timing;
    return json(out);
  }

  async getAudio(id, request) {
    const turn = await this.ctx.storage.get(`turn:${id}`);
    if (!turn || !turn.audio_chunks) return new Response("not found", { status: 404 });
    const keys = Array.from({ length: turn.audio_chunks }, (_, i) => `audio:${id}:${i}`);
    const got = await this.ctx.storage.get(keys);
    const audio = concatAll(keys.map((k) => got.get(k)).filter(Boolean));
    const headers = { "content-type": "audio/mpeg", "cache-control": "private, max-age=3600", "accept-ranges": "bytes" };
    const range = request.headers.get("range");
    const m = range && range.match(/^bytes=(\d*)-(\d*)$/);
    if (m && (m[1] || m[2])) {
      let start = m[1] ? Number(m[1]) : Math.max(0, audio.length - Number(m[2]));
      let end = m[1] && m[2] ? Math.min(Number(m[2]), audio.length - 1) : audio.length - 1;
      if (start >= audio.length || start > end) return new Response(null, { status: 416, headers: { "content-range": `bytes */${audio.length}` } });
      const part = audio.slice(start, end + 1);
      return new Response(request.method === "HEAD" ? null : part, { status: 206, headers: { ...headers, "content-range": `bytes ${start}-${end}/${audio.length}`, "content-length": String(part.length) } });
    }
    return new Response(request.method === "HEAD" ? null : audio, { headers: { ...headers, "content-length": String(audio.length) } });
  }

  async prune() {
    const keep = this.cfg().keepTurns;
    const order = (await this.ctx.storage.get("turns")) || [];
    if (order.length <= keep) return;
    const drop = [], kept = [];
    const excess = order.length - keep;
    for (const id of order) {
      if (drop.length < excess && !this.active.has(id)) drop.push(id); else kept.push(id);
    }
    for (const id of drop) {
      const t = await this.ctx.storage.get(`turn:${id}`);
      const keys = [`turn:${id}`];
      for (let i = 0; i < ((t && t.audio_chunks) || 0); i++) keys.push(`audio:${id}:${i}`);
      await this.ctx.storage.delete(keys);
    }
    await this.ctx.storage.put("turns", kept);
  }

  async status() {
    const id = await this.identity();
    const order = (await this.ctx.storage.get("turns")) || [];
    return {
      ok: true,
      paired: await this.paired(),
      revoked: !!(id && id.revoked),
      node_id: id ? id.node_id : null,
      token_age_s: id && id.access_token_saved_at ? Math.floor(now() / 1000 - id.access_token_saved_at) : null,
      session_open: !!(this.link && this.link.alive),
      connects: this.connects || 0,
      invokes_refused: this.invokesRefused || 0,
      turns: order,
      version: VERSION,
    };
  }
}

function concatAll(parts) {
  let n = 0;
  for (const p of parts) n += p.length;
  const out = new Uint8Array(n);
  let i = 0;
  for (const p of parts) { out.set(p, i); i += p.length; }
  return out;
}
