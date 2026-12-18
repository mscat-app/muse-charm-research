
// ---------------------------------------------------------------------------------------------------
// Muse on the phone (route A, 2026-12-15). This file is appended to inwatch/js/dist/musedirect.iife.js
// (var MuseDirectLib) and shipped as assets/server.jsc: WearPro runs it on the iPhone when the watch
// app calls @system.server start(), the same way the store's translate app runs its phone side.
//
// The watch only records, shows and plays. This script owns the Muse pairing and does the heavy part:
// token refresh, the Noise WebSocket (websocketfactory, wss straight to Muse), the voice upload and the
// TTS download. The watch's JS heap (768 KB) is no longer the limit.
//
// Messages (all JSON strings):
//   watch -> phone  server.exec("server-msg", s)
//     {t:"hello", v, rand}          rand: base64 bytes from the watch's hardware TRNG (or "")
//     {t:"ident", id, rand}         the pairing, handed over once by the watch (tokens: never logged)
//     {t:"vstart", id, rate, bytes, parts}   {t:"vpart", id, i, b64}   {t:"vend", id, file?}
//     {t:"text", id, text}          a typed question (tests)
//     {t:"ping"}
//   phone -> watch  messageChannel.send({receiver, topic:"server-worker", message: s})
//     {t:"status", v, paired, node, rng, why}   {t:"ident_ok", node}   {t:"ident_bad", why}
//     {t:"ident_backup", id}        rotated tokens, kept by the watch as the backup (it never uses them)
//     {t:"vmissing", id, list}      {t:"thinking", id}
//     {t:"answer", id, heard, text, ms, audio}   {t:"audio", id, uri, bytes}   {t:"audio_fail", id, why}
//     {t:"error", id, why}          {t:"pong", ...}
//   9.1.24: watch -> phone {t:"nudge"} {t:"drop_held"}; phone -> watch {t:"awake", id} {t:"held_drop", id},
//     error gets asleep/held/holdS, status gets vm/held/frozen/frozenMaxS, audio_part gets pause/drop
//   9.1.25: watch -> phone {t:"shown", holdS} {t:"hidden", holdS} {t:"nudge", shown:1, holdS | hidden:1};
//     hello gets holdS; status gets ka/wake.
//   Call probe (2026-12-17, private_notes): a vend with call:true
//     asks the question in a realtime voice call (museDirect call(): /voice/realtime on a second, voice-only
//     Noise session) instead of a voice note. The watch gets the same messages as for a voice note:
//     {t:"thinking", id}, {t:"answer_text", id, heard:"", text}, {t:"answer", id, heard:"", text, ms, audio, pieces:true}
//     and {t:"audio_part", id, k, uri, bytes, ms, last, pause:0, drop:0} with uri internal://files/muse_call_p<k%6>.wav:
//     8 kHz 16-bit mono WAV pieces (the first ~1.5 s, then ~3 s; an empty last one {uri:"", bytes:0, ms:0, last:true}
//     when the voice ended on a piece). A call that is not live (refused, asleep, an error) falls back to the
//     normal voice-note turn with the same recording.
//     Keep awake (only around app use): while the watch app is shown and
//     was used in the last 10 min, and up to 10 min after it is hidden, museDirect sends the SDK's keepalive (an empty BodyChunk 15 s after
//     the last send) and checks a silent session; 20 s after that it closes the session. After the app is
//     hidden this is best effort: iOS freezes WearPro ~30 s after the last Bluetooth traffic.
//     Muse asleep: POST /vm/wake with the SDK's waits (the server refuses device tokens there today).
// ---------------------------------------------------------------------------------------------------
var MusePhone = (function () {
  var PKG = "com.xfaith.woodenfish";
  var VER = "phone-9.1.46";   // the watch restarts a phone script whose version is not its own
  var TOPIC = "server-worker";
  var LOG_URL = "http://YOUR-MAC-LAN-IP:8770/log";      // the Mac's watch_log_server.py; best effort, LAN only
  var IDENT_KEY = "museDirect.identity";
  var IDENT_URI = "internal://files/muse_phone_identity.json";
  var REPLY_URI = "internal://files/muse_reply.mp3";
  var WAKE_KEY = "museDirect.wakeHold", WAKE_URI = "internal://files/muse_wake_hold.json";   // 9.1.25: /vm/wake waits (no tokens)
  var L = MuseDirectLib, NC = L.NoiseCrypto, B = L.bytes;
  var T = (typeof globalThis !== "undefined" && globalThis.__MUSE_PHONE_TEST__) || null;

  function mod(n) {
    try { var m = require(n); return m && m.default ? m.default : m; } catch (e) { return null; }
  }
  var server = mod("@system.server"), mc = mod("@system.messageChannel"), fetchM = mod("@system.fetch"),
    file = mod("@system.file"), cipher = mod("@system.cipher"), filetrans = mod("@system.filetrans"),
    wsf = mod("@system.websocketfactory"), kv = mod("@system.storage");
  var T0 = Date.now();

  // ---- log: console plus the Mac (batched); never tokens
  var LQ = [], LB = false, LOFF = 0, LT = null, MACOK = 0;
  // 2026-12-18 (9.1.31): Muse's answers in the sheep's voice: Muse gives the text only, and the Mac's
  // watch_log_server.py makes it in Kyoko (voicekit, candidate B) - while the Mac answered the log
  // lately (at home). Away from the Mac, Muse's own voice as before.
  var SPEAK_URL = LOG_URL.replace(/\/log$/, "/speak"), MAC_FRESH_MS = 90000;
  function shipLogs() {
    LT = null;
    if (!LQ.length || LB || Date.now() < LOFF || !fetchM || T) return;
    var batch = LQ.splice(0, 40);
    LB = true;
    var back = function () { LB = false; LOFF = Date.now() + 30000; LQ = batch.concat(LQ).slice(-200); };
    try {
      fetchM.fetch({ url: LOG_URL, method: "POST", header: { "Content-Type": "text/plain; charset=utf-8" }, data: batch.join("\n"), timeout: 5000 })
        .then(function (r) { if (!r || r.code !== 200) back(); else { LB = false; MACOK = Date.now(); if (LQ.length) LT = setTimeout(shipLogs, 200); } }, back);
    } catch (e) { back(); }
  }
  function say(s) {
    var line = "phone: +" + Math.round((Date.now() - T0) / 1000) + "s " + String(s).slice(0, 900);
    try { console.log(line); } catch (e) {}
    if (T && T.log) T.log(line);
    LQ.push(line); if (LQ.length > 200) LQ.shift();
    if (!LT) LT = setTimeout(shipLogs, 300);
  }
  var why = function (e) { return String(L.safeError ? L.safeError(e) : ((e && e.message) || e)).slice(0, 200); };
  var then = function (x, ok, bad) { if (x && typeof x.then === "function") return x.then(ok, bad); try { return ok(x); } catch (e) { return bad(e); } };
  var promise = function (x) { return x && typeof x.then === "function" ? x : Promise.resolve(x); };

  // ---- to the watch
  function toWatch(o) {
    var s = JSON.stringify(o);
    try {
      return promise(mc.send({ receiver: PKG, topic: TOPIC, message: s })).then(function (r) { return r; }, function (e) { say("send " + o.t + " failed " + JSON.stringify(e)); });
    } catch (e) { say("send " + o.t + " threw " + why(e)); return Promise.resolve(); }
  }

  // ---- randomness. Noise keys need strong random bytes; this runtime has no crypto.getRandomValues.
  // Strong sources: the watch's hardware TRNG (sent with every hello/turn) and the phone's own key
  // generator (cipher.generatePairKey, keys made by iOS). Both go through SHA-256 into a pool; output is
  // SHA-256 in counter mode. Without a strong source museDirect is not created (it refuses weak RNG).
  var ENT = { pool: NC.sha256(L.sampleJitter(8, 20000)), strong: 0, ctr: 0, srcs: {} };
  function u32(n) { return new Uint8Array([n & 255, (n >>> 8) & 255, (n >>> 16) & 255, (n >>> 24) & 255]); }
  function addEntropy(bytes, label, strong) {
    if (!bytes || !bytes.length) return;
    ENT.pool = NC.sha256(ENT.pool, bytes, u32(Date.now() & 0xffffffff), L.sampleJitter(2, 3000));
    if (strong) { ENT.strong++; ENT.srcs[label] = (ENT.srcs[label] || 0) + 1; }
  }
  function poolBytes(n) {
    if (!ENT.strong) return null;
    var out = new Uint8Array(n), off = 0;
    while (off < n) {
      ENT.ctr++;
      var blk = NC.sha256(ENT.pool, u32(ENT.ctr), u32(Date.now() & 0xffffffff));
      out.set(blk.subarray(0, Math.min(32, n - off)), off); off += 32;
    }
    ENT.pool = NC.sha256(ENT.pool, u32(ENT.ctr), new Uint8Array([0x6e]));
    return out;
  }
  function anyBytes(x) {
    if (x == null) return null;
    if (typeof x === "string") return B.utf8Encode(x);
    if (x instanceof ArrayBuffer) return new Uint8Array(x);
    if (x.buffer instanceof ArrayBuffer) return new Uint8Array(x.buffer, x.byteOffset || 0, x.byteLength);
    try { return B.utf8Encode(JSON.stringify(x)); } catch (e) { return null; }
  }
  // The phone's own randomness (2026-12-15 on the device: generatePairKeySync threw "not a function").
  // RSA encryption pads with fresh random bytes from iOS, so two encryptions of the same text differ;
  // the public key below is a throwaway (its private half is not in this repository and nothing depends on it). Each way is tried in turn and
  // only counts when two results are 32+ bytes and different.
  var ENT_PUB = "MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQDcktTXUyeGOIVFzcW903R1ND4AKDwMWo0ELCMY3bRdU6bPj3q98RIK+kHclMeM58krHQRMMvp+10T4OH3kj0bvJTCpLfew8SaI/CS22nGJ4RhEl+vRckSwnKC4GRJSXi1SOwYdW57Yezn9kPfK7CZ4ThTwkVJ4PPB/aO89F3XCKwIDAQAB";
  function callForms(name, args) {
    // value / Promise / {success, fail} callback forms of one cipher call -> Promise of the result
    return new Promise(function (ok, bad) {
      var f = cipher && cipher[name];
      if (typeof f !== "function") { bad(new Error(name + " missing")); return; }
      var done = false;
      var o = {}; for (var k in args) o[k] = args[k];
      o.success = function (d) { if (!done) { done = true; ok(d); } };
      o.fail = function (d, c) { if (!done) { done = true; bad(new Error(name + " fail " + JSON.stringify(d) + " " + c)); } };
      try {
        var r = cipher[name](o);     // as a method: native functions here have no .call / .apply
        if (r && typeof r.then === "function") r.then(function (d) { if (!done) { done = true; ok(d); } }, function (e) { if (!done) { done = true; bad(e); } });
        else if (r !== undefined && !done) { done = true; ok(r); }
      } catch (e) { if (!done) { done = true; bad(e); } }
      setTimeout(function () { if (!done) { done = true; bad(new Error(name + " no answer")); } }, 4000);
    });
  }
  function resBytes(d) {
    if (d == null) return null;
    if (typeof d === "object" && !(d instanceof ArrayBuffer) && !(d.buffer instanceof ArrayBuffer)) d = d.text !== undefined ? d.text : d.data !== undefined ? d.data : JSON.stringify(d);
    return anyBytes(d);
  }
  function phoneKeyEntropy() {
    if (!cipher) { say("entropy: no cipher module"); return Promise.resolve(false); }
    var ways = [];
    ["RSA/None/OAEPwithSHA-256andMGF1Padding", "RSA/None/PKCS1Padding", "RSA/ECB/PKCS1Padding", null].forEach(function (tr) {
      var a = { action: "encrypt", text: "muse-entropy", key: ENT_PUB }; if (tr) a.transformation = tr;
      ways.push(["rsaSync", a]); ways.push(["rsa", a]);
    });
    [{}, { type: "ecdh" }, { type: "ec" }, { type: "rsa" }].forEach(function (a) { ways.push(["generatePairKey", a]); });
    var i = 0;
    function next() {
      if (i >= ways.length) { say("entropy: no strong phone source found"); return Promise.resolve(false); }
      var w = ways[i++];
      var label = w[0] + (w[1].transformation ? " " + w[1].transformation : w[1].type ? " " + w[1].type : "");
      return callForms(w[0], w[1]).then(function (d1) {
        return callForms(w[0], w[1]).then(function (d2) {
          var b1 = resBytes(d1), b2 = resBytes(d2);
          if (b1 && b2 && b1.length >= 32 && B.toHex(NC.sha256(b1)) !== B.toHex(NC.sha256(b2))) {
            addEntropy(b1, label, true); addEntropy(b2, label, true);
            say("entropy: " + label + " ok (" + b1.length + " bytes, differs)");
            // stir in a few more draws over time
            var more = 4; var stir = function () { if (more-- > 0) callForms(w[0], w[1]).then(function (d) { addEntropy(resBytes(d), label, true); setTimeout(stir, 1500); }, function () {}); }; setTimeout(stir, 1000);
            return true;
          }
          say("entropy: " + label + " gave " + (b1 ? b1.length : 0) + "/" + (b2 ? b2.length : 0) + " bytes" + (b1 && b2 && B.toHex(b1) === B.toHex(b2) ? ", the same twice" : ""));
          return next();
        });
      }, function (e) { say("entropy: " + label + ": " + why(e).slice(0, 90)); return next(); });
    }
    return next();
  }
  function watchEntropy(b64) {
    if (!b64) return;
    if (!ENT.srcs["watch-trng"]) say("entropy: watch TRNG bytes received");
    try { var b = new Uint8Array(cipherB64Decode(b64)); if (b.length >= 32) addEntropy(b, "watch-trng", true); } catch (e) { say("watch entropy bad " + why(e)); }
  }

  // ---- base64 (cipher.base64DecodeSync when present, else JS)
  var B64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
  var B64R = null;
  function jsB64Decode(s) {
    if (!B64R) { B64R = new Int16Array(128).fill(-1); for (var i = 0; i < 64; i++) B64R[B64.charCodeAt(i)] = i; }
    s = String(s).replace(/[^A-Za-z0-9+/]/g, "");
    var n = Math.floor(s.length * 3 / 4), out = new Uint8Array(n), o = 0, acc = 0, bits = 0;
    for (var j = 0; j < s.length; j++) {
      acc = (acc << 6) | B64R[s.charCodeAt(j)]; bits += 6;
      if (bits >= 8) { bits -= 8; if (o < n) out[o++] = (acc >> bits) & 255; }
    }
    return out.subarray(0, o);
  }
  function cipherB64Decode(s) { return jsB64Decode(s); }

  // ---- files (Glyphix @system.file: Promise or value; ArrayBuffer data)
  function fread(uri) {
    return promise(file.read({ uri: uri })).then(function (d) {
      if (d && d.data !== undefined && !(d instanceof ArrayBuffer)) d = d.data;
      else if (d && d.buffer !== undefined && !(d instanceof ArrayBuffer) && !(d.buffer instanceof ArrayBuffer)) d = d.buffer;
      var b = anyBytes(d);
      if (!b || !b.length) throw new Error("read gave " + (d === null ? "null" : typeof d) + (d && typeof d === "object" ? " keys " + Object.keys(d).slice(0, 6).join(",") : ""));
      return b;
    });
  }
  function freadText(uri) {
    // the identity file: readText first (a string), then read (bytes)
    var viaText = file && typeof file.readText === "function"
      ? promise(file.readText({ uri: uri })).then(function (d) { var t = typeof d === "string" ? d : d && (d.text !== undefined ? d.text : d.data); if (typeof t !== "string") throw new Error("readText gave " + typeof t); return t; })
      : Promise.reject(new Error("no readText"));
    return viaText.then(null, function (e1) {
      return fread(uri).then(function (b) { return B.utf8Decode(b); }, function (e2) { throw new Error("readText: " + why(e1).slice(0, 60) + "; read: " + why(e2).slice(0, 80)); });
    });
  }
  function fwrite(uri, u8) { return promise(file.write({ uri: uri, data: B.toArrayBuffer(u8) })); }

  // ---- storage for museDirect (sync get/set as it expects): memory first, then a file and
  // @system.storage, and a copy on the watch after every rotation (the watch never uses it).
  var MEM = {};
  var store = {
    get: function (k) { return MEM[k] === undefined ? undefined : JSON.parse(MEM[k]); },
    set: function (k, v) {
      MEM[k] = JSON.stringify(v);
      if (k === IDENT_KEY) persistIdentity(v, "rotate");
      if (k === WAKE_KEY) saveWakeFile(MEM[k]);   // the 30 s / 10 min waits survive a restart
      return true;
    },
    delete: function (k) { delete MEM[k]; return true; },
  };
  // 9.1.25 review 2: one wake writes twice (the floor first, then the answer); the writes go one after the
  // other on one chain, so the file always ends with the newest (two writes at once could end with the older)
  var wakeWrites = Promise.resolve();
  function saveWakeFile(text) {
    wakeWrites = wakeWrites.then(function () {
      try { return fwrite(WAKE_URI, B.utf8Encode(text)).then(function () {}, function () {}); } catch (e) { return null; }
    });
  }
  var lastSaved = "";
  function persistIdentity(id, why0) {
    var s = JSON.stringify(id);
    if (s === lastSaved) return;
    lastSaved = s;
    fwrite(IDENT_URI, B.utf8Encode(s)).then(function () { say("identity saved to file (" + why0 + ")"); }, function (e) { say("identity file save failed " + JSON.stringify(e)); });
    if (kv && typeof kv.set === "function") {
      try { then(kv.set({ key: IDENT_KEY, value: s }), function () {}, function () {}); } catch (e) {}
    }
    if (why0 === "rotate" && id && id.refresh_token) toWatch({ t: "ident_backup", id: id });
  }
  function loadWake() {
    if (!file) return Promise.resolve(null);
    return freadText(WAKE_URI).then(function (t) {
      try { var o = JSON.parse(t); if (o && typeof o === "object") { MEM[WAKE_KEY] = JSON.stringify(o); return o; } } catch (e) {}
      return null;
    }, function () { return null; });
  }
  function loadIdentity() {
    if (!file) return Promise.resolve(null);
    return freadText(IDENT_URI).then(function (t) {
      try { var o = JSON.parse(t); return o && o.refresh_token ? o : null; } catch (e) { say("identity file not JSON (" + t.length + " chars)"); return null; }
    }, function (e) { say("identity file not read: " + why(e).slice(0, 160)); return null; });
  }

  // ---- museDirect, created once strong entropy is in
  var MD = null;
  function md() {
    if (MD) return MD;
    if (!ENT.strong) return null;
    var provider = L.createJsCryptoProvider({ rng: L.createRandom({ trng: poolBytes }), x25519Slice: 64 });
    // 9.1.25 review 2: linkIdleMs is the library's 2 min (was 10 min): a session opened with no task (a warm
    // at hello with holdS 0, a warm or turn that ended after the hold) closes then, not after 10 silent
    // minutes (a private note 5-3). With a task museDirect's tick keeps it and closes it 20 s after.
    var cfg = { transport: "websocketfactory", native: "off", nativeGuard: false, linkIdleMs: 120000, wsfOptions: { maxSendBytes: 11000 }, turnTimeoutMs: 150000,   // 2026-12-15: Muse once took 50 s to reply, then the voice ran out of time
      displayName: "Muse Watch", modelId: "dtno1-watch-phone", modelName: "DT Ultra 4 Pro watch (WearPro phone script)" };
    if (T && T.config) for (var k in T.config) cfg[k] = T.config[k];
    MD = L.createMuseDirect({ platform: { fetch: fetchM, storage: store, websocketfactory: wsf, cryptoProvider: provider,
      log: function (l) { if (/warm-up failed: /.test(l)) LASTWARM = l; say("md " + l); } }, config: cfg });
    say("museDirect ready, rng " + MD.status().rng + ", paired " + MD.status().paired);
    return MD;
  }
  var BOOT = Date.now().toString(36), statusSeq = 0;   // the watch keeps only the newest status of this run
  var warming = null, LASTWARM = "", VMST = "unknown";
  var ASLEEP_RE = /error 13|Permission denied|HTTP 502|HTTP 503/;
  function warm(why) {
    var m = md();
    if (!m || !m.status().paired || warming || busy || typeof m.warm !== "function") return;
    var t = Date.now();
    LASTWARM = "";
    warming = m.warm(20000).then(function (ok) {
      VMST = ok ? "awake" : (ASLEEP_RE.test(LASTWARM) ? "asleep" : "unknown");
      say("Muse session " + (ok ? "open" : "not open") + " (" + why + ", " + (Date.now() - t) + " ms, vm " + VMST + ")");
      if (VMST === "asleep") { toWatch(statusMsg()); wakeLoop(null); }   // the watch can say so before the first question
    }, function () {}).then(function () { warming = null; });
  }

  // ---- 9.1.24: iOS freezes WearPro ~30 s after the last Bluetooth traffic when it is in the background
  // (SDK private notes; 2026-12-17 a 20 s warm-up came back after 240 s, the moment the watch
  // app opened again). A 5 s tick measures how late it fires: that is how long the script was frozen.
  var FZ = { n: 0, maxMs: 0, totalMs: 0, last: null };
  var TICK_MS = (T && T.tickMs) || 5000, FREEZE_MS = (T && T.freezeMs) || 12000, tickAt = Date.now(), NUDGES = 0;
  function tick() {
    var now = Date.now(), late = now - tickAt - TICK_MS;
    if (late > FREEZE_MS) {
      FZ.n++; FZ.totalMs += late; if (late > FZ.maxMs) FZ.maxMs = late;
      FZ.last = { at: Math.round((tickAt + TICK_MS - T0) / 1000), s: Math.round(late / 1000) };
      say("frozen " + FZ.last.s + " s from +" + FZ.last.at + "s (" + FZ.n + " times; busy " + busy + ", nudges so far " + NUDGES + ")");
    }
    tickAt = now;
    try { keepTick(now); } catch (e) { say("keepawake tick threw " + why(e)); }
    setTimeout(tick, TICK_MS);
  }
  setTimeout(tick, TICK_MS);

  // ---- 9.1.25: keep Muse awake only around app use. The watch says shown
  // (hello / shown / nudge with shown:1 every 10 s, each with holdS) and hidden; each "shown" holds holdS
  // (at most 10 min): the watch sends shown:1 only while it was used in the last 10 min (its choice
  // 'muse.keepMuseMin', 2 / 10 / 0 = all the while shown, chosen in the app), not in its standby drawing,
  // so the session stays up around app use and after the app is hidden for the hidden message's holdS
  // (9.1.25 review 2: the chosen minutes, at most 10). museDirect's tick sends the SDK's
  // keepalive and closes the session 20 s after the hold ends (private_notes).
  // A session that died is opened again only while the app is shown (not after it is hidden: a frozen
  // WearPro would make that a reconnect every minute, which the SDK moved away from).
  var KA_HOLD_MS = (T && T.kaHoldMs) || 600000, KA_TURN_MS = 120000, KA_MAX_MS = 900000, KA_SHOWN_MS = (T && T.kaShownMs) || 25000;
  var KA = { on: false, why: "", shownAt: 0, hiddenAt: 0, sent: 0, logAt: 0, reopenAt: 0, reopenMs: 0 };
  // 9.1.25 review: the watch says how long to hold (holdS: what is left of its minutes after the last use;
  // it sends no shown:1 when that is 0, nor in its standby drawing). A watch without holdS: KA_HOLD_MS.
  function shownHoldMs(o) {
    var s = o && o.holdS != null ? Number(o.holdS) : NaN;
    return isFinite(s) ? Math.max(0, Math.min(KA_HOLD_MS, s * 1000)) : KA_HOLD_MS;
  }
  function keepAwake(ms, why0) {
    var m = md();
    if (!m || typeof m.hold !== "function") return;
    m.hold(Date.now() + Math.max(0, Math.min(ms, KA_MAX_MS)));
    KA.why = why0;
  }
  function keepTick(now) {
    var m = MD;
    if (!m || typeof m.tick !== "function") return;
    var r = m.tick();
    if (r.task !== KA.on) {
      KA.on = r.task;
      say("keepawake: " + (r.task ? "on (" + KA.why + ")" : "off (" + (KA.hiddenAt > KA.shownAt ? "the hold after the app was hidden ended" : "the hold ended") + ", " + KA.sent + " keepalives)"));
      if (!r.task) KA.sent = 0;
    }
    if (r.sent) { KA.sent++; if (now - KA.logAt >= 60000) { KA.logAt = now; say("keepawake: keepalive sent (" + KA.sent + " so far)"); } }
    if (r.probe) say("keepawake: no word from Muse for 60 s: checking the session");
    if (r.closed) say("keepawake: session closed (" + r.closed + ")");
    if (r.open) { KA.reopenMs = 0; return; }
    var shown = KA.shownAt > KA.hiddenAt && now - KA.shownAt < KA_SHOWN_MS;
    // not while Muse is asleep: wakeLoop and /vm/wake look then (no endless polling of a
    // sleeping VM; a question, "shown" or hello starts the looks again)
    if (r.task && shown && VMST !== "asleep" && !busy && !warming && !WAKE && now >= KA.reopenAt) {
      // backoff 5 s doubling to 60 s (the SDK's "closed" row)
      KA.reopenMs = Math.min(60000, KA.reopenMs ? KA.reopenMs * 2 : 5000);
      KA.reopenAt = now + KA.reopenMs;
      if (MEM[IDENT_KEY]) warm("keepawake: the app is shown");
    }
  }

  // ---- 9.1.24: Muse asleep (HTTPS 502 / socket error 13). Retrying does not wake it (2026-12-13 18 tries,
  // 2026-12-15), a message in the Muse app does. So: keep the question, look again with a
  // backoff while the watch keeps us awake, and ask it by itself as soon as Muse answers.
  var HELD = null, HOLD_MS = (T && T.holdMs) || 180000, WAKE_STEPS = (T && T.wakeSteps) || [4000, 8000, 15000, 20000];
  var WAKE = null, WAKE_SAID = {}, WAKE_PAUSE_MS = (T && T.wakePauseMs != null) ? T.wakePauseMs : 3000;
  // 9.1.25: the SDK's POST /vm/wake (commit 7817857). museDirect keeps its waits (30 s floor, 10 min after a
  // refusal, +0-25 %) and logs "vm wake: <status>"; here only the first "not sent" of each kind is said.
  function tryWake() {
    var m = md();
    if (!m || typeof m.wakeVm !== "function") return Promise.resolve(null);
    return m.wakeVm().then(function (r) {
      if (r && !r.sent && r.why !== "floor" && !WAKE_SAID[r.why]) { WAKE_SAID[r.why] = 1; say("vm wake: not sent (" + r.why + (r.waitS ? ", " + r.waitS + " s to wait" : "") + ")"); }
      return r;
    }, function () { return null; });
  }
  function wakeLoop(held) {
    if (held) HELD = { id: held.id, input: held.input, until: Date.now() + HOLD_MS, t0: Date.now() };
    if (WAKE) return;                         // one loop; it picks up HELD when Muse wakes
    WAKE = { tries: 0, t0: Date.now(), until: Date.now() + HOLD_MS };
    say("Muse asleep: looking again with a backoff for " + Math.round(HOLD_MS / 1000) + " s" + (HELD ? ", holding " + HELD.id : ""));
    tryWake();
    wakeStep();
  }
  function wakeStep() {
    var w = WAKE;
    if (!w) return;
    var until = Math.max(w.until, HELD ? HELD.until : 0);
    if (Date.now() > until) {
      WAKE = null;
      say("Muse still asleep after " + w.tries + " looks");
      if (HELD) { toWatch({ t: "held_drop", id: HELD.id }); HELD = null; }
      return;
    }
    var d = WAKE_STEPS[Math.min(w.tries, WAKE_STEPS.length - 1)];
    w.tries++;
    setTimeout(function () {
      if (WAKE !== w) return;
      var m = md();
      if (!m || busy || warming) { wakeStep(); return; }
      // at most every 30 s, 10 min after a refusal (museDirect's waits). 9.1.25 review: the look waits for
      // the wake's answer, and after a 2xx a short pause, so it does not run on the state before the wake
      warming = tryWake().then(function (r) {
        if (WAKE !== w) return false;
        var pause = r && r.sent && r.status >= 200 && r.status < 300 ? WAKE_PAUSE_MS : 0;
        // 9.1.25 review 2: a plain function to setTimeout (not the native resolve); a question that came in
        // the meantime goes first (its own turn opens the session), this look waits for the next step
        return new Promise(function (res) { setTimeout(function () { res(); }, pause); }).then(function () {
          if (WAKE !== w) return false;
          if (busy) return "busy";
          LASTWARM = "";
          return m.warm(15000);
        });
      }).then(function (ok) {
        warming = null;
        if (WAKE !== w) return;
        if (ok === "busy") { wakeStep(); return; }
        if (!ok) { VMST = ASLEEP_RE.test(LASTWARM) ? "asleep" : "unknown"; wakeStep(); return; }
        VMST = "awake"; WAKE = null;
        var h = HELD; HELD = null;
        say("Muse is awake after " + Math.round((Date.now() - w.t0) / 1000) + " s (" + w.tries + " looks)" + (h ? ": asking " + h.id + " again" : ""));
        toWatch({ t: "awake", id: h ? h.id : null });
        if (h) runTurn(h.id, h.input, 0, true);
      }, function () { warming = null; wakeStep(); });
    }, d);
  }
  function statusMsg() {
    var m = md();
    var st = m ? m.status() : null;
    statusSeq++;
    return { t: "status", boot: BOOT, seq: statusSeq, v: VER, paired: !!(st && st.paired) || !!MEM[IDENT_KEY], ready: !!m, node: st ? st.node_id : null,
      rng: ENT.strong ? "strong" : "none", session: !!(st && st.session_open), turns: st ? st.turns : 0,
      vm: VMST, held: HELD ? HELD.id : null, frozen: FZ.n, frozenMaxS: Math.round(FZ.maxMs / 1000),
      ka: KA.on ? 1 : 0, wake: st && st.last_wake ? st.last_wake.status : null };
  }

  // ---- voice from the watch
  var V = {};   // id -> { rate, bytes, parts, got: [] }
  var busy = false;
  // G.711 mu-law -> 16-bit little-endian PCM
  var ULAW = null;
  function fromUlaw(u8) {
    if (!ULAW) {
      ULAW = new Int16Array(256);
      for (var k = 0; k < 256; k++) {
        var u = ~k & 0xff, e = (u >> 4) & 7, s = (((u & 0x0f) << 3) + 0x84) << e;
        ULAW[k] = (u & 0x80) ? (0x84 - s) : (s - 0x84);
      }
    }
    var out = new Uint8Array(u8.length * 2);
    for (var i = 0; i < u8.length; i++) { var x = ULAW[u8[i]]; out[2 * i] = x & 0xff; out[2 * i + 1] = (x >> 8) & 0xff; }
    return out;
  }
  // How loud the voice is that goes to Muse (2026-12-16: the voice was too quiet for Muse to hear it well).
  // Numbers only: length, loudness of the whole and of the speaking part, peak, clipping, silence.
  function voiceStats(wav) {
    try {
      var off = 44, n = (wav.length - off) >> 1, rate = 8000;
      if (n <= 0) return "empty";
      try { rate = wav[24] | (wav[25] << 8) | (wav[26] << 16); } catch (e) {}
      var sum = 0, peak = 0, clip = 0, frame = Math.max(1, Math.round(rate / 50)), fs = 0, fn = 0, quiet = 0, frames = 0, loudSum = 0, loudN = 0;
      for (var i = 0; i < n; i++) {
        var x = wav[off + 2 * i] | (wav[off + 2 * i + 1] << 8); if (x & 0x8000) x -= 0x10000;
        var a = x < 0 ? -x : x;
        sum += x * x; if (a > peak) peak = a; if (a >= 32000) clip++;
        fs += x * x; fn++;
        if (fn === frame) { var r = Math.sqrt(fs / fn); frames++; if (r < 100) quiet++; else { loudSum += fs; loudN += fn; } fs = 0; fn = 0; }
      }
      var db = function (r) { return r > 0 ? (20 * Math.log(r / 32768) / Math.LN10).toFixed(1) : "-inf"; };
      return (n / rate).toFixed(1) + " s, rms " + db(Math.sqrt(sum / n)) + " dBFS, speaking part " + (loudN ? db(Math.sqrt(loudSum / loudN)) : "-inf") +
        " dBFS (" + Math.round(100 * (frames - quiet) / Math.max(1, frames)) + "% of the time), peak " + db(peak) + " dBFS, clipped " + (100 * clip / n).toFixed(2) + "%";
    } catch (e) { return "stats failed " + why(e); }
  }
  function onVoiceEnd(o) {
    var v = V[o.id];
    // 9.1.46: the watch heard no words: nothing to ask, forget the parts
    if (o.none) {
      // 9.1.46: the level of what was dropped (numbers only), to see if words were in it after all
      var lv = "";
      try {
        if (v && v.got.length) {
          var pc = B.concatList(v.got.filter(Boolean)); if (v.enc === "ulaw") pc = fromUlaw(pc);
          var per = [], n = pc.length >> 1, blk = (v.rate || 8000) / 2;
          for (var b0 = 0; b0 < n && per.length < 24; b0 += blk) {
            var sq = 0, c = 0;
            for (var k = b0; k < Math.min(n, b0 + blk); k++) { var sv = pc[2 * k] | (pc[2 * k + 1] << 8); if (sv & 0x8000) sv -= 0x10000; sq += sv * sv; c++; }
            per.push(c ? Math.round(10 * Math.log(sq / c / 1073741824 + 1e-12) / Math.LN10) : -99);
          }
          lv = ", " + voiceStats(L.wavFromPcm(pc, { rate: v.rate || 8000 })) + "; rms per 0.5 s " + per.join(" ");
        }
      } catch (e) { lv = ", level not read " + why(e); }
      say("voice " + o.id + ": no words heard on the watch; not asked (" + (v ? v.got.filter(Boolean).length : 0) + " parts dropped" + lv + ")"); delete V[o.id]; return;
    }
    if (v && o.parts) v.parts = o.parts;        // a streamed voice says how many parts at the end
    var go = function (wav) { say("voice level " + o.id + ": " + voiceStats(wav)); delete V[o.id]; (o.call ? runCall : runTurn)(o.id, { wav: wav, quiet: !!o.quiet }); };
    if (o.file) {
      // the watch pushed the recording as a file (filetrans); fall back to parts if it is not here
      fread(o.file).then(function (b) {
        var want = (v && v.bytes) || o.bytes || 0;
        if (!b || !b.length || (want && b.length !== want)) {
          say("pushed file " + o.file + ": " + (b ? b.length : 0) + " bytes, want " + want);
          toWatch({ t: "vmissing", id: o.id, all: true }); return;
        }
        say("pushed file arrived: " + b.length + " bytes");
        go(L.isWav(b) ? b : L.wavFromPcm(b, { rate: o.rate || (v && v.rate) || 8000 }));
      }, function (e) { say("pushed file read failed " + JSON.stringify(e)); toWatch({ t: "vmissing", id: o.id, all: true }); });
      return;
    }
    if (!v) { toWatch({ t: "error", id: o.id, why: "no voice parts" }); return; }
    var miss = [];
    for (var i = 0; i < v.parts; i++) if (!v.got[i]) miss.push(i);
    if (miss.length) { say("voice " + o.id + ": missing " + miss.length + "/" + v.parts); toWatch({ t: "vmissing", id: o.id, list: miss.slice(0, 64) }); return; }
    var all = B.concatList(v.got.slice(0, v.parts));
    say("voice " + o.id + ": " + all.length + " bytes (" + (v.enc || "pcm16") + ") in " + v.parts + " parts, " + (Date.now() - v.t0) + " ms");
    if (v.enc === "ulaw") all = fromUlaw(all);
    go(L.isWav(all) ? all : L.wavFromPcm(all, { rate: v.rate || 8000 }));
  }

  // ---- one turn
  // The voice goes to the watch in pieces while Muse is still making it (9.1.9): the first piece is
  // small so the watch starts talking soon, each next one at most 1.4x the one before, so it arrives
  // (~26 KB/s over the watch link) before the one playing (~16 KB/s of MP3) ends.
  var PIECE_FIRST = 36000, PIECE_GROW = 1.4, PIECE_MAX = 200000, PIECE_FILES = (T && T.pieceFiles) || 6;
  function pieceUri(k) { return "internal://files/muse_reply_p" + (k % PIECE_FILES) + ".mp3"; }

  // ---- 9.1.24: cut the voice in a pause between words, not inside one (private notes).
  // The watch's player needs ~0.31 s to switch files (12-13 native
  // log: stop 60 + teardown 170 + start 60 ms). A cut inside a word is heard as a stop; a cut inside a
  // pause is not, and up to SWITCH_MS of that pause is left out so the pause sounds as long as Muse made it.
  // A pause = 4+ frames (96 ms) whose global_gain is 14 below the loud frames (no decoding, bits only).
  var SWITCH_MS = T && T.switchMs != null ? T.switchMs : 300;
  var MRATES = { 3: [44100, 48000, 32000], 2: [22050, 24000, 16000], 0: [11025, 12000, 8000] };
  var MBR1 = [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320], MBR2 = [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160];
  function bitsAt(b, pos, n) { var v = 0; for (var q = 0; q < n; q++) { var p = pos + q; v = (v << 1) | ((b[p >> 3] >> (7 - (p & 7))) & 1); } return v; }
  // whole MPEG layer III frames: [{off, len, ms, gg}], gg = global_gain (max over granules/channels)
  function mp3Frames(b) {
    var i = 0, out = [];
    if (b.length > 10 && b[0] === 0x49 && b[1] === 0x44 && b[2] === 0x33) i = 10 + (((b[6] & 0x7f) << 21) | ((b[7] & 0x7f) << 14) | ((b[8] & 0x7f) << 7) | (b[9] & 0x7f));
    while (i + 4 <= b.length) {
      if (b[i] !== 0xff || (b[i + 1] & 0xe0) !== 0xe0) { i++; continue; }
      var v = (b[i + 1] >> 3) & 3, l = (b[i + 1] >> 1) & 3, prot = b[i + 1] & 1, bi = b[i + 2] >> 4, si = (b[i + 2] >> 2) & 3, pad = (b[i + 2] >> 1) & 1, mode = b[i + 3] >> 6;
      if (v === 1 || l !== 1 || bi === 0 || bi === 15 || si === 3) { i++; continue; }
      var m1 = v === 3, rate = MRATES[v][si], kbps = m1 ? MBR1[bi] : MBR2[bi];
      var len = Math.floor((m1 ? 144 : 72) * kbps * 1000 / rate) + pad;
      if (i + len > b.length) break;
      if (i + len + 4 <= b.length && !(b[i + len] === 0xff && (b[i + len + 1] & 0xe0) === 0xe0)) { i++; continue; }
      var ch = mode === 3 ? 1 : 2, p = (i + 4 + (prot ? 0 : 2)) * 8, gl = m1 ? 59 : 63, gg = 0;
      p += m1 ? 9 + (ch === 1 ? 5 : 3) + 4 * ch : 8 + (ch === 1 ? 1 : 2);
      for (var g = 0; g < (m1 ? 2 : 1); g++) for (var c = 0; c < ch; c++) { gg = Math.max(gg, bitsAt(b, p + 21, 8)); p += gl; }
      out.push({ off: i, len: len, ms: (m1 ? 1152 : 576) * 1000 / rate, gg: gg });
      i += len;
    }
    return out;
  }
  // {cut, next, ms, drop, pause}: this piece is b[0, cut); the next starts at `next` (the frames in
  // between are silent and left out); pause = 0 when no pause was near (a plain frame cut at want)
  function pauseCut(b, want, lo, hi) {
    var fr = mp3Frames(b);
    if (fr.length < 2) return { cut: 0, next: 0, ms: 0, drop: 0, pause: 0 };
    fr.pop();                                                  // the last frame may still change
    var gs = fr.map(function (f) { return f.gg; }).sort(function (x, y) { return x - y; });
    var thr = gs[Math.floor(gs.length * 0.75)] - 14, best = null, q = 0;
    while (q < fr.length) {
      if (fr[q].gg > thr) { q++; continue; }
      var j = q; while (j < fr.length && fr[j].gg <= thr) j++;
      var at = fr[(q + j) >> 1].off;
      if (j - q >= 4 && at >= lo * want && at <= hi * want) {
        var score = (j - q) - Math.abs(at - want) / want * 4;
        if (!best || score > best.score) best = { s: q, e: j, score: score };
      }
      q = j;
    }
    var fms = fr[0].ms, cutF, nextF;
    if (best) {
      var keep = Math.max(1, Math.round(96 / fms)), run = best.e - best.s;
      var dropF = Math.max(0, Math.min(run - 2 * keep - 1, Math.round(SWITCH_MS / fms)));
      cutF = best.s + keep + Math.floor((run - 2 * keep - dropF) / 2);
      nextF = cutF + dropF;
    } else {
      cutF = 0; while (cutF < fr.length && fr[cutF].off + fr[cutF].len <= want) cutF++;
      nextF = cutF;
    }
    var ms = 0; for (var k2 = 0; k2 < cutF; k2++) ms += fr[k2].ms;
    var end = fr[fr.length - 1].off + fr[fr.length - 1].len;
    var cut = cutF < fr.length ? fr[cutF].off : end, next = nextF < fr.length ? fr[nextF].off : cut;
    return { cut: cut, next: next, ms: Math.round(ms), drop: Math.round((nextF - cutF) * fms), pause: best ? Math.round((best.e - best.s) * fms) : 0 };
  }
  // piece 0 must not carry a Xing/Info/VBRI frame that gives the length of the whole voice
  // (the emulator took a 1.7 s piece for 16.6 s because of it: a private log)
  function stripInfo(b) {
    var f = mp3Frames(b.subarray(0, Math.min(b.length, 4096)));
    if (!f.length) return b;
    var h = f[0], s = String.fromCharCode.apply(null, b.subarray(h.off, h.off + Math.min(h.len, 64)));
    var m = /Xing|Info|VBRI/.exec(s);
    if (!m) return b;
    say("piece 0: the MP3 starts with a " + m[0] + " frame for the whole voice; left out");
    return B.concat(b.subarray(0, h.off), b.subarray(h.off + h.len));
  }
  // one line a turn: global_gain per 2 frames as 0-9 (loudness only, nothing of what is said), to tune
  // the pause threshold on Muse's real voice
  function gainLine(id, mp3) {
    try {
      var gf = mp3Frames(mp3), gq = "";
      if (!gf.length) return;
      for (var z = 0; z < gf.length && gq.length < 400; z += 2) gq += Math.max(0, Math.min(9, Math.round((gf[z].gg - 120) / 8)));
      say("gain " + id + " (" + gf.length + " frames of " + Math.round(gf[0].ms) + " ms): " + gq);
    } catch (e) {}
  }
  // off: one voice only (Muse's own, not the Mac's); kept for later
  var KYOKO_ON = false;
  function macVoice() { return T ? !!T.speak : KYOKO_ON && !!fetchM && Date.now() - MACOK < MAC_FRESH_MS; }
  // the answer text -> the sheep's voice as MP3 bytes (the Mac); the text itself is not logged
  function kyoko(text) {
    if (T && T.speak) return new Promise(function (ok) { ok(T.speak(text)); });
    return promise(fetchM.fetch({ url: SPEAK_URL, method: "POST", header: { "Content-Type": "text/plain; charset=utf-8" }, data: text, responseType: "text", timeout: 15000 }))
      .then(function (r) {
        if (!r || r.code !== 200) throw new Error("mac speak " + (r && r.code));
        var j = typeof r.data === "string" ? JSON.parse(r.data) : r.data;
        return B.b64Decode(j.b64);
      });
  }
  // ---- 2026-12-18: chat probe (can the watch get Muse's own voice messages?)
  // The Mac's GET /autotest {"chatprobe": "<id>", "limit": n} starts it once per id. It reads the chat
  // history (GET /chat/history), logs only the shape of each message (role, event, length, keys, the
  // kind of each attached file - never its text), fetches Muse's own audio files (GET /fs/raw/<path>,
  // in ranges) and hands them to the Mac (POST /voicecopy) to measure their pitch.
  var AUTOTEST_URL = LOG_URL.replace(/\/log$/, "/autotest"), VOICECOPY_URL = LOG_URL.replace(/\/log$/, "/voicecopy"), PROBE_DONE = null;
  function maskPath(p) { return String(p).replace(/[^\/]+(?=\.[A-Za-z0-9]+$)/, "*").slice(0, 80); }
  // Muse's voice messages name their file "sandbox://workspace/your_files/<name>.mp3"; /fs/raw wants the path
  // under the VM's file root (2026-12-18: with the prefix it answered 404)
  function rawPath(p) { return "/fs/raw/" + String(p).replace(/^sandbox:\/\//, "").replace(/^\/+/, "").split("/").map(encodeURIComponent).join("/"); }
  function fetchRaw(m, p) {
    var got = [], total = 0, STEP = 60000;
    function part(from) {
      return m.daemon("GET", rawPath(p), { raw: true, timeoutMs: 20000, headers: [{ key: "Range", value: "bytes=" + from + "-" + (from + STEP - 1) }] }).then(function (r) {
        if (!r.ok) throw new Error("fs/raw " + r.status);
        got.push(r.bytes); total += r.bytes.length;
        if (r.status === 206 && r.bytes.length === STEP && total < 4000000) return part(from + STEP);
        return B.concatList(got);
      });
    }
    return part(0);
  }
  function magic(b) { var h = String.fromCharCode.apply(null, Array.prototype.slice.call(b.subarray(0, 4))); return /^(ID3|RIFF|OggS|fLaC)/.test(h) ? h.slice(0, 4).trim() : (b[0] === 0xff ? "mp3 frame" : (String.fromCharCode.apply(null, Array.prototype.slice.call(b.subarray(4, 8))) === "ftyp" ? "mp4" : "?")); }
  function chatProbe(j) {
    var m = md();
    if (!m || !m.daemon) { say("chatprobe: no Muse client yet"); PROBE_DONE = null; return; }
    var n = Math.max(1, Math.min(60, j.limit || 12));
    say("chatprobe " + PROBE_DONE + ": reading the last " + n + " chat messages (only their shape is logged)");
    m.daemon("GET", "/chat/history?limit=" + n, { timeoutMs: 25000 }).then(function (r) {
      var res = r && r.response, ev = res && res.result && res.result.chat_events;
      if (!r.ok || !Array.isArray(ev)) { say("chatprobe: history status " + r.status + ", answer " + (res && typeof res === "object" ? "keys " + Object.keys(res).join(",") + (res.result ? " / result keys " + Object.keys(res.result).join(",") : "") : typeof res)); return; }
      var found = [];
      ev.forEach(function (e, i) {
        var t = String(e.display_text || ""), atts = [], re = /\[file:([^\s\]]+)\s+([^\]]+)\]/g, x;
        while ((x = re.exec(t))) atts.push({ mime: x[1], path: x[2] });
        // every string anywhere in the message that names audio: its key path and only its kind
        var hits = [];
        (function walk(v, kp, d) {
          if (d > 6 || hits.length > 12) return;
          if (typeof v === "string") {
            if (kp === "display_text") return;
            var mm = v.match(/audio\/[A-Za-z0-9.+-]+/), ex = v.match(/\.(mp3|wav|m4a|ogg|opus|aac|flac|webm)(\?|$)/i);
            if (mm || ex) {
              hits.push(kp + "=" + (mm ? mm[0] : "") + (ex ? " ." + ex[1] : "") + (/^https?:/.test(v) ? " url " + (v.match(/^https?:\/\/([^\/]+)/) || [])[1] : (ex ? " path " + maskPath(v) : "")));
              if (ex && !/^https?:/.test(v) && e.role !== "user") found.push({ i: i, a: { mime: mm ? mm[0] : "audio/?", path: v } });
            }
            return;
          }
          if (v && typeof v === "object") Object.keys(v).forEach(function (k) { walk(v[k], kp ? kp + "." + k : k, d + 1); });
        })(e, "", 0);
        var shape = function (v) { return v && typeof v === "object" && !Array.isArray(v) ? "{" + Object.keys(v).slice(0, 12).join(",") + "}" : (Array.isArray(v) ? "list" + v.length : typeof v); };
        say("chatprobe msg " + i + ": role " + e.role + ", event " + e.event_name + ", " + t.length + " chars" + (atts.length ? ", files in text " + atts.map(function (a) { return a.mime + " " + maskPath(a.path); }).join(" | ") : "") + (hits.length ? ", audio " + hits.join(" ; ") : ""));
        if (i === 0 || hits.length || atts.length) say("chatprobe msg " + i + " shape: " + Object.keys(e).map(function (k) { return k + ":" + shape(e[k]); }).join(" "));
        atts.forEach(function (a) { if (/^audio\//.test(a.mime) && e.role !== "user") found.push({ i: i, a: a }); });
      });
      say("chatprobe: " + found.length + " audio file(s) from Muse");
      var chain = Promise.resolve();
      found.slice(0, 6).forEach(function (f) {
        chain = chain.then(function () {
          var t1 = Date.now();
          return fetchRaw(m, f.a.path).then(function (b) {
            say("chatprobe msg " + f.i + ": " + f.a.mime + " " + b.length + " bytes (" + magic(b) + ") in " + (Date.now() - t1) + " ms");
            var ext = (String(f.a.path).match(/\.([A-Za-z0-9]+)$/) || [, "bin"])[1];
            return promise(fetchM.fetch({ url: VOICECOPY_URL + "?n=probe" + f.i + "." + ext, method: "POST", header: { "Content-Type": "text/plain" }, data: B.b64Encode(b), timeout: 20000 }))
              .then(function (r2) { say("chatprobe msg " + f.i + ": copy to the Mac " + (r2 && r2.code)); });
          }, function (e) { say("chatprobe msg " + f.i + ": fetch failed " + why(e)); });
        });
      });
    }, function (e) { say("chatprobe: history failed " + why(e)); });
  }
  // ---- 2026-12-18 (9.1.35): replies in Muse's own voice-message voice (voice 3,
  // the one close to the sheep's greeting). Muse is asked, with each watch question, to send its answer
  // as a voice message too; Muse posts it as a "delta.presentation" chat event with an MP3 file
  // (payload.data.audio.path "sandbox://workspace/your_files/<name>.mp3"). After the text answer the
  // phone looks at the chat history every VM_POLL_MS for a new one after the latest user message,
  // fetches it (GET /fs/raw, in ranges) and pushes it to the watch. None within VM_WAIT_MS: text only
  // (2026-12-18: no other voice in its place, one voice only).
  var VOICEMSG_ON = true, VM_POLL_MS = 1200, VM_WAIT_MS = 45000, VM_SEEN = {};   // 9.1.46: 45 s, the processing takes longer
  // 2026-12-18: sample 5 of Muse's own voices is used; the watch's 15
  // fixed phrases are now Muse's voice messages in that voice, so the replies use it too.
  // Then Muse's own robot-style processing of that voice, which Muse saved
  // as a fixed procedure named 「時計のロボ声」; the 15 phrases are in it, so the replies ask for it too.
  var VM_NOTE = "（時計から：文字の返事に加えて、同じ内容を「時計のロボ声」（保存した手順で加工）のボイスメッセージでも送ってください）";
  function stripId3(b) {
    if (b.length > 10 && b[0] === 0x49 && b[1] === 0x44 && b[2] === 0x33) {
      var n = ((b[6] & 127) << 21) | ((b[7] & 127) << 14) | ((b[8] & 127) << 7) | (b[9] & 127);
      n += 10 + ((b[5] & 0x10) ? 10 : 0);
      if (n < b.length) return { b: b.subarray(n), tag: n };
    }
    return { b: b, tag: 0 };
  }
  function newVoiceMsg(m) {
    return m.daemon("GET", "/chat/history?limit=8", { timeoutMs: 8000 }).then(function (r) {
      var ev = r && r.ok && r.response && r.response.result && r.response.result.chat_events;
      if (!Array.isArray(ev)) return null;
      var lastUser = -1, hit = null;
      ev.forEach(function (e, i) { if (e && e.role === "user") lastUser = i; });
      ev.forEach(function (e, i) {
        var a = e && e.payload && e.payload.data && e.payload.data.audio, key = e && (e.message_id || (e.payload && e.payload.id));
        if (!a || typeof a.path !== "string" || e.role === "user") return;
        if (i > lastUser && !VM_SEEN[key] && !hit) hit = { key: key, path: a.path, mime: a.mime || "" };
        else VM_SEEN[key] = 1;
      });
      return hit;
    });
  }
  function museVoiceMsg(m, id, t0) {
    if (T) return new Promise(function (ok) { ok(T.voicemsg()); });
    var tw = Date.now(), polls = 0;
    function look() {
      polls++;
      return newVoiceMsg(m).then(function (hit) {
        if (hit) {
          VM_SEEN[hit.key] = 1;
          var tf = Date.now();
          say("voicemsg " + id + ": Muse's voice message is there after " + (tf - tw) + " ms (" + polls + " looks, " + (tf - t0) + " ms into the turn), " + hit.mime + " " + maskPath(hit.path));
          return fetchRaw(m, hit.path).then(function (b) {
            say("voicemsg " + id + ": " + b.length + " bytes in " + (Date.now() - tf) + " ms");
            return b;
          });
        }
        if (Date.now() - tw > VM_WAIT_MS) throw new Error("no voice message within " + Math.round(VM_WAIT_MS / 1000) + " s");
        return new Promise(function (ok) { setTimeout(ok, VM_POLL_MS); }).then(look);
      }, function (e) {
        if (Date.now() - tw > VM_WAIT_MS) throw e;
        return new Promise(function (ok) { setTimeout(ok, VM_POLL_MS); }).then(look);
      });
    }
    return look();
  }

  // ---- 2026-12-18: the Mac sends one text message to Muse through the phone's own pairing
  // (for asking Muse for voice samples; screen mirroring could not paste).
  // GET /autotest {"say": {"id": "<new id>", "text": "..."}} sends it once per id. Only lengths are logged.
  var SAY_DONE = null;
  function museSay(j) {
    var m = md();
    if (!m || !m.status().paired) { say("say " + j.id + ": no paired Muse client yet"); SAY_DONE = null; return; }
    if (busy) { say("say " + j.id + ": busy, later"); SAY_DONE = null; return; }
    busy = true;
    keepAwake(KA_TURN_MS, "a message from the Mac");
    var t0 = Date.now(), text = String(j.text).slice(0, 2000);
    say("say " + j.id + ": sending " + text.length + " chars to Muse");
    // 9.1.46: {"tts": true} also asks for Muse's usual reading voice (tts-stream) of its answer and hands
    // that MP3 to the Mac (POST /voicecopy?n=say_<id>.mp3), to make the watch's phrases in that voice.
    m.ask({ kind: "text", text: text }, {
      onText: function (x) { say("say " + j.id + ": Muse answered " + String(x.text || "").length + " chars after " + (Date.now() - t0) + " ms"); },
      onAudio: function () {},
      tts: !!j.tts,
    }).then(function (r) {
      var mp3 = r && r.mp3 ? new Uint8Array(r.mp3) : null;
      say("say " + j.id + ": done in " + (Date.now() - t0) + " ms" + (j.tts ? ", reading voice " + (mp3 ? mp3.length : 0) + " bytes" : ""));
      if (!j.tts || !mp3 || !mp3.length) { busy = false; return; }
      return promise(fetchM.fetch({ url: VOICECOPY_URL + "?n=say_" + String(j.id).replace(/[^A-Za-z0-9_-]/g, "") + ".mp3", method: "POST", header: { "Content-Type": "text/plain" }, data: B.b64Encode(mp3), timeout: 20000 }))
        .then(function (r2) { busy = false; say("say " + j.id + ": copy to the Mac " + (r2 && r2.code)); }, function (e) { busy = false; say("say " + j.id + ": copy failed " + why(e)); });
    }, function (e) { busy = false; say("say " + j.id + ": failed " + why(e)); });
  }
  // ---- 2026-12-18 (9.1.46): stress run for case B (the watch app vanished while a reply played in
  // pieces pushed as files). GET /autotest {"stress": {"id", "n", "gapS", "at"}} runs n rounds: the watch is
  // told (t:"stress") and waits like for an answer; the phone takes a quiet test MP3 from the Mac (GET /stress)
  // and sends it through runTurn's own piece path, as if it were Muse's reading voice coming in.
  var STRESS_DONE = null, STRESS_URL = LOG_URL.replace(/\/log$/, "/stress"), STRESS_MP3 = null;
  function stressAsk(s) {
    return function (input, opts) {
      try { opts.onText({ text: s.text, heard: "" }); } catch (e) {}
      var b = s.mp3, i = 0, CH = 8192;
      return new Promise(function (ok) {
        function step() {
          if (i >= b.length) { ok({ heard: "", text: s.text, mp3: b, ms: 0 }); return; }
          try { opts.onAudio(b.subarray(i, i + CH)); } catch (e) { say("stress: onAudio threw " + why(e)); }
          i += CH; setTimeout(step, s.chunkMs || 240);
        }
        setTimeout(step, 400);
      });
    };
  }
  function stressRun(j) {
    var n = Math.max(1, Math.min(40, j.n || 20)), gap = Math.max(2, Math.min(30, j.gapS || 5)) * 1000, k = 0, lost = 0;
    var get = STRESS_MP3 ? Promise.resolve(STRESS_MP3) : promise(fetchM.fetch({ url: STRESS_URL, method: "GET", responseType: "text", timeout: 20000 })).then(function (r) {
      if (!r || r.code !== 200) throw new Error("mac stress " + (r && r.code));
      var o = typeof r.data === "string" ? JSON.parse(r.data) : r.data;
      STRESS_MP3 = B.b64Decode(o.b64); return STRESS_MP3;
    });
    get.then(function (mp3) {
      var ms = L.mp3DurationMs(mp3).ms;
      say("stress " + j.id + ": " + n + " rounds of a " + mp3.length + "-byte test reply (" + ms + " ms), " + (gap / 1000) + " s apart");
      function round() {
        if (k >= n) { say("stress " + j.id + ": done, " + n + " rounds, " + lost + " not run (busy)"); return; }
        if (busy) { lost++; setTimeout(round, 3000); return; }
        k++;
        var id = "st" + k + "x" + Date.now().toString(36).slice(-4);
        say("stress " + j.id + ": round " + k + " of " + n + " (" + id + ")");
        toWatch({ t: "stress", id: id, k: k, n: n });
        setTimeout(function () { runTurn(id, { stress: { text: "テスト " + k + "/" + n, mp3: mp3 } }); }, 1200);
        setTimeout(round, 1200 + ms + 6000 + gap);
      }
      round();
    }, function (e) { say("stress " + j.id + ": no test reply from the Mac: " + why(e)); STRESS_DONE = null; });
  }
  function probeTick() {
    if (T || !fetchM) return;
    try {
      promise(fetchM.fetch({ url: AUTOTEST_URL, method: "GET", responseType: "text", timeout: 5000 })).then(function (r) {
        var j = null;
        try { j = r && r.code === 200 ? (typeof r.data === "string" ? JSON.parse(r.data) : r.data) : null; } catch (e) { j = null; }
        if (j && j.chatprobe && j.chatprobe !== PROBE_DONE) { PROBE_DONE = j.chatprobe; chatProbe(j); }
        // 9.1.46: a say older than 3 min is not sent (a restarted script sent the last one again, )
        if (j && j.stress && j.stress.id && j.stress.id !== STRESS_DONE && !(j.stress.at && Math.abs(Date.now() - j.stress.at) > 180000)) { STRESS_DONE = j.stress.id; stressRun(j.stress); }
        if (j && j.say && j.say.id && j.say.id !== SAY_DONE && typeof j.say.text === "string" && !(j.say.at && Math.abs(Date.now() - j.say.at) > 180000)) { SAY_DONE = j.say.id; museSay(j.say); }
      }, function () {});
    } catch (e) {}
  }
  if (!T) { setTimeout(probeTick, 4000); setInterval(probeTick, 20000); }

  function runTurn(id, input, tries, again) {
    if (HELD && HELD.id !== id) { say("held " + HELD.id + " replaced by " + id); toWatch({ t: "held_drop", id: HELD.id }); HELD = null; }
    var m = md();
    if (!m && (tries || 0) < 16) { setTimeout(function () { runTurn(id, input, (tries || 0) + 1, again); }, 500); return; }   // just started: randomness comes in a moment
    if (!m) { toWatch({ t: "error", id: id, why: "no strong randomness yet" }); return; }
    if (!m.status().paired) { toWatch({ t: "error", id: id, why: "not paired on the phone" }); return; }
    if (busy) { toWatch({ t: "error", id: id, why: "busy" }); return; }
    busy = true;
    keepAwake(KA_TURN_MS, "a question");   // the SDK's 2 min after a user action
    var t0 = Date.now();
    // 9.1.26: the watch's sound is chosen as 0 (quiet): ask Muse for the text only, no reply voice
    if (input.quiet) say("quiet " + id + ": the watch's sound is off, text only (no reply voice asked)");
    var ky = !input.quiet && !input.stress && macVoice(), kyP = null, kyT = 0;
    var vm = !input.quiet && !ky && !input.stress && (T ? !!T.voicemsg : VOICEMSG_ON && !!(m && m.daemon));
    // 9.1.46: a stress round (case B) asks nobody: the test reply comes like Muse's reading voice would
    var askFn = input.stress ? stressAsk(input.stress) : function (i, o) { return m.ask(i, o); };
    if (vm) say("voice " + id + ": Muse's voice-message voice (the watch robot voice); Muse is asked to send one with the answer");
    if (ky) say("voice " + id + ": the sheep's voice (Kyoko, made on the Mac); Muse gives the text only");
    function startKyoko(text) {
      if (!ky || kyP || !text) return;
      kyT = Date.now();
      kyP = kyoko(String(text)).then(function (b) {
        say("kyoko " + id + ": " + b.length + " bytes after " + (Date.now() - kyT) + " ms (" + (Date.now() - t0) + " ms into the turn)");
        return b;
      }, function (e) { say("kyoko " + id + " failed: " + why(e) + " (text only)"); return null; });
    }
    toWatch({ t: "thinking", id: id });
    // ---- the voice in pieces
    var pend = new Uint8Array(0), k = 0, want = PIECE_FIRST, chain = Promise.resolve(), pieceFail = null, piecesBytes = 0;
    function sendPiece(bytes, ms, last, info) {
      var n = k++, uri = pieceUri(n), tq = Date.now();
      if (n === 0) bytes = stripInfo(bytes);
      info = info || {};
      chain = chain.then(function () {
        if (pieceFail) return;
        var tp = Date.now();
        return fwrite(uri, bytes).then(function () { return promise(filetrans.push({ local: uri, remote: uri })); }).then(function () {
          piecesBytes += bytes.length;
          linkMs += ms; linkWall += Date.now() - tp;
          say("piece " + n + ": " + bytes.length + " bytes, " + ms + " ms of voice, " +
            (info.pause ? "cut in a " + info.pause + " ms pause (" + info.drop + " ms of it left out)" : (last ? "the last" : "cut inside a word (no pause near)")) + ", pushed in " + (Date.now() - tp) + " ms after " + (tp - tq) + " ms in the queue (" + (Date.now() - t0) + " ms into the turn; link " + (linkMs / Math.max(1, linkWall)).toFixed(2) + "x)");
          toWatch({ t: "audio_part", id: id, k: n, uri: uri, bytes: bytes.length, ms: ms, last: !!last, pause: info.pause || 0, drop: info.drop || 0 });
        }, function (e) { pieceFail = e; say("piece " + n + " push failed " + JSON.stringify(e)); });
      });
    }
    // 2026-12-15: Muse made the voice slower than it plays (99 KB took 40 s), so the watch ran dry
    // between pieces and it sounded like a bad phone line. Pieces now go early only while the voice comes
    // in at least RATE_OK times faster than it plays; otherwise it is all collected first and sent in
    // big pieces, which the watch link carries faster than they play.
    //
    // 2026-12-16 (9.1.18): the rule is now worked out from two speeds, both in "ms of voice per ms":
    //   a = how fast Muse makes the voice, l = how fast the watch link carries it (measured on the
    //   pieces already pushed; 1.4 before the first one, it was 1.43 = 23 KB/s for 16 KB/s MP3).
    // The voice reaches the watch at e = min(a, l). With e >= 1 it never runs dry as long as a piece is
    // at most e times the one before (it arrives within e * its length after the last one): so the
    // pieces grow by min(1.4, 0.85 e) instead of always 1.4. had a = 1.23, which the old rule
    // (a < 1.5) collected whole: the first word came 47 s into the turn instead of about 20 s.
    // With e < 1 the start waits until enough is in: the voice D (estimated from the text, ~170 ms a
    // character) plays out without a gap when D (1 - e) plus a margin has come before the start.
    var MS_PER_CHAR = 170, ttsT0 = 0, ttsMs = 0, slow = false, linkMs = 0, linkWall = 0, estMs = 0, grow = PIECE_GROW, said = false;
    function onAudio(chunk) {
      var c = chunk instanceof Uint8Array ? chunk : new Uint8Array(chunk);
      if (!ttsT0) ttsT0 = Date.now();
      pend = B.concat(pend, c);
      if (pend.length < want) return;
      var have = L.mp3Cut(pend, false).ms + ttsMs;            // voice ms received so far
      var wall = Date.now() - ttsT0 + 1;
      var a = have / wall;
      if (T && T.rateOk) a = a / T.rateOk;                    // tests: a slow Muse
      if (T && T.rateA) a = T.rateA;                          // tests: Muse at this speed
      var l = linkWall > 0 ? linkMs / linkWall : 1.4;
      var e = Math.min(a, l);
      var settled = wall > (T && (T.rateOk || T.rateA) ? 0 : 1500);
      if (settled && e < 1.05) {
        // slow: hold until D (1 - e) + 4 s is in (or all of it, if the text length is not known)
        var hold = estMs && e > 0.3 ? estMs * (1 - e) + 4000 : Infinity;
        if (!said) { said = true; say("voice comes at " + a.toFixed(2) + "x real time (link " + l.toFixed(2) + "x): " + (hold === Infinity ? "collecting it all first" : "starting when " + Math.round(hold) + " ms of " + Math.round(estMs) + " are in")); }
        if (have < hold) { slow = true; return; }
        grow = 1;
        if (slow) { slow = false; want = Math.min(PIECE_MAX, pend.length); }
      } else if (settled) grow = Math.max(1, Math.min(PIECE_GROW, 0.85 * e));
      if (slow) return;
      var lim = Math.min(want, PIECE_MAX);
      var cut = pauseCut(pend.length > PIECE_MAX ? pend.subarray(0, PIECE_MAX) : pend, lim, 0.55, 1.25);
      if (cut.cut < lim * 0.55 || !cut.ms) return;
      sendPiece(pend.slice(0, cut.cut), cut.ms, false, cut);
      ttsMs += cut.ms + cut.drop;
      pend = pend.slice(cut.next);
      want = Math.min(PIECE_MAX, Math.round(want * grow));
    }
    // 9.1.46: a voice message comes whole. it went in 2 pieces and the 2nd (79 KB) came 1.37 s
    // after the 1st had played. A push takes about VM_OV_S plus bytes / VM_RATE (25 KB 1.46 s,
    // 79 KB 3.30 s), so each piece is at most what is pushed while the one before plays:
    // (its ms - VM_OV_S) * VM_RATE bytes, cut in a pause. The rest goes as the last piece below.
    // 9.1.46: the first piece is 16 KB (about 2 s of the 64 kbps robot voice; it was 30 KB): a
    // 25-30 KB first piece took 1.0-1.5 s to push (once 4.5 s), so the voice starts about 0.5 s sooner
    var VM_FIRST = 16000, VM_OV_S = 0.7, VM_RATE = 26000;
    function sendWhole(b, id) {
      var rest = b, lim = VM_FIRST, plan = [];
      while (rest.length > lim * 1.15 && plan.length < 12) {
        var cut = pauseCut(rest.subarray(0, Math.min(rest.length, lim + 4096)), lim, 0.6, 1);
        if (!cut.cut || !cut.ms) break;
        sendPiece(rest.slice(0, cut.cut), cut.ms, false, cut);
        plan.push(cut.cut);
        rest = rest.slice(cut.next);
        lim = Math.max(16000, Math.round((cut.ms / 1000 - VM_OV_S) * VM_RATE));
      }
      say("voicemsg " + id + ": " + (plan.length + 1) + " pieces (" + plan.concat([rest.length]).join("+") + " bytes)");
      pend = rest;
    }
    askFn(input, {
      onText: function (x) {
        say("text " + id + ": " + String(x.text || "").length + " chars after " + (Date.now() - t0) + " ms");
        estMs = String(x.text || "").length * MS_PER_CHAR;
        VMST = "awake"; if (!HELD) WAKE = null;   // Muse answered, so it is awake: no late "awake" message
        toWatch({ t: "answer_text", id: id, heard: x.heard || "", text: x.text || "" });
        startKyoko(x.text);
      },
      onAudio: onAudio,
      tts: !input.quiet && !ky && !vm,
      message: vm ? VM_NOTE : "",
    }).then(function (r) {
      if (vm) {
        return museVoiceMsg(m, id, t0).then(function (b) {
          if (b && b.length) {
            var s3 = stripId3(b instanceof Uint8Array ? b : new Uint8Array(b));
            if (s3.tag) say("voicemsg " + id + ": a " + s3.tag + "-byte ID3 tag left out");
            r.mp3 = s3.b; sendWhole(s3.b, id);
          }
          return r;
        }, function (e) {
          // no other voice in its place: one voice only, so text only
          say("voicemsg " + id + ": " + why(e) + "; text only");
          return r;
        });
      }
      if (!ky) return r;
      startKyoko(r.text);
      return (kyP || Promise.resolve(null)).then(function (b) {
        if (b && b.length) { r.mp3 = b; onAudio(b); }
        return r;
      });
    }).then(function (r) {
      var mp3 = r.mp3 ? new Uint8Array(r.mp3) : null;
      say("answer " + id + ": " + String(r.text || "").length + " chars, mp3 " + (mp3 ? mp3.length : 0) + " bytes, " + (Date.now() - t0) + " ms" +
        (r.timing ? " timing " + JSON.stringify(r.timing) : ""));
      toWatch({ t: "answer", id: id, heard: r.heard || "", text: r.text || "", ms: r.ms || (Date.now() - t0), audio: !!mp3, pieces: true });
      if (!mp3) { busy = false; return; }
      gainLine(id, mp3);
      // what is left: in pieces of up to PIECE_MAX, cut on frames; the last one says last
      if (pend.length) while (pend.length) {
        var fin = pend.length <= PIECE_MAX;
        var c2 = fin ? { cut: pend.length, next: pend.length, ms: L.mp3DurationMs(pend).ms, drop: 0, pause: 0 } : pauseCut(pend.subarray(0, PIECE_MAX), PIECE_MAX, 0.6, 1);
        if (!c2.cut) { c2 = { cut: pend.length, next: pend.length, ms: L.mp3DurationMs(pend).ms, drop: 0, pause: 0 }; fin = true; }
        sendPiece(pend.slice(0, c2.cut), c2.ms, fin, c2);
        pend = pend.slice(c2.next);
      }
      else if (k) { toWatch({ t: "audio_part", id: id, k: k, uri: "", bytes: 0, ms: 0, last: true }); k++; }
      chain.then(function () {
        if (pieceFail) toWatch({ t: "audio_fail", id: id, why: String((pieceFail && (pieceFail.message || pieceFail.code)) || pieceFail).slice(0, 60) });
        else say("all " + k + " pieces pushed (" + piecesBytes + " of " + mp3.length + " bytes) " + (Date.now() - t0) + " ms into the turn");
      }).then(function () { busy = false; }, function () { busy = false; });
    }, function (e) {
      busy = false;
      say("turn " + id + " failed: " + why(e));
      // the socket refused with error 13 while the API answers: Muse itself is asleep (2026-12-13
      // and 2026-12-15; it answered again right after a message in the Muse app)
      var asleep = ASLEEP_RE.test(why(e));
      if (asleep) VMST = "asleep";
      if (asleep && !again) {
        // keep the question (the WAV stays in memory, ~160 KB at most) and ask it when Muse wakes
        toWatch({ t: "error", id: id, why: why(e).slice(0, 120), asleep: true, held: true, holdS: Math.round(HOLD_MS / 1000) });
        wakeLoop({ id: id, input: input });
        return;
      }
      toWatch({ t: "error", id: id, why: why(e).slice(0, 120), asleep: asleep });
    });
  }


  // ---- the call probe (vend with call:true): the question in a realtime voice call
  // The reply comes as 24 kHz PCM; the watch gets 8 kHz 16-bit mono WAV pieces: a low-pass FIR (31-tap
  // Hamming-windowed sinc, cut at 3.4 kHz, unity gain at DC), then every 3rd sample. One filter state runs
  // across the whole call, so the pieces join without a click and add up to a third of the samples.
  var DS_TAPS = 31, DS_H = null, CALL_FIRST = 12000, CALL_PIECE = 24000;   // pieces: 1.5 s, then 3 s (8 kHz samples)
  function dsCoefs() {
    if (DS_H) return DS_H;
    var h = [], sum = 0, M = (DS_TAPS - 1) / 2, fc = 3400 / 24000;
    for (var n = 0; n < DS_TAPS; n++) {
      var x = n - M, sinc = x === 0 ? 2 * fc : Math.sin(2 * Math.PI * fc * x) / (Math.PI * x);
      var w = 0.54 - 0.46 * Math.cos(2 * Math.PI * n / (DS_TAPS - 1));
      h.push(sinc * w); sum += sinc * w;
    }
    for (var j = 0; j < DS_TAPS; j++) h[j] /= sum;
    DS_H = h;
    return h;
  }
  function downState() { return { ring: new Int16Array(DS_TAPS), pos: 0, phase: 0 }; }
  // 24 kHz samples (Int16Array) -> 8 kHz samples, written as 16-bit LE into sk.buf at sk.o; sk.full() is
  // called whenever sk.buf is full (it hands the piece on and gives sk a new buf and o = 0)
  function downInto(st, pcm, sk) {
    var h = dsCoefs(), ring = st.ring;
    for (var i = 0; i < pcm.length; i++) {
      ring[st.pos] = pcm[i]; st.pos = st.pos + 1 === DS_TAPS ? 0 : st.pos + 1;
      if (++st.phase < 3) continue;
      st.phase = 0;
      var acc = 0, p = st.pos;                       // the oldest sample first (the filter is symmetric)
      for (var k = 0; k < DS_TAPS; k++) { acc += h[k] * ring[p]; p = p + 1 === DS_TAPS ? 0 : p + 1; }
      var v = Math.round(acc); if (v > 32767) v = 32767; else if (v < -32768) v = -32768;
      sk.buf[sk.o] = v & 255; sk.buf[sk.o + 1] = (v >> 8) & 255; sk.o += 2;
      if (sk.o >= sk.buf.length) sk.full();
    }
  }
  function callPieceUri(k) { return "internal://files/muse_call_p" + (k % PIECE_FILES) + ".wav"; }
  function runCall(id, input, tries) {
    var m = md();
    if (!m && (tries || 0) < 16) { setTimeout(function () { runCall(id, input, (tries || 0) + 1); }, 500); return; }
    if (!m || typeof m.call !== "function") { runTurn(id, input); return; }   // no randomness yet / an older library: the normal turn says why
    if (HELD && HELD.id !== id) { say("held " + HELD.id + " replaced by " + id); toWatch({ t: "held_drop", id: HELD.id }); HELD = null; }
    if (!m.status().paired) { toWatch({ t: "error", id: id, why: "not paired on the phone" }); return; }
    if (busy) { toWatch({ t: "error", id: id, why: "busy" }); return; }
    busy = true;
    keepAwake(KA_TURN_MS, "a call");
    var t0 = Date.now();
    say("call " + id + ": asking in a realtime voice call" + (input.quiet ? " (the watch's sound is off: no reply voice to the watch)" : ""));
    toWatch({ t: "thinking", id: id });
    var ds = downState(), k = 0, chain = Promise.resolve(), pieceFail = null, piecesBytes = 0, outMs = 0;
    var textSent = false, live = false;
    function sendPiece(pcmBytes, last) {
      var n = k++, uri = callPieceUri(n), samples = pcmBytes.length >> 1, ms = Math.round(samples / 8), wav = L.wavFromPcm(pcmBytes, { rate: 8000 }), tq = Date.now();
      outMs += ms;
      chain = chain.then(function () {
        if (pieceFail) return;
        var tp = Date.now();
        return fwrite(uri, wav).then(function () { return promise(filetrans.push({ local: uri, remote: uri })); }).then(function () {
          piecesBytes += wav.length;
          say("call piece " + n + ": " + wav.length + " bytes, " + ms + " ms of voice" + (last ? ", the last" : "") + ", pushed in " + (Date.now() - tp) + " ms after " + (tp - tq) + " ms in the queue (" + (Date.now() - t0) + " ms into the call)");
          toWatch({ t: "audio_part", id: id, k: n, uri: uri, bytes: wav.length, ms: ms, last: !!last, pause: 0, drop: 0 });
        }, function (e) { pieceFail = e; say("call piece " + n + " push failed " + JSON.stringify(e)); });
      });
    }
    // the piece being filled: ~1.5 s first, then ~3 s (only this one piece of the reply is held here)
    var sk = { buf: new Uint8Array(CALL_FIRST * 2), o: 0, full: function () { sendPiece(sk.buf.slice(0, sk.o), false); sk.buf = new Uint8Array(CALL_PIECE * 2); sk.o = 0; } };
    function textNow(t) {
      if (textSent) return;
      textSent = true;
      toWatch({ t: "answer_text", id: id, heard: "", text: t || "（通話の試験）" });
    }
    m.call(input.wav, {
      onEvent: function (type) {
        if (type === "hatch.voice.session" && !live) { live = true; VMST = "awake"; if (!HELD) WAKE = null; }
      },
      onAudio: function (pcm) {
        if (input.quiet) return;
        downInto(ds, pcm, sk);
      },
      onText: function (t, info) {
        if (info && info.role === "assistant" && info.final && t) textNow(t);   // the text is never logged
      },
    }).then(function (r) {
      var tm = r.timing || {};
      say("call " + id + ": opened in " + tm.open_ms + " ms (+" + tm.connect_ms + " ms before), first server event after " + tm.first_event_ms + " ms, live after " + tm.live_ms + " ms, call " + r.callId);
      say("call " + id + ": first reply audio " + (tm.first_audio_after_speech_ms != null ? tm.first_audio_after_speech_ms + " ms after the last speech sample went up" : "never") +
        " (question " + r.speechMs + " ms, " + r.framesSent + " appends); reply audio " + r.audioMs + " ms in " + r.audioDeltas + " deltas (" + r.silenceDropped + " quiet keepalives, " + r.audioBadFormat + " bad, " + r.audioDuplicate + " duplicate left out)");
      if (sk.o) { var rest = sk.buf.slice(0, sk.o); sk.o = 0; sendPiece(rest, true); }
      else if (k) { toWatch({ t: "audio_part", id: id, k: k, uri: "", bytes: 0, ms: 0, last: true, pause: 0, drop: 0 }); k++; }
      var text = r.text || "（通話の試験）";
      textNow(text);
      toWatch({ t: "answer", id: id, heard: "", text: text, ms: outMs || r.audioMs || (Date.now() - t0), audio: k > 0, pieces: true });
      say("call " + id + ": " + k + " pieces (" + outMs + " ms at 8 kHz), ended (" + r.reason + "), end-call " + (r.endConfirmed ? "confirmed" : "NOT confirmed") +
        (r.endStatus != null ? " (HTTP " + r.endStatus + ")" : "") + ", " + String(r.text || "").length + " chars of text, " + (Date.now() - t0) + " ms in all");
      chain.then(function () {
        if (pieceFail) toWatch({ t: "audio_fail", id: id, why: String((pieceFail && (pieceFail.message || pieceFail.code)) || pieceFail).slice(0, 60) });
        else if (k) say("call " + id + ": all " + k + " pieces pushed (" + piecesBytes + " bytes) " + (Date.now() - t0) + " ms into the call");
      }).then(function () { busy = false; }, function () { busy = false; });
    }, function (e) {
      busy = false;
      say("call " + id + " not live: " + why(e) + (e && e.status ? " (HTTP " + e.status + ")" : "") + (e && e.asleep ? " (Muse asleep)" : "") +
        (e && e.code ? " (error " + e.code + ")" : "") + ", end-call " + (e && e.endConfirmed ? "confirmed" : "not confirmed") + ", after " + (Date.now() - t0) + " ms: asking as a voice note");
      runTurn(id, input);   // the user still gets an answer; a sleeping Muse is held there as before
    });
  }

  // ---- messages from the watch
  function onWatch(raw) {
    var o;
    try { o = typeof raw === "string" ? JSON.parse(raw) : raw; } catch (e) { say("not JSON from watch: " + String(raw).slice(0, 60)); return; }
    if (!o || !o.t) return;
    if (o.rand) watchEntropy(o.rand);
    switch (o.t) {
      case "hello":
        say("hello from watch " + (o.v || "?"));
        KA.shownAt = Date.now(); keepAwake(shownHoldMs(o), "the app opened");
        toWatch(statusMsg());
        warm("the app opened");      // finds a sleeping Muse before the first question
        break;
      case "shown":                  // 9.1.25: the app came to the screen again (the script kept running)
        KA.shownAt = Date.now(); keepAwake(shownHoldMs(o), "the app is shown");
        warm("the app was shown");
        break;
      case "hidden": {
        var hs = Math.max(0, Math.min(KA_MAX_MS / 1000, Number(o.holdS) || KA_HOLD_MS / 1000));
        KA.hiddenAt = Date.now(); keepAwake(hs * 1000, "after the app was hidden");
        say("keepawake: the app was hidden; holding up to " + Math.round(hs) + " s (best effort: iOS may freeze WearPro)");
        break;
      }
      case "nudge":                  // the message itself wakes WearPro; 9.1.25: shown:1 also holds
        NUDGES++;
        if (o.shown) { KA.shownAt = Date.now(); keepAwake(shownHoldMs(o), "the app is shown"); }
        break;
      case "ident": {
        var m = md();
        if (!m) { toWatch({ t: "ident_bad", why: "no strong randomness yet" }); break; }
        var r = m.setup(o.id || null);   // validates; saves through store.set (file + storage)
        if (!r.ok) { say("identity refused: " + r.error); toWatch({ t: "ident_bad", why: String(r.error).slice(0, 80) }); break; }
        persistIdentity(store.get(IDENT_KEY), "handover");
        // confirm only when the file holds the same refresh token (read back; the token is not logged)
        setTimeout(function () {
          loadIdentity().then(function (back) {
            var cur = store.get(IDENT_KEY);
            var okFile = !!(back && cur && back.refresh_token === cur.refresh_token);
            say("identity handed over for " + r.node_id + ", file " + (okFile ? "verified" : "NOT verified"));
            toWatch({ t: "ident_ok", node: r.node_id, file: okFile });
          });
        }, 300);
        break;
      }
      case "vstart": {
        // parts can come before vstart (messages are not always in order): keep what is already here
        var v0 = V[o.id] || (V[o.id] = { got: [], t0: Date.now() });
        v0.rate = o.rate || 8000; v0.bytes = o.bytes || 0; v0.parts = o.parts || 0; v0.enc = o.enc || "pcm16"; v0.stream = !!o.stream;
        break;
      }
      case "vpart": {
        var v = V[o.id] || (V[o.id] = { got: [], t0: Date.now(), rate: 8000, enc: "ulaw", stream: true, parts: 0 });
        try { v.got[o.i] = jsB64Decode(o.b64); } catch (e) { say("bad part " + o.i); }
        break;
      }
      case "vend": onVoiceEnd(o); break;
      case "text": runTurn(o.id, { text: String(o.text || ""), quiet: !!o.quiet }); break;
      case "ping": { var s = statusMsg(); s.t = "pong"; toWatch(s); break; }
      case "drop_held": if (HELD) { say("held " + HELD.id + " dropped by the watch"); HELD = null; } WAKE = null; break;
      case "warm": keepAwake(KA_TURN_MS, "recording"); warm("the watch is recording"); break;
      default: say("unknown message " + o.t);
    }
  }

  // ---- start
  say("up " + VER + " (" + (typeof MuseDirectLib !== "undefined" ? "museDirect " + L.VERSION : "no lib") + ")");
  var srv = server.create();
  srv.route("server-msg", function (m) { try { onWatch(m); } catch (e) { say("handler threw " + why(e)); } return "ok"; });
  srv.route("exit", function () { say("exit route called"); return "ok"; });
  loadIdentity().then(function (id) {
    if (id) { MEM[IDENT_KEY] = JSON.stringify(id); lastSaved = MEM[IDENT_KEY]; say("identity found in the phone file (" + id.node_id + ")"); }
    else say("no identity on the phone yet");
    return loadWake();
  }).then(function (w) {
    if (w && w.floor) say("vm wake: earlier waits loaded (floor +" + Math.max(0, Math.round((w.floor - Date.now()) / 1000)) + " s)");
    return phoneKeyEntropy();
  }).then(function () {
    if (ENT.strong) md();
    warm("start");
    toWatch(statusMsg());      // the watch hands the pairing over when this says paired:false and ready:true
  });
  if (T && T.stressMp3) { STRESS_MP3 = T.stressMp3; T.stressRun = stressRun; }
  return { onWatch: onWatch, status: statusMsg, _ent: ENT };
})();
