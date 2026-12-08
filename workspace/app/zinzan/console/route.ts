import { triggerIdentity } from "@/lib/trigger";
import { activeTenant } from "@/lib/tenant";
import { commandRequest } from "@/lib/tank";
import { sameOrigin } from "@/lib/settings-api";

export const dynamic = "force-dynamic";

// "Open store console": Tank makes a one-use, 60-second link to the console on the Zin.Zan
// edge (Tank #1409). The sign-in rides in the link's fragment, so this route only redirects.
const CONSOLE = /^https:\/\/[a-z0-9.-]+\/console#t=[0-9a-f-]{36}&a=[A-Za-z0-9._~%-]+$/;

function back(request: Request, reason: "refused" | "unavailable"): Response {
  return Response.redirect(new URL(`/zinzan?console=${reason}`, request.url), 303);
}

export async function POST(request: Request): Promise<Response> {
  try { sameOrigin(request); } catch { return new Response(null, { status: 403 }); }
  try {
    const identity = await triggerIdentity(await activeTenant());
    if (!identity) return back(request, "refused");
    const answer = await commandRequest(identity, "access/zinzan/console-link", { method: "POST", body: "{}" }, { passThroughErrors: true });
    if (answer.status === 403) return back(request, "refused");
    if (!answer.ok) return back(request, "unavailable");
    const body: unknown = await answer.json();
    const url = body && typeof body === "object" ? (body as { url?: unknown }).url : null;
    if (typeof url !== "string" || !CONSOLE.test(url)) return back(request, "unavailable");
    return new Response(null, { status: 303, headers: { location: url, "cache-control": "no-store", "referrer-policy": "no-referrer" } });
  } catch {
    return back(request, "unavailable");
  }
}
