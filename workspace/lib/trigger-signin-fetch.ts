import "server-only";
import { cookies } from "next/headers";
import { serviceCall } from "../edge/tank-transport";
import { serviceFetch, sessionTransport } from "./tank-service-fetch";
import { auth, signinToken } from "./trigger-signin";
import { edgeContext, fetchWithDeadline } from "./request";
import { MOBILE_COOKIE, mobileIdentity } from "./mobile";

export async function signinFetch(input: URL | string | Request, init: RequestInit = {}): Promise<Response> {
  const target = new URL(input instanceof Request ? input.url : input.toString());
  const local = process.env.TANK_URL ?? "http://tank:8000";
  const headers = new Headers(init.headers ?? (input instanceof Request ? input.headers : undefined));
  if (!headers.has("x-tank-key") || serviceCall(target.pathname)) return serviceFetch(input, init);

  const mobile = (await cookies()).get(MOBILE_COOKIE)?.value;
  const method = init.method ?? (input instanceof Request ? input.method : "GET");
  const nativeOnly = method === "POST" && ["/v1/mobile/handshake", "/v1/personal-tokens"].includes(target.pathname);
  if (!nativeOnly && mobile && /^[a-f0-9-]{36}_[A-Za-z0-9_-]{43}$/.test(mobile)) {
    const identity = await mobileIdentity();
    const user = headers.get("x-tervory-user") || headers.get("x-tervory-admin");
    const tenant = headers.get("x-tervory-tenant");
    if (identity && (!user || user === identity.userId) && (!tenant || tenant === identity.tenantId)) {
      if (target.origin !== new URL(local).origin) throw new Error("Mobile sign-in belongs to its owning box");
      // Tank has just checked this opaque session against its database. Bind this one call.
      return fetchWithDeadline(input, init, sessionTransport({ ...identity, mobileSession: mobile,
        orgRole: identity.tenantAdmin ? "org:admin" : null }));
    }
  }
  const edgeSend = edgeContext()?.ctx.workspaceEdge?.tankFetch;
  if (edgeSend) return fetchWithDeadline(input, init, edgeSend);
  const principal = await auth();
  const actor = principal.userId && "expiresAt" in principal
    ? { ...principal, idToken: await signinToken() } : null;
  return fetchWithDeadline(input, init, sessionTransport(actor));
}
