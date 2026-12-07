import { triggerIdentity } from "@/lib/trigger";
import { activeTenant } from "@/lib/tenant";
import { commandRequest, CommandRequestError } from "@/lib/tank";

// Shared by the tenant-admin settings proxies (developer keys, agent purchases). Tank checks
// the admin role itself; these only refuse what never needs a Tank call.
export const json = (body: unknown, status = 200) => Response.json(body, { status, headers: { "Cache-Control": "no-store" } });
export const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
export const MONEY = /^\d{1,7}(\.\d{1,2})?$/;

export class Refused extends Error { constructor(public status: number) { super(String(status)); } }

export function sameOrigin(request: Request): void {
  if (request.method === "GET") return;
  const origin = request.headers.get("origin");
  let host: string | null = null;
  try { host = origin ? new URL(origin).host : null; } catch { host = null; }
  if (!host || host !== (request.headers.get("host") ?? new URL(request.url).host)) throw new Refused(403);
}

export async function readJson(request: Request, limit = 4096): Promise<Record<string, unknown>> {
  if (!request.headers.get("content-type")?.startsWith("application/json")) throw new Refused(415);
  const reader = request.body?.getReader();
  if (!reader) throw new Refused(422);
  let raw = "", bytes = 0;
  const decoder = new TextDecoder();
  try {
    while (true) {
      const chunk = await reader.read();
      if (chunk.done) break;
      bytes += chunk.value.byteLength;
      if (bytes > limit) throw new Refused(413);
      raw += decoder.decode(chunk.value, { stream: true });
    }
    raw += decoder.decode();
  } finally { await reader.cancel().catch(() => {}); reader.releaseLock(); }
  let value: unknown;
  try { value = JSON.parse(raw); } catch { throw new Refused(422); }
  if (!value || typeof value !== "object" || Array.isArray(value)) throw new Refused(422);
  return value as Record<string, unknown>;
}

export type Identity = NonNullable<Awaited<ReturnType<typeof triggerIdentity>>>;

/** Runs one admin settings request; Tank's status passes through so pages can say why. */
export async function settingsProxy(request: Request, run: (identity: Identity) => Promise<Response>): Promise<Response> {
  try {
    sameOrigin(request);
    const identity = await triggerIdentity(await activeTenant());
    if (!identity) return json({}, 401);
    return await run(identity);
  } catch (error) {
    if (error instanceof Refused) return json({}, error.status);
    if (error instanceof CommandRequestError) return json({}, error.status);
    return json({}, 400);
  }
}

/** One Tank call; a refusal comes back as {} with Tank's status, never Tank's wording. */
export async function tank(identity: Identity, path: string, init: RequestInit = {}): Promise<Response> {
  const response = await commandRequest(identity, path, init, { passThroughErrors: true });
  if (response.status === 204) return json({ done: true });
  if (!response.ok) { await response.body?.cancel().catch(() => {}); return json({}, response.status); }
  return json(await response.json());
}
