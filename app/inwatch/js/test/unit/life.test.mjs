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
  // opts.autoPlay(src) -> ms (onplay after 15 ms, onended ms later), 'error' (onerror) or 0 (nothing): 2026-12-17 lab tests
  const player = () => ({
    tok: 0, stop() { this.tok++; }, release() { this.tok++; }, src: "", onended: null, onplay: null, onerror: null,
    play() {
      out.plays.push(this.src);
      const me = this, tok = ++this.tok, r = opts.autoPlay ? opts.autoPlay(this.src) : 0;
      if (r === "error") setT(() => { if (me.tok === tok && me.onerror) me.onerror({ code: 1002, message: "audio type not support error" }); }, 20);
      else if (r > 0) { setT(() => { if (me.tok === tok && me.onplay) me.onplay(); }, 15); setT(() => { if (me.tok === tok && me.onended) me.onended(); }, 15 + r); }
    },
  });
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
    fetch: { fetch: (o) => (opts.fetch ? opts.fetch(o) : Promise.reject({ code: 1 })) },
    file: { read: () => Promise.reject({ code: 301 }), write: () => Promise.resolve(),
      // like the emulator (2026-12-17): copy and mkdir answer with a promise
      copy: (o) => { (out.copies = out.copies || []).push(o.dstUri); return new Promise((ok) => setT(ok, 5)); }, mkdir: () => new Promise((ok) => setT(ok, 5)),
      access: (o) => ((out.copies || []).includes(o.uri) ? Promise.resolve() : Promise.reject({ code: 301 })) },
    storage: st,
  };
  let src = LIFE.replace(/^import (\w+) from '[^']+'\n/gm, "").replace("export default {", "globalThis.PAGE = {")
    .replace("const VOICE_MS = {} // filled by gen_ux", "const VOICE_MS = " + JSON.stringify(VOICE));
  if (opts.phone) src = src.replace("const PHONE = false // filled by gen_ux", "const PHONE = true");
  if (opts.inwatch) src = src.replace("const INWATCH = false // filled by gen_ux", "const INWATCH = true");   // LOGSHIP and the Mac's test bench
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

test("life page 9.1.25: shown with no phone script yet starts the phone link (ping first), version strings are 9.1.46", async () => {
  const w = world({ phone: true, storage: { "muse.volumeForm": 4 } });
  w.call("onInit"); w.call("onShow");
  await w.run(4500);
  assert.equal(w.out.sent[0] && w.out.sent[0].t, "ping");
  await w.run(6000);                                    // no answer: the script is started, then hello
  assert.equal(w.out.started, 1);
  const hello = w.out.sent.find((m) => m.t === "hello");
  assert.ok(hello, JSON.stringify(w.out.sent.map((m) => m.t)));
  assert.equal(hello.v, "9.1.46");
  assert.equal(vm.runInContext("PHONE_VER", w.ctx), "phone-9.1.46");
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

// 9.1.26: sound chosen as 0 -> text only; a held question -> Muse dozes
test("life 9.1.26: quiet only when 0 is chosen in the app; every vend to the phone goes through withQuiet", () => {
  const vend = (LIFE.match(/t: 'vend'/g) || []).length;
  const wrapped = (LIFE.match(/withQuiet\(\{ t: 'vend'/g) || []).length;
  assert.ok(vend >= 4 && wrapped === vend, vend + " vend sends, " + wrapped + " with withQuiet");
  for (const [storage, want] of [[{}, false], [{ "muse.appStep": 0 }, true], [{ "muse.appStep": 5 }, false]]) {
    const w = world({ storage });
    assert.equal(vm.runInContext("quietNow()", w.ctx), want, JSON.stringify(storage));
    assert.equal(vm.runInContext("withQuiet({ t: 'vend' }).quiet", w.ctx), want ? true : undefined);
  }
});

test("life page 9.1.26: while the question is held (Muse asleep) the sheep dozes with Z's under the hint, then thinks again and talks", async () => {
  const w = world({ phone: true, storage: { "muse.volumeForm": 4 } });
  vm.runInContext("PH.started = true; PH.heardAt = Date.now()", w.ctx);
  w.call("onInit"); w.call("onShow");
  await w.run(3000);
  vm.runInContext(`S.brain = () => new Promise((res) => {
    setTimeout(() => { S.wakeText = 'Muse がねてるの。iPhone の Muse アプリで ひとこと話しかけて おこしてね' }, 1000)
    setTimeout(() => { S.wakeText = '' }, 12000)
    setTimeout(() => res({ text: 'おはよう' }), 14000)
  }); think(null)`, w.ctx);
  await w.run(500);
  assert.equal(w.S().mode, "think"); assert.equal(w.vm.pose, "close");
  const zs = new Set();
  for (let i = 0; i < 40; i++) { await w.run(250); if (i > 4) zs.add(w.vm.zz); }
  assert.equal(w.vm.pose, "sit"); assert.equal(w.vm.eyes, "closed");
  assert.match(w.vm.say, /ねてる/);
  assert.ok(zs.size >= 2, "Z's come and go: " + [...zs]);
  await w.run(2000);                                    // Muse woke: thinking again
  assert.equal(w.S().mode, "think"); assert.equal(w.vm.pose, "close"); assert.equal(w.vm.zz, 0);
  assert.match(w.vm.say, /うーん/);
  await w.run(2500);
  assert.equal(w.S().mode, "talk");
  assert.ok(w.out.logs.some((l) => /^talk: 4 chars/.test(l)), "the answer is said");   // vm.say may hold the diag line in this fake world
  assert.ok(w.out.logs.some((l) => /question is held: dozing/.test(l)));
  assert.deepEqual(w.out.errors, []);
});

// ---------------------------------------------------------------- 2026-12-17 playback-format lab and the call switch
// (private_notes)
// the Mac's log server: POST /log is taken, GET /autotest answers `cfg()`
const macBench = (cfg) => (o) => {
  if (/\/log$/.test(o.url)) return Promise.resolve({ code: 200 });
  if (/\/autotest$/.test(o.url)) return Promise.resolve({ code: 200, data: JSON.stringify(typeof cfg === "function" ? cfg() : cfg) });
  return Promise.reject({ code: 1 });
};
// lab clips play for their length; live:// gives an error, as the emulator's player does for an unknown scheme
const labPlayer = (src) => (/^live:/.test(src) ? "error" : /seq_\d\.wav|mseq_\d\.mp3/.test(src) ? 1000 : /\/assets\/lab\//.test(src) ? 1000 : 0);
const labLines = (w) => w.out.logs.filter((l) => /^LAB /.test(l));

test("lab 2026-12-17: off by default - no lab lines and no lab clips, also with the Mac's test bench on without \"lab\"", async () => {
  const w = world({ storage: { "muse.volumeForm": 4 }, autoPlay: labPlayer });
  w.call("onInit"); w.call("onShow");
  await w.run(120000);
  assert.deepEqual(labLines(w), []);
  assert.ok(!w.out.plays.some((s) => /\/assets\/lab\/|^live:/.test(s)), w.out.plays.join(","));
  assert.equal(vm.runInContext("LAB.running", w.ctx), false);
  const w2 = world({ inwatch: true, storage: { "muse.volumeForm": 4 }, autoPlay: labPlayer, fetch: macBench({ on: true, ask: false }) });
  w2.call("onInit"); w2.call("onShow");
  await w2.run(120000);
  assert.ok(w2.out.logs.some((l) => /^autotest: on/.test(l)), "the bench was polled");
  assert.deepEqual(labLines(w2), []);
  assert.ok(!w2.out.plays.some((s) => /\/assets\/lab\//.test(s)));
  assert.deepEqual(w.out.errors.concat(w2.out.errors), []);
});

test("lab 2026-12-17: on only via the autotest JSON {on, lab:'play'}: every clip once on a fresh player, gaps per switch, live://, one 'LAB DONE'", async () => {
  let cfg = { on: true, lab: "play" };
  const w = world({ inwatch: true, storage: { "muse.volumeForm": 4 }, autoPlay: labPlayer, fetch: macBench(() => cfg) });
  w.call("onInit"); w.call("onShow");
  await w.run(3000);
  assert.ok(w.out.logs.some((l) => /^LAB start \(autotest\)/.test(l)), labLines(w).join("\n"));
  const p0 = w.out.plays.length;
  let secs = 0;
  while (!labLines(w).some((l) => /^LAB (DONE|FAIL)/.test(l)) && secs < 300) { await w.run(1000); secs++; }
  const during = w.out.plays.slice(p0);
  await w.run(5000);
  const L = labLines(w);
  const done = L.filter((l) => /^LAB DONE/.test(l));
  assert.equal(done.length, 1, L.join("\n"));
  assert.ok(!L.some((l) => /^LAB FAIL/.test(l)), L.join("\n"));
  for (const f of ["tone_w8k16.wav", "tone_w8k8.wav", "tone_w8kmu.wav", "tone_w16k16.wav", "tone_w24k16.wav", "tone_w8kima.wav", "tone_aac.m4a", "tone_aac.aac", "tone_mp3.mp3"]) {
    assert.ok(L.some((l) => l.includes("/assets/lab/" + f + ": onended, onplay 15 ms after play(), played 1000 ms of")), f + "\n" + L.join("\n"));
  }
  assert.equal(L.filter((l) => /^LAB seq1 wav switch/.test(l)).length, 9, "one line per switch (one player, the vqPump way)");
  assert.equal(L.filter((l) => /^LAB seq2 wav switch/.test(l)).length, 9, "one line per switch (two players)");
  assert.ok(L.some((l) => /^LAB seq1 mp3: 10 of 10 pieces started/.test(l)));
  assert.ok(L.some((l) => /^LAB live live:\/\/\/assets\/lab\/seq_0\.wav: onerror .*audio type not support/.test(l)), L.join("\n"));
  assert.ok(L.some((l) => /^LAB copies: mkdir ok, 20 copies to internal:\/\/files\/lab$/.test(l)), L.filter((l) => /copies/.test(l)).join("\n"));
  assert.ok(L.some((l) => /^LAB file check: a missing file reads false, a lab asset reads /.test(l)), L.filter((l) => /check/.test(l)).join("\n"));
  assert.ok(L.some((l) => /^LAB live after \/data\/files\/com\.xfaith\.woodenfish\/live1: none gone \(of 3\)/.test(l)), L.filter((l) => /after/.test(l)).join("\n"));
  assert.ok(L.some((l) => /^LAB live: no root started/.test(l)));
  assert.ok(w.out.logs.some((l) => /^phone: piece 9 play\(\) \d+ ms after the last ended by onended/.test(l)), "the real reply path played the WAV pieces");
  assert.match(done[0], /one player WAV median \d+/);
  // Muse's own clips were silent while it ran; no question was asked
  assert.ok(!during.some((s) => /\/assets\/voice\//.test(s)), during.filter((s) => /voice/.test(s)).join(","));
  assert.ok(secs > 30 && secs < 200, "the lab took " + secs + " s");
  assert.ok(!w.out.logs.some((l) => /^autotest: run/.test(l)));
  assert.equal(vm.runInContext("LAB.running", w.ctx), false);
  // later polls with the same JSON do not run it again; a new "labRun" does
  await w.run(60000);
  assert.equal(labLines(w).filter((l) => /^LAB start/.test(l)).length, 1);
  cfg = { on: true, lab: "play", labRun: 2 };
  await w.run(25000);
  assert.equal(labLines(w).filter((l) => /^LAB start/.test(l)).length, 2);
  for (let i = 0; i < 300 && labLines(w).filter((l) => /^LAB DONE/.test(l)).length < 2; i++) await w.run(1000);
  cfg = { on: true, lab: "live", labRun: 3 };          // only the live:// part
  for (let i = 0; i < 200 && !labLines(w).some((l) => /^LAB DONE \(live only\)/.test(l)); i++) await w.run(1000);
  assert.ok(labLines(w).some((l) => /^LAB DONE \(live only\)/.test(l)));
  assert.deepEqual(w.out.errors, []);
  // the storage key: one run, and the key is gone
  const w2 = world({ storage: { "muse.volumeForm": 4, "muse.lab": "play" }, autoPlay: labPlayer });
  w2.call("onInit"); w2.call("onShow");
  await w2.run(5000);
  assert.ok(w2.out.logs.some((l) => /^LAB start \(storage\)/.test(l)));
  assert.equal(w2.st.m.has("muse.lab"), false, "the key is deleted");
  await w2.run(240000);
  assert.equal(labLines(w2).filter((l) => /^LAB DONE/.test(l)).length, 1);
  assert.deepEqual(w2.out.errors, []);
});

test("lab 2026-12-17: the call switch {\"call\": true} adds call:true to the vends to the phone (logged once); off by default and with the bench off", async () => {
  let cfg = { on: true, call: true, ask: false };
  const w = world({ phone: true, inwatch: true, storage: { "muse.volumeForm": 4 }, fetch: macBench(() => cfg) });
  w.call("onInit"); w.call("onShow");
  await w.run(3000);
  assert.ok(w.out.logs.some((l) => /^lab: call switch on/.test(l)), w.out.logs.filter((l) => /lab|autotest/.test(l)).join("\n"));
  vm.runInContext("SERVER = require('@system.server')", w.ctx);
  w.out.sent.length = 0;
  vm.runInContext("sendParts('q1', new Uint8Array(7000)); sendParts('q2', new Uint8Array(100))", w.ctx);
  await w.run(3000);
  const vends = w.out.sent.filter((m) => m.t === "vend");
  assert.equal(vends.length, 2, JSON.stringify(w.out.sent.map((m) => m.t)));
  assert.ok(vends.every((m) => m.call === true), JSON.stringify(vends));
  assert.equal(w.out.logs.filter((l) => /carries call:true/.test(l)).length, 1, "logged once");
  assert.equal(vm.runInContext("withQuiet({ t: 'vend', id: 'x' }).call", w.ctx), true);
  assert.equal(vm.runInContext("vqNew('q9').call", w.ctx), true, "the reply queue knows it is a call");
  cfg = { on: false };
  await w.run(21000);
  assert.ok(w.out.logs.some((l) => /^lab: call switch off/.test(l)));
  assert.equal(vm.runInContext("withQuiet({ t: 'vend' }).call", w.ctx), undefined);
  const w2 = world({ phone: true, storage: { "muse.volumeForm": 4 } });
  assert.equal(vm.runInContext("withQuiet({ t: 'vend' }).call", w2.ctx), undefined, "off by default");
  assert.deepEqual(w.out.errors.concat(w2.out.errors), []);
});

test("life 9.1.46: a stress round from the phone waits like an answer and plays its pieces; busy, it is skipped", async () => {
  const w = world({ phone: true, storage: { "muse.volumeForm": 4 } });
  w.call("onInit"); w.call("onShow");
  await w.run(2000);
  vm.runInContext("S.mode = 'idle'; onPhone(JSON.stringify({ t: 'stress', id: 'st1', k: 1, n: 20 }))", w.ctx);
  assert.equal(w.S().mode, "think");
  assert.ok(w.out.logs.some((l) => /^stress: round 1 of 20 \(st1\)/.test(l)));
  assert.ok(!w.out.plays.some((u) => /think/.test(u)), "no thinking voice: " + w.out.plays.join(","));
  vm.runInContext("onPhone(JSON.stringify({ t: 'stress', id: 'st2', k: 2, n: 20 }))", w.ctx);
  assert.ok(w.out.logs.some((l) => /^stress: round 2 skipped \(mode think\)/.test(l)));
  vm.runInContext("onPhone(JSON.stringify({ t: 'answer_text', id: 'st1', text: 'テスト 1/20' }))", w.ctx);
  await w.run(100);
  assert.equal(w.S().mode, "talk");
  vm.runInContext("onPhone(JSON.stringify({ t: 'audio_part', id: 'st1', k: 0, uri: 'internal://files/muse_reply_p0.mp3', bytes: 30000, ms: 1800, last: true }))", w.ctx);
  await w.run(100);
  assert.ok(w.out.plays.includes("internal://files/muse_reply_p0.mp3"), w.out.plays.join(","));
  await w.run(3000);
  assert.ok(w.out.logs.some((l) => /voice done \(1 pieces played\)/.test(l)));
  assert.deepEqual(w.out.errors, []);
});

test("lab 2026-12-17: 8 kHz 16-bit WAV audio_part pieces play through the vq path; a WAV piece with no ms waits its own length", async () => {
  const w = world({ phone: true, storage: { "muse.volumeForm": 4 } });
  w.call("onInit"); w.call("onShow");
  await w.run(2000);
  vm.runInContext(`vqNew('q1'); talk({ text: 'つうわの おへんじ', vq: S.vq });
    onPhone(JSON.stringify({ t: 'audio_part', id: 'q1', k: 0, uri: 'internal://files/muse_reply_p0.wav', bytes: 16044, rate: 8000 }))`, w.ctx);
  await w.run(100);
  assert.ok(w.out.plays.includes("internal://files/muse_reply_p0.wav"), w.out.plays.join(","));
  vm.runInContext("S.player.onplay()", w.ctx);
  vm.runInContext("onPhone(JSON.stringify({ t: 'audio_part', id: 'q1', k: 1, uri: 'internal://files/muse_reply_p1.wav', bytes: 80044, last: true }))", w.ctx);
  await w.run(500);
  vm.runInContext("S.player.onended()", w.ctx);
  await w.run(50);
  assert.ok(w.out.plays.includes("internal://files/muse_reply_p1.wav"));
  assert.ok(w.out.logs.some((l) => /piece 1 play\(\) \d+ ms after the last ended by onended/.test(l)));
  assert.equal(vm.runInContext("pieceMs({ uri: 'x.wav', bytes: 80044 })", w.ctx), 5000, "5 s of 8 kHz 16-bit");
  assert.equal(vm.runInContext("pieceMs({ uri: 'x.mp3', bytes: 80044 })", w.ctx), 3000);
  await w.run(4500);                                    // no onended for piece 1: its 5 s, not 3 s, are waited
  assert.ok(!w.out.logs.some((l) => /voice done/.test(l)), "not cut at 3.6 s");
  await w.run(1500);
  assert.ok(w.out.logs.some((l) => /voice done \(2 pieces played\)/.test(l)));
  assert.deepEqual(w.out.errors, []);
});

test("lab 2026-12-17: a call reply whose WAV voice comes before any text still plays (the first piece stands in for the text)", async () => {
  const w = world({ phone: true, storage: { "muse.volumeForm": 4 } });
  w.call("onInit"); w.call("onShow");
  await w.run(2000);
  vm.runInContext("CALLF.on = true; phoneAnswer('q2', Date.now()).then((a) => talk(a))", w.ctx);
  await w.run(200);
  vm.runInContext("onPhone(JSON.stringify({ t: 'audio_part', id: 'q2', k: 0, uri: 'internal://files/muse_reply_p0.wav', bytes: 16044, last: true }))", w.ctx);
  await w.run(200);
  assert.ok(w.out.logs.some((l) => /call reply: the voice came before the text/.test(l)));
  assert.equal(w.S().mode, "talk");
  assert.ok(w.out.plays.includes("internal://files/muse_reply_p0.wav"), w.out.plays.join(","));
  vm.runInContext("onPhone(JSON.stringify({ t: 'answer_text', id: 'q2', text: 'こんにちは' }))", w.ctx);
  assert.ok(w.out.logs.some((l) => /call reply text after its voice \(5 chars\)/.test(l)));
  assert.equal(w.vm.say, "こんにちは", "the late words replace the stand-in");
  await w.run(4000);
  assert.deepEqual(w.out.errors, []);
  // not a call: the voice still waits for the text, as before
  const w2 = world({ phone: true, storage: { "muse.volumeForm": 4 } });
  w2.call("onInit"); w2.call("onShow");
  await w2.run(2000);
  vm.runInContext("phoneAnswer('q3', Date.now()).then((a) => talk(a))", w2.ctx);
  await w2.run(200);
  vm.runInContext("onPhone(JSON.stringify({ t: 'audio_part', id: 'q3', k: 0, uri: 'internal://files/muse_reply_p0.wav', bytes: 16044, last: true }))", w2.ctx);
  await w2.run(500);
  assert.notEqual(w2.S().mode, "talk");
  assert.ok(!w2.out.plays.includes("internal://files/muse_reply_p0.wav"));
  assert.deepEqual(w.out.errors.concat(w2.out.errors), []);
});

// ---- 9.1.28: the end of speech, and the function button held down to talk
function pcmOf(fromMs, toMs, level) {   // 8 kHz 16-bit: a 300 Hz tone at `level` (0..32767) with a little hiss
  const n = Math.round((toMs - fromMs) * 8), b = new Uint8Array(n * 2);
  for (let i = 0; i < n; i++) {
    const k = Math.round(fromMs * 8) + i;
    let v = Math.round(level * Math.sin(2 * Math.PI * 300 * k / 8000) + 40 * Math.sin(k * 1.7) * Math.sin(k * 0.31));
    v &= 0xffff; b[2 * i] = v & 0xff; b[2 * i + 1] = v >> 8;
  }
  return b;
}
test("life 9.1.28: vadFeed ends after speech and 1.2 s of quiet; hiss alone ends it after 4 s as no words (9.1.46)", () => {
  const w = world({});
  const feed = (v, ms0, ms1, lvl) => vm.runInContext("vadFeed", w.ctx)(v, pcmOf(ms0, ms1, lvl));
  const v = vm.runInContext("vadNew()", w.ctx);
  assert.equal(feed(v, 0, 700, 0), false);
  assert.equal(feed(v, 700, 1400, 2500), false, "speech");
  assert.equal(v.heard, true);
  assert.equal(feed(v, 1400, 2100, 0), false, "0.7 s of quiet is not the end");
  assert.equal(feed(v, 2100, 2800, 0), true, "1.4 s of quiet is");
  // 9.1.46: hiss alone ends it after 3 s as "no words" (none); held down (noneOk false) it never does
  const q = vm.runInContext("vadNew()", w.ctx);
  let end = -1;
  for (let t = 0; t < 10000 && end < 0; t += 700) if (feed(q, t, t + 700, 0)) end = t + 700;
  assert.equal(q.heard, false);
  assert.equal(q.none, true);
  assert.ok(end >= 4000 && end <= 4500, "ended at " + end);
  const h = vm.runInContext("vadNew()", w.ctx);
  for (let t = 0; t < 10000; t += 700) assert.equal(vm.runInContext("vadFeed", w.ctx)(h, pcmOf(t, t + 700, 0), false), false);
  assert.equal(h.none, false);
  // words that start late (2.5 s) are still heard
  const l = vm.runInContext("vadNew()", w.ctx);
  assert.equal(feed(l, 0, 2500, 0), false);
  assert.equal(feed(l, 2500, 3200, 2500), false);
  assert.equal(l.heard, true); assert.equal(l.none, false);
  // 9.1.46: short loud bits (40 ms, never 3 blocks in a row) are not "no words"
  const c = vm.runInContext("vadNew()", w.ctx);
  let cEnd = false;
  for (let t = 0; t < 6000; t += 100) { const b = t >= 1000 && t % 500 === 0; if (feed(c, t, t + (b ? 40 : 100), b ? 3000 : 0)) cEnd = true; if (b && feed(c, t + 40, t + 100, 0)) cEnd = true; }
  assert.equal(c.none, false); assert.equal(cEnd, false); assert.ok(c.loud >= 3);
  // 9.1.46: quiet words (about -45 dBFS) are heard in a quiet room
  const s45 = vm.runInContext("vadNew()", w.ctx);
  feed(s45, 0, 700, 0); feed(s45, 700, 1400, 200);
  assert.equal(s45.heard, true);
});
test("life page 9.1.46: nobody speaks: the question ends after about 4 s, nothing is asked, the words say so (no voice)", async () => {
  const w = streamWorld(0);
  await w.run(3000);
  w.call("onKey", { type: "keydown", key: "Fn", stopPropagation() {} });
  await w.run(100);
  w.call("onKey", { type: "keyup", key: "Fn" });
  const plays = w.out.plays.length;
  await w.run(7000);
  const logs = w.out.logs.join("\n");
  assert.match(logs, /listen: no words in the first 4000 ms .*0 loud blocks, loudest per 0.5 s [-\d ]+\): the question ends and is not sent/);
  assert.match(logs, /listen: nothing said; not asked/);
  const stop = /step: recording 1 stops after (\d+) ms/.exec(logs);
  assert.ok(stop && +stop[1] < 6000, "stopped early: " + (stop && stop[1]));
  const ends = w.out.sent.filter((m) => m.t === "vend");
  assert.equal(ends.length, 1); assert.equal(ends[0].none, true);
  assert.equal(w.S().mode, "talk");
  assert.match(logs, /nothing said; not asked\n[^]*talk: 19 chars, clip -/);
  assert.equal(w.out.plays.length, plays, "no voice");
  assert.ok(!/think/.test(logs.split("nothing said")[1] || ""), "not thinking");
  assert.deepEqual(w.out.errors, []);
});
test("life page 9.1.46: held down and quiet, it keeps listening (the let-go ends it)", async () => {
  const w = streamWorld(0);
  await w.run(3000);
  vm.runInContext("S.keyUpSeen = true", w.ctx);
  w.call("onKey", { type: "keydown", key: "Fn", stopPropagation() {} });
  await w.run(5000);
  assert.equal(w.S().mode, "listen");
  assert.ok(!/no words in the first/.test(w.out.logs.join("\n")));
  assert.deepEqual(w.out.errors, []);
});
function streamWorld(talkUntilMs) {
  const w = phoneShownWorld({});
  vm.runInContext("SERVER = require('@system.server')", w.ctx);
  w.ctx.file.read = (o) => {                       // the recording as it grows: speech, then quiet
    const t0 = vm.runInContext("S.recT0", w.ctx) || 0, have = Math.max(0, (vm.runInContext("Date.now()", w.ctx) - t0) * 16);
    const from = o.position || 0, to = Math.min(have, from + (o.length || 16000)) & ~1;
    if (to <= from) return Promise.resolve(new ArrayBuffer(0));
    const ms0 = from / 16, ms1 = to / 16, out = new Uint8Array(to - from);
    const a = pcmOf(ms0, Math.min(ms1, Math.max(ms0, talkUntilMs)), 3000), b = pcmOf(Math.max(ms0, Math.min(ms1, talkUntilMs)), ms1, 0);
    out.set(a, 0); out.set(b.subarray(0, out.length - a.length), a.length);
    return Promise.resolve(out.buffer);
  };
  return w;
}
test("life page 9.1.46: the streamed question is taken late (the phone script restarting): its answer is used, nothing is sent again, no sorry", async () => {
  const w = streamWorld(1500);
  await w.run(3000);
  w.call("onKey", { type: "keydown", key: "Fn", stopPropagation() {} });
  w.call("onKey", { type: "keyup", key: "Fn", stopPropagation() {} });
  await w.run(4500);
  const vend = w.out.sent.find((m) => m.t === "vend");
  assert.ok(vend, "the stream ended");
  await w.run(10500);                                   // no word from the phone for 10 s
  let logs = w.out.logs.join("\n");
  assert.match(logs, /streaming did not work \(no answer\); sending the whole recording/);
  const sentBefore = w.out.sent.length;
  vm.runInContext("onPhone(JSON.stringify({ t: 'status', ready: true, paired: true, v: PHONE_VER })); onPhone(JSON.stringify({ t: 'thinking', id: " + JSON.stringify(vend.id) + " }))", w.ctx);
  await w.run(3000);
  logs = w.out.logs.join("\n");
  assert.match(logs, /the streamed question was taken after all \([^)]*\); its answer is used/);
  assert.equal(w.out.sent.slice(sentBefore).filter((m) => m.t === "vstart" || m.t === "vpart" || (m.t === "vend" && m.id !== vend.id)).length, 0, "not sent again");
  vm.runInContext("onPhone(JSON.stringify({ t: 'answer_text', id: " + JSON.stringify(vend.id) + ", text: 'こんにちは' }))", w.ctx);
  await w.run(300);
  assert.equal(w.S().mode, "talk");
  assert.equal(w.vm.say, "こんにちは");
  assert.ok(!/clip sorry/.test(w.out.logs.join("\n")), "no sorry");
  assert.deepEqual(w.out.errors, []);
});
test("life page 9.1.28: the function button listens at once (no greeting) and the end of speech ends the question in about 3 s", async () => {
  const w = streamWorld(1500);
  await w.run(3000);
  const plays = w.out.plays.length;
  w.call("onKey", { type: "keydown", key: "Fn", stopPropagation() {} });
  assert.equal(w.S().mode, "listen");
  await w.run(50);
  assert.equal(w.out.plays.length, plays, "no greeting voice");
  await w.run(4500);
  const logs = w.out.logs.join("\n");
  assert.match(logs, /input: key keydown Fn/);
  assert.match(logs, /listen: the end of speech: 1200 ms quiet after \d+ ms of speech/);
  const stop = /step: recording 1 stops after (\d+) ms/.exec(logs);
  assert.ok(stop && +stop[1] < 4000, "stopped by the end of speech, not after 10 s: " + (stop && stop[1]));
  assert.ok(w.out.sent.some((m) => m.t === "vend"), "the question went to the phone");
  assert.match(logs, /streamed .* speech \d+ ms/);
  assert.deepEqual(w.out.errors, []);
});
test("life page 9.1.28: held down, the let-go ends the question; the end of speech waits while it is held", async () => {
  const w = streamWorld(800);
  await w.run(3000);
  vm.runInContext("S.keyUpSeen = true", w.ctx);     // this watch has sent a keyup before
  w.call("onKey", { type: "keydown", key: "Fn", stopPropagation() {} });
  await w.run(4000);
  assert.equal(w.S().mode, "listen", "held: still listening although the talk paused");
  w.call("onKey", { type: "keyup", key: "Fn" });
  await w.run(1500);
  const logs = w.out.logs.join("\n");
  assert.match(logs, /input: Fn let go after 40\d\d ms: the question ends/);
  assert.match(logs, /step: recording 1 stops after 3\d\d\d ms/);
  assert.deepEqual(w.out.errors, []);
});
test("life page 9.1.28: a short press, then the end of speech; a second press while listening ends it", async () => {
  const w = streamWorld(9000);
  await w.run(3000);
  w.call("onKey", { type: "keydown", key: "Fn", stopPropagation() {} });
  await w.run(100);
  w.call("onKey", { type: "keyup", key: "Fn" });
  await w.run(2000);
  assert.equal(w.S().mode, "listen", "still talking");
  w.call("onKey", { type: "keydown", key: "Fn", stopPropagation() {} });
  await w.run(1500);
  const logs = w.out.logs.join("\n");
  assert.match(logs, /input: Fn let go after 100 ms: the end of speech will end the question/);
  assert.match(logs, /input: Fn pressed while listening: the question ends/);
  assert.match(logs, /step: recording 1 stops after [12]\d\d\d ms/);
  assert.deepEqual(w.out.errors, []);
});
test("life page 9.1.30: after the words the reads come every 300 ms, and the quiet after them is not sent", async () => {
  const w = streamWorld(1500);
  const reads = [];
  const orig = w.ctx.file.read;
  w.ctx.file.read = (o) => { reads.push(vm.runInContext("Date.now()", w.ctx)); return orig(o); };
  await w.run(3000);
  w.call("onKey", { type: "keydown", key: "Fn", stopPropagation() {} });
  await w.run(6000);
  const logs = w.out.logs.join("\n");
  const gaps = reads.slice(1).map((t, i) => t - reads[i]);
  assert.ok(gaps.includes(300), "fast reads: " + gaps.join(","));
  const stop = /step: recording 1 stops after (\d+) ms/.exec(logs);
  assert.ok(stop && +stop[1] <= 3200, "stopped sooner: " + (stop && stop[1]));
  const m = /listen: (\d+) bytes of quiet after the words not sent/.exec(logs);
  assert.ok(m && +m[1] > 0, logs.slice(-600));
  const vend = w.out.sent.find((x) => x.t === "vend");
  assert.ok(vend && vend.bytes <= (1500 + 400 + 100) * 16, "kept about the words + 0.4 s: " + (vend && vend.bytes));
  assert.deepEqual(w.out.errors, []);
});
