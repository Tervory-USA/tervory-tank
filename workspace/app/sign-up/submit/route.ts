import { createHash, timingSafeEqual } from "node:crypto";
import { isIP } from "node:net";
import { isWorkspaceOrigin } from "@/lib/workspace-origin";
import { registerClient } from "@/lib/tank";

export const runtime = "nodejs";
const headers = { "Cache-Control": "private, no-store" };

export async function POST(request: Request) {
  if (process.env.CLIENT_SIGNON_REGISTRATION_ENABLED !== "true") {
    return Response.json({ key: "signon.registration_unavailable" }, { status: 404, headers });
  }
  const expected = process.env.CLIENT_SIGNON_INGRESS_KEY;
  const presented = request.headers.get("x-signon-ingress");
  const address = request.headers.get("cf-connecting-ip") ?? "";
  const digest = (s: string) => createHash("sha256").update(s).digest();
  if (!expected || !presented || !timingSafeEqual(digest(expected), digest(presented)) || !isIP(address) ||
      !isWorkspaceOrigin(request) || request.headers.get("content-type")?.split(";")[0].trim() !== "application/json") {
    return Response.json({ key: "signon.origin_refused" }, { status: 403, headers });
  }
  try {
    const status = await registerClient(address, await request.json());
    const key = status === 202 ? "signon.check_email" : status === 429 ? "signon.registration_limited"
      : status === 422 ? "signon.invalid_contact" : "signon.registration_unavailable";
    return Response.json({ key }, { status, headers });
  } catch {
    return Response.json({ key: "signon.registration_unavailable" }, { status: 503, headers });
  }
}
