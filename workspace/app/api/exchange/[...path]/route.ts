import { auth } from "@/lib/trigger-signin";
import { tenantIdFor } from "@/lib/tenant";
import { commandRequest } from "@/lib/tank";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

const id = "[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}";
const reads = new RegExp(`^imports/${id}(/rejected)?$`);
const writes = new RegExp(`^(connections|connections/${id}/imports|imports|imports/${id}/(chunks|preview|undo|confirm|writeback|writeback/${id}/confirm)|exports/[a-z][a-z0-9-]*)$`);
const headers = { "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff" };
const empty = (status: number) => new Response(null, { status, headers });

async function route(request: Request, context: { params: Promise<{ path: string[] }> }) {
  const session = await auth();
  if (!session.userId || !session.orgId) return empty(401);
  const url = new URL(request.url);
  const write = request.method === "POST";
  if (write && request.headers.get("origin") !== url.origin) return empty(403);
  const target = (await context.params).path.join("/");
  if (!(write ? writes : reads).test(target)) return empty(404);
  if (url.search && !(target.endsWith("/rejected") && /^\?after=\d+$/.test(url.search))) return empty(422);
  if (write && !request.headers.get("content-type")?.startsWith("application/json")) return empty(415);
  let body: Uint8Array<ArrayBuffer> | undefined;
  if (write && request.body) {
    const reader = request.body.getReader();
    const chunks: Uint8Array[] = [];
    let length = 0;
    // Base64 overhead and the JSON wrapper around one Tank upload part.
    const limit = Math.ceil(32 * 1024 * 1024 / 3) * 4 + 1024;
    try {
      while (true) {
        const chunk = await reader.read();
        if (chunk.done) break;
        length += chunk.value.byteLength;
        if (length > limit) { await reader.cancel(); return empty(413); }
        chunks.push(chunk.value);
      }
    } finally { reader.releaseLock(); }
    body = new Uint8Array(length);
    let offset = 0;
    for (const chunk of chunks) { body.set(chunk, offset); offset += chunk.byteLength; }
  }
  try {
    const upstream = await commandRequest({ userId: session.userId, tenantId: tenantIdFor(session.orgId),
      tenantAdmin: session.orgRole === "org:admin" }, "exchange/" + target + url.search,
      { method: request.method, body, signal: request.signal },
      { passThroughErrors: true });
    return new Response(upstream.body, { status: upstream.status, headers: {
      ...headers, "Content-Type": upstream.headers.get("content-type") ?? "application/json",
    } });
  } catch { return empty(502); }
}

export { route as GET, route as POST };
