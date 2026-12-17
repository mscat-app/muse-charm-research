// Phone-side probe (runs inside WearPro, started by the watch app's server.start()).
// Same module set the store's translate app uses on the phone. It reports what this runtime offers
// (WebSocket? require? crypto? speed) to the Mac log receiver and back to the watch. No secrets.
import server from "@system.server";
import mc from "@system.messageChannel";
import fetch from "@system.fetch";
import file from "@system.file";
import cipher from "@system.cipher";
import filetrans from "@system.filetrans";

const MAC = "http://YOUR-MAC-LAN-IP:8770/log";
const WS = "ws://YOUR-MAC-LAN-IP:8767/phone-probe";
const lines = [];
function say(s) {
  const line = "phone: " + s;
  lines.push(line);
  try { console.log(line); } catch (e) {}
  try { fetch.fetch({ url: MAC, method: "POST", header: { "Content-Type": "text/plain; charset=utf-8" }, data: line }).then(() => {}, () => {}); } catch (e) {}
  try { mc.send({ receiver: packageName, topic: "server-worker", message: line }); } catch (e) {}
}
function t(f) { try { return f(); } catch (e) { return "err:" + e; } }
function keys(o) { const r = []; try { for (const k in o) r.push(k); } catch (e) {} try { Object.getOwnPropertyNames(o).forEach((k) => { if (r.indexOf(k) < 0) r.push(k); }); } catch (e) {} return r.join(","); }

say("up, package " + t(() => packageName));
say("types " + JSON.stringify({
  WebSocket: t(() => typeof WebSocket), XMLHttpRequest: t(() => typeof XMLHttpRequest), fetchGlobal: t(() => typeof globalThis.fetch),
  require: t(() => typeof require), crypto: t(() => typeof crypto), subtle: t(() => typeof (crypto && crypto.subtle)),
  getRandomValues: t(() => typeof (crypto && crypto.getRandomValues)), TextEncoder: t(() => typeof TextEncoder),
  atob: t(() => typeof atob), BigInt: t(() => typeof BigInt), setTimeout: t(() => typeof setTimeout),
  navigator: t(() => typeof navigator === "object" ? String(navigator.userAgent).slice(0, 120) : typeof navigator),
}));
say("globals " + t(() => keys(globalThis)).slice(0, 500));
say("modules server[" + keys(server) + "] mc[" + keys(mc) + "] fetch[" + keys(fetch) + "] file[" + keys(file) + "] cipher[" + keys(cipher) + "] filetrans[" + keys(filetrans) + "]");
if (typeof require === "function") {
  for (const m of ["@system.websocketfactory", "@system.websocket", "@system.network", "@system.request", "@system.crypto", "@system.storage"]) {
    say("require " + m + " -> " + t(() => keys(require(m)) || "(empty)"));
  }
}
{
  const t0 = Date.now(); let x = 0;
  for (let i = 0; i < 2000000; i++) x = (x * 31 + i) | 0;
  say("speed: 2M loop steps in " + (Date.now() - t0) + " ms (" + (x & 1) + ")");
}
if (typeof WebSocket === "function") {
  try {
    const ws = new WebSocket(WS);
    try { ws.binaryType = "arraybuffer"; } catch (e) {}
    ws.onopen = () => { say("ws open"); try { ws.send("phone-hello"); ws.send(new Uint8Array([0xb9, 1, 2, 3]).buffer); } catch (e) { say("ws send threw " + e); } };
    ws.onmessage = (ev) => say("ws message " + (typeof ev.data) + " " + (ev.data && (ev.data.byteLength != null ? ev.data.byteLength + " bytes" : String(ev.data).slice(0, 60))));
    ws.onerror = (ev) => say("ws error " + t(() => JSON.stringify(ev)).slice(0, 120));
    ws.onclose = (ev) => say("ws close " + t(() => ev.code + " " + ev.reason));
    setTimeout(() => { try { ws.close(); } catch (e) {} }, 6000);
  } catch (e) { say("ws threw " + e); }
}
const s = server.create();
s.route("server-msg", (m) => { say("got from watch: " + t(() => JSON.stringify(m)).slice(0, 200)); });
s.route("exit", () => { say("exit"); });
say("routes ready");
