import "server-only";
import { auth, signinToken } from "@/lib/trigger-signin";
import { commandRequest } from "@/lib/tank";

/** Server-side exchange point for a same-origin private-viewer proxy. Never send
 * the OIDC credential or Tank service key to the Worker/browser. No origin comes
 * from browser input. A host route must enforce same-origin before calling this. */
export async function viewerAttestation(method: string, target: string): Promise<string> {
  if (process.env.ZINZAN_PRIVATE_ACCOUNT_BRIDGE !== "tank-signed-v1") throw new Error("Account viewer unavailable");
  if (!/^(GET|POST)$/.test(method) || !/^\/v1\/zinzan\/private-viewer\/[A-Za-z0-9_/?=&.%~-]{1,4096}$/.test(target)) throw new Error("Invalid viewer target");
  const principal = await auth();
  if (!principal.userId || !principal.tenantId || !principal.orgId) throw new Error("Sign-in required");
  const answer = await commandRequest({tenantId: principal.tenantId, userId: principal.userId}, "access/zinzan/viewer-attestation", {
    method: "POST", headers: {"x-trigger-signin-token": await signinToken(), "x-trigger-signin-org": principal.orgId},
    body: JSON.stringify({method, target}),
  });
  const text = await answer.text();
  if (text.length > 12000) throw new Error("Account viewer unavailable");
  // Opaque signed envelope. Only the server proxy forwards this header; it must
  // replace, never append to, any incoming X-Zinzan-Account-Attestation header.
  return Buffer.from(text, "utf8").toString("base64url");
}

/** Same-origin BFF for existing viewer API routes. Publication/session authority
 * stays at the Worker. Workspace cookies, service keys and OIDC tokens never go
 * to it; only the explicit viewer cookie and single-use attestation do. */
export async function forwardPrivateViewer(request: Request): Promise<Response> {
  const refused = (status: number) => new Response(null, {status, headers: {"cache-control": "private, no-store"}});
  if (process.env.ZINZAN_PRIVATE_ACCOUNT_BRIDGE !== "tank-signed-v1") return refused(503);
  const incoming = new URL(request.url);
  if ((request.headers.get("origin") && request.headers.get("origin") !== incoming.origin) ||
      (request.headers.get("sec-fetch-site") && !["same-origin", "none"].includes(request.headers.get("sec-fetch-site")!))) return refused(403);
  if (request.method === "POST" && request.headers.get("origin") !== incoming.origin) return refused(403);
  const target = incoming.pathname + incoming.search;
  const configured = process.env.ZINZAN_CONSOLE_ORIGIN ?? "";
  let origin: URL;
  try { origin = new URL(configured); } catch { return refused(503); }
  if (origin.protocol !== "https:" || origin.username || origin.password || configured !== origin.origin || origin.origin === incoming.origin) return refused(503);
  try {
    const headers = new Headers({"X-Zinzan-Account-Attestation": await viewerAttestation(request.method, target)});
    const cookie = /(?:^|;\s*)zz_private_viewer=([A-Za-z0-9_-]{43})(?:;|$)/.exec(request.headers.get("cookie") ?? "");
    if (cookie) headers.set("cookie", `zz_private_viewer=${cookie[1]}`);
    headers.set("origin", origin.origin);
    const range = request.headers.get("range");
    if (range) { if (!/^bytes=[0-9]{1,15}-[0-9]{0,15}$/.test(range)) return refused(416); headers.set("range", range); }
    let body: string | undefined;
    if (request.method === "POST") {
      // Stream-bound before materialising. No arbitrary upstream body or headers.
      const reader = request.body?.getReader(); let length = 0; const chunks: Uint8Array[] = [];
      if (reader) for (;;) { const part = await reader.read(); if (part.done) break;
        length += part.value.byteLength; if (length > 1024) { await reader.cancel(); return refused(413); } chunks.push(part.value); }
      body = Buffer.concat(chunks).toString("utf8"); headers.set("content-type", "application/json");
    }
    const result = await fetch(origin.origin + target, {method: request.method, headers, body, cache: "no-store", redirect: "error", signal: AbortSignal.timeout(5000)});
    const forwarded = new Headers({"cache-control": "private, no-store", "x-content-type-options": "nosniff"});
    for (const name of ["content-type", "content-range"]) if (result.headers.has(name)) forwarded.set(name, result.headers.get(name)!);
    const setCookie = result.headers.get("set-cookie");
    if (setCookie && /^zz_private_viewer=[A-Za-z0-9_-]{43}; Max-Age=[0-9]+; Path=\/v1\/zinzan\/private-viewer\/; HttpOnly; Secure; SameSite=Strict$/.test(setCookie)) forwarded.set("set-cookie", setCookie);
    const type = result.headers.get("content-type") ?? "";
    if (type.startsWith("application/json") || type.includes("mpegurl")) {
      const reader = result.body?.getReader(); const chunks: Uint8Array[] = []; let size = 0;
      if (reader) for (;;) { const part = await reader.read(); if (part.done) break; size += part.value.byteLength;
        if (size > 262144) { await reader.cancel(); return refused(502); } chunks.push(part.value); }
      const text = Buffer.concat(chunks).toString("utf8");
      if (type.startsWith("application/json")) {
        const data = JSON.parse(text);
        if (data.media_url) {
          const media = new URL(data.media_url);
          if (media.origin !== origin.origin || media.pathname !== incoming.pathname.replace(/\/timeline$/, "/media") || media.search || media.hash) return refused(502);
          data.media_url = incoming.origin + media.pathname;
        }
        return new Response(JSON.stringify(data), {status: result.status, headers: forwarded});
      }
      return new Response(text.split(origin.origin + incoming.pathname + "?resource=").join(incoming.origin + incoming.pathname + "?resource="), {status: result.status, headers: forwarded});
    }
    return new Response(result.body, {status: result.status, headers: forwarded});
  } catch { return refused(503); }
}

/** Reuse the exact Worker viewer shell/assets on the Workspace origin so media
 * requests traverse the authenticated API bridge. Never proxy authoring pages. */
export async function privateViewerAsset(request: Request): Promise<Response> {
  const no = (status: number) => new Response(null, {status, headers: {"cache-control": "private, no-store"}});
  if (process.env.ZINZAN_PRIVATE_ACCOUNT_BRIDGE !== "tank-signed-v1") return no(503);
  const path = new URL(request.url).pathname;
  if (!["/private-viewer", "/private-viewer.js", "/console/review-embed", "/console/review-embed.js", "/v1/rig/video-shop/widget.js"].includes(path)
      && !/^\/v1\/rig\/video-shop\/assets\/[a-z0-9-]+\.(svg|png)$/.test(path)) return no(404);
  try {
    const principal = await auth();
    if (!principal.userId || !principal.tenantId) return no(401);
    const origin = process.env.ZINZAN_CONSOLE_ORIGIN ?? "", parsed = new URL(origin);
    if (parsed.protocol !== "https:" || parsed.origin !== origin || parsed.username || parsed.password || origin === new URL(request.url).origin) return no(503);
    const result = await fetch(origin + path, {cache: "no-store", redirect: "error", signal: AbortSignal.timeout(5000)});
    const headers = new Headers({"cache-control": "private, no-store", "referrer-policy": "no-referrer", "x-content-type-options": "nosniff"});
    for (const name of ["content-type", "content-security-policy"]) if (result.headers.has(name)) headers.set(name, result.headers.get(name)!);
    return new Response(result.body, {status: result.status, headers});
  } catch { return no(503); }
}
