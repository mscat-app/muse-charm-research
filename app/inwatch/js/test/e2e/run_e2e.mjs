// End-to-end in the Glyphix emulator:
//   fake Muse (fake_muse.py, the SDK's own Python Noise responder + codecs)
//   <- @system.fetch / @system.websocketfactory <- lab app com.museling.inwatchlab
//   running museDirect.ask({ text: 'こんにちは' }) from dist/musedirect.iife.js.
//
//   node test/e2e/run_e2e.mjs [--second-turn] [--slice N]   (N = X25519 ladder steps per setTimeout slice, default 16)
//
// Env: MUSE_PY (python with `websockets`), MUSE_SDK_SRC (SDK linux/src for PYTHONPATH),
//      GX_BIN (Glyphix toolchain bin dir). Everything binds to 127.0.0.1; all
//      tokens are made up here. Kills only the processes it started.
import { spawn, spawnSync, execFileSync } from "node:child_process";
import { readFileSync, writeFileSync, mkdirSync, existsSync } from "node:fs";
import { createServer } from "node:net";
import { createHash } from "node:crypto";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const ROOT = join(here, "../..");
const BUILD = join(here, "build");
const LAB = join(ROOT, "lab/app");
const DT = join(ROOT, "../../..");
const PY = process.env.MUSE_PY || join(DT, "venv-gadget/bin/python");
const SDK_SRC = process.env.MUSE_SDK_SRC || join(DT, "third_party/muse-gadget-sdk/linux/src");
const SECOND = process.argv.includes("--second-turn");
const SLICE = (() => { const i = process.argv.indexOf("--slice"); return i > 0 ? Number(process.argv[i + 1]) : 16; })();
const FORBIDDEN = new Set([8765, 8766, 8178, 7768, 14200, 14201]);
mkdirSync(BUILD, { recursive: true });
const sha = (b) => createHash("sha256").update(b).digest("hex");
const wait = (ms) => new Promise((r) => setTimeout(r, ms));

async function freePort() {
  for (;;) {
    const p = await new Promise((res, rej) => { const s = createServer(); s.listen(0, "127.0.0.1", () => { const { port } = s.address(); s.close(() => res(port)); }); s.on("error", rej); });
    if (!FORBIDDEN.has(p)) return p;
  }
}

function makeMp3() {
  // 2.4 s 440 Hz tone, 24 kHz mono, encoded with lame (any MP3 works: the test compares bytes).
  const out = join(BUILD, "tts_fixture.mp3");
  if (existsSync(out)) return out;
  const rate = 24000, n = Math.round(rate * 2.4);
  const wav = Buffer.alloc(44 + n * 2);
  wav.write("RIFF", 0); wav.writeUInt32LE(36 + n * 2, 4); wav.write("WAVEfmt ", 8); wav.writeUInt32LE(16, 16);
  wav.writeUInt16LE(1, 20); wav.writeUInt16LE(1, 22); wav.writeUInt32LE(rate, 24); wav.writeUInt32LE(rate * 2, 28);
  wav.writeUInt16LE(2, 32); wav.writeUInt16LE(16, 34); wav.write("data", 36); wav.writeUInt32LE(n * 2, 40);
  for (let i = 0; i < n; i++) wav.writeInt16LE(Math.round(8000 * Math.sin(2 * Math.PI * 440 * i / rate)), 44 + i * 2);
  writeFileSync(join(BUILD, "tts_fixture.wav"), wav);
  execFileSync("lame", ["--quiet", "-m", "m", "-b", "48", join(BUILD, "tts_fixture.wav"), out]);
  return out;
}

async function http(port, method, path, body) {
  const r = await fetch(`http://127.0.0.1:${port}${path}`, { method, body: body ? JSON.stringify(body) : undefined });
  return r.json();
}

async function main() {
  execFileSync("node", [join(ROOT, "tools/bundle.mjs")], { stdio: "inherit" });
  const mp3Path = makeMp3();
  const mp3 = readFileSync(mp3Path);
  const httpPort = await freePort();
  const wsPort = await freePort();
  const fake = spawn(PY, [join(here, "fake_muse.py"), "--http-port", String(httpPort), "--ws-port", String(wsPort)], {
    env: Object.assign({}, process.env, { PYTHONPATH: SDK_SRC }), stdio: ["ignore", "pipe", "pipe"],
  });
  let fakeOut = "";
  fake.stdout.on("data", (d) => { fakeOut += d; });
  fake.stderr.on("data", (d) => { fakeOut += d; });
  const killFake = () => { try { fake.kill("SIGTERM"); } catch (e) { /* gone */ } };
  process.on("exit", killFake);
  for (let i = 0; i < 100 && !/ws ready/.test(fakeOut); i++) await wait(100);
  if (!/ws ready/.test(fakeOut)) throw new Error("fake did not start: " + fakeOut);

  // Server-side truth. The watch starts with a STALE access token, so it must
  // see 401 on fetch_vms, refresh (rotating tokens), persist, then retry.
  const tokens = { access_token: "acc-server-" + sha(String(Math.random())).slice(0, 12), refresh_token: "hatch_refresh:ref-initial-" + sha(String(Math.random())).slice(0, 12) };
  const nodeId = "gadget-a1b2c3";
  await http(httpPort, "POST", "/_control", { reset_log: true, access_token: tokens.access_token, refresh_token: tokens.refresh_token, node_id: nodeId, vm_token: "vmtok-" + sha(String(Math.random())).slice(0, 16), tts_mp3: mp3Path, scenario: "normal" });

  const CFG = {
    apiBase: `http://127.0.0.1:${httpPort}`,
    noiseBase: `ws://127.0.0.1:${wsPort}`,
    identity: { access_token: "acc-stale-on-watch", refresh_token: tokens.refresh_token, node_id: nodeId, access_token_saved_at: Math.floor(Date.now() / 1000) },
    secondTurn: SECOND,
    x25519Slice: SLICE,
    turnTimeoutMs: 90000,
  };
  const bundle = readFileSync(join(ROOT, "dist/musedirect.iife.js"), "utf8");
  const labMain = readFileSync(join(ROOT, "lab/app_template/lab_main.js"), "utf8");
  writeFileSync(join(LAB, "src/app.js"), [
    "/* GENERATED by test/e2e/run_e2e.mjs: @system imports + dist/musedirect.iife.js + lab/app_template/lab_main.js */",
    "import wsf from '@system.websocketfactory'", "import fetch from '@system.fetch'", "import file from '@system.file'",
    "import media from '@system.media'", "import storage from '@system.storage'",
    bundle,
    `const CFG = ${JSON.stringify(CFG)}`,
    labMain,
  ].join("\n"));

  const log = join(BUILD, "emu.log");
  const emu = spawn(join(ROOT, "lab/run_emu.sh"), [LAB, "com.museling.inwatchlab", log, "150", "LAB DONE|LAB FAIL"], {
    env: Object.assign({}, process.env, { EXTRA_WAIT: "2" }), stdio: "inherit",
  });
  // coarse memory: emulator process RSS while the lab runs
  let rssMax = 0, rssMin = Infinity, samples = 0;
  const sampler = setInterval(() => {
    try {
      const pid = readFileSync(log + ".pid", "utf8").trim();
      const r = spawnSync("ps", ["-o", "rss=", "-p", pid], { encoding: "utf8" });
      const kb = parseInt(r.stdout.trim(), 10);
      if (kb > 0) { samples++; rssMax = Math.max(rssMax, kb); rssMin = Math.min(rssMin, kb); }
    } catch (e) { /* not started yet */ }
  }, 250);
  const code = await new Promise((r) => emu.on("exit", r));
  clearInterval(sampler);
  const serverLog = await http(httpPort, "GET", "/_log");
  killFake();

  const text = existsSync(log) ? readFileSync(log, "utf8") : "";
  const m = text.match(/LAB DONE (\{.*\})/);
  const fail = text.match(/LAB FAIL.*/);
  const lab = m ? JSON.parse(m[1]) : null;
  const checks = [];
  const ok = (c, name) => checks.push({ name, ok: !!c });
  ok(code === 0 || code === null || lab, "emulator run finished");
  ok(lab, "lab printed LAB DONE" + (fail ? ` (${fail[0].slice(0, 300)})` : ""));
  if (lab) {
    ok(lab.text === "今日は晴れです。傘はいりません。", "reply text from the fake");
    ok(lab.mp3_sha256 === sha(mp3) && lab.mp3_len === mp3.length, `TTS bytes identical to the fake's MP3 (${mp3.length} B)`);
    ok(lab.file_sha256 === sha(mp3), "MP3 written to internal://files/ intact");
    ok(lab.play.started && lab.play.ended === "ended", `MP3 played (duration ${lab.play.duration}, ${lab.play.ended})`);
    ok(lab.saved_refresh_sha256 && lab.saved_refresh_sha256 !== sha(tokens.refresh_token) && lab.saved_access_present, "rotated refresh token persisted on the watch (compared by hash; the lab never prints tokens)");
    ok(lab.status.transport === "websocketfactory", "transport websocketfactory");
  }
  ok(serverLog.handshakes >= 1, "fake: Noise handshake completed (SDK responder)");
  ok(serverLog.register.length >= 1 && serverLog.register[0].node_id === nodeId, "fake: link.register");
  ok(serverLog.chat.length >= 1, "fake: /chat/stream");
  ok(serverLog.subscribe.length >= 1, "fake: /chat/subscribe");
  ok(serverLog.tts.length >= 1, "fake: TTS stream requested");
  ok(serverLog.fetch_vms.length >= 2 && !serverLog.fetch_vms[0].ok && serverLog.fetch_vms.at(-1).ok, "fake: stale token 401 then fetch_vms ok");
  ok(serverLog.refresh.length === 1 && serverLog.refresh[0].ok, "fake: one successful refresh");
  ok(serverLog.upgrades.every((u) => u.auth_ok), "fake: WS upgrades carried the VM bearer");
  ok(serverLog.errors.length === 0, "fake: no errors " + JSON.stringify(serverLog.errors));
  const report = {
    ok: checks.every((c) => c.ok), checks,
    x25519_slice: SLICE, timing: lab && lab.timing, second: lab && lab.second, wall_ms: lab && lab.wall_ms, play: lab && lab.play,
    server_handshake_ms: serverLog.handshake_ms,
    emulator_rss_kb: { min: rssMin === Infinity ? null : rssMin, max: rssMax || null, samples },
    server_log_counts: { handshakes: serverLog.handshakes, register: serverLog.register.length, chat: serverLog.chat.length, subscribe: serverLog.subscribe.length, tts: serverLog.tts.length, fetch_vms: serverLog.fetch_vms.length, refresh: serverLog.refresh.length, upgrades: serverLog.upgrades.length, link_result: serverLog.link_result.length },
  };
  writeFileSync(join(BUILD, "last_run.json"), JSON.stringify(report, null, 2));
  for (const c of checks) console.log(`${c.ok ? "PASS" : "FAIL"} ${c.name}`);
  console.log("E2E " + (report.ok ? "OK" : "FAIL") + " " + JSON.stringify({ slice: SLICE, timing: report.timing, second: report.second && report.second.timing, server_handshake_ms: report.server_handshake_ms, emulator_rss_kb: report.emulator_rss_kb }));
  process.exit(report.ok ? 0 : 1);
}
main().catch((e) => { console.error("E2E FAIL", e); process.exit(1); });
