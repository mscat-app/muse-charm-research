// CPU-ish cost of one turn, measured in Node (same V8 engine and WebCrypto API
// shape as workerd; workerd itself freezes timers during CPU work, so it can't
// time itself). Runs the relay's own LinkSession + sendAndWait against
// test/fake_muse.py. Usage: node test/bench_node.mjs [turns]
import { spawn } from "node:child_process";
import { createServer } from "node:net";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import { readFileSync, writeFileSync, mkdtempSync, mkdirSync } from "node:fs";
import { execFileSync } from "node:child_process";
import { performance } from "node:perf_hooks";
import { LinkSession, noiseUrl } from "../src/link.js";
import { sendAndWait } from "../src/converse.js";
import * as N from "../src/noise.js";

const here = dirname(fileURLToPath(import.meta.url));
const root = join(here, "..");
const SDK = process.env.MUSE_SDK_DIR || join(root, "../../third_party/muse-gadget-sdk");
const PY = process.env.MUSE_SDK_PYTHON || join(root, "../../venv-gadget/bin/python");
const TURNS = Number(process.argv[2] || 10);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const cpu = () => { const u = process.cpuUsage(); return (u.user + u.system) / 1000; };

async function freePort() {
  for (;;) {
    const p = await new Promise((res) => { const s = createServer(); s.listen(0, "127.0.0.1", () => { const q = s.address().port; s.close(() => res(q)); }); });
    if (![8765, 8766, 8178].includes(p)) return p;
  }
}

function nodeConnect(url, headers) {
  return new Promise((resolve, reject) => {
    const ws = new WebSocket(url, { headers });
    ws.binaryType = "arraybuffer";
    const a = { onmessage: null, onclose: null, send: (b) => ws.send(b), close: () => ws.close() };
    ws.onopen = () => resolve(a);
    ws.onerror = () => reject(new Error("ws error"));
    ws.onmessage = (ev) => a.onmessage && a.onmessage(typeof ev.data === "string" ? ev.data : new Uint8Array(ev.data));
    ws.onclose = () => a.onclose && a.onclose("closed");
  });
}

const [hp, wp] = [await freePort(), await freePort()];
const tmp = process.env.E2E_TMP || join(process.env.TMPDIR || "/tmp", "muse-relay-e2e");
mkdirSync(tmp, { recursive: true });
const dir = mkdtempSync(join(tmp, "bench-"));
// 2.4 s synthetic tone reply MP3
{
  const rate = 24000, n = rate * 2.4, pcm = Buffer.alloc(n * 2);
  for (let i = 0; i < n; i++) pcm.writeInt16LE(Math.round(8000 * Math.sin((2 * Math.PI * 440 * i) / rate)), i * 2);
  const h = Buffer.alloc(44);
  h.write("RIFF", 0); h.writeUInt32LE(36 + pcm.length, 4); h.write("WAVE", 8); h.write("fmt ", 12); h.writeUInt32LE(16, 16);
  h.writeUInt16LE(1, 20); h.writeUInt16LE(1, 22); h.writeUInt32LE(rate, 24); h.writeUInt32LE(rate * 2, 28); h.writeUInt16LE(2, 32); h.writeUInt16LE(16, 34);
  h.write("data", 36); h.writeUInt32LE(pcm.length, 40);
  writeFileSync(join(dir, "t.wav"), Buffer.concat([h, pcm]));
  execFileSync("lame", ["--quiet", "-m", "m", "-b", "48", join(dir, "t.wav"), join(dir, "t.mp3")]);
}
const fake = spawn(PY, [join(here, "fake_muse.py"), "--http-port", String(hp), "--ws-port", String(wp)], {
  env: { ...process.env, PYTHONPATH: join(SDK, "linux/src") }, cwd: here, stdio: ["ignore", "pipe", "pipe"], detached: true });
try {
  await new Promise((res, rej) => { let o = ""; fake.stdout.on("data", (d) => { o += d; if (/ws ready/.test(o)) res(); }); fake.on("exit", () => rej(new Error("fake exited"))); });
  await fetch(`http://127.0.0.1:${hp}/_control`, { method: "POST", body: JSON.stringify({ vm_token: "bench-vm", tts_mp3: join(dir, "t.mp3") }) });

  // 1) Crypto alone.
  let t = performance.now(), c = cpu();
  const HS = 20;
  for (let i = 0; i < HS; i++) {
    const ini = new N.NoiseXXInitiator(); await ini.initialize();
    const r = new N.NoiseXXInitiator(); await r.initialize(); // stand-in work: keygen + hashing
    await ini.writeMessage1();
    await N.generateKeyPair(); await N.generateKeyPair();
  }
  const keyCpu = (cpu() - c) / HS;
  const send = new N.CipherState(); await send.initializeKey(new Uint8Array(32));
  const tr = new N.NoiseTransport(send, send);
  const body = new Uint8Array(16 * 1024);
  c = cpu(); t = performance.now();
  const FR = 500;
  for (let i = 0; i < FR; i++) await tr.httpRequest("POST", "/chat/stream", { body }).frames;
  const frameCpu = (cpu() - c) / FR;

  // 2) Whole turns against the fake (handshake + register on the first).
  const link = new LinkSession({ url: noiseUrl(`ws://127.0.0.1:${wp}`, "vm-test-1"), vmToken: "bench-vm", connect: nodeConnect,
    device: { nodeId: "gadget-abcdef", displayName: "Bench", version: "0.1.0", modelId: "dtno1-watch-relay", modelName: "Bench" } });
  c = cpu(); t = performance.now();
  await link.open();
  const openCpu = cpu() - c, openWall = performance.now() - t;
  const rows = [];
  for (let i = 0; i < TURNS; i++) {
    const c0 = cpu(), t0 = performance.now();
    const res = await sendAndWait(link, () => link.sendChat("ベンチ", { outputModality: "voice", device: "mcu-wearable" }), null, Date.now() + 20000);
    const mp3 = await link.fetchTts([...res.turn.replies.keys()][0]);
    rows.push({ cpu: cpu() - c0, wall: performance.now() - t0, bytes: mp3.length, ok: !!res.reply });
    await sleep(50);
  }
  link.close();
  const avg = (k) => rows.reduce((s, r) => s + r[k], 0) / rows.length;
  console.log(JSON.stringify({
    node: process.version,
    x25519_keygen_and_hash_ms_cpu: +keyCpu.toFixed(3),
    encrypt_16KiB_request_ms_cpu: +frameCpu.toFixed(3),
    open_session_ms: { cpu: +openCpu.toFixed(1), wall: +openWall.toFixed(1) },
    turn_ms_avg: { cpu: +avg("cpu").toFixed(1), wall: +avg("wall").toFixed(1), turns: rows.length, all_ok: rows.every((r) => r.ok), tts_bytes: rows[0].bytes },
    note: "cpu = process user+system time for the whole Node process (relay code + Node's WebSocket client); wall includes the fake's ~50 ms answer delay and the 3 s/0.5 s MuseTurn rules are NOT hit because the fake sends task.status completed",
  }, null, 1));
} finally {
  try { process.kill(-fake.pid, "SIGTERM"); } catch { /* gone */ }
}
