// Token handling, host allowlist, redirects, STT modes and audio helpers.
import { test } from "node:test";
import assert from "node:assert/strict";
import { apiRoot, noiseBase, sameOrigin, fetchWithinOrigin } from "../../src/net.js";
import { fetchVms, refreshDeviceToken, selectVm } from "../../src/muse_api.js";
import { transcribe } from "../../src/stt.js";
import { mp3DurationMs, isMp3, isWav, wavFromPcm, l16ToLittleEndian } from "../../src/audio.js";
import { pyJson, noiseUrl, registerParams, MessageDecoder, encodeMessage } from "../../src/link.js";
import { safeError } from "../../src/converse.js";

const resp = (status, body, headers = {}) => new Response(body === undefined ? null : typeof body === "string" ? body : JSON.stringify(body), { status, headers });

test("server_hosts allowlist: only Muse's API/Noise hosts; test overrides only on loopback", () => {
  assert.equal(apiRoot(""), "https://api.muse.ai");
  assert.equal(apiRoot("https://api.muse.ai"), "https://api.muse.ai");
  assert.equal(apiRoot("https://hatch-api.meta.ai"), "https://hatch-api.meta.ai");
  assert.equal(apiRoot("https://evil.example"), "https://api.muse.ai");
  assert.equal(apiRoot("https://api.muse.ai.evil.example"), "https://api.muse.ai");
  assert.equal(noiseBase("hatch.metaaivm.com"), "wss://hatch.metaaivm.com");
  assert.equal(noiseBase("evil.metaaivm.com"), "wss://hatch.metaaivm.com");
  assert.equal(noiseBase(""), "wss://hatch.metaaivm.com");
  assert.equal(apiRoot("", { MUSE_API_BASE: "http://127.0.0.1:9999/" }), "http://127.0.0.1:9999");
  assert.equal(noiseBase("", { MUSE_NOISE_BASE: "ws://127.0.0.1:9998" }), "ws://127.0.0.1:9998");
  assert.throws(() => apiRoot("", { MUSE_API_BASE: "https://evil.example" }), /local tests only/);
  assert.throws(() => noiseBase("", { MUSE_NOISE_BASE: "wss://evil.example" }), /local tests only/);
});

test("same_origin: scheme, host and port; no user names", () => {
  assert.ok(sameOrigin("https://api.muse.ai/fetch_vms", "https://api.muse.ai:443/x"));
  assert.ok(!sameOrigin("https://api.muse.ai/", "http://api.muse.ai/"));
  assert.ok(!sameOrigin("https://api.muse.ai/", "https://api.muse.ai:8443/"));
  assert.ok(!sameOrigin("https://api.muse.ai/", "https://evil.example/"));
  assert.ok(!sameOrigin("https://api.muse.ai/", "https://user@api.muse.ai/"));
});

test("redirects: GET follows within the origin only, at most 5; POST only 307/308", async () => {
  const calls = [];
  const chain = (map) => async (url, init) => { calls.push([url, init.redirect]); return map(url); };
  let r = await fetchWithinOrigin("https://api.muse.ai/a", {}, chain((u) => u.endsWith("/a") ? resp(302, "", { location: "/b" }) : resp(200, "ok")));
  assert.equal(r.status, 200); assert.deepEqual(calls.map((c) => c[0]), ["https://api.muse.ai/a", "https://api.muse.ai/b"]);
  assert.ok(calls.every((c) => c[1] === "manual"));
  calls.length = 0;
  r = await fetchWithinOrigin("https://api.muse.ai/a", {}, chain(() => resp(302, "", { location: "https://evil.example/steal" })));
  assert.equal(r.status, 302); assert.equal(calls.length, 1);
  calls.length = 0;
  r = await fetchWithinOrigin("https://api.muse.ai/a", {}, chain(() => resp(301, "", { location: "/loop" })));
  assert.equal(r.status, 301); assert.equal(calls.length, 6);
  calls.length = 0;
  r = await fetchWithinOrigin("https://api.muse.ai/a", { method: "POST", body: "x" }, chain(() => resp(302, "", { location: "/b" })));
  assert.equal(r.status, 302); assert.equal(calls.length, 1);
  calls.length = 0;
  r = await fetchWithinOrigin("https://api.muse.ai/a", { method: "POST", body: "x" }, chain((u) => u.endsWith("/a") ? resp(307, "", { location: "/b" }) : resp(200, "ok")));
  assert.equal(r.status, 200); assert.equal(calls.length, 2);
});

test("fetch_vms: bearer + X-API-Version, parses vm_list, 401 status, select_vm rules", async () => {
  let seen;
  const f = async (url, init) => { seen = init; return resp(200, { vm_list: [
    { vm_ws_url: "wss://x", vm_auth_token: "t1", vm_name: "A", vm_id: "a" },
    { vm_url: "wss://y", vm_auth_token: "t2", vm_name: "B", vm_id: "b", default: true },
    { vm_name: "no token" }] }); };
  const { vms, status } = await fetchVms("ACCESS", "https://api.muse.ai", f);
  assert.equal(status, 200);
  assert.equal(seen.headers.Authorization, "Bearer ACCESS");
  assert.equal(seen.headers["X-API-Version"], "1.0.0");
  assert.deepEqual(vms.map((v) => v.vm_id), ["a", "b"]);
  assert.equal(selectVm(vms, "a").vm_id, "a");
  assert.equal(selectVm(vms, "gone").vm_id, "b");
  assert.equal(selectVm(vms, null).vm_id, "b");
  assert.equal(selectVm([], null), null);
  assert.deepEqual(await fetchVms("X", "https://api.muse.ai", async () => resp(401, {})), { vms: [], status: 401 });
  assert.deepEqual(await fetchVms("X", "https://api.muse.ai", async () => resp(200, { error_title: "nope" })), { vms: [], status: 200 });
  assert.deepEqual(await fetchVms("X", "https://api.muse.ai", async () => { throw new TypeError("network"); }), { vms: [], status: null });
});

test("refresh: Bearer hatch_refresh:<raw> (never doubled), device_id + sdk_token, payload unwrapped", async () => {
  let seen;
  const ok = async (url, init) => { seen = { url, ...init }; return resp(200, { payload: { access_token: "A2", refresh_token: "R2" } }); };
  let r = await refreshDeviceToken("hatch_refresh:RAW", "gadget-abcdef", "https://api.muse.ai", "mgst_x", ok);
  assert.deepEqual(r, { tokens: { access_token: "A2", refresh_token: "R2" }, status: 200 });
  assert.equal(seen.url, "https://api.muse.ai/device_token/refresh");
  assert.equal(seen.headers.Authorization, "Bearer hatch_refresh:RAW");
  assert.deepEqual(JSON.parse(seen.body), { device_id: "gadget-abcdef", sdk_token: "mgst_x" });
  await refreshDeviceToken("RAW", "gadget-abcdef", "https://api.muse.ai", null, ok);
  assert.equal(seen.headers.Authorization, "Bearer hatch_refresh:RAW");
  assert.deepEqual(JSON.parse(seen.body), { device_id: "gadget-abcdef" });
  r = await refreshDeviceToken("R", "gadget-abcdef", "https://api.muse.ai", null, async () => resp(401, {}));
  assert.deepEqual(r, { tokens: null, status: 401 });
  r = await refreshDeviceToken("R", "gadget-abcdef", "https://api.muse.ai", null, async () => resp(200, { access_token: "only" }));
  assert.deepEqual(r, { tokens: null, status: null });
});

test("STT workers-ai: Whisper via env.AI, base64 for large-v3-turbo, bytes for whisper", async () => {
  const mp3 = new Uint8Array([0xff, 0xf3, 1, 2, 3]);
  let call;
  const env = { STT: "workers-ai", AI: { run: async (model, input) => { call = { model, input }; return { text: "  こんにちは  " }; } } };
  assert.equal(await transcribe(mp3, env), "こんにちは");
  assert.equal(call.model, "@cf/openai/whisper-large-v3-turbo");
  assert.equal(call.input.audio, Buffer.from(mp3).toString("base64"));
  assert.equal(call.input.language, "ja");
  await transcribe(mp3, { ...env, STT_MODEL: "@cf/openai/whisper" });
  assert.deepEqual(call.input.audio, [...mp3]);
  await assert.rejects(transcribe(mp3, { STT: "workers-ai" }), /AI binding/);
});

test("STT http: multipart file to whisper-server /inference; voice mode refuses MP3", async () => {
  let seen;
  const f = async (url, init) => { seen = { url, form: init.body }; return resp(200, { text: "テスト" }); };
  assert.equal(await transcribe(new Uint8Array([1, 2, 3]), { STT: "http", STT_URL: "http://stt/inference" }, f), "テスト");
  assert.equal(seen.url, "http://stt/inference");
  const file = seen.form.get("file");
  assert.equal(file.type, "audio/mpeg");
  assert.deepEqual(new Uint8Array(await file.arrayBuffer()), new Uint8Array([1, 2, 3]));
  assert.equal(seen.form.get("response_format"), "json");
  await assert.rejects(transcribe(new Uint8Array(1), { STT: "http" }, f), /STT_URL/);
  await assert.rejects(transcribe(new Uint8Array(1), { STT: "http", STT_URL: "http://x" }, async () => resp(500, "")), /HTTP 500/);
  await assert.rejects(transcribe(new Uint8Array(1), { STT: "voice" }), /WAV/);
});

test("MP3 duration from frame headers: MPEG1/2/2.5 layer III, ID3 skipped, junk ignored", () => {
  const frame = (b1, b2, len) => { const f = new Uint8Array(len); f[0] = 0xff; f[1] = b1; f[2] = b2; return f; };
  // MPEG2 L3 16 kHz 16 kbps: 72*16000/16000 = 72 bytes, 576 samples = 36 ms
  const m2 = frame(0xf3, 0x28, 72);
  const id3 = new Uint8Array([0x49, 0x44, 0x33, 4, 0, 0, 0, 0, 0, 5, 1, 2, 3, 4, 5]);
  const many = (f, n) => { const out = new Uint8Array(f.length * n); for (let i = 0; i < n; i++) out.set(f, i * f.length); return out; };
  const a = new Uint8Array([...id3, ...many(m2, 100)]);
  assert.deepEqual(mp3DurationMs(a), { ms: 3600, frames: 100 });
  // MPEG1 L3 44.1 kHz 128 kbps: 417 bytes, 1152 samples
  const m1 = frame(0xfb, 0x90, 417);
  assert.equal(mp3DurationMs(many(m1, 10)).ms, Math.round((10 * 1152 / 44100) * 1000));
  assert.equal(mp3DurationMs(new Uint8Array([1, 2, 3, ...many(m2, 10), 9, 9])).frames, 10);
  assert.ok(isMp3(a) && isMp3(m2) && !isMp3(new Uint8Array([1, 2, 3, 4])));
});

test("WAV wrapping of PCM; L16 byte order", () => {
  const pcm = new Uint8Array([1, 2, 3, 4]);
  const w = wavFromPcm(pcm);
  assert.ok(isWav(w));
  const dv = new DataView(w.buffer);
  assert.equal(dv.getUint32(24, true), 16000);
  assert.equal(dv.getUint16(22, true), 1);
  assert.equal(dv.getUint16(34, true), 16);
  assert.equal(dv.getUint32(40, true), 4);
  assert.deepEqual([...w.subarray(44)], [1, 2, 3, 4]);
  assert.deepEqual([...l16ToLittleEndian(new Uint8Array([1, 2, 3, 4, 5]))], [2, 1, 4, 3]);
});

test("link helpers: Python-style JSON, noise URL encoding, register params, message decoder", () => {
  assert.equal(pyJson({ a: "é😀", b: [1, true, null] }), '{"a":"\\u00e9\\ud83d\\ude00","b":[1,true,null]}');
  assert.equal(noiseUrl("wss://hatch.metaaivm.com", "vm 1&x"), "wss://hatch.metaaivm.com/v1/noise?vm_id=vm%201%26x");
  const p = registerParams({ nodeId: "gadget-abcdef", displayName: "Muse Watch", version: "0.1.0", modelId: "dtno1-watch-relay", modelName: "DT Ultra 4 Pro watch relay" });
  assert.deepEqual(p.commands_v2, {});
  assert.equal(p.is_wakeup_supported, false);
  assert.throws(() => registerParams({ nodeId: "g", displayName: "x", version: "1", modelId: "Bad_ID", modelName: "ok" }), /model_id/);
  const d = new MessageDecoder();
  const two = new Uint8Array([...encodeMessage({ a: 1 }), 0, 0, 0, 0, ...encodeMessage({ b: 2 })]);
  assert.deepEqual(d.feed(two.subarray(0, 5)), []);
  assert.deepEqual(d.feed(two.subarray(5)), [{ a: 1 }, { b: 2 }]);
});

test("errors shown to the watch never carry a token", () => {
  assert.equal(safeError(new Error("x Bearer abc.def y")), "x Bearer *** y");
  assert.equal(safeError(new Error("hatch_refresh:secret1 failed")), "hatch_refresh: *** failed");
  assert.ok(!safeError(new Error("mgst_" + "a".repeat(43))).includes("aaaa"));
});
