import { triggerIdentity } from "@/lib/trigger";
import { activeTenant } from "@/lib/tenant";
import { commandRequest, CommandRequestError } from "@/lib/tank";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

// OPLI in the browser (founder, 14 Dec 2026). Two corridors, both same-origin and signed in:
//  tank/...  the signed-in identity's Tank code threads (create one, run a code turn). Model calls
//            stay in Tank's code-turn: ledger, receipts, routing and training capture unchanged.
//  gh/...    a fixed list of GitHub REST calls with the user's own token, which stays in their
//            browser and is sent only here (the page's CSP keeps the browser off other origins).
// There is no merge, delete or settings call: OPLI opens a pull request and stops.

const headers = { "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff" };
const json = (data: unknown, status = 200) => Response.json(data, { status, headers });
const sameHost = (request: Request) => {
  try { return new URL(request.headers.get("origin") ?? "").host === (request.headers.get("host") ?? new URL(request.url).host); }
  catch { return false; }
};
const id = "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}";
const repo = "repos/[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_][A-Za-z0-9_.-]*";
const sha = "[0-9a-f]{40}";
const ref = "[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*";
const GITHUB: Record<string, RegExp> = {
  GET: new RegExp(`^(user|user/repos|orgs/[A-Za-z0-9-]+/repos|search/code|${repo}|${repo}/git/ref/heads/${ref}|${repo}/git/(trees|blobs)/${sha}|${repo}/pulls)$`),
  POST: new RegExp(`^(${repo}/git/(blobs|trees|commits|refs)|${repo}/pulls)$`),
  PATCH: new RegExp(`^${repo}/git/refs/heads/${ref}$`),
};
const QUERY = new Set(["recursive", "per_page", "page", "sort", "q", "head", "state", "affiliation", "type"]);
// Fine-grained, classic, OAuth and app tokens. Newer app installation tokens are longer and may carry other printable characters.
const TOKEN = /^(?:github_pat_[A-Za-z0-9_]{20,255}|gh[pousr]_[!-~]{20,1000})$/;
const LIMIT = 2_000_000;

async function bounded(request: Request): Promise<Uint8Array | null> {
  const reader = request.body?.getReader();
  if (!reader) return new Uint8Array();
  const chunks: Uint8Array[] = []; let size = 0;
  try {
    while (true) {
      const { value, done } = await reader.read(); if (done) break;
      size += value.byteLength; if (size > LIMIT) return null;
      chunks.push(value);
    }
  } finally { await reader.cancel().catch(() => {}); reader.releaseLock(); }
  const bytes = new Uint8Array(size); let offset = 0;
  for (const chunk of chunks) { bytes.set(chunk, offset); offset += chunk.byteLength; }
  return bytes;
}

async function github(request: Request, path: string[]): Promise<Response> {
  const token = request.headers.get("x-opli-github") ?? "";
  if (!TOKEN.test(token)) return json({ error: "Add a GitHub token first." }, 401);
  const target = path.join("/");
  if (!GITHUB[request.method]?.test(target)) return json({ error: "Unknown request." }, 404);
  const incoming = new URL(request.url).searchParams;
  const url = new URL(`https://api.github.com/${target}`);
  for (const [key, value] of incoming) {
    if (!QUERY.has(key) || value.length > 600) return json({ error: "Unknown request." }, 400);
    url.searchParams.set(key, value);
  }
  let body: Uint8Array | undefined;
  if (request.method !== "GET") {
    if (!request.headers.get("content-type")?.startsWith("application/json")) return json({ error: "Send JSON." }, 415);
    const bytes = await bounded(request);
    if (!bytes) return json({ error: "That change is too large." }, 413);
    body = bytes;
  }
  const upstream = await fetch(url, {
    // Cloudflare Workers accept only "follow" or "manual"; a redirect is refused below.
    method: request.method, body: body as BodyInit | undefined, redirect: "manual", cache: "no-store",
    headers: { Authorization: `Bearer ${token}`, Accept: "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
      "User-Agent": "Tervory-OPLI", ...(body ? { "Content-Type": "application/json" } : {}) },
  }).catch((error: unknown) => error instanceof Error ? error : new Error(String(error)));
  // The reason (never the token) helps when the edge refuses an outbound call.
  if (upstream instanceof Error) return json({ error: `GitHub did not answer (${upstream.name}: ${upstream.message.slice(0, 200)}).` }, 502);
  if (upstream.status >= 300 && upstream.status < 400) return json({ error: "GitHub moved this repository. Open it by its new name." }, 502);
  const text = await upstream.text();
  return new Response(text, { status: upstream.status, headers: { ...headers, "Content-Type": "application/json" } });
}

async function tank(request: Request, path: string[]): Promise<Response> {
  const identity = await triggerIdentity(await activeTenant());
  if (!identity) return json({ error: "Please sign in and choose your workspace." }, 401);
  const target = path.join("/");
  const create = target === "threads" && request.method === "POST";
  const turn = new RegExp(`^threads/${id}/code-turn$`).test(target) && request.method === "POST";
  const read = new RegExp(`^threads/${id}$`).test(target) && request.method === "GET";
  if (!create && !turn && !read) return json({ error: "Unknown request." }, 404);
  let body: Uint8Array | undefined;
  if (request.method === "POST") {
    if (!request.headers.get("content-type")?.startsWith("application/json")) return json({ error: "Send JSON." }, 415);
    const bytes = await bounded(request);
    if (!bytes) return json({ error: "This turn is too large." }, 413);
    body = create ? new TextEncoder().encode("{}") : bytes;
  }
  try {
    const upstream = await commandRequest({ userId: identity.userId, tenantId: identity.tenantId, tenantAdmin: identity.tenantAdmin },
      target, { method: request.method, body: body as BodyInit | undefined, signal: request.signal }, { passThroughErrors: true });
    const text = await upstream.text();
    if (!upstream.ok) {
      let detail: unknown;
      try { detail = JSON.parse(text).detail; } catch { detail = undefined; }
      // Name the status and Tank's reason so a failed turn can be traced (validation lists included).
      const reason = typeof detail === "string" ? detail
        : Array.isArray(detail) ? detail.slice(0, 3).map(item => [item?.loc?.join?.("."), item?.msg].filter(Boolean).join(": ")).join("; ")
        : text.replace(/<[^>]*>/g, " ").replace(/\s+/g, " ").trim().slice(0, 200);
      const message = typeof detail === "string" ? detail : `Tank could not complete this turn (HTTP ${upstream.status}${reason ? `: ${reason}` : ""}).`;
      return json({ error: message }, upstream.status);
    }
    return new Response(text, { status: upstream.status, headers: { ...headers, "Content-Type": "application/json" } });
  } catch (error) {
    if (error instanceof CommandRequestError) return json({ error: error.message }, error.status);
    return json({ error: "Tank did not answer. Try again." }, 502);
  }
}

async function route(request: Request, context: { params: Promise<{ path: string[] }> }) {
  if (request.method !== "GET" && !sameHost(request)) return json({ error: "This request must come from your workspace." }, 403);
  const path = (await context.params).path;
  if (path.some(part => !/^[A-Za-z0-9._-]+$/.test(part) || part === "." || part === "..")) return json({ error: "Unknown request." }, 404);
  if (path[0] === "gh") {
    // GitHub calls need a signed-in workspace too: OPLI is not an open GitHub proxy.
    if (!await triggerIdentity(await activeTenant())) return json({ error: "Please sign in and choose your workspace." }, 401);
    return github(request, path.slice(1));
  }
  if (path[0] === "tank") return tank(request, path.slice(1));
  return json({ error: "Unknown request." }, 404);
}

export { route as GET, route as POST, route as PATCH };
