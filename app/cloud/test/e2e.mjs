// End-to-end test, fully local: fake Muse (SDK Python code) + `wrangler dev --local`.
// No Cloudflare account, no real Muse host. Usage: node test/e2e.mjs
import { spawn, execFileSync } from "node:child_process";
import { createServer } from "node:net";
import { mkdtempSync, writeFileSync, readFileSync, existsSync } from "node:fs";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import { randomBytes, createHash } from "node:crypto";
import { mp3DurationMs } from "../src/audio.js";

const here = dirname(fileURLToPath(import.meta.url));
const root = join(here, "..");
const SDK = process.env.MUSE_SDK_DIR || join(root, "../../third_party/muse-gadget-sdk");
const PY = process.env.MUSE_SDK_PYTHON || join(root, "../../venv-gadget/bin/python");
const SCRATCH = process.env.E2E_TMP || join(process.env.TMPDIR || "/tmp", "muse-relay-e2e");
const AVOID = new Set([8765, 8766, 8178]);
const results = [];
const children = [];
const sha = (b) => createHash("sha256").update(b).digest("hex").slice(0, 16);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function check(name, ok, detail = "") {
  results.push({ name, ok: !!ok, detail });
  console.log(`${ok ? "PASS" : "FAIL"}  ${name}${detail ? "  — " + detail : ""}`);
}

async function freePort() {
  for (;;) {
    const port = await new Promise((res, rej) => {
      const s = createServer();
      s.listen(0, "127.0.0.1", () => { const p = s.address().port; s.close(() => res(p)); });
      s.on("error", rej);
    });
    if (!AVOID.has(port)) return port;
  }
}

function start(cmd, args, opts, readyRe, label) {
  const child = spawn(cmd, args, { ...opts, stdio: ["ignore", "pipe", "pipe"], detached: true });
  children.push(child);
  let out = "";
  const ready = new Promise((resolve, reject) => {
    const onData = (d) => {
      out += d.toString();
      if (process.env.E2E_VERBOSE) process.stdout.write(`[${label}] ${d}`);
      if (readyRe.test(out)) resolve();
    };
    child.stdout.on("data", onData);
    child.stderr.on("data", onData);
    child.on("exit", (code) => reject(new Error(`${label} exited (${code}):\n${out.slice(-3000)}`)));
    setTimeout(() => reject(new Error(`${label} not ready:\n${out.slice(-3000)}`)), 90_000);
  });
  return { child, ready, output: () => out };
}

function makeMp3s(dir) {
  // Synthetic tones only (no vendor voice): sine waves -> WAV -> lame MP3.
  const tone = (path, seconds, rate, freq) => {
    const n = Math.round(seconds * rate);
    const pcm = Buffer.alloc(n * 2);
    for (let i = 0; i < n; i++) pcm.writeInt16LE(Math.round(8000 * Math.sin((2 * Math.PI * freq * i) / rate) * Math.min(1, (n - i) / 800)), i * 2);
    const h = Buffer.alloc(44);
    h.write("RIFF", 0); h.writeUInt32LE(36 + pcm.length, 4); h.write("WAVE", 8); h.write("fmt ", 12);
    h.writeUInt32LE(16, 16); h.writeUInt16LE(1, 20); h.writeUInt16LE(1, 22); h.writeUInt32LE(rate, 24);
    h.writeUInt32LE(rate * 2, 28); h.writeUInt16LE(2, 32); h.writeUInt16LE(16, 34); h.write("data", 36); h.writeUInt32LE(pcm.length, 40);
    writeFileSync(path, Buffer.concat([h, pcm]));
  };
  tone(join(dir, "tts.wav"), 2.4, 24000, 440);
  tone(join(dir, "tts_b.wav"), 0.9, 24000, 660);
  tone(join(dir, "watch.wav"), 1.8, 16000, 300);
  execFileSync("lame", ["--quiet", "-m", "m", "-b", "48", join(dir, "tts.wav"), join(dir, "tts.mp3")]);
  execFileSync("lame", ["--quiet", "-m", "m", "-b", "48", join(dir, "tts_b.wav"), join(dir, "tts_b.mp3")]);
  execFileSync("lame", ["--quiet", "-m", "m", "-b", "16", join(dir, "watch.wav"), join(dir, "watch.mp3")]);
}

function afinfoMs(path) {
  try {
    const out = execFileSync("afinfo", [path]).toString();
    const m = out.match(/estimated duration: ([\d.]+) sec/);
    return m ? Math.round(Number(m[1]) * 1000) : null;
  } catch { return null; }
}

async function main() {
  execFileSync("mkdir", ["-p", SCRATCH]);
  const dir = mkdtempSync(join(SCRATCH, "run-"));
  makeMp3s(dir);
  const [httpPort, wsPort, relayPort, inspectorPort] = [await freePort(), await freePort(), await freePort(), await freePort()];
  const fakeBase = `http://127.0.0.1:${httpPort}`;
  const WATCH = "w" + randomBytes(16).toString("hex"), ADMIN = "a" + randomBytes(16).toString("hex");
  const tokens = { access: "acc-initial-" + randomBytes(6).toString("hex"), refresh: "ref-" + randomBytes(8).toString("hex"), vm: "vmtok-" + randomBytes(8).toString("hex") };
  const NODE_ID = "gadget-a1b2c3";

  const fake = start(PY, [join(here, "fake_muse.py"), "--http-port", String(httpPort), "--ws-port", String(wsPort)],
    { env: { ...process.env, PYTHONPATH: join(SDK, "linux/src") }, cwd: here }, /ws ready/, "fake");
  await fake.ready;
  const control = (obj) => fetch(`${fakeBase}/_control`, { method: "POST", body: JSON.stringify(obj) }).then((r) => r.json());
  const fakeLog = () => fetch(`${fakeBase}/_log`).then((r) => r.json());
  // The pairing's access token is already stale on the fake: the first connect must refresh.
  await control({ access_token: "acc-rotated-elsewhere", refresh_token: "hatch_refresh:" + tokens.refresh, node_id: NODE_ID, vm_token: tokens.vm,
    tts_mp3: join(dir, "tts.mp3"), tts_mp3_b: join(dir, "tts_b.mp3") });

  const vars = {
    WATCH_KEY: WATCH, ADMIN_KEY: ADMIN, MUSE_API_BASE: fakeBase, MUSE_NOISE_BASE: `ws://127.0.0.1:${wsPort}`,
    STT: "http", STT_URL: `${fakeBase}/inference`, TURN_TIMEOUT_S: "10", KEEP_TURNS: "3", LINK_IDLE_S: "60",
  };
  const wargs = ["wrangler", "dev", "--config", join(here, "wrangler.test.toml"), "--local", "--ip", "127.0.0.1",
    "--port", String(relayPort), "--inspector-port", String(inspectorPort), "--persist-to", join(dir, "state"), "--show-interactive-dev-session=false"];
  // Secrets go in an env file (wrangler shows those as "(hidden)"), like `wrangler secret put` in production.
  const envFile = join(dir, "test.env");
  writeFileSync(envFile, Object.entries(vars).map(([k, v]) => `${k}=${v}`).join("\n") + "\n", { mode: 0o600 });
  wargs.push("--env-file", envFile);
  const t0 = Date.now();
  const relay = start(process.execPath, [join(root, "node_modules/wrangler/bin/wrangler.js"), ...wargs.slice(1)], { cwd: root, env: { ...process.env, WRANGLER_SEND_METRICS: "false", CI: "1", NO_COLOR: "1" } }, /Ready on/, "wrangler");
  await relay.ready;
  console.log(`wrangler dev ready in ${Date.now() - t0} ms on 127.0.0.1:${relayPort}`);
  await sleep(500);

  const R = `http://127.0.0.1:${relayPort}`;
  const W = `${R}/k/${WATCH}`, A = `${R}/k/${ADMIN}`;
  const get = (u, init) => fetch(u, init);

  // ---- wrong keys -> 404 --------------------------------------------------------
  const wrong = await Promise.all([`${R}/`, `${R}/k/`, `${R}/k/nottherightkey000000/ping`, `${R}/k/${WATCH}x/ping`, `${R}/ping`, `${A}/ping`, `${W}/setup`, `${W}/%2e%2e/status`].map((u) => get(u).then((r) => r.status)));
  check("wrong key / wrong route -> 404", wrong.every((s) => s === 404), wrong.join(","));
  const setupWithWatch = await get(`${W}/setup`, { method: "POST", body: "{}" });
  check("watch key cannot call admin setup (404)", setupWithWatch.status === 404);

  // ---- ping before setup ----------------------------------------------------------
  let t = Date.now();
  let r = await get(`${W}/ping`);
  let j = await r.json();
  check("ping before setup -> paired:false", r.status === 200 && j.ok === true && j.paired === false, `${Date.now() - t} ms`);
  r = await get(`${W}/turn`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ text: "x" }) });
  check("turn before setup -> 409", r.status === 409);

  // ---- setup (push identity) -------------------------------------------------------
  const pairing = {
    access_token: tokens.access, refresh_token: "hatch_refresh:" + tokens.refresh, token_type: "device", username: "test-user",
    api_url: "", api_url_v2: "https://api.muse.ai", noise_host: "hatch.metaaivm.com",
    access_token_saved_at: Math.floor(Date.now() / 1000), sdk_token_hint: "none", node_id: NODE_ID, preferred_vm_id: "vm-test-1",
  };
  r = await get(`${A}/setup`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ ...pairing, node_id: "bad" }) });
  check("setup rejects a pairing without a valid node_id", r.status === 400);
  // push_identity.py, the real tool, from a fake SDK state dir
  const stateDir = join(dir, "sdkstate");
  execFileSync("mkdir", ["-p", stateDir]);
  writeFileSync(join(stateDir, "pairing.json"), JSON.stringify(pairing));
  writeFileSync(join(stateDir, "identity.json"), JSON.stringify({ mac: "02:00:00:00:00:01" }));
  const pushOut = execFileSync("python3", ["-I", join(root, "tools/push_identity.py"), "--url", R, "--state-dir", stateDir, "--allow-http"],
    { env: { ...process.env, MUSE_RELAY_ADMIN_KEY: ADMIN } }).toString();
  check("push_identity.py loads the identity and prints no token", /paired/.test(pushOut) && !pushOut.includes(tokens.access) && !pushOut.includes(tokens.refresh) && !pushOut.includes(ADMIN), pushOut.trim().split("\n").pop());
  j = await (await get(`${W}/ping`)).json();
  check("ping after setup -> paired:true", j.paired === true);

  // ---- turn 1: JSON text, with the token refresh path --------------------------
  const runTurn = async (body, headers, label) => {
    const ts = Date.now();
    const resp = await get(`${W}/turn`, { method: "POST", headers, body });
    const postMs = Date.now() - ts;
    const first = await resp.json();
    let st, polls = 0;
    for (;;) {
      await sleep(150);
      polls++;
      st = await (await get(`${W}/turn/${first.id}`)).json();
      if (st.state !== "working") break;
      if (Date.now() - ts > 30_000) break;
    }
    return { postStatus: resp.status, postMs, id: first.id, st, totalMs: Date.now() - ts, polls, label };
  };
  const latencies = [];
  let a = await runTurn(JSON.stringify({ text: "今日の天気は？" }), { "content-type": "application/json" }, "text");
  latencies.push(a);
  check("POST /turn (JSON) answers fast with {id}", a.postStatus === 200 && /^[a-z0-9]{16}$/.test(a.id) && a.postMs < 2000, `${a.postMs} ms`);
  check("text turn -> done with reply text", a.st.state === "done" && a.st.text === "今日は晴れです。傘はいりません。" && a.st.heard === "今日の天気は？", JSON.stringify({ state: a.st.state, error: a.st.error, text: a.st.text }));
  const tts = readFileSync(join(dir, "tts.mp3"));
  let audioResp = await get(`${R}${a.st.audio}`);
  let audio = new Uint8Array(await audioResp.arrayBuffer());
  check("audio URL serves the fake's MP3 byte for byte", audioResp.status === 200 && audioResp.headers.get("content-type") === "audio/mpeg" && sha(audio) === sha(tts),
    `${audio.length} B vs ${tts.length} B`);
  check("audio_url is absolute and under the watch prefix", a.st.audio_url === `${R}/k/${WATCH}/audio/${a.id}.mp3`);
  const af = afinfoMs(join(dir, "tts.mp3"));
  check("ms = MP3 duration from frame headers (vs afinfo)", af === null ? a.st.ms > 2300 && a.st.ms < 2700 : Math.abs(a.st.ms - af) <= 60, `ms=${a.st.ms} afinfo=${af}`);
  r = await get(`${R}${a.st.audio}`, { headers: { range: "bytes=0-99" } });
  check("audio supports Range requests", r.status === 206 && (await r.arrayBuffer()).byteLength === 100);
  let L = await fakeLog();
  const ref = L.refresh;
  check("token refresh: fetch_vms 401 -> /device_token/refresh with Bearer hatch_refresh:<raw> (prefix not doubled), device_id = node_id, never the access token",
    ref.length === 1 && ref[0].ok && ref[0].prefix_ok && ref[0].device_id === NODE_ID && !ref[0].presented_access_token,
    JSON.stringify(ref));
  check("fetch_vms retried with the rotated token", L.fetch_vms.length === 2 && !L.fetch_vms[0].ok && L.fetch_vms[1].ok && L.fetch_vms[1].api_version === "1.0.0");
  check("upgrade carried Bearer <vm token> and the default VM id, no compression",
    L.upgrades.length === 1 && L.upgrades[0].auth_ok && L.upgrades[0].vm_id === "vm-test-1" && !L.upgrades[0].ext, JSON.stringify(L.upgrades));
  const reg = L.register[0] || {};
  check("link.register: node_id, model dtno1-watch-relay (not the reserved muse- prefix), NO commands",
    reg.node_id === NODE_ID && reg.model_id === "dtno1-watch-relay" && JSON.stringify(reg.commands_v2) === "{}" && reg.device_family === "gadget" && reg.is_wakeup_supported === false,
    JSON.stringify(reg));
  const chat = L.chat[0] || {};
  check("/chat/stream body: message, output_modality voice, device mcu-wearable, device_id, no session_id, daemon service, x-app-id",
    chat.message === "今日の天気は？" && chat.output_modality === "voice" && chat.device === "mcu-wearable" && chat.device_id === NODE_ID && !("session_id" in chat) && chat.service === 0 && chat.x_app_id === "musegadget" && chat.has_request_id,
    JSON.stringify(chat));
  check("subscribed to the main chat ({}) with NDJSON accept before sending", L.subscribe.length >= 1 && JSON.stringify(L.subscribe[0].body) === "{}" && L.subscribe[0].accept === "application/x-ndjson");
  check("TTS fetched for the reply message with Accept audio/mpeg", L.tts.length === 1 && L.tts[0].message_id.startsWith("r-u1") && L.tts[0].accept === "audio/mpeg");

  // ---- turn 2: MP3 recording, STT=http --------------------------------------------
  const watchMp3 = readFileSync(join(dir, "watch.mp3"));
  a = await runTurn(watchMp3, { "content-type": "audio/mpeg" }, "mp3+stt");
  latencies.push(a);
  L = await fakeLog();
  check("MP3 turn: STT http got the MP3 as multipart 'file'", L.stt.length === 1 && L.stt[0].bytes === watchMp3.length && L.stt[0].fields.response_format === "json", JSON.stringify(L.stt[0]));
  check("MP3 turn -> heard = STT text, chat message = STT text, done", a.st.state === "done" && a.st.heard === "今日の天気を教えて" && L.chat[1] && L.chat[1].message === "今日の天気を教えて", JSON.stringify({ st: a.st.state, heard: a.st.heard, err: a.st.error }));
  check("second turn reused the open Noise session", L.handshakes === 1 && a.st.timing && a.st.timing.reused_session === true, `handshakes=${L.handshakes}`);

  // ---- turn 3: Muse tries to invoke a command ---------------------------------------
  await control({ scenario: "invoke" });
  a = await runTurn(JSON.stringify({ text: "ライトをつけて" }), { "content-type": "application/json" }, "invoke");
  latencies.push(a);
  L = await fakeLog();
  const lr = L.link_result[0] || {};
  check("Muse command invocation refused with link.result ok:false, turn still completes",
    lr.id === "inv-1" && lr.ok === false && typeof lr.error === "string" && a.st.state === "done", JSON.stringify(lr));
  j = await (await get(`${A}/status`)).json();
  check("admin status counts the refused invoke and shows no token", j.invokes_refused === 1 && !JSON.stringify(j).includes(tokens.refresh) && !JSON.stringify(j).includes("acc-"), JSON.stringify(j));

  // ---- turn 4: never finishes -> error after the bound -------------------------------
  await control({ scenario: "never_finish" });
  a = await runTurn(JSON.stringify({ text: "終わらない質問" }), { "content-type": "application/json" }, "timeout");
  check("turn that never finishes -> error after TURN_TIMEOUT_S (10 s)", a.st.state === "error" && /no answer within/.test(a.st.error || "") && a.totalMs >= 9500 && a.totalMs < 14000, `${a.totalMs} ms, ${a.st.error}`);

  // ---- retention: KEEP_TURNS=3 -> turn 1 audio gone --------------------------------
  const first = latencies[0];
  r = await get(`${R}${first.st.audio}`);
  check("only the last KEEP_TURNS replies are kept (oldest audio -> 404)", r.status === 404, `status ${r.status}`);

  // ---- reconnect after the VM drops the connection -------------------------------------
  await control({ scenario: "two_replies", drop_after_turn: true });
  a = await runTurn(JSON.stringify({ text: "ふたつ答えて" }), { "content-type": "application/json" }, "two replies");
  latencies.push(a);
  const both = Buffer.concat([readFileSync(join(dir, "tts.mp3")), readFileSync(join(dir, "tts_b.mp3"))]);
  audio = new Uint8Array(await (await get(`${R}${a.st.audio}`)).arrayBuffer());
  check("two reply messages -> text joined, both TTS MP3s concatenated", a.st.state === "done" && a.st.text === "今日は晴れです。傘はいりません。\n\nもうひとつ。" && sha(audio) === sha(both), `${audio.length} B`);
  await sleep(1800); // the fake closes the socket 1 s after answering
  await control({ scenario: "normal" });
  a = await runTurn(JSON.stringify({ text: "もう一度" }), { "content-type": "application/json" }, "after reconnect");
  latencies.push(a);
  L = await fakeLog();
  check("after the VM dropped the connection, the next turn reconnects cleanly", a.st.state === "done" && L.handshakes === 2 && a.st.timing.reused_session === false, `handshakes=${L.handshakes}, ${a.st.error || ""}`);

  // ---- voice mode: WAV body -> send_voice ------------------------------------------------
  const wav = readFileSync(join(dir, "watch.wav"));
  a = await runTurn(wav, { "content-type": "audio/wav" }, "wav voice");
  L = await fakeLog();
  const vc = L.chat[L.chat.length - 1] || {};
  check("WAV body (>64 KiB, uploaded in 16 KiB body chunks) -> send_voice (items: audio/wav file, voice modality, mcu-wearable)", a.st.state === "done" && Array.isArray(vc.items) && vc.items[0].mime_type === "audio/wav" && vc.items[0].data_base64 === Math.ceil(wav.length / 3) * 4 && vc.output_modality === "voice" && vc.device === "mcu-wearable" && vc.x_app_id === "musegadget" && vc.has_request_id,
    JSON.stringify(vc).slice(0, 300));
  const pcm = wav.subarray(44);
  const be = Buffer.alloc(pcm.length);
  for (let i = 0; i < pcm.length; i += 2) { be[i] = pcm[i + 1]; be[i + 1] = pcm[i]; }
  a = await runTurn(be, { "content-type": "audio/L16;rate=16000;channels=1" }, "l16 voice");
  L = await fakeLog();
  const vc2 = L.chat[L.chat.length - 1] || {};
  check("audio/L16 body -> wrapped in a WAV header -> send_voice", a.st.state === "done" && vc2.items && vc2.items[0].data_base64 === Math.ceil((pcm.length + 44) / 3) * 4);

  // ---- pairing revoked: fetch_vms 401, then refresh 401 -> unpaired ----------------------
  await control({ drop_after_turn: true });
  await runTurn(JSON.stringify({ text: "最後の質問" }), { "content-type": "application/json" }, "before revoke");
  await sleep(1800);
  await control({ access_token: "acc-revoked-elsewhere", refresh_token: "hatch_refresh:ref-revoked-elsewhere" });
  a = await runTurn(JSON.stringify({ text: "取り消し後" }), { "content-type": "application/json" }, "revoked");
  j = await (await get(`${W}/ping`)).json();
  const st = await (await get(`${A}/status`)).json();
  check("pairing revoked (refresh -> 401): turn errors, ping paired:false, tokens dropped", a.st.state === "error" && /revoked/.test(a.st.error || "") && j.paired === false && st.revoked === true,
    `${a.st.error}; ping=${JSON.stringify(j)}`);

  // ---- no secrets in the relay's console ------------------------------------------------
  L = await fakeLog();
  // wrangler's own access log ("[wrangler:info] GET /k/<key>/...") prints request paths, and the
  // key is in the path by design (the watch's player cannot send headers). Everything else
  // (bindings table, the Worker's and Durable Object's own logs, errors) must be clean.
  const out = relay.output().split("\n").filter((l) => !/^\[wrangler:info\] (GET|POST|HEAD) \/k\//.test(l.trim())).join("\n");
  const secrets = { access: tokens.access, refresh: tokens.refresh, vm: tokens.vm, watch_key: WATCH, admin_key: ADMIN, rotated_access: "acc-" };
  const leaked = Object.entries(secrets).filter(([, v]) => out.includes(v)).map(([k]) => k);
  check("relay console output contains no token or key (excluding wrangler's own URL access log)", leaked.length === 0, leaked.length ? `leaked: ${leaked.join(",")}` : `${out.split("\n").length} lines checked`);
  check("fake Muse saw no protocol errors", L.errors.length === 0, JSON.stringify(L.errors));

  // ---- latency summary ---------------------------------------------------------------------
  console.log("\nLatency on the fake (POST -> state done, includes the 150 ms poll interval):");
  for (const l of latencies) console.log(`  ${l.label.padEnd(16)} total ${String(l.totalMs).padStart(5)} ms   relay timing ${JSON.stringify(l.st.timing)}`);
}

let failed = false;
try {
  await main();
} catch (e) {
  failed = true;
  console.error("E2E crashed:", e.stack || e);
} finally {
  // Only the processes this script started: each child leads its own process group.
  for (const c of children) { try { process.kill(-c.pid, "SIGTERM"); } catch { /* gone */ } }
  await sleep(500);
  for (const c of children) { try { process.kill(-c.pid, "SIGKILL"); } catch { /* gone */ } }
  const pass = results.filter((r) => r.ok).length;
  console.log(`\nE2E: ${pass}/${results.length} passed${failed ? " (crashed)" : ""}`);
  process.exit(failed || pass !== results.length ? 1 : 0);
}
