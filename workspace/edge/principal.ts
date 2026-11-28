import { decode } from "next-auth/jwt";
import { tenantBindings, type SigninPrincipal } from "../lib/trigger-signin-principal";
import { WORKSPACE_SESSION_COOKIE } from "../lib/signin-cookies";

type SessionSettings = { TRIGGER_SIGNIN_WORKSPACE_SECRET?: string; TRIGGER_SIGNIN_ORG_TENANTS?: string };

export async function requestPrincipal(request: Request, env: SessionSettings): Promise<(SigninPrincipal & { idToken: string }) | null> {
  if (!env.TRIGGER_SIGNIN_WORKSPACE_SECRET) return null;
  try {
    // Match NextAuth's chunked HttpOnly session cookie, without importing the
    // Next server into the outer Worker before OpenNext initializes its runtime.
    const chunks = new Map<number, string>();
    let whole: string | undefined;
    for (const part of (request.headers.get("cookie") ?? "").split(";")) {
      const split = part.indexOf("=");
      if (split < 0) continue;
      const name = part.slice(0, split).trim();
      const value = part.slice(split + 1).trim();
      if (name === WORKSPACE_SESSION_COOKIE) {
        if (whole !== undefined) return null;
        whole = value;
      }
      const chunk = name.startsWith(`${WORKSPACE_SESSION_COOKIE}.`) ? /^\.(\d+)$/.exec(name.slice(WORKSPACE_SESSION_COOKIE.length)) : null;
      if (chunk) {
        const index = Number(chunk[1]);
        if (index > 15 || chunks.has(index)) return null;
        chunks.set(index, value);
      }
    }
    if (whole !== undefined && chunks.size) return null;
    const sorted = [...chunks].sort(([a], [b]) => a - b);
    if (sorted.some(([index], expected) => index !== expected)) return null;
    const cookie = whole ?? sorted.map(([, value]) => value).join("");
    if (!cookie || cookie.length > 65536) return null;
    const token = await decode({ token: cookie, secret: env.TRIGGER_SIGNIN_WORKSPACE_SECRET });
    const principal = token?.principal as SigninPrincipal | undefined;
    if (!principal || typeof principal.userId !== "string" || !/^[A-Za-z0-9_-]{1,200}$/.test(principal.userId)
      || typeof principal.orgId !== "string" || !Number.isSafeInteger(principal.expiresAt) || principal.expiresAt <= Date.now()
      || tenantBindings(env.TRIGGER_SIGNIN_ORG_TENANTS)[principal.orgId] !== principal.tenantId) return null;
    return typeof token?.idToken === "string" && token.idToken ? { ...principal, idToken: token.idToken } : null;
  } catch { return null; }
}
