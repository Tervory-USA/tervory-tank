// Rig's approved 3D part models, served from Cloudflare (founder, 9 Dec 2026: model
// storage lives in the cloud, not on the servers). Rig copies every approved model to
// its R2 bucket under one shared, content-addressed prefix; this route reads that
// prefix only and lets Cloudflare's edge and the shopper's browser keep each file for
// good. A file's name is its SHA-256, so its bytes never change, and Rig's viewer
// checks every byte against the digest the Rig server approved for that build.
// Nothing here is tenant data: no listing, no other prefix, no key, no cookie.

export const RIG_MODEL_PATH = /^\/rig-models\/([0-9a-f]{64})\.glb$/;
export const RIG_MODEL_PREFIX = "us-east/00000000-0000-0000-0000-000000000001/work/rig-3d/models/";
const MAX_BYTES = 32 * 1024 * 1024;

const shared = {
  "access-control-allow-origin": "*",
  "access-control-allow-methods": "GET, HEAD, OPTIONS",
  "cross-origin-resource-policy": "cross-origin",
  "x-content-type-options": "nosniff",
};

/** Returns a response for /rig-models/<sha256>.glb, or null for every other path. */
export async function serveRigModel(request, env, ctx, cache = globalThis.caches?.default) {
  const url = new URL(request.url);
  if (!url.pathname.startsWith("/rig-models/")) return null;
  const match = RIG_MODEL_PATH.exec(url.pathname);
  const miss = (status) => new Response(null, { status, headers: { ...shared, "cache-control": "no-store" } });
  if (request.method === "OPTIONS") return new Response(null, { status: 204, headers: { ...shared, "access-control-max-age": "86400" } });
  if (request.method !== "GET" && request.method !== "HEAD") return miss(405);
  if (!match || url.search || !env.RIG_MODELS) return miss(404);
  // One cache key per digest; query strings and headers never split or poison it.
  const key = new Request(`${url.origin}/rig-models/${match[1]}.glb`, { method: "GET" });
  let response = cache ? await cache.match(key) : undefined;
  if (!response) {
    const object = await env.RIG_MODELS.get(RIG_MODEL_PREFIX + match[1] + ".glb");
    if (!object || object.size > MAX_BYTES) return miss(404);
    response = new Response(object.body, { headers: {
      ...shared,
      "content-type": "model/gltf-binary",
      "content-length": String(object.size),
      "cache-control": "public, max-age=31536000, immutable",
      etag: `"${match[1]}"`,
    } });
    if (cache) ctx.waitUntil(cache.put(key, response.clone()));
  }
  return request.method === "HEAD" ? new Response(null, response) : response;
}
