// 9.1.25 (private_notes): the SDK's keepalive while there is a
// task (an empty BodyChunk on the open control stream, no new POST), the silent-session check, the close
// 20 s after the task, and POST /vm/wake with the SDK's waits (commit 7817857).
import { test } from "node:test";
import assert from "node:assert/strict";
import { memoryStorage, NODE_ID } from "../support/loopback.js";
import { FakeMuse, syntheticMp3, VM_ID } from "../support/fake_vm.js";
import { createMuseDirect } from "../../src/muse_direct.js";
import { createJsCryptoProvider } from "../../src/crypto_provider.js";
import { USER_AGENT, wakeAnswer, fnv1a, jittered } from "../../src/muse_api.js";

const TEST = { apiBase: "http://127.0.0.1:9", noiseBase: "ws://127.0.0.1:9" };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const P = createJsCryptoProvider({ x25519Slice: 64 });

function makeFake() {
  const fake = new FakeMuse(P, { mp3: syntheticMp3(10), scenario: "normal" });
  Object.assign(fake.state, { access_token: "acc-initial", refresh_token: "hatch_refresh:ref-initial", node_id: NODE_ID, vm_token: "vmtok-synthetic" });
  return fake;
}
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
function makeMd({ fake, wsf = null, storage = memoryStorage(), config = {}, random = () => 0.5 }) {
  const logs = [];
  const md = createMuseDirect({
    platform: { fetch: fake.fetchModule(), storage, websocketfactory: wsf || fake.websocketFactory(), cryptoProvider: P, log: (l) => logs.push(l), random },
    config: Object.assign({ transport: "websocketfactory", turnTimeoutMs: 3000, linkIdleMs: 60000, test: TEST, keepaliveMs: 100, rxCheckMs: 100000, rxDeadMs: 200000, idleCloseMs: 200, probeTimeoutMs: 150 }, config),
  });
  md.setup({ access_token: "acc-initial", refresh_token: "hatch_refresh:ref-initial", node_id: NODE_ID, access_token_saved_at: Math.floor(Date.now() / 1000) });
  return { md, logs, storage };
}
// calls md.tick() every `every` ms for `ms` ms
async function ticks(md, ms, every = 20) {
  const out = [];
  for (const t0 = Date.now(); Date.now() - t0 < ms;) { out.push(md.tick()); await sleep(every); }
  return out;
}

test("keepalive: with a task, an empty BodyChunk on the open control stream (gadget service) every keepaliveMs, no new request", async () => {
  const fake = makeFake();
  const { md } = makeMd({ fake });
  try {
    assert.equal(await md.warm(3000), true);
    await sleep(50);
    const before = fake.log.requests.length;
    md.hold(Date.now() + 5000);
    await ticks(md, 480);
    const ka = fake.log.keepalives;
    assert.ok(ka.length >= 3 && ka.length <= 6, "keepalives: " + ka.length);
    for (const k of ka) { assert.equal(k.service, 6); assert.equal(k.end_body, false); }
    for (let i = 1; i < ka.length; i++) assert.ok(ka[i].at - ka[i - 1].at >= 90, "spaced by keepaliveMs");
    assert.equal(fake.log.requests.length, before, "no new POST for a keepalive");
    assert.equal(fake.log.requests.filter((r) => r.path === "/api/gadget/control").length, 1);
    assert.equal(md.status().session_open, true);
    assert.equal(md.status().keepawake, true);
    assert.ok(md.status().keepalives >= 3);
  } finally { md.close(); }
});

test("keepalive: none without a task, and the old idle close still applies", async () => {
  const fake = makeFake();
  const { md } = makeMd({ fake, config: { linkIdleMs: 250 } });
  try {
    assert.equal(await md.warm(3000), true);
    await ticks(md, 200);
    assert.equal(fake.log.keepalives.length, 0);
    await sleep(150);
    assert.equal(md.status().session_open, false, "closed by linkIdleMs as before 9.1.25");
  } finally { md.close(); }
});

test("keepalive: idleCloseMs after the task the session is closed once; a new task inside it keeps the same session", async () => {
  const fake = makeFake();
  const { md, logs } = makeMd({ fake });
  try {
    await md.warm(3000);
    md.hold(Date.now() + 100);
    await ticks(md, 180);                       // task ended 80 ms ago (< idleCloseMs 200)
    assert.equal(md.status().session_open, true);
    md.hold(Date.now() + 100);                  // the next task comes in time
    await ticks(md, 150);
    assert.equal(md.status().session_open, true);
    assert.equal(md.status().connects, 1, "the same session");
    await ticks(md, 300);                       // now 200+ ms without a task
    assert.equal(md.status().session_open, false);
    assert.equal(logs.filter((l) => /keepawake: no task for/.test(l)).length, 1, logs.join("\n"));
    const n = fake.log.keepalives.length;
    await ticks(md, 150);
    assert.equal(fake.log.keepalives.length, n, "nothing after the close");
  } finally { md.close(); }
});

test("keepalive: a silent session is checked with GET /api/gadget/me; a dead one is closed", async () => {
  const fake = makeFake();
  const wsf = deadableWsf(fake.websocketFactory());
  const { md, logs } = makeMd({ fake, wsf, config: { rxCheckMs: 120, keepaliveMs: 1000 } });
  try {
    await md.warm(3000);
    md.hold(Date.now() + 5000);
    await ticks(md, 200);
    assert.ok(fake.log.gadget_me.length >= 1, "probed");
    assert.equal(md.status().session_open, true, "it answered");
    wsf.socks[0].dead = true;                   // half-open: nothing comes back, no close event
    await ticks(md, 500);
    assert.equal(md.status().session_open, false);
    assert.ok(logs.some((l) => /keepawake: the session did not answer/.test(l)), logs.join("\n"));
  } finally { md.close(); }
});

test("keepalive: rxDeadMs without a word closes the session", async () => {
  const fake = makeFake();
  const wsf = deadableWsf(fake.websocketFactory());
  const { md, logs } = makeMd({ fake, wsf, config: { rxDeadMs: 150, rxCheckMs: 100000 } });
  try {
    await md.warm(3000);
    wsf.socks[0].dead = true;
    md.hold(Date.now() + 5000);
    const rs = await ticks(md, 300);
    assert.equal(md.status().session_open, false);
    assert.ok(rs.some((r) => r.closed === "silent"));
    assert.ok(logs.some((l) => /no word from Muse for \d+ s/.test(l)));
  } finally { md.close(); }
});

test("vm wake: the SDK's request, 403 waits 600-750 s for that VM and 30-37.5 s overall, no token refresh, nothing secret logged", async () => {
  const fake = makeFake();
  const { md, logs, storage } = makeMd({ fake });
  const t = Date.now();
  const r = await md.wakeVm();
  assert.equal(r.sent, true); assert.equal(r.status, 403);
  assert.equal(fake.log.wake.length, 1);
  const w = fake.log.wake[0];
  assert.equal(w.auth_ok, true);
  assert.deepEqual(w.body, { vm_id: VM_ID });
  assert.equal(w.api_version, "1.0.0");
  assert.equal(w.content_type, "application/json");
  assert.equal(w.user_agent, USER_AGENT);
  const rec = storage.get("museDirect.wakeHold");
  assert.ok(rec.floor - t >= 30000 && rec.floor - t <= 37500 + 1000, "floor " + (rec.floor - t));
  const e = rec.vms[fnv1a(VM_ID)];
  assert.ok(e.until - t >= 600000 && e.until - t <= 750000 + 1000, "refused wait " + (e.until - t));
  assert.ok(!JSON.stringify(rec).includes(VM_ID), "the VM id is kept only as a hash");
  // a 403 is not a bad token: no refresh, the pairing stays
  assert.equal(fake.log.refresh.length, 0);
  assert.equal(md.status().paired, true);
  // inside the floor: nothing goes out
  const r2 = await md.wakeVm();
  assert.equal(r2.sent, false); assert.equal(r2.why, "floor");
  // past the floor but inside the VM's 10 min
  storage.set("museDirect.wakeHold", Object.assign({}, storage.get("museDirect.wakeHold"), { floor: 0 }));
  const r3 = await md.wakeVm();
  assert.equal(r3.sent, false); assert.equal(r3.why, "refused");
  assert.equal(fake.log.wake.length, 1);
  assert.ok(logs.some((l) => /vm wake: 403/.test(l)), logs.join("\n"));
  for (const l of logs) for (const secret of ["acc-initial", "ref-initial", "vmtok-synthetic", VM_ID]) assert.ok(!l.includes(secret), "leaked in: " + l);
  md.close();
});

test("vm wake: 2xx clears the VM's wait, 401 refreshes nothing, the waits survive a new instance", async () => {
  const fake = makeFake();
  const storage = memoryStorage();
  const a = makeMd({ fake, storage });
  fake.state.wakeStatus = 200;
  assert.equal((await a.md.wakeVm()).status, 200);
  assert.deepEqual(storage.get("museDirect.wakeHold").vms, {});
  storage.set("museDirect.wakeHold", Object.assign({}, storage.get("museDirect.wakeHold"), { floor: 0 }));
  fake.state.wakeStatus = 401;
  assert.equal((await a.md.wakeVm()).status, 401);
  assert.equal(fake.log.refresh.length, 0, "401 on wake is not a token problem");
  assert.ok(storage.get("museDirect.wakeHold").vms[fnv1a(VM_ID)].until > Date.now() + 590000);
  a.md.close();
  // the phone script restarts: a new instance with the same storage keeps waiting
  const b = makeMd({ fake, storage });
  const r = await b.md.wakeVm();
  assert.equal(r.sent, false);
  assert.equal(fake.log.wake.length, 2);
  b.md.close();
});

test("vm wake: the answer rules (429 doubles 60 s -> 3600 s, network clears, other codes only the floor, +0-25 %)", () => {
  const k = fnv1a("vm-x");
  let rec = { floor: 0, vms: {} };
  const seen = [];
  for (let i = 0; i < 8; i++) { rec = wakeAnswer(rec, k, 429, 0, () => 0); seen.push(rec.vms[k].limited); }
  assert.deepEqual(seen, [60000, 120000, 240000, 480000, 960000, 1920000, 3600000, 3600000]);
  rec = wakeAnswer(rec, k, null, 0, () => 0);
  assert.equal(rec.vms[k], undefined);
  rec = wakeAnswer(rec, k, 500, 1000, () => 0.999);
  assert.equal(rec.vms[k], undefined);
  assert.ok(rec.floor > 1000 + 30000 && rec.floor < 1000 + 37500);
  rec = wakeAnswer(rec, k, 404, 0, () => 1);
  assert.equal(rec.vms[k].until, 750000);
  assert.equal(jittered(30000, () => 0), 30000);
  assert.equal(jittered(30000, () => 1), 37500);
  // at most 8 VMs are remembered (the ESP32's table)
  let big = { floor: 0, vms: {} };
  for (let i = 0; i < 12; i++) big = wakeAnswer(big, fnv1a("vm-" + i), 403, 0, () => 0);
  assert.equal(Object.keys(big.vms).length, 8);
});

// 9.1.25 review: stored waits are capped when read; a second caller during a wake never sees a rejection
test("vm wake: a saved wait of hours (clock set back, damaged file) is cut to 37.5 s / 4500 s once, and kept cut", async () => {
  const fake = makeFake();
  const storage = memoryStorage();
  const t = Date.now();
  const { md, logs } = makeMd({ fake, storage });
  storage.set("museDirect.wakeHold", { floor: t + 10 * 3600000, node: NODE_ID, vms: { [fnv1a(VM_ID)]: { until: t + 10 * 3600000, limited: 99e9 }, junk: 5 } });
  const r = await md.wakeVm();
  assert.equal(r.sent, false); assert.equal(r.why, "floor");
  assert.ok(r.waitS <= 38, "floor wait " + r.waitS);
  const rec = storage.get("museDirect.wakeHold");
  assert.ok(rec.floor - t <= 37500 + 1000, "floor " + (rec.floor - t));
  const e = rec.vms[fnv1a(VM_ID)];
  assert.ok(e.until - t <= 4500000 + 1000, "until " + (e.until - t));
  assert.equal(e.limited, 3600000);
  assert.equal(rec.vms.junk, undefined);
  assert.equal(logs.filter((l) => /a saved wait was too long/.test(l)).length, 1, logs.join("\n"));
  await sleep(30);
  const floor1 = rec.floor;
  await md.wakeVm();
  assert.equal(storage.get("museDirect.wakeHold").floor, floor1, "the cut wait counts down; it is not moved by every read");
  assert.equal(logs.filter((l) => /a saved wait was too long/.test(l)).length, 1);
  assert.equal(fake.log.wake.length, 0);
  md.close();
});

test("vm wake: two callers at once get the same promise, which never rejects", async () => {
  const fake = makeFake();
  let boom = false;
  const { md } = makeMd({ fake, random: () => { if (boom) throw new Error("boom"); return 0.5; } });
  boom = true;
  const p1 = md.wakeVm(), p2 = md.wakeVm();
  assert.equal(p1, p2, "the same promise");
  const [a, b] = await Promise.all([p1, p2]);
  assert.deepEqual(a, b);
  assert.equal(a.sent, false);
  assert.equal(a.why, "error");
  boom = false;
  const c = await md.wakeVm();                               // the next call runs again
  assert.equal(c.sent, true);
  md.close();
});

// 9.1.25 review 2: a turn has its own traffic and deadline; tick() leaves it alone (muse_direct.js tick, st.inTurn)
test("keepalive: during a long turn no keepalive and no probe go out, and the end of the task does not close the session", async () => {
  const fake = makeFake();
  const { md, logs } = makeMd({ fake, config: { keepaliveMs: 50, rxCheckMs: 60 } });
  try {
    assert.equal(await md.warm(3000), true);
    fake.state.answerDelayMs = 700;             // Muse thinks for 0.7 s
    md.hold(Date.now() + 100);                  // the task ends 100 ms into the turn; idleCloseMs is 200
    const job = md.ask({ text: "slow" });
    await sleep(30);
    const ka0 = fake.log.keepalives.length, me0 = fake.log.gadget_me.length;
    const rs = await ticks(md, 550);            // past the task + idleCloseMs, still inside the turn
    assert.equal(fake.log.keepalives.length, ka0, "no keepalive during the turn");
    assert.equal(fake.log.gadget_me.length, me0, "no probe during the turn");
    assert.ok(rs.every((r) => !r.closed && !r.sent && !r.probe), JSON.stringify(rs.filter((r) => r.closed || r.sent || r.probe)));
    assert.equal(md.status().session_open, true);
    assert.ok(!logs.some((l) => /keepawake: no task for|keepawake: no word|closing it/.test(l)), logs.join("\n"));
    const r = await job;
    assert.ok(r.text.length > 0);
    assert.equal(md.status().session_open, true, "the turn kept its session");
    assert.equal(md.status().connects, 1);
  } finally { md.close(); }
});

test("keepalive: a probe that times out after a turn started does not cut the turn", async () => {
  const fake = makeFake();
  const { md, logs } = makeMd({ fake, config: { keepaliveMs: 100000, rxCheckMs: 40, probeTimeoutMs: 150 } });
  try {
    assert.equal(await md.warm(3000), true);
    md.hold(Date.now() + 5000);
    await sleep(70);
    fake.state.meSilent = true;                 // the probe gets no answer; the socket itself is fine
    const r0 = md.tick();
    assert.equal(r0.probe, true, "the tick started a probe");
    fake.state.answerDelayMs = 400;
    const job = md.ask({ text: "during the probe" });   // the turn starts while the probe waits
    const r = await job;                        // the probe times out at 150 ms, inside the turn
    assert.ok(r.text.length > 0, "the turn got its answer");
    assert.ok(logs.some((l) => /did not answer .*a turn is running, so it is left to the turn/.test(l)), logs.join("\n"));
    assert.ok(!logs.some((l) => /did not answer .*: closing it/.test(l)));
    assert.equal(md.status().connects, 1, "the same session");
  } finally { md.close(); }
});

test("vm wake: no VM in the list keeps the floor too, so the next look does not ask for the list again", async () => {
  const fake = makeFake();
  fake.state.noVms = true;
  const { md, storage } = makeMd({ fake });
  const t = Date.now();
  const r1 = await md.wakeVm();
  assert.equal(r1.sent, false); assert.equal(r1.why, "no vm");
  assert.equal(fake.log.fetch_vms.length, 1);
  const rec = storage.get("museDirect.wakeHold");
  assert.ok(rec.floor - t >= 30000 && rec.floor - t <= 37500 + 1000, "floor " + (rec.floor - t));
  const r2 = await md.wakeVm();
  assert.equal(r2.sent, false); assert.equal(r2.why, "floor");
  assert.equal(fake.log.fetch_vms.length, 1, "no second VM list inside the floor");
  assert.equal(fake.log.wake.length, 0);
  md.close();
});
