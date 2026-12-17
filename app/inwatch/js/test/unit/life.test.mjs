// The watch app's page logic (muse-app/logic/life.js) in Node, 9.1.24: the pure block (volume, switches,
// walking legs, idle life) and the whole page on a fake clock with mocked @system modules. The fake
// clearTimeout/clearInterval count ids that are no longer live, like the Glyphix runtime's "clear invalid
// timer ID" warning (49 in 40 s of wander in 9.1.23, a private log).
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

const here = dirname(fileURLToPath(import.meta.url));
const LIFE = readFileSync(join(here, "../../../../logic/life.js"), "utf8");
const VOICE = JSON.parse(readFileSync(join(here, "../../../../src/assets/voice.json"), "utf8"));

function pure() {
  const a = LIFE.indexOf("// ---- pure: begin"), b = LIFE.indexOf("// ---- pure: end");
  assert.ok(a > 0 && b > a, "the pure block is marked");
  const ctx = { Math, JSON, Object, Array, String, Number };
  vm.createContext(ctx);
  vm.runInContext(LIFE.slice(a, b) + "\n;globalThis.P = { createVolume, createSwitch, createMurmur, createKeepMuse, walkLegs, stepMs, pickSpot, idleFidget, pickActivity, scaleAt, WALK, MURMUR_IDS };", ctx);
  return ctx.P;
}
function memStore(init = {}) { const m = new Map(Object.entries(init)); return { get: (k) => m.get(k), set: (k, v) => { m.set(k, v) }, delete: (k) => m.delete(k), m }; }
function seq(...xs) { let i = 0; return () => xs[i++ % xs.length]; }

// ---------------------------------------------------------------- the pure block
test("life: volume step is the owner's (at most 5) until chosen, then exactly the chosen one; storage keeps it", () => {
  const P = pure(), st = memStore(), applied = [], timers = [];
  const v = P.createVolume({ storage: st, setTimeout: (f) => { timers.push(f); return timers.length; }, clearTimeout: (i) => { timers[i - 1] = null; }, apply: (n) => applied.push(n) });
  assert.equal(v.chosen(), false);
  assert.equal(v.want(14), 5); assert.equal(v.want(3), 3); assert.equal(v.want(null), 5);
  v.by(1, 3); v.by(1, 3); v.by(1, 3);              // three crown clicks from the owner's 3
  assert.equal(v.get(), 6); assert.equal(st.m.get("muse.appStep"), 6);
  assert.equal(timers.filter(Boolean).length, 1, "applied once, after the crown pauses");
  timers.filter(Boolean)[0]();
  assert.deepEqual(applied, [6]);
  assert.equal(v.want(2), 6, "chosen: raises too");
  for (let i = 0; i < 30; i++) v.by(1);
  assert.equal(v.get(), 15);
  for (let i = 0; i < 30; i++) v.by(-1);
  assert.equal(v.get(), 0);
  assert.equal(v.label(0), "おと なし"); assert.equal(v.label(7), "おと 7 / 15");
  assert.equal(v.bar(4), "●●●●○○○○○○○○○○○");
  const v2 = P.createVolume({ storage: memStore({ "muse.appStep": 9 }), setTimeout, clearTimeout, apply() {} });
  assert.equal(v2.want(14), 9);
  const v3 = P.createVolume({ storage: memStore({ "muse.appStep": 99 }), setTimeout, clearTimeout, apply() {} });
  assert.equal(v3.chosen(), false, "a bad stored value is ignored");
});

test("life: murmurs OFF silence only the lines Muse says by itself", () => {
  const P = pure(), st = memStore();
  const m = P.createMurmur({ storage: st });
  assert.equal(m.on(), true);
  for (const id of ["yawn", "hello", "work", "done", "wake", "call", "listen", "think", "sorry", "tap1", "ans1"]) assert.equal(m.allow(id), true);
  m.toggle();
  assert.equal(st.m.get("muse.murmur"), false);
  for (const id of P.MURMUR_IDS) assert.equal(m.allow(id), false, id);
  for (const id of ["call", "listen", "think", "sorry", "tap1", "tap2", "tap3", "ans1"]) assert.equal(m.allow(id), true, id);
  assert.equal(m.label(), "ひとりごと OFF");
  assert.equal(P.createMurmur({ storage: st }).on(), false, "kept across restarts");
  const k = P.createSwitch({ storage: st }, "muse.keepOn", false, "がめん ずっと");
  assert.equal(k.on(), false); k.toggle(); assert.equal(st.m.get("muse.keepOn"), true); assert.equal(k.label(), "がめん ずっと ON");
});

test("life: walks go in legs of about the same speed; far Muse steps quicker; spots stay on screen", () => {
  const P = pure();
  const maxX = (d) => Math.max(0, 184 - 125 * P.scaleAt(d) - 6);
  let r = 1;
  const rnd = () => { r = (r * 16807) % 2147483647; return r / 2147483647; };
  let pos = { x: 0, d: 1 }, short = 0;
  for (let i = 0; i < 500; i++) {
    const to = P.pickSpot(pos, rnd, maxX);
    assert.ok(to.d >= 0 && to.d <= 1 && Math.abs(to.x) <= maxX(to.d) + 1e-9, JSON.stringify(to));
    const legs = P.walkLegs(pos, to);
    assert.ok(legs.length >= 1);
    const last = legs[legs.length - 1];
    assert.ok(Math.abs(last.x - to.x) < 1e-9 && Math.abs(last.d - to.d) < 1e-9, "ends where it should");
    const s = (P.scaleAt(pos.d) + P.scaleAt(to.d)) / 2;
    const dist = Math.hypot(to.x - pos.x, (to.d - pos.d) * 144) / s;
    if (dist < 0.6 * P.WALK.SPEED * P.WALK.MS / 1000) short++;
    else {
      const speed = dist / legs.length / (P.WALK.MS / 1000);
      assert.ok(speed > P.WALK.SPEED * 0.6 && speed < P.WALK.SPEED * 1.5, "speed " + speed.toFixed(1) + " for " + dist.toFixed(0) + " px in " + legs.length);
    }
    pos = to;
  }
  assert.ok(short < 40, "few strolls too short for one walk: " + short);
  assert.equal(P.walkLegs({ x: -50, d: 1 }, { x: 50, d: 1 }).length, 1, "100 px near: one leg");
  assert.ok(P.walkLegs({ x: -50, d: 0 }, { x: 50, d: 1 }).length >= 2, "far to near: more legs");
  assert.ok(P.stepMs(0) < P.stepMs(1) && P.stepMs(0) >= 170 && P.stepMs(1) <= 225, P.stepMs(0) + " " + P.stepMs(1));
});

test("life: idle fidgets are small and timed; the last activity is less likely next", () => {
  const P = pure();
  const kinds = new Set();
  let r = 7;
  const rnd = () => { r = (r * 16807) % 2147483647; return r / 2147483647; };
  for (let i = 0; i < 400; i++) {
    const f = P.idleFidget(rnd);
    kinds.add(f.kind);
    assert.ok(f.hold >= 0 && f.hold <= 2200);
    if (f.roll) assert.ok(Math.abs(f.roll) <= 3);
    if (f.frame) assert.ok(f.frame === "tp30" || f.frame === "tm30");
  }
  assert.deepEqual([...kinds].sort(), ["glance", "still", "sway", "turn", "up"]);
  const table = [["wander", 24], ["look", 16], ["busy", 16], ["approach", 10]];
  const count = (last, since) => { let n = 0; for (let i = 0; i < 4000; i++) if (P.pickActivity(table, last, rnd, since) === last) n++; return n / 4000; };
  assert.ok(count("wander", 1e9) < 0.2, "wander again after wander is rarer than 24/66");
  let a = 0; for (let i = 0; i < 4000; i++) if (P.pickActivity(table, "look", rnd, 1000) === "approach") a++;
  assert.ok(a / 4000 > 0.2, "approach is likelier right after a touch");
});

// ---------------------------------------------------------------- the whole page on a fake clock
// 9.1.25 review: the page gets a seeded Math.random (opts.seed), so a run is the same every time ("4 minutes
// of life" failed about 1 in 40 runs with the real Math.random)
function seededMath(seed) {
  let r = (seed >>> 0) % 2147483647 || 1;
  const M = Object.create(Math);
  M.random = () => { r = (r * 16807) % 2147483647; return (r - 1) / 2147483646; };
  return M;
}
function world(opts = {}) {
  let now = 1_800_000_000_000, nextId = 1;
  const live = new Map(), out = { invalidClears: 0, errors: [], logs: [], keep: [], plays: [], volSets: [] };
  const fire = (id) => {
    const t = live.get(id);
    if (!t) return;
    if (t.every) t.at += t.every; else live.delete(id);
    try { t.fn(); } catch (e) { out.errors.push(String(e && e.stack || e)); }
  };
  const setT = (fn, ms) => { const id = nextId++; live.set(id, { fn, at: now + Math.max(0, +ms || 0), every: 0 }); return id; };
  const setI = (fn, ms) => { const id = nextId++; live.set(id, { fn, at: now + Math.max(1, +ms || 1), every: Math.max(1, +ms || 1) }); return id; };
  const clear = (id) => { if (!live.delete(id)) out.invalidClears++; };
  class FDate extends Date { constructor(...a) { if (a.length) super(...a); else super(now); } static now() { return now; } }
  let media = opts.media == null ? 14 / 15 : opts.media;
  const st = memStore(opts.storage || {});
  const player = () => ({ stop() {}, release() {}, play() { out.plays.push(this.src); }, src: "", onended: null, onplay: null });
  const mods = {
    brightness: { setKeepScreenOn: (v) => out.keep.push(v) },
    media: {
      createAudioPlayer: player,
      createAudioRecord: () => ({ start: () => Promise.resolve(), stop() {}, release() {} }),
      getVolume: (o) => { setT(() => o.success(media), 5); },
      // like the watch (2026-12-17 log): only setVolume(0..1) moves it
      setVolume: (x) => { out.volSets.push(x); if (typeof x === "number" && x >= 0 && x <= 1) media = Math.round(x * 15) / 15; },
    },
    app: { keepForeground() {} },
    fetch: { fetch: () => Promise.reject({ code: 1 }) },
    file: { read: () => Promise.reject({ code: 301 }), write: () => Promise.resolve() },
    storage: st,
  };
  let src = LIFE.replace(/^import (\w+) from '[^']+'\n/gm, "").replace("export default {", "globalThis.PAGE = {")
    .replace("const VOICE_MS = {} // filled by gen_ux", "const VOICE_MS = " + JSON.stringify(VOICE));
  if (opts.phone) src = src.replace("const PHONE = false // filled by gen_ux", "const PHONE = true");
  out.sent = [];
  const phoneMods = {   // 9.1.25 tests: what the watch sends to the phone script
    "@system.server": { exec: (route, msg) => { out.sent.push(JSON.parse(msg)); return Promise.resolve({}); }, start: (o) => { out.started = (out.started || 0) + 1; if (o && o.success) o.success({}); } },
    "@system.messageChannel": { on: (topic, fn) => { out.onPhone = fn; } },
    "@system.filetrans": { push: () => Promise.resolve({}) },
  };
  const ctx = {
    ...mods, console: { log: (s) => out.logs.push(String(s)) }, setTimeout: setT, clearTimeout: clear, setInterval: setI, clearInterval: clear,
    Date: FDate, Math: seededMath(opts.seed == null ? 20261217 : opts.seed), JSON, Promise, Object, Array, String, Number, Error, RegExp, Map, Set, Uint8Array, DataView, ArrayBuffer, Boolean, isNaN, parseInt,
  };
  if (opts.phone) ctx.require = (n) => { if (n in phoneMods) return phoneMods[n]; throw new Error("no module " + n); };
  ctx.globalThis = ctx;
  vm.createContext(ctx);
  vm.runInContext(src, ctx, { filename: "life.js" });
  const page = ctx.PAGE;
  const vmData = Object.assign(Object.create(page), JSON.parse(JSON.stringify(page.data)));
  const run = async (ms) => {
    const end = now + ms;
    for (;;) {
      let id = null, at = Infinity;
      for (const [k, t] of live) if (t.at <= end && t.at < at) { at = t.at; id = k; }
      if (id == null) break;
      now = at;
      fire(id);
      for (let i = 0; i < 4; i++) await Promise.resolve();
    }
    now = end;
    for (let i = 0; i < 4; i++) await Promise.resolve();
  };
  const S = () => vm.runInContext("S", ctx);
  return { page, vm: vmData, run, out, st, S, ctx, media: () => media, call: (name, ...a) => page[name].apply(vmData, a) };
}

test("life page: 4 minutes of life, no thrown errors and no clears of dead timers; Muse walks and fidgets", async () => {
  const w = world();
  w.call("onInit"); w.call("onShow");
  const seen = { walkT: new Set(), eyes: new Set(), pose: new Set(), rollT: new Set() };
  for (let i = 0; i < 240 * 4; i++) {
    await w.run(250);
    for (const k of Object.keys(seen)) seen[k].add(w.vm[k]);
  }
  assert.deepEqual(w.out.errors, []);
  assert.equal(w.out.invalidClears, 0, "no clear of a timer that is gone");
  assert.ok(seen.walkT.size > 2, "it moved: " + seen.walkT.size);
  assert.ok(seen.eyes.size >= 3, "eyes: " + [...seen.eyes]);
  assert.ok(seen.pose.size >= 4, "poses: " + [...seen.pose]);
  assert.ok(w.S().act.length < 40 && w.S().base.length < 40, "buckets do not grow: " + w.S().act.length + "/" + w.S().base.length);
});

test("life page: the volume panel - learn the form, Muse at 5, +2 -> 7 applied once with a sample, owner's 14 back on hide", async () => {
  const w = world({ media: 14 / 15 });
  w.call("onInit"); w.call("onShow");
  await w.run(5000);
  assert.equal(Math.round(w.media() * 15), 5, "Muse speaks at 5 of 15");
  assert.ok(w.out.logs.some((l) => /the form that works is \(0\.\.1\)/.test(l)));
  w.call("onLong", { stopPropagation() {} });
  assert.equal(w.vm.volOn, true);
  assert.equal(w.vm.volLabel, "おと 5 / 15");
  await w.run(1600);                                   // past the tap that may follow a long press
  const sets = w.out.volSets.length, plays = w.out.plays.length;
  w.call("onVolUp", { stopPropagation() {} }); w.call("onVolUp", { stopPropagation() {} });
  assert.equal(w.vm.volLabel, "おと 7 / 15");
  w.call("onTap");                                    // the bubbled-up click of the button: ignored
  assert.equal(w.vm.volOn, true);
  await w.run(1500);
  assert.equal(Math.round(w.media() * 15), 7);
  assert.equal(w.out.volSets.length - sets, 1, "set once for two clicks");
  assert.equal(w.st.m.get("muse.appStep"), 7);
  assert.ok(w.out.plays.slice(plays).some((s) => /tap1/.test(s)), "a sample clip");
  await w.run(5000);
  assert.equal(w.vm.volOn, false, "closes by itself");
  w.call("onHide");
  await w.run(2000);
  assert.equal(Math.round(w.media() * 15), 14, "the owner's step is back");
  // next show: the chosen 7, also upwards from a quiet owner
  w.ctx.media = null;
  const w2 = world({ media: 3 / 15, storage: { "muse.appStep": 7, "muse.volumeForm": 4 } });
  w2.call("onInit"); w2.call("onShow");
  await w2.run(3000);
  assert.equal(Math.round(w2.media() * 15), 7, "chosen step, raised from 3");
  w2.call("onHide"); await w2.run(2000);
  assert.equal(Math.round(w2.media() * 15), 3);
  assert.deepEqual(w.out.errors.concat(w2.out.errors), []);
});

test("life page: a volume change while the form is still being learned waits for the lock", async () => {
  const w = world({ media: 14 / 15 });
  w.call("onInit"); w.call("onShow");
  await w.run(100);                                    // talkVolume is reading / trying forms now
  w.call("onLong", { stopPropagation() {} });
  w.call("onSwipe", { direction: "down", stopPropagation() {} });
  await w.run(8000);
  assert.equal(w.st.m.get("muse.appStep"), 4, "5 shown, one down");
  assert.equal(Math.round(w.media() * 15), 4, "the chosen step wins after the lock");
  assert.ok(!w.out.logs.some((l) => /reads null/.test(l)), w.out.logs.filter((l) => /volume/.test(l)).join("\n"));
});

test("life page: murmurs OFF -> no yawn clip, a tap still answers; the crown while talking changes the volume", async () => {
  const w = world({ storage: { "muse.volumeForm": 4 } });
  w.call("onInit"); w.call("onShow");
  await w.run(3000);
  w.call("onLong", {}); await w.run(1600);
  w.call("onMur", {});
  assert.equal(w.st.m.get("muse.murmur"), false);
  assert.equal(w.vm.murLabel, "ひとりごと OFF");
  const n = w.out.plays.length;
  vm.runInContext("voice('yawn'); voice('wake')", w.ctx);
  assert.equal(w.out.plays.length, n, "murmurs not played");
  vm.runInContext("voice('tap2')", w.ctx);
  assert.equal(w.out.plays.length, n + 1);
  vm.runInContext("talk({ text: 'こんにちは', voice: 'ans1' })", w.ctx);
  assert.equal(w.S().mode, "talk");
  w.call("onWheel", { deltaY: -1 });
  assert.equal(w.S().mode, "talk", "the crown did not call");
  assert.equal(w.vm.volMini, true);
  assert.equal(w.st.m.get("muse.appStep"), 6);
  await w.run(1000);
  assert.deepEqual(w.out.errors, []);
});

test("life page: 'screen stays on' switch keeps the screen on past 90 s and goes to the standby drawing after 3 min", async () => {
  const w = world({ storage: { "muse.volumeForm": 4 } });
  w.call("onInit"); w.call("onShow");
  await w.run(2000);
  w.call("onLong", {}); await w.run(1600);
  w.call("onKeep", {});
  assert.equal(w.vm.keepLabel, "がめん ずっと ON");
  assert.equal(w.out.keep[w.out.keep.length - 1], true);
  await w.run(100000);
  assert.ok(!w.out.keep.slice(1).includes(false), "never released while the switch is ON: " + w.out.keep.join(","));
  await w.run(120000);
  assert.equal(w.vm.aod, true, "standby drawing");
  assert.equal(w.S().standby, true);
  w.call("onTap");
  assert.equal(w.vm.aod, false, "a tap brings Muse back");
  await w.run(5000);
  w.call("onHide");
  assert.equal(w.out.keep[w.out.keep.length - 1], false, "released when the app is left");
  // switch OFF (default): released at 90 s as before
  const w2 = world({ storage: { "muse.volumeForm": 4 } });
  w2.call("onInit"); w2.call("onShow");
  await w2.run(91000);
  assert.equal(w2.out.keep[w2.out.keep.length - 1], false);
  assert.deepEqual(w.out.errors.concat(w2.out.errors), []);
  assert.equal(w.out.invalidClears + w2.out.invalidClears, 0);
});

test("life page: reply pieces log the gap in ms and whether the phone cut in a pause", async () => {
  const w = world({ storage: { "muse.volumeForm": 4 } });
  w.call("onInit"); w.call("onShow");
  await w.run(2000);
  vm.runInContext(`vqNew('q1'); talk({ text: 'ながい おへんじ', vq: S.vq });
    vqAdd({ id: 'q1', k: 0, uri: 'internal://files/muse_reply_p0.mp3', ms: 2000, pause: 480, drop: 264 })`, w.ctx);
  await w.run(100);
  vm.runInContext("S.player.onplay()", w.ctx);
  await w.run(1000);
  vm.runInContext("vqAdd({ id: 'q1', k: 1, uri: 'internal://files/muse_reply_p1.mp3', ms: 3000, last: true })", w.ctx);
  await w.run(1000);
  vm.runInContext("S.player.onended()", w.ctx);
  await w.run(50);
  assert.ok(w.out.logs.some((l) => /piece 1 play\(\) \d+ ms after the last ended by onended, cut in a 480 ms pause \(264 ms left out\)/.test(l)), w.out.logs.filter((l) => /piece|player/.test(l)).join("\n"));
  assert.ok(w.out.logs.some((l) => /the player started \d+ ms after play\(\)/.test(l)));
  await w.run(4000);
  assert.ok(w.out.logs.some((l) => /voice done \(2 pieces played\)/.test(l)));
  assert.deepEqual(w.out.errors, []);
});

test("life page 9.1.25: shown -> 'shown' and nudges with shown:1 (and holdS) every 10 s; hidden -> {hidden, holdS 600}, then a nudge a minute for 10 min", async () => {
  const w = world({ phone: true, storage: { "muse.volumeForm": 4 } });
  vm.runInContext("PH.started = true; PH.heardAt = Date.now()", w.ctx);   // the phone script is running
  w.call("onInit"); w.call("onShow");
  await w.run(5000);
  vm.runInContext("SERVER = require('@system.server')", w.ctx);           // phoneInit would have loaded it
  await w.run(1);
  w.out.sent.length = 0;
  vm.runInContext("phoneShown()", w.ctx);
  assert.deepEqual(w.out.sent.map((m) => m.t), ["shown"]);
  w.out.sent.length = 0;
  await w.run(60000);
  const nudges = w.out.sent.filter((m) => m.t === "nudge");
  assert.ok(nudges.length >= 5 && nudges.length <= 7, "every 10 s: " + nudges.length);
  assert.ok(nudges.every((m) => m.shown === 1), JSON.stringify(nudges));
  assert.ok(nudges.every((m) => m.holdS > 500 && m.holdS <= 600), JSON.stringify(nudges));
  w.out.sent.length = 0;
  w.call("onHide");
  assert.deepEqual(w.out.sent.filter((m) => m.t === "hidden"), [{ t: "hidden", holdS: 600 }]);
  assert.ok(w.out.logs.some((l) => /keepawake: app hidden; asking the phone to hold Muse 600 s/.test(l)));
  w.out.sent.length = 0;
  await w.run(11 * 60000);
  const hn = w.out.sent.filter((m) => m.t === "nudge");
  assert.ok(hn.length >= 9 && hn.length <= 10, "a nudge a minute for 10 min after hide: " + hn.length);
  assert.ok(hn.every((m) => m.hidden === 1 && !m.shown));
  w.out.sent.length = 0;
  await w.run(5 * 60000);
  assert.equal(w.out.sent.length, 0, "nothing after the 10 min");
  assert.deepEqual(w.out.errors, []);
  assert.equal(w.out.invalidClears, 0);
});

test("life page 9.1.25: shown with no phone script yet starts the phone link (ping first), version strings are 9.1.25", async () => {
  const w = world({ phone: true, storage: { "muse.volumeForm": 4 } });
  w.call("onInit"); w.call("onShow");
  await w.run(4500);
  assert.equal(w.out.sent[0] && w.out.sent[0].t, "ping");
  await w.run(6000);                                    // no answer: the script is started, then hello
  assert.equal(w.out.started, 1);
  const hello = w.out.sent.find((m) => m.t === "hello");
  assert.ok(hello, JSON.stringify(w.out.sent.map((m) => m.t)));
  assert.equal(hello.v, "9.1.25");
  assert.equal(vm.runInContext("PHONE_VER", w.ctx), "phone-9.1.25");
  assert.deepEqual(w.out.errors, []);
});

// 9.1.25 review (a private note 1-1, 5-1): a screen that is only on does not keep Muse awake
const shownNudges = (w) => w.out.sent.filter((m) => m.t === "nudge" && m.shown === 1);
function phoneShownWorld(storage) {
  const w = world({ phone: true, storage: Object.assign({ "muse.volumeForm": 4 }, storage) });
  vm.runInContext("PH.started = true; PH.heardAt = Date.now()", w.ctx);
  w.call("onInit"); w.call("onShow");
  return w;
}
test("life page 9.1.25 review: shown:1 holds only 10 min after the last use; then nothing; a touch brings it back with holdS 600", async () => {
  const w = phoneShownWorld({});
  await w.run(5000);
  vm.runInContext("SERVER = require('@system.server')", w.ctx);
  await w.run(9 * 60000);
  const a = shownNudges(w);
  assert.ok(a.length >= 50, "shown nudges in the first 9 min: " + a.length);
  for (let i = 1; i < a.length; i++) assert.ok(a[i].holdS <= a[i - 1].holdS, "holdS counts down");
  w.out.sent.length = 0;
  await w.run(2 * 60000);                               // 11 min after the show, no touch
  w.out.sent.length = 0;
  await w.run(5 * 60000);
  assert.equal(w.out.sent.filter((m) => m.t === "nudge").length, 0, "no nudge at all: " + JSON.stringify(w.out.sent));
  vm.runInContext("wakeStandby()", w.ctx);              // a touch
  await w.run(20000);
  const b = shownNudges(w);
  assert.ok(b.length >= 1 && b[0].holdS >= 580 && b[0].holdS <= 600, JSON.stringify(b));
  w.out.sent.length = 0;
  vm.runInContext("phoneShown()", w.ctx);
  assert.ok(w.out.sent[0].t === "shown" && w.out.sent[0].holdS > 0, JSON.stringify(w.out.sent));
  assert.deepEqual(w.out.errors, []);
});
test("life page 9.1.25 review: with 'がめん ずっと' ON, the in-app standby drawing sends no shown:1", async () => {
  const w = phoneShownWorld({ "muse.keepOn": true });
  await w.run(5000);
  vm.runInContext("SERVER = require('@system.server')", w.ctx);
  await w.run(5 * 60000);
  assert.equal(w.S().standby, true, "in the standby drawing after 3 min");
  w.out.sent.length = 0;
  await w.run(60 * 60000);
  assert.equal(shownNudges(w).length, 0, "an hour of standby holds nothing");
  assert.deepEqual(w.out.errors, []);
});
test("life page 9.1.25 review: 'muse.keepMuseMin' 0 (chosen in the app) keeps shown:1 all the while, standby too; 2 stops after 2 min", async () => {
  const w = phoneShownWorld({ "muse.keepOn": true, "muse.keepMuseMin": 0 });
  await w.run(5000);
  vm.runInContext("SERVER = require('@system.server')", w.ctx);
  await w.run(30 * 60000);
  w.out.sent.length = 0;
  await w.run(60000);
  const a = shownNudges(w);
  assert.ok(a.length >= 5 && a.every((m) => m.holdS === 600), JSON.stringify(a));
  assert.ok(w.out.logs.some((l) => /Muse おきる ずっと/.test(l)));
  const w2 = phoneShownWorld({ "muse.keepMuseMin": 2 });
  await w2.run(5000);
  vm.runInContext("SERVER = require('@system.server')", w2.ctx);
  await w2.run(3 * 60000);
  w2.out.sent.length = 0;
  await w2.run(5 * 60000);
  assert.equal(shownNudges(w2).length, 0);
  const w3 = phoneShownWorld({ "muse.keepMuseMin": 99 });
  assert.ok(w3.out.logs.some((l) => /Muse おきる 10 ふん/.test(l)), "a bad stored value is ignored");
  assert.deepEqual(w.out.errors.concat(w2.out.errors, w3.out.errors), []);
});

// 9.1.25 review 2: the hold after hide is at most the chosen minutes; a change of minutes works at once
test("life 9.1.25 review 2: createKeepMuse - set/next keep only 2, 10, 0 and store them; hideS is the chosen minutes, at most maxS", () => {
  const P = pure(), st = memStore();
  const k = P.createKeepMuse({ storage: st });
  assert.equal(k.min(), 10);
  assert.equal(k.hideS(600), 600);
  assert.equal(k.set(2), 2); assert.equal(st.m.get("muse.keepMuseMin"), 2);
  assert.equal(k.hideS(600), 120);
  assert.equal(k.holdS(0, false, 600), 120);
  assert.equal(k.set(99), 2, "a value that is not a choice is ignored"); assert.equal(st.m.get("muse.keepMuseMin"), 2);
  assert.equal(k.set(0), 0); assert.equal(k.hideS(600), 600, "ずっと: the longest after hide");
  assert.equal(k.next(), 2); assert.equal(k.next(), 10); assert.equal(k.next(), 0);
  assert.equal(k.label(), "Muse おきる ずっと");
  assert.equal(P.createKeepMuse({ storage: memStore({ "muse.keepMuseMin": 2 }) }).hideS(600), 120);
});
test("life page 9.1.25 review 2: 'Muse おきる 2 ふん' holds 2 min after hide (hidden holdS 120, hidden nudges for 2 min only)", async () => {
  const w = phoneShownWorld({ "muse.keepMuseMin": 2 });
  await w.run(5000);
  vm.runInContext("SERVER = require('@system.server')", w.ctx);
  await w.run(1);
  w.out.sent.length = 0;
  w.call("onHide");
  assert.deepEqual(w.out.sent.filter((m) => m.t === "hidden"), [{ t: "hidden", holdS: 120 }]);
  assert.ok(w.out.logs.some((l) => /asking the phone to hold Muse 120 s/.test(l)));
  w.out.sent.length = 0;
  await w.run(10 * 60000);
  const hn = w.out.sent.filter((m) => m.t === "nudge");
  assert.ok(hn.length >= 1 && hn.length <= 2, "a nudge a minute for 2 min: " + hn.length);
  assert.deepEqual(w.out.errors, []);
});
test("life page 9.1.25 review 2: KEEPMUSE.set() works at once (no restart): shown holdS follows the new minutes", async () => {
  const w = phoneShownWorld({});
  await w.run(5000);
  vm.runInContext("SERVER = require('@system.server')", w.ctx);
  await w.run(30000);
  assert.ok(shownNudges(w).every((m) => m.holdS > 500), JSON.stringify(shownNudges(w)));
  vm.runInContext("KEEPMUSE.set(2)", w.ctx);
  w.out.sent.length = 0;
  await w.run(30000);
  const a = shownNudges(w);
  assert.ok(a.length >= 2 && a.every((m) => m.holdS <= 120), JSON.stringify(a));
  assert.equal(w.st.m.get("muse.keepMuseMin"), 2);
  assert.deepEqual(w.out.errors, []);
});

// 9.1.25 review 2: the default seed hid a failure in about 1 run in 10 ("it moved: 1", seeds 3, 15, 27, 38,
// 47, 50 of 1-60, also before 9.1.25). Looked into: in those runs pickActivity never picked 'wander' in 4 min
// (8-17 picks at 24/118 each, a doze takes 50-113 s), and approach and busy walk home from home, so the
// place never changes. The app is as designed; whether Muse should be made to walk more often (a walk at
// least every N activities) is left open (postponed). Here: many seeds; each run
// with a walk moves; most runs walk.
test("life page 9.1.25 review 2: 4 minutes of life with seeds 1-20: no errors; a run that wanders moves; most runs wander", async () => {
  let walked = 0;
  const still = [];
  for (let seed = 1; seed <= 20; seed++) {
    const w = world({ seed });
    w.call("onInit"); w.call("onShow");
    const walkT = new Set(), acts = new Set();
    for (let i = 0; i < 240 * 4; i++) { await w.run(250); walkT.add(w.vm.walkT); acts.add(w.S().lastAct); }
    assert.deepEqual(w.out.errors, [], "seed " + seed);
    assert.equal(w.out.invalidClears, 0, "seed " + seed);
    if (acts.has("wander")) { assert.ok(walkT.size > 2, "seed " + seed + " wandered but did not move: " + walkT.size); walked++; }
    else { assert.equal(walkT.size, 1, "seed " + seed + ": no wander, no move"); still.push(seed); }
  }
  assert.ok(walked >= 14, "runs that wandered: " + walked + " of 20 (no wander: " + still.join(",") + ")");
});
