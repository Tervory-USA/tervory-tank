import { auth, signinDirectory } from "@/lib/trigger-signin";
import { CommandRequestError, workspaceRequest } from "@/lib/tank";

export const dynamic = "force-dynamic";

export async function GET() {
  const headers = { "Cache-Control": "private, no-store" };
  const principal = await auth();
  if (!principal.tenantId || !principal.userId || !principal.orgId) {
    return Response.json({ key: "signon.signin_required" }, { status: 401, headers });
  }
  try {
    const actor = { userId: principal.userId, tenantId: principal.tenantId };
    const directory = await signinDirectory();
    const [org, store] = await Promise.all([
      directory.organizations.getOrganization({ organizationId: principal.orgId }),
      workspaceRequest<{ store: string | null; connection: string; catalogue: string; counts: unknown }>(actor, "/signon/store-status"),
    ]);
    return Response.json({ organisation: org.name, ...store }, { headers });
  } catch (err) {
    return Response.json({ key: "signon.context_unavailable" },
      { status: err instanceof CommandRequestError ? err.status : 503, headers });
  }
}
