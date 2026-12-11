// Muse cloud relay: the watch's HTTP API, all under a secret path prefix.
//
//   GET  /k/<WATCH_KEY>/ping
//   POST /k/<WATCH_KEY>/turn             audio/mpeg | audio/wav | audio/L16 | JSON {"text"}
//   GET  /k/<WATCH_KEY>/turn/<id>
//   GET  /k/<WATCH_KEY>/audio/<id>.mp3
//   POST /k/<ADMIN_KEY>/setup            pairing state JSON (tools/push_identity.py)
//   GET  /k/<ADMIN_KEY>/status
//   POST /k/<ADMIN_KEY>/unpair
// Everything else is 404.

export { MuseLink } from "./muselink.js";

const te = new TextEncoder();
const MIN_KEY_LEN = 16;
const ROUTES = {
  watch: [["GET", /^\/ping$/], ["POST", /^\/turn$/], ["GET", /^\/turn\/[a-z0-9]{8,32}$/], ["GET", /^\/audio\/[a-z0-9]{8,32}\.mp3$/], ["HEAD", /^\/audio\/[a-z0-9]{8,32}\.mp3$/]],
  admin: [["POST", /^\/setup$/], ["GET", /^\/status$/], ["POST", /^\/unpair$/]],
};
const MAX_BODY = 2 * 1024 * 1024 + 64 * 1024;

const notFound = () => new Response("not found", { status: 404, headers: { "cache-control": "no-store" } });

async function sameSecret(a, b) {
  const [x, y] = await Promise.all([crypto.subtle.digest("SHA-256", te.encode(a)), crypto.subtle.digest("SHA-256", te.encode(b))]);
  const u = new Uint8Array(x), v = new Uint8Array(y);
  if (crypto.subtle.timingSafeEqual) return crypto.subtle.timingSafeEqual(u, v);
  let d = 0;
  for (let i = 0; i < u.length; i++) d |= u[i] ^ v[i];
  return d === 0;
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const m = url.pathname.match(/^\/k\/([A-Za-z0-9_-]{1,128})(\/[A-Za-z0-9_./-]*)$/);
    if (!m) return notFound();
    const watchKey = env.WATCH_KEY || "", adminKey = env.ADMIN_KEY || "";
    if (watchKey.length < MIN_KEY_LEN || adminKey.length < MIN_KEY_LEN || watchKey === adminKey) {
      console.log("[relay] WATCH_KEY / ADMIN_KEY missing, shorter than 16 characters or equal: refusing everything");
      return notFound();
    }
    const [, key, rest] = m;
    const [isWatch, isAdmin] = await Promise.all([sameSecret(key, watchKey), sameSecret(key, adminKey)]);
    const role = isWatch ? "watch" : isAdmin ? "admin" : null;
    if (!role || !ROUTES[role].some(([method, re]) => method === request.method && re.test(rest))) return notFound();
    const length = Number(request.headers.get("content-length") || 0);
    if (length > MAX_BODY) return new Response("too large", { status: 413 });

    const stub = env.MUSE_LINK.get(env.MUSE_LINK.idFromName("muse"));
    const headers = new Headers();
    for (const h of ["content-type", "range"]) if (request.headers.has(h)) headers.set(h, request.headers.get(h));
    headers.set("x-role", role);
    headers.set("x-prefix", `/k/${key}`);
    headers.set("x-origin", url.origin);
    const hasBody = request.method === "POST";
    const body = hasBody ? await request.arrayBuffer() : undefined;
    if (body && body.byteLength > MAX_BODY) return new Response("too large", { status: 413 });
    return stub.fetch(new Request(`https://muselink${rest}`, { method: request.method, headers, body }));
  },
};
