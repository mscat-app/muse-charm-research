// muse_api over a @system.fetch-shaped function: Glyphix rejects non-2xx
// responses with {code, message}, and transport failures with its own codes.
import { test } from "node:test";
import assert from "node:assert/strict";
import { httpJson, fetchVms, refreshDeviceToken, selectVm, isTestUrl, apiRoot, noiseBase, parseUrl } from "../../src/muse_api.js";
import { pyJson, utf8Decode, utf8Encode, b64Encode } from "../../src/bytes.js";
import { noiseUrl } from "../../src/link.js";

const resolving = (code, data, seen = []) => (opts) => { seen.push(opts); return Promise.resolve({ code, headers: {}, data }); };
const rejecting = (err, seen = []) => (opts) => { seen.push(opts); return Promise.reject(err); };

test("httpJson: 2xx JSON, Glyphix-style rejections carry the HTTP status, transport errors give null", async () => {
  assert.deepEqual(await httpJson(resolving(200, '{"a":1}'), { url: "x" }), { status: 200, data: { a: 1 } });
  assert.deepEqual(await httpJson(rejecting({ code: 401, message: "Unauthorized{}\u0000" }), { url: "x" }), { status: 401, data: null });
  assert.deepEqual(await httpJson(rejecting({ code: 1002, message: "connect ECONNREFUSED" }), { url: "x" }), { status: null, data: null });
  assert.deepEqual(await httpJson(rejecting(new Error("boom")), { url: "x" }), { status: null, data: null });
});

test("fetch_vms: bearer + X-API-Version, parses vm_list, selectVm rules", async () => {
  const seen = [];
  const body = JSON.stringify({ vm_list: [{ vm_ws_url: "wss://a", vm_auth_token: "t1", vm_id: "v1" }, { vm_url: "wss://b", vm_auth_token: "t2", vm_id: "v2", default: true }, { vm_id: "no-token" }] });
  const r = await fetchVms(resolving(200, body, seen), "ACC", "https://api.muse.ai");
  assert.equal(seen[0].url, "https://api.muse.ai/fetch_vms");
  assert.equal(seen[0].header.Authorization, "Bearer ACC");
  assert.equal(seen[0].header["X-API-Version"], "1.0.0");
  assert.equal(r.vms.length, 2);
  assert.equal(selectVm(r.vms, null).vm_id, "v2");
  assert.equal(selectVm(r.vms, "v1").vm_id, "v1");
  assert.deepEqual(await fetchVms(rejecting({ code: 401 }), "x", "r"), { vms: [], status: 401 });
});

test("refresh: Bearer hatch_refresh:<raw> (never doubled), device_id + sdk_token, payload unwrapped", async () => {
  const seen = [];
  const r = await refreshDeviceToken(resolving(200, JSON.stringify({ payload: { access_token: "A2", refresh_token: "R2" } }), seen), "hatch_refresh:R1", "gadget-a1b2c3", "https://api.muse.ai", "mgst_x");
  assert.equal(seen[0].header.Authorization, "Bearer hatch_refresh:R1");
  assert.equal(seen[0].method, "POST");
  assert.deepEqual(JSON.parse(seen[0].data), { device_id: "gadget-a1b2c3", sdk_token: "mgst_x" });
  assert.deepEqual(r, { tokens: { access_token: "A2", refresh_token: "R2" }, status: 200 });
  assert.deepEqual(await refreshDeviceToken(rejecting({ code: 401 }), "R", "d", "r"), { tokens: null, status: 401 });
});

test("test overrides: only http/ws to loopback or private LAN; production hosts otherwise", () => {
  for (const u of ["http://127.0.0.1:9", "ws://localhost:1", "http://127.0.0.20:8080", "ws://127.0.0.2", "http://127.0.0.1"]) assert.ok(isTestUrl(u), u);
  for (const u of ["https://127.0.0.1", "wss://127.0.0.1", "http://api.muse.ai", "http://8.8.8.8", "http://172.32.0.1", "ftp://127.0.0.1"]) assert.ok(!isTestUrl(u), u);
  assert.equal(apiRoot("https://hatch-api.meta.ai"), "https://hatch-api.meta.ai");
  assert.equal(apiRoot("https://evil.example"), "https://api.muse.ai");
  assert.equal(noiseBase("evil.example"), "wss://hatch.metaaivm.com");
  assert.throws(() => apiRoot("", { apiBase: "https://evil.example" }), /local tests/);
  assert.deepEqual(parseUrl("http://[::1]:80/x"), { scheme: "http", host: "[::1]", port: "80" });
});

test("bytes: pyJson ensure_ascii, UTF-8 round trip incl. emoji, fatal decoding, base64", () => {
  assert.equal(pyJson({ a: "こんにちは😀" }), '{"a":"\\u3053\\u3093\\u306b\\u3061\\u306f\\ud83d\\ude00"}');
  const s = "日本語 and emoji 😀 and ascii";
  assert.equal(utf8Decode(utf8Encode(s)), s);
  assert.deepEqual([...utf8Encode(s)], [...new TextEncoder().encode(s)]);
  assert.throws(() => utf8Decode(Uint8Array.from([0xc3, 0x28]), true), /invalid/);
  assert.throws(() => utf8Decode(Uint8Array.from([0xe3, 0x81]), true), /invalid/);
  const b = Uint8Array.from({ length: 1000 }, (_, i) => (i * 7) & 255);
  assert.equal(b64Encode(b), Buffer.from(b).toString("base64"));
  assert.equal(b64Encode(b.subarray(0, 2)), Buffer.from(b.subarray(0, 2)).toString("base64"));
});

test("random: weak fallback is labelled, outputs differ; uuid4 format", async () => {
  const { createRandom, uuid4 } = await import("../../src/random.js");
  const r = createRandom();
  assert.equal(r.source, "fallback-weak");
  const a = r.randomBytes(32), b = r.randomBytes(32);
  assert.equal(a.length, 32);
  assert.notDeepEqual([...a], [...b]);
  assert.notDeepEqual([...createRandom().randomBytes(32)], [...createRandom().randomBytes(32)]);
  assert.match(uuid4(r), /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
  assert.equal(createRandom({ trng: () => null }).source, "fallback-weak", "a TRNG that returns null at probe time is not used");
});

test("noiseBase: the LAN relay (tools/noise_relay.py) wins; only ws:// to LAN/loopback is taken", () => {
  assert.equal(noiseBase(null, {}, "ws://127.0.0.253:8771/abcdefghijklmnop/"), "ws://127.0.0.253:8771/abcdefghijklmnop");
  assert.equal(noiseUrl(noiseBase(null, {}, "ws://127.0.0.253:8771/s3cr3t-path-xyz"), "vm 1"), "ws://127.0.0.253:8771/s3cr3t-path-xyz/v1/noise?vm_id=vm%201");
  assert.equal(noiseBase(null, {}, null), "wss://hatch.metaaivm.com");
  assert.throws(() => noiseBase(null, {}, "ws://evil.example.com:8771/x"), /LAN/);
  assert.throws(() => noiseBase(null, {}, "wss://127.0.0.253:8771/x"), /LAN/);
});
