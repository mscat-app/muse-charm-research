// Differential test: native C (host build, via nc_cli) vs node:crypto (OpenSSL).
// usage: node diff_node.mjs <path-to-nc_cli> [cases]
import { spawn } from 'node:child_process';
import crypto from 'node:crypto';
import readline from 'node:readline';

const cli = process.argv[2];
const N = parseInt(process.argv[3] || '2000', 10);
const P = spawn(cli, [], { stdio: ['pipe', 'pipe', 'inherit'] });
const rl = readline.createInterface({ input: P.stdout });
const waiters = [];
rl.on('line', (l) => waiters.shift()(l));
const ask = (q) => new Promise((res) => { waiters.push(res); P.stdin.write(q + '\n'); });

const PK8 = Buffer.from('302e020100300506032b656e04220420', 'hex');
const SPKI = Buffer.from('302a300506032b656e032100', 'hex');
function nodeX25519(k, u) {
  const privateKey = crypto.createPrivateKey({ key: Buffer.concat([PK8, k]), format: 'der', type: 'pkcs8' });
  const publicKey = crypto.createPublicKey({ key: Buffer.concat([SPKI, u]), format: 'der', type: 'spki' });
  try { return crypto.diffieHellman({ privateKey, publicKey }).toString('hex'); } catch (e) { return 'THROW'; }
}
const hx = (b) => (b.length ? b.toString('hex') : '-');
const rnd = (n) => crypto.randomBytes(n);
let fail = 0, pass = 0;
function cmp(name, got, want, info) {
  if (got === want) { pass++; return; }
  fail++;
  if (fail < 10) console.log('MISMATCH', name, info, '\n got ', got, '\n want', want);
}

// edge-case u values (canonical and non-canonical encodings, small order, high bit)
const p = (1n << 255n) - 19n;
const le = (x) => { const b = Buffer.alloc(32); for (let i = 0; i < 32; i++) { b[i] = Number(x & 0xffn); x >>= 8n; } return b; };
const edgeU = [0n, 1n, 2n, 9n, p - 1n, p, p + 1n, p + 2n, (1n << 255n) - 1n, (1n << 254n), (1n << 255n) - 20n,
  0x5f9c95bca3508c24b1d0b1559c83ef5b04445cc4581c8e86d8224eddd09f1157n, 0xb8495f16056286fdb1329ceb8d09da6ac49ff1fae35616aeb8413b7c7aebe0n].map(le);

for (const u of edgeU) for (let t = 0; t < 4; t++) {
  const k = rnd(32);
  const u2 = Buffer.from(u); if (t & 1) u2[31] |= 0x80;
  const g = await ask(`x ${hx(k)} ${hx(u2)}`);
  const w = nodeX25519(k, u2);
  // node (OpenSSL) refuses an all-zero shared secret; native returns -1 ("ZERO ...") in that case
  cmp('x25519-edge', g.startsWith('ZERO ') ? 'THROW' : g, w, `k=${hx(k)} u=${hx(u2)}`);
}
for (let i = 0; i < N; i++) {
  const k = rnd(32), u = rnd(32);
  const g = await ask(`x ${hx(k)} ${hx(u)}`);
  cmp('x25519', g.startsWith('ZERO ') ? 'THROW' : g, nodeX25519(k, u), `k=${hx(k)} u=${hx(u)}`);
}
for (let i = 0; i < N; i++) {
  const key = rnd(32), iv = rnd(12);
  const ad = rnd(i % 7 === 0 ? 0 : crypto.randomInt(0, 80));
  const pt = rnd(i % 11 === 0 ? 0 : crypto.randomInt(0, i % 50 === 0 ? 4000 : 300));
  const c = crypto.createCipheriv('aes-256-gcm', key, iv);
  if (ad.length) c.setAAD(ad);
  const want = Buffer.concat([c.update(pt), c.final(), c.getAuthTag()]);
  const g = await ask(`s ${hx(key)} ${hx(iv)} ${hx(ad)} ${hx(pt)}`);
  cmp('gcm-seal', g, want.toString('hex'), `len=${pt.length} ad=${ad.length}`);
  const o = await ask(`o ${hx(key)} ${hx(iv)} ${hx(ad)} ${hx(want)}`);
  cmp('gcm-open', o, hx(pt), `len=${pt.length}`);
  const bad = Buffer.from(want); bad[crypto.randomInt(0, bad.length)] ^= 1 << crypto.randomInt(0, 8);
  const ob = await ask(`o ${hx(key)} ${hx(iv)} ${hx(ad)} ${hx(bad)}`);
  cmp('gcm-open-tampered', ob, 'FAIL', `len=${pt.length}`);
}
// the known-answer constants used by test_vectors.c, re-derived independently from OpenSSL
const kat = [
  ['a546e36bf0527c9d3b16154b82465edd62144c0ac1fc5a18506a2244ba449ac4', 'e6db6867583030db3594c1a424b15f7c726624ec26b3353b10a903a6d0ab1c4c', 'c3da55379de9c6908e94ea4df28d084f32eccf03491c71f754b4075577a28552'],
  ['4b66e9d4d1b4673c5ad22691957d6af5c11b6421e0ea01d42ca4169e7918ba0d', 'e5210f12786811d3f4b7959d0538ae2c31dbe7106fc03c3efc4cd549c715a493', '95cbde9476e8907d7aade45cb4b873f88b595a68799fa152e6f8f7647aac7957'],
];
for (const [k, u, w] of kat) cmp('rfc7748-kat-node', nodeX25519(Buffer.from(k, 'hex'), Buffer.from(u, 'hex')), w, k);
P.stdin.end();
console.log(`diff_node: ${pass} matched, ${fail} mismatched (x25519 ${N + edgeU.length * 4} cases, aes-256-gcm ${N} x 3 ops)`);
process.exit(fail ? 1 : 0);
