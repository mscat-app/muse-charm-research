// node test/qjs/run_qjs.mjs : bundles qjs_entry.js and runs it on
//   test/qjs/build/qjsrun2021 (QuickJS 2021-03-27, no BigInt; build with build_qjs.sh)
//   and on stock `qjs` if on PATH (QJS env overrides). Exits non-zero on failure.
import { writeFileSync, readFileSync, existsSync, mkdirSync } from "node:fs";
import { execFileSync, spawnSync } from "node:child_process";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";
const here = dirname(fileURLToPath(import.meta.url));
mkdirSync(join(here, "build"), { recursive: true });
const HS = readFileSync(join(here, "../vectors/device_handshake_transcript_v1.json"), "utf8").replace(/\s+/g, " ");
const W = JSON.stringify(JSON.parse(readFileSync(join(here, "../vectors/sdk_wire_vectors.json"), "utf8")));
writeFileSync(join(here, "build/vectors.js"), `export const HS = ${HS};\nexport const W = ${W};\n`);
execFileSync("node", [join(here, "../../tools/bundle.mjs"), join(here, "qjs_entry.js"), join(here, "build/qjs_test"), "QjsTest"], { stdio: "inherit" });
// stock qjs (--std) has timers only on `os`: give it the browser-style globals.
const PRELUDE = `if (typeof setTimeout === "undefined" && typeof os !== "undefined") {
  globalThis.setTimeout = os.setTimeout; globalThis.clearTimeout = os.clearTimeout;
  const iv = new Map(); let n = 1;
  globalThis.setInterval = (f, ms) => { const id = n++; const tick = () => { if (!iv.has(id)) return; iv.set(id, os.setTimeout(tick, ms)); f(); }; iv.set(id, os.setTimeout(tick, ms)); return id; };
  globalThis.clearInterval = (id) => { if (iv.has(id)) { os.clearTimeout(iv.get(id)); iv.delete(id); } };
}\n`;
const script = join(here, "build/qjs_test.run.js");
writeFileSync(script, PRELUDE + readFileSync(join(here, "build/qjs_test.iife.js"), "utf8"));
let failed = false;
const engines = [[join(here, "build/qjsrun2021"), [script]]];
const qjs = process.env.QJS || "qjs";
if (spawnSync(qjs, ["-h"]).error === undefined) engines.push([qjs, ["--std", "--script", script]]);
for (const [bin, args] of engines) {
  if (!existsSync(bin) && bin.includes("/")) { console.log(`skip ${bin} (run build_qjs.sh)`); failed = true; continue; }
  const r = spawnSync(bin, args, { encoding: "utf8", timeout: 600000 });
  const out = (r.stdout || "") + (r.stderr || "");
  console.log(`==== ${bin}\n${out}`);
  if (!/QJS RESULT OK/.test(out) || r.status !== 0) failed = true;
}
// Baseline: heap after just loading the shipped bundle (no vectors, no fake).
const bin = join(here, "build/qjsrun2021");
if (existsSync(bin)) {
  const base = join(here, "build/load_only.js");
  writeFileSync(base, readFileSync(join(here, "../../dist/musedirect.iife.js"), "utf8") + "\nvar __md = MuseDirectLib.createMuseDirect({ platform: { storage: { get() {}, set() {}, delete() {} } } }); console.log('LOADED ' + __md.status().version + ' heap_used=' + __heap().used);\n");
  const r = spawnSync(bin, [base], { encoding: "utf8" });
  console.log(`==== bundle load only (dist/musedirect.iife.js)\n${r.stdout}`);
}
process.exit(failed ? 1 : 0);
