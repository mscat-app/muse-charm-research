
// ---- phone probe 2 (2026-12-14): speed of our pure-JS crypto, websocketfactory, phone -> watch
var PKG = "com.xfaith.woodenfish";
var MAC = "http://YOUR-MAC-LAN-IP:8770/log";
var server = require("@system.server"); server = server.default || server;
var mc = require("@system.messageChannel"); mc = mc.default || mc;
var fetchM = require("@system.fetch"); fetchM = fetchM.default || fetchM;
var wsf = require("@system.websocketfactory"); wsf = wsf.default || wsf;
function say(s) {
  var line = "phone2: " + s;
  try { fetchM.fetch({ url: MAC, method: "POST", header: { "Content-Type": "text/plain; charset=utf-8" }, data: line }).then(function () {}, function () {}); } catch (e) {}
}
function t(f) { try { return f(); } catch (e) { return "err:" + e; } }
say("up; wsf keys " + t(function () { return Object.keys(wsf).join(","); }));
try { var r = mc.send({ receiver: PKG, topic: "server-worker", message: "phone2 hello to watch" }); say("mc.send -> " + t(function () { return JSON.stringify(r); })); if (r && r.then) r.then(function (x) { say("mc.send resolved " + JSON.stringify(x)); }, function (e) { say("mc.send rejected " + JSON.stringify(e)); }); } catch (e) { say("mc.send threw " + e); }
setTimeout(function () {
  try {
    var NC = MuseDirectLib.NoiseCrypto;
    var a = new Uint8Array(32), b = new Uint8Array(32);
    for (var i = 0; i < 32; i++) { a[i] = i * 7 + 1; b[i] = i * 13 + 5; }
    var t0 = Date.now(); var pub = NC.scalarMult(a, NC.scalarMult(b, (function () { var g = new Uint8Array(32); g[0] = 9; return g; })())); var t1 = Date.now();
    say("x25519: 2 scalar mults in " + (t1 - t0) + " ms");
    var key = new Uint8Array(32), nonce = new Uint8Array(12), pt = new Uint8Array(81920);
    var g = new NC.Gcm(key); t0 = Date.now(); var ct = g.seal(nonce, new Uint8Array(0), pt); t1 = Date.now();
    say("aes-gcm: 80 KB in " + (t1 - t0) + " ms (" + ct.length + ")");
    t0 = Date.now(); NC.sha256(pt); say("sha256: 80 KB in " + (Date.now() - t0) + " ms");
  } catch (e) { say("crypto threw " + e + " " + String(e && e.stack).slice(0, 200)); }
}, 500);
function wsTry(name, url, header, sends) {
  try {
    var ws = wsf.create({ url: url, header: header || {} });
    var t0 = Date.now();
    ws.onopen = function () { say(name + " open +" + (Date.now() - t0) + "ms"); (sends || []).forEach(function (d) { try { ws.send({ data: d }); } catch (e) { say(name + " send threw " + e); } }); };
    ws.onmessage = function (m) { var d = m && m.data; say(name + " message " + (typeof d) + " " + (d && d.byteLength != null ? d.byteLength + " bytes first " + new Uint8Array(d)[0] : String(d).slice(0, 40)) + " isBinary " + (m && m.isBinary)); };
    ws.onerror = function (e) { say(name + " error " + t(function () { return JSON.stringify(e); })); };
    ws.onclose = function (c) { say(name + " close " + t(function () { return JSON.stringify(c); })); };
    setTimeout(function () { try { ws.close({ code: 1000, reason: "bye" }); } catch (e) { try { ws.close(); } catch (x) {} } }, 8000);
  } catch (e) { say(name + " create threw " + e); }
}
setTimeout(function () {
  var full = new Uint8Array(257); for (var i = 0; i < 257; i++) full[i] = i & 255; full[0] = 0xb6;
  var small = new Uint8Array(32); for (var j = 0; j < 32; j++) small[j] = j; small[0] = 0xb9;
  wsTry("wsMac", "ws://YOUR-MAC-LAN-IP:8767/phone-wsf", {}, ["phone-hello", small.buffer, full.buffer]);
}, 1500);
setTimeout(function () { wsTry("wsHatch", "wss://hatch.metaaivm.com/v1/noise", {}, []); }, 3000);
var s2 = server.create();
s2.route("server-msg", function (m) { say("got from watch: " + String(m).slice(0, 120)); try { mc.send({ receiver: PKG, topic: "server-worker", message: "phone2 echo " + String(m).slice(0, 60) }); } catch (e) { say("echo threw " + e); } });
say("routes ready");
