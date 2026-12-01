import { auth } from "@/lib/trigger-signin";
import { tenantIdFor } from "@/lib/tenant";
import { commandRequest } from "@/lib/tank";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

// OPLI cloud sessions for the signed-in browser (founder brief, 30 Nov 2026, Stage 2).
// Server side only: Tank receives the SigninDirectory identity through commandRequest, never
// a browser-supplied header. The routes are exactly Tank's owner routes (window_sessions.py,
// window_capture.py, window_agents.py); Tank scopes every one to the caller's tenant and user.
// No screen uses this yet: the browser session frames await approval in Figma.
const id = "[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}";
const allowed: Record<string, RegExp> = {
  GET: new RegExp(`^(jobs|jobs/${id}/(receipt|asks)|vault/github|training-capture)$`),
  POST: new RegExp(`^(sessions|jobs/${id}/(messages|cancel|asks/${id})|vault/github)$`),
  PUT: /^training-capture$/,
};
const headers = { "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff" };
const empty = (status: number) => new Response(null, { status, headers });
// One code-mode edit decision, message or credential: far below Tank's own body bounds.
const LIMIT = 64 * 1024;

async function route(request: Request, context: { params: Promise<{ path: string[] }> }) {
  const session = await auth();
  if (!session.userId || !session.orgId) return empty(401);
  const url = new URL(request.url);
  const write = request.method !== "GET";
  if (write && request.headers.get("origin") !== url.origin) return empty(403);
  const target = (await context.params).path.join("/");
  if (!allowed[request.method]?.test(target)) return empty(404);
  if (url.search) return empty(422);
  if (write && !request.headers.get("content-type")?.startsWith("application/json")) return empty(415);
  let body: Uint8Array<ArrayBuffer> | undefined;
  if (write && request.body) {
    const reader = request.body.getReader();
    const chunks: Uint8Array[] = [];
    let length = 0;
    try {
      while (true) {
        const chunk = await reader.read();
        if (chunk.done) break;
        length += chunk.value.byteLength;
        if (length > LIMIT) { await reader.cancel(); return empty(413); }
        chunks.push(chunk.value);
      }
    } finally { reader.releaseLock(); }
    body = new Uint8Array(length);
    let offset = 0;
    for (const chunk of chunks) { body.set(chunk, offset); offset += chunk.byteLength; }
  }
  try {
    const upstream = await commandRequest({ userId: session.userId, tenantId: tenantIdFor(session.orgId),
      tenantAdmin: session.orgRole === "org:admin" }, "window-agents/" + target,
      { method: request.method, body, signal: request.signal },
      { passThroughErrors: true });
    return new Response(upstream.body, { status: upstream.status, headers: {
      ...headers, "Content-Type": upstream.headers.get("content-type") ?? "application/json",
    } });
  } catch { return empty(502); }
}

export { route as GET, route as POST, route as PUT };
