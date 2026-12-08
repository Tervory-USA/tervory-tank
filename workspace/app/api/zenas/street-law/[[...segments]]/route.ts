import { auth, signinDirectory } from "@/lib/trigger-signin";
import { currentTenant } from "@/lib/tenant";
import { isWorkspaceOrigin } from "@/lib/workspace-origin";
import { cleanBody, refusal, roomPath } from "@/app/zenas/street-law/street-law";
import { zenas } from "../../tank";

/**
 * Street Law, server side only. The signed-in person is the actor; the active workspace is the
 * tenant. Tank (South Africa) accepts this attestation only with the Workspace key and works out
 * the founder flag itself; any flag a browser sends is never forwarded. The key stays here.
 */
export const runtime = "nodejs";
export const dynamic = "force-dynamic";

type Context = { params: Promise<{ segments?: string[] }> };
const reply = (body: unknown, status = 200) => Response.json(body, { status, headers: { "Cache-Control": "no-store" } });

async function jsonBody(req: Request): Promise<Record<string, unknown> | null> {
  const text = await req.text().catch(() => "");
  if (text.length > 64_000) return null;
  try {
    const value: unknown = JSON.parse(text || "{}");
    return value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : null;
  } catch {
    return null;
  }
}

async function serve(req: Request, context: Context) {
  if (req.method === "POST" && !isWorkspaceOrigin(req)) return reply({ error: "origin_required" }, 403);
  const path = roomPath(req.method, (await context.params).segments ?? []);
  if (!path) return reply({ error: "not_found" }, 404);
  let body: Record<string, unknown> | null = null;
  if (req.method === "POST") {
    const raw = await jsonBody(req);
    body = raw && cleanBody(path, raw);
    if (!body) return reply({ error: "invalid_request", message: "Check what you typed and try again." }, 400);
  }
  try {
    const identity = await auth();
    if (!identity.userId) return reply({ error: "not_signed_in" }, 401);
    const tenant = await currentTenant();
    if (tenant.userId !== identity.userId) return reply({ error: "not_found" }, 404);
    const client = await signinDirectory();
    const own = await client.organizations.getOrganizationMembershipList({ organizationId: tenant.orgId, userId: [tenant.userId], limit: 1 });
    if (!own.data.some((m) => m.publicUserData?.userId === tenant.userId)) return reply({ error: "not_found" }, 404);
    const headers = { "X-Street-Law-Actor": tenant.userId, "X-Street-Law-Tenant": tenant.tenantId };
    const response = body
      ? await zenas(path, { method: "POST", headers, body: JSON.stringify({ ...body, tenant_id: tenant.tenantId }), signal: req.signal })
      : await zenas(`${path}?${new URLSearchParams({ tenant_id: tenant.tenantId })}`, { method: "GET", headers, signal: req.signal });
    const data = await response.json().catch(() => null) as Record<string, unknown> | null;
    if (!response.ok) {
      const status = response.status >= 500 ? 503 : response.status;
      return reply({ error: "refused", message: refusal(response.status, data?.detail) }, status);
    }
    return reply(data ?? {}, response.status);
  } catch {
    return reply({ error: "room_unavailable", message: refusal(503, null) }, 503);
  }
}

export const GET = serve;
export const POST = serve;
