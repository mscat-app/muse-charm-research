// Phone probe 3 (2026-12-14): does this script keep running after the watch app closes? Plus TLS (wss) check.
var PKG = "com.xfaith.woodenfish";
var MAC = "http://YOUR-MAC-LAN-IP:8770/log";
var server = require("@system.server"); server = server.default || server;
var mc = require("@system.messageChannel"); mc = mc.default || mc;
var fetchM = require("@system.fetch"); fetchM = fetchM.default || fetchM;
var wsf = require("@system.websocketfactory"); wsf = wsf.default || wsf;
var T0 = Date.now();
function say(s) {
  try { fetchM.fetch({ url: MAC, method: "POST", header: { "Content-Type": "text/plain; charset=utf-8" }, data: "phone3: +" + Math.round((Date.now() - T0) / 1000) + "s " + s }).then(function () {}, function () {}); } catch (e) {}
}
say("up");
var n = 0;
setInterval(function () { n++; say("alive " + n); }, 20000);
setTimeout(function () {
  try {
    var ws = wsf.create({ url: "wss://echo.websocket.org/", header: {} });
    ws.onopen = function () { say("wss echo open"); try { ws.send({ data: "phone3-tls-hello" }); } catch (e) { say("wss send threw " + e); } };
    ws.onmessage = function (m) { say("wss echo message " + String(m && m.data).slice(0, 50)); };
    ws.onerror = function (e) { say("wss echo error " + JSON.stringify(e)); };
    ws.onclose = function (c) { say("wss echo close " + JSON.stringify(c)); };
    setTimeout(function () { try { ws.close({ code: 1000, reason: "bye" }); } catch (e) {} }, 6000);
  } catch (e) { say("wss create threw " + e); }
}, 1000);
var s = server.create();
s.route("server-msg", function (m) { say("got from watch: " + String(m).slice(0, 80)); try { mc.send({ receiver: PKG, topic: "server-worker", message: "phone3 echo" }); } catch (e) {} });
s.route("exit", function () { say("exit route called"); });
