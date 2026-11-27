import { auth } from "@/lib/trigger-signin";
import { isWorkspaceOrigin } from "@/lib/workspace-origin";
import { CommandRequestError, workspaceRequest } from "@/lib/tank";

export async function POST(request: Request) {
  const headers = { "Cache-Control": "private, no-store" };
  if (!isWorkspaceOrigin(request)) return Response.json({ key: "signon.origin_refused" }, { status: 403, headers });
  const principal = await auth();
  if (!principal.userId || !principal.tenantId) return Response.json({ key: "signon.signin_required" }, { status: 401, headers });
  try {
    const reply = await workspaceRequest({ userId: principal.userId, tenantId: principal.tenantId }, "/signon/team",
      { method: "POST", body: JSON.stringify(await request.json()) });
    return Response.json(reply, { status: 202, headers });
  } catch (err) {
    const status = err instanceof CommandRequestError ? err.status : 503;
    return Response.json({ key: "signon.invite_unavailable" }, { status, headers });
  }
}
