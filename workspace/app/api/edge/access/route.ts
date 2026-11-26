import { currentTenant } from "@/lib/tenant";
import { auth } from "@/lib/trigger-signin";
import { commandRequest, CommandRequestError } from "@/lib/tank";

export async function GET() {
  try {
    const actor = await currentTenant();
    const identity = await auth();
    const result = await commandRequest({ ...actor, tenantAdmin: identity.orgRole === "org:admin" }, "tools");
    await result.body?.cancel();
    return new Response(null, { status: 204, headers: { "cache-control": "private, no-store" } });
  } catch (error) {
    return new Response(null, { status: error instanceof CommandRequestError && [401, 403].includes(error.status) ? error.status : 503,
      headers: { "cache-control": "private, no-store" } });
  }
}
