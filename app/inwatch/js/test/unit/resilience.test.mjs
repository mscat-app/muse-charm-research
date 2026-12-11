// Review fixes, in-process: half-open sessions, the idle liveness probe, connect bounded by the turn
// deadline, the weak-RNG refusal, the native kill switch, unsaved rotated tokens, the gxws adapter's
// two-phase drain / free grace / empty-data events, and the static key made before message 2.
import { test } from "node:test";
import assert from "node:assert/strict";
import { memoryStorage, NODE_ID } from "../support/loopback.js";
import { FakeMuse, syntheticMp3, REPLY_TEXT } from "../support/fake_vm.js";
import { createMuseDirect } from "../../src/muse_direct.js";
import { createJsCryptoProvider } from "../../src/crypto_provider.js";
import { gxwsConnector } from "../../src/ws_adapters.js";
import { NoiseXXInitiator, NoiseXXResponder, generateKeyPair } from "../../src/noise.js";
import { toHex } from "../../src/bytes.js";
import { USER_AGENT } from "../../src/muse_api.js";

const TEST = { apiBase: "http://127.0.0.1:9", noiseBase: "ws://127.0.0.1:9" };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function makeFake(P) {
  const fake = new FakeMuse(P, { mp3: syntheticMp3(10), scenario: "normal" });
  Object.assign(fake.state, { access_token: "acc-initial", refresh_token: "hatch_refresh:ref-initial", node_id: NODE_ID, vm_token: "vmtok-synthetic" });
  return fake;
}

// @system.websocketfactory whose individual sockets can go half-open: sends vanish, nothing
// arrives, and no close or error is ever reported.
function deadableWsf(real) {
  const socks = [];
  return {
    socks,
    create(o) {
      const inner = real.create(o);
      const outer = { dead: false, onopen: null, onmessage: null, onclose: null, onerror: null };
      for (const ev of ["onopen", "onmessage", "onerror", "onclose"]) inner[ev] = (m) => { if (!outer.dead && outer[ev]) outer[ev](m); };
      outer.send = (m) => { if (!outer.dead) inner.send(m); };
      outer.close = (x) => { if (!outer.dead) inner.close(x); };
      socks.push(outer);
      return outer;
    },
  };
}

function makeMd({ P, fake, wsf, storage = memoryStorage(), config = {}, platform = {} }) {
  const logs = [];
  const md = createMuseDirect({
    platform: Object.assign({ fetch: fake.fetchModule(), storage, websocketfactory: wsf, cryptoProvider: P, log: (l) => logs.push(l) }, platform),
    config: Object.assign({ transport: "websocketfactory", turnTimeoutMs: 1500, test: TEST }, config),
  });
  md.setup({ access_token: "acc-initial", refresh_token: "hatch_refresh:ref-initial", node_id: NODE_ID, access_token_saved_at: Math.floor(Date.now() / 1000) });
  return { md, logs, storage };
}

test("half-open session: the failed turn closes it and the next ask reconnects", async () => {
  const P = createJsCryptoProvider({ x25519Slice: 64 });
  const fake = makeFake(P);
  const wsf = deadableWsf(fake.websocketFactory());
  const { md } = makeMd({ P, fake, wsf });
  try {
    assert.equal((await md.ask({ text: "one" })).text, REPLY_TEXT);
    wsf.socks[0].dead = true; // phone link dropped; no close event ever comes
    await assert.rejects(md.ask({ text: "two" }), /timed out|no answer/);
    assert.equal(md.status().session_open, false, "the dead session is not kept");
    const r3 = await md.ask({ text: "three" });
    assert.equal(r3.text, REPLY_TEXT);
    assert.equal(r3.timing.reused_session, false);
    assert.equal(md.status().connects, 2);
    assert.equal(fake.log.handshakes, 2);
  } finally { md.close(); }
});

test("idle session: a liveness probe replaces a half-open link inside the same turn", async () => {
  const P = createJsCryptoProvider({ x25519Slice: 64 });
  const fake = makeFake(P);
  const wsf = deadableWsf(fake.websocketFactory());
  const { md } = makeMd({ P, fake, wsf, config: { probeIdleMs: 100, probeTimeoutMs: 300, turnTimeoutMs: 5000 } });
  try {
    await md.ask({ text: "one" });
    wsf.socks[0].dead = true;
    await sleep(150);
    const r = await md.ask({ text: "two" });
    assert.equal(r.text, REPLY_TEXT);
    const s = md.status();
    assert.equal(s.probes, 1);
    assert.equal(s.probe_failures, 1);
    assert.equal(s.connects, 2);
    assert.equal(r.timing.reused_session, false);
  } finally { md.close(); }
});

test("idle session that still answers the probe is reused (GET /api/gadget/me on the gadget service)", async () => {
  const P = createJsCryptoProvider({ x25519Slice: 64 });
  const fake = makeFake(P);
  const { md } = makeMd({ P, fake, wsf: fake.websocketFactory(), config: { probeIdleMs: 50, turnTimeoutMs: 5000 } });
  try {
    await md.ask({ text: "one" });
    await sleep(100);
    const r = await md.ask({ text: "two" });
    assert.equal(r.timing.reused_session, true);
    assert.equal(fake.log.handshakes, 1);
    assert.equal(md.status().probes, 1);
    assert.equal(md.status().probe_failures, 0);
    assert.deepEqual(fake.log.gadget_me, [{ service: 6 }]);
  } finally { md.close(); }
});

test("upgrade carries the SDK-style User-Agent; REST too", async () => {
  const P = createJsCryptoProvider({ x25519Slice: 64 });
  const fake = makeFake(P);
  const seen = [];
  const fetchMod = fake.fetchModule();
  const fetch = { fetch: (o) => { seen.push(o.header["User-Agent"]); return fetchMod.fetch(o); } };
  const { md } = makeMd({ P, fake, wsf: fake.websocketFactory(), config: { turnTimeoutMs: 5000 }, platform: { fetch } });
  try {
    await md.ask({ text: "one" });
    assert.match(USER_AGENT, /^musegadget\/0\.1\.0 \(/);
    assert.equal(fake.log.upgrades[0].user_agent, USER_AGENT);
    assert.ok(seen.length >= 1 && seen.every((u) => u === USER_AGENT));
    assert.equal(fake.log.register[0].version, "0.1.0", "link.register carries the SDK version");
  } finally { md.close(); }
});

test("connecting is bounded by the turn deadline (a socket that never opens)", async () => {
  const P = createJsCryptoProvider({ x25519Slice: 64 });
  const fake = makeFake(P);
  let late = null;
  const wsf = { create() { const ws = { send() {}, close() { ws.closed = true; } }; late = ws; return ws; } }; // never opens
  const { md } = makeMd({ P, fake, wsf, config: { turnTimeoutMs: 600, wsfOptions: { openTimeoutMs: 15000 } } });
  const t0 = Date.now();
  await assert.rejects(md.ask({ text: "hi" }), /timed out|deadline/);
  const took = Date.now() - t0;
  assert.ok(took < 2000, `ask gave up after ${took} ms (turn budget 600 ms, open cap 15 s)`);
  await sleep(20);
  assert.ok(late, "a socket was created");
  md.close();
});

test("fallback-weak RNG: connecting to the real Muse is refused unless allowed", async () => {
  const P = createJsCryptoProvider({ x25519Slice: 64 });
  assert.equal(P.rngSource, "fallback-weak");
  let fetched = 0;
  const logs = [];
  const md = createMuseDirect({ platform: { fetch: () => { fetched++; return Promise.reject({ code: 1002 }); }, storage: memoryStorage(), websocketfactory: { create() {} }, cryptoProvider: P, log: (l) => logs.push(l) } });
  md.setup({ access_token: "a", refresh_token: "b", node_id: NODE_ID, access_token_saved_at: Math.floor(Date.now() / 1000) });
  assert.equal(md.status().rng_weak_refused, true);
  await assert.rejects(md.ask({ text: "hi" }), /hardware RNG/);
  assert.equal(fetched, 0, "nothing was sent");
  assert.ok(logs.some((l) => /WARNING: no hardware RNG/.test(l)));
  const dev = createMuseDirect({ platform: { storage: memoryStorage(), cryptoProvider: P, log: () => {} }, config: { allowWeakRng: true } });
  assert.equal(dev.status().rng_weak_refused, false);
  const trng = createMuseDirect({ platform: { storage: memoryStorage(), cryptoProvider: Object.assign({}, P, { rngSource: "trng" }), log: () => {} } });
  assert.equal(trng.status().rng_weak_refused, false);
});

// A "crash" inside a native stage: the watch reboots before leave() runs. Simulated by taking the
// storage as it was persisted at that moment and starting a fresh museDirect on it.
function snapshot(storage) { const s = memoryStorage(); for (const [k, v] of storage._map) s._map.set(k, v); return s; }

test("native kill switch: two crashes in loadNative() and the native module is never loaded again", () => {
  let disk = memoryStorage();
  let loads = 0, crashDisk = null;
  const loadNative = () => { loads++; crashDisk = snapshot(disk); return {}; };
  for (let boot = 1; boot <= 2; boot++) {
    createMuseDirect({ platform: { storage: disk, loadNative, log: () => {} } });
    disk = crashDisk; // the watch rebooted inside loadNative
  }
  assert.equal(loads, 2);
  assert.deepEqual(disk.get("museDirect.nativeGuard"), { load: 2 });
  const md = createMuseDirect({ platform: { storage: disk, loadNative, log: () => {} } });
  assert.equal(loads, 2, "third start: loadNative not called");
  assert.match(md.status().native_notes.join(";"), /load: disabled by the kill switch/);
  assert.equal(md.status().crypto, "js");
  // a JS error in the stage is not a crash: the counter goes back to 0
  const ok = memoryStorage();
  createMuseDirect({ platform: { storage: ok, loadNative: () => { throw new Error("no module"); }, log: () => {} } });
  assert.deepEqual(ok.get("museDirect.nativeGuard"), { load: 0 });
  md.resetNativeGuard();
  createMuseDirect({ platform: { storage: disk, loadNative, log: () => {} } });
  assert.equal(loads, 3, "resetNativeGuard re-enables it");
});

test("native kill switch: two crashes in the crypto self-test -> pure JS crypto", () => {
  let disk = memoryStorage();
  let crashDisk = null, calls = 0;
  const mod = { x25519() { calls++; crashDisk = snapshot(disk); return null; } };
  for (let boot = 1; boot <= 2; boot++) { createMuseDirect({ platform: { storage: disk, gxws: mod, log: () => {} } }); disk = crashDisk; }
  const before = calls;
  const md = createMuseDirect({ platform: { storage: disk, gxws: mod, log: () => {} } });
  assert.equal(calls, before, "the self-test did not run again");
  assert.equal(md.status().crypto, "js");
  assert.match(md.status().native_notes.join(";"), /crypto: disabled/);
});

test("native kill switch: two crashes while opening gxws -> gxws is not used", async () => {
  let disk = memoryStorage();
  let crashDisk = null, opens = 0;
  const gx = { open() { opens++; crashDisk = snapshot(disk); return -1; }, poll() {}, send() { return 0; }, close() { return 0; }, free() { return 0; } };
  const P = Object.assign({}, createJsCryptoProvider(), { rngSource: "trng" });
  for (let boot = 1; boot <= 2; boot++) {
    const fake = makeFake(P);
    const { md } = makeMd({ P, fake, wsf: null, storage: disk, config: { transport: "auto" }, platform: { gxws: gx } });
    await assert.rejects(md.ask({ text: "hi" }), /gxws open failed/);
    disk = crashDisk;
  }
  assert.equal(opens, 2);
  assert.equal(disk.get("museDirect.nativeGuard").gxws, 2);
  const fake = makeFake(P);
  const { md } = makeMd({ P, fake, wsf: null, storage: disk, config: { transport: "auto" }, platform: { gxws: gx } });
  await assert.rejects(md.ask({ text: "hi" }), /no WebSocket transport/);
  assert.equal(opens, 2, "gxws.open not called again");
  assert.match(md.status().native_notes.join(";"), /gxws: disabled/);
});

test("rotated tokens that storage cannot keep go to onIdentityUnsaved, stay in memory, and are never logged", async () => {
  const P = createJsCryptoProvider({ x25519Slice: 64 });
  const fake = makeFake(P);
  fake.state.access_token = "acc-rotated-elsewhere"; // forces 401 -> refresh
  const base = memoryStorage();
  let broken = false;
  const storage = { get: base.get, delete: base.delete, set: (k, v) => { if (broken && k === "museDirect.identity") throw new Error("flash full"); base.set(k, v); } };
  const handed = [];
  const { md, logs } = makeMd({ P, fake, wsf: fake.websocketFactory(), storage, config: { turnTimeoutMs: 5000 }, platform: { onIdentityUnsaved: (id) => handed.push(id) } });
  broken = true;
  const r = await md.ask({ text: "hi" });
  assert.equal(r.text, REPLY_TEXT);
  assert.equal(handed.length, 1);
  assert.equal(handed[0].refresh_token, fake.state.refresh_token);
  assert.equal(md.status().identity_unsaved, true);
  assert.ok(!logs.some((l) => l.indexOf(fake.state.refresh_token.split(":").pop()) >= 0 || l.indexOf(fake.state.access_token) >= 0), "no token in the log");
  broken = false; // storage recovers: the next connect persists the in-memory pair
  md.close();
  await md.ask({ text: "again" });
  assert.equal(md.status().identity_unsaved, false);
  assert.equal(base.get("museDirect.identity").refresh_token, fake.state.refresh_token);
  md.close();
});

test("link.js session-end log goes through safeError", async () => {
  const { LinkSession } = await import("../../src/link.js");
  const logs = [];
  const l = new LinkSession({ url: "ws://x", vmToken: "t", device: {}, connect: async () => ({}), provider: createJsCryptoProvider(), log: (m) => logs.push(m) });
  l._end("closed", new Error("upgrade failed: Bearer secret-token-123 rejected"));
  assert.ok(logs[0].indexOf("secret-token-123") < 0 && /Bearer \*\*\*/.test(logs[0]), logs[0]);
});

// ---- gxws adapter ----

function nativeQueue({ cap = 64, onDeliverPush = 0 } = {}) {
  const q = [];
  let dropped = 0, freed = 0, freedAt = 0;
  const m = {
    push(ev) { if (q.length >= cap) { dropped++; return; } q.push(ev); },
    open: () => 8,
    poll: () => (q.length ? Object.assign({ dropped }, q.shift()) : undefined),
    send: () => 0,
    close: () => { m.push({ event: 2, code: 1000, opcode: 1, data: "" }); return 0; },
    free: () => { freed++; freedAt = Date.now(); return 0; },
    get freed() { return freed; },
    get freedAt() { return freedAt; },
    get dropped() { return dropped; },
    onDeliverPush,
  };
  return m;
}

test("gxws: two-phase drain keeps the native queue empty while JS is busy decrypting", async () => {
  // cap 3; every delivered message makes two more arrive natively (a burst while JS decrypts).
  const gx = nativeQueue({ cap: 3 });
  gx.push({ event: 0, code: 0, opcode: 0, data: undefined });
  const a = await gxwsConnector(gx, { pollMs: 5, freeGraceMs: 0 })("ws://127.0.0.1/x", {});
  let got = 0, budget = 20;
  a.onclose = (why) => { throw new Error("closed: " + why); };
  a.onmessage = () => { got++; if (budget > 0) { budget -= 2; gx.push({ event: 1, code: 0, opcode: 2, data: new ArrayBuffer(4) }); gx.push({ event: 1, code: 0, opcode: 2, data: new ArrayBuffer(4) }); } };
  gx.push({ event: 1, code: 0, opcode: 2, data: new ArrayBuffer(4) });
  await sleep(60);
  assert.equal(gx.dropped, 0, "no native drops");
  assert.equal(got, 21);
  a.onclose = null;
  a.close();
});

test("gxws: open event with data undefined, free only after the grace period", async () => {
  const gx = nativeQueue();
  gx.push({ event: 0, code: 0, opcode: 0, data: undefined }); // gxws.c: no zero-length ArrayBuffer
  const a = await gxwsConnector(gx, { pollMs: 5, freeGraceMs: 120 })("ws://127.0.0.1/x", {});
  let closed = null;
  a.onclose = (why) => { closed = why; };
  const t0 = Date.now();
  a.close();
  await sleep(30);
  assert.match(String(closed), /closed \(code 1000\)/);
  assert.equal(gx.freed, 0, "not freed right after the close event");
  await sleep(150);
  assert.equal(gx.freed, 1);
  assert.ok(gx.freedAt - t0 >= 110);
});

test("Noise: the static key is made before message 2, so msg2 -> msg3 needs only ee, es and se", async () => {
  const P = createJsCryptoProvider({ x25519Slice: 64 });
  let n = 0;
  const counting = Object.assign({}, P, { x25519: (a, b) => { n++; return P.x25519(a, b); } });
  counting.x25519Base = (priv) => counting.x25519(priv, Uint8Array.of(9, ...new Uint8Array(31)));
  const ini = new NoiseXXInitiator(counting);
  const resp = new NoiseXXResponder(P);
  const m1 = await ini.writeMessage1();
  await ini.prepareStatic();
  const m2 = await resp.readMessage1WriteMessage2(m1);
  n = 0;
  await ini.readMessage2(m2);
  const m3 = await ini.writeMessage3();
  assert.equal(n, 3, "X25519 operations between msg2 and msg3");
  await resp.readMessage3(m3);
  const [is] = ini.split();
  const [, rr] = resp.split();
  assert.deepEqual([...rr.decryptWithAd(new Uint8Array(0), is.encryptWithAd(new Uint8Array(0), Uint8Array.of(1, 2, 3)))], [1, 2, 3]);
});

test("pinRemoteStatic: a different VM key is refused after message 2, before message 3 and link.register", async () => {
  const P = createJsCryptoProvider({ x25519Slice: 64 });
  const fake = makeFake(P);
  const S = await generateKeyPair(P);
  const accept = fake.accept.bind(fake);
  fake.accept = (...a) => { const r = accept(...a); if (r.conn) r.conn.responder = new NoiseXXResponder(P, { s: S }); return r; };
  const wrong = makeMd({ P, fake, wsf: fake.websocketFactory(), config: { pinRemoteStatic: "11".repeat(32) } });
  try {
    await assert.rejects(wrong.md.ask({ text: "one" }), /does not match the pinned key/);
    assert.equal(fake.log.handshakes, 0, "message 3 never reached the VM");
    assert.equal(fake.log.register.length, 0, "link.register was not sent");
    assert.equal(wrong.md.status().session_open, false);
  } finally { wrong.md.close(); }
  const right = makeMd({ P, fake, wsf: fake.websocketFactory(), config: { pinRemoteStatic: toHex(S.pub).toUpperCase() } });
  try {
    assert.equal((await right.md.ask({ text: "two" })).text, REPLY_TEXT);
    assert.equal(fake.log.handshakes, 1);
  } finally { right.md.close(); }
});
