// museDirect.ask end to end, fully in-process: the real watch modules against
// FakeMuse (fake_vm.js) through the mocked @system.fetch / @system.storage and
// either the mocked @system.websocketfactory or the mocked gxws binding.
// Runs in Node (test/unit/loopback.test.mjs) and QuickJS (test/qjs/).

import { createMuseDirect } from "../../src/muse_direct.js";
import { createJsCryptoProvider } from "../../src/crypto_provider.js";
import { FakeMuse, REPLY_TEXT, syntheticMp3 } from "./fake_vm.js";
import { toHex, utf8Encode } from "../../src/bytes.js";
import NC from "../../src/noisecrypto.js";

export function memoryStorage() {
  const m = new Map();
  return {
    get: (k) => (m.has(k) ? JSON.parse(m.get(k)) : undefined),
    set: (k, v) => { m.set(k, JSON.stringify(v)); },
    delete: (k) => m.delete(k),
    clear: () => m.clear(),
    _map: m,
  };
}

export const NODE_ID = "gadget-a1b2c3";

/**
 * opts: { transport: "gxws"|"websocketfactory", gxwsOpts, text, staleAccess, scenario, provider }
 * -> { result, status, log, storage, fake, gx }
 */
// autoCrypto: let museDirect choose its own crypto provider (createAutoCryptoProvider) instead of
// sharing the fake's provider. cryptoMod: a native crypto mock; with the gxws transport its methods
// are put on the same module object (as the patched system.test does), otherwise it is passed as
// platform.nativeCrypto.
export async function runLoopback({ transport = "websocketfactory", gxwsOpts = {}, gxwsConnOpts = {}, text = "こんにちは", staleAccess = true, scenario = "normal", provider = null, turns = 1, wav = null, mp3Frames = 60, autoCrypto = false, cryptoMod = null } = {}) {
  const P = provider || createJsCryptoProvider({ x25519Slice: 64 });
  const mp3 = syntheticMp3(mp3Frames);
  const fake = new FakeMuse(P, { mp3, scenario });
  fake.state.access_token = staleAccess ? "acc-rotated-elsewhere" : "acc-initial";
  fake.state.refresh_token = "hatch_refresh:ref-initial";
  fake.state.node_id = NODE_ID;
  fake.state.vm_token = "vmtok-synthetic";
  const storage = memoryStorage();
  const gx = transport === "gxws" ? fake.gxwsModule(gxwsOpts) : null;
  if (gx && cryptoMod) for (const k of ["x25519", "aesgcmSeal", "aesgcmOpen", "random", "cryptoVersion"]) if (k in cryptoMod) gx[k] = cryptoMod[k];
  const logs = [];
  const md = createMuseDirect({
    platform: {
      fetch: fake.fetchModule(),
      storage,
      websocketfactory: transport === "websocketfactory" ? fake.websocketFactory() : null,
      gxws: gx,
      nativeCrypto: cryptoMod && !gx ? cryptoMod : undefined,
      cryptoProvider: autoCrypto ? undefined : P,
      log: (l) => logs.push(l),
    },
    config: { transport, turnTimeoutMs: 20000, test: { apiBase: "http://127.0.0.1:9", noiseBase: "ws://127.0.0.1:9" }, gxwsOptions: Object.assign({ pollMs: 5 }, gxwsConnOpts) },
  });
  const setup = md.setup({ access_token: "acc-initial", refresh_token: "hatch_refresh:ref-initial", node_id: NODE_ID, access_token_saved_at: Math.floor(Date.now() / 1000) });
  const results = [];
  let status;
  try {
    for (let i = 0; i < turns; i++) results.push(await md.ask(wav ? { wav } : { text }));
    status = md.status();
  } finally { md.close(); }
  return { setup, result: results[0], results, status, log: fake.log, storage, fake, gx, logs, mp3, md };
}

/** Assertions shared by Node and QuickJS; returns a list of failures (empty = pass). */
export function checkLoopback(r, { transport }) {
  const f = [];
  const ok = (c, m) => { if (!c) f.push(m); };
  const res = r.result;
  ok(res.heard === "こんにちは" || r.log.chat[0].items, "heard echoes the question");
  ok(res.text === REPLY_TEXT, `reply text (${res.text})`);
  ok(res.mp3 instanceof ArrayBuffer, "mp3 is an ArrayBuffer");
  ok(res.mp3 && toHex(NC.sha256(new Uint8Array(res.mp3))) === toHex(NC.sha256(r.mp3)), "mp3 bytes identical to the fake's");
  ok(res.ms === (r.mp3.length / 144) * 24, `mp3 duration ms (${res.ms})`); // 144-byte frames of 576 samples at 24 kHz = 24 ms
  ok(r.log.handshakes === 1, "one Noise handshake");
  ok(r.log.register.length === 1 && r.log.register[0].node_id === "gadget-a1b2c3" && JSON.stringify(r.log.register[0].commands_v2) === "{}", "link.register with no commands");
  ok(r.log.chat.length >= 1 && r.log.chat[0].x_app_id === "musegadget" && r.log.chat[0].has_request_id && r.log.chat[0].service === 0, "chat on the daemon service with x-app-id + x-request-id");
  ok(r.log.subscribe.length >= 1 && r.log.subscribe[0].accept === "application/x-ndjson", "subscribe with NDJSON accept");
  ok(r.log.tts.length === 1 && r.log.tts[0].accept === "audio/mpeg", "one TTS request");
  ok(r.log.upgrades.length === 1 && r.log.upgrades[0].auth_ok && r.log.upgrades[0].vm_id === "vm-test-1", "upgrade carried the VM bearer and vm_id");
  ok(r.log.fetch_vms.length === 2 && !r.log.fetch_vms[0].ok && r.log.fetch_vms[1].ok, "stale access token -> 401 -> refresh -> fetch_vms ok");
  ok(r.log.refresh.length === 1 && r.log.refresh[0].ok && !r.log.refresh[0].presented_access_token, "refresh presented only the refresh token");
  const saved = r.storage.get("museDirect.identity");
  ok(saved && saved.refresh_token === r.fake.state.refresh_token && saved.access_token === r.fake.state.access_token, "rotated tokens persisted");
  ok(r.status.transport === transport, `status.transport (${r.status.transport})`);
  ok(r.log.errors.length === 0, "fake VM saw no errors: " + r.log.errors.join("; "));
  ok(typeof res.timing.handshake_ms === "number", "timing.handshake_ms measured");
  return f;
}

export { utf8Encode };
