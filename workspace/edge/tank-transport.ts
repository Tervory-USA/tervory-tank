import type { SigninPrincipal } from "../lib/trigger-signin-principal";

export type TankSettings = {
  TANK_URL?: string;
  TANK_URL_US?: string;
  TANK_URL_ZA?: string;
  TANK_WORKSPACE_ASSERTION_KEY?: string;
  TANK_ACCESS_CLIENT_ID?: string;
  TANK_ACCESS_CLIENT_SECRET?: string;
};

const bytes = new TextEncoder();
const hex = (buffer: ArrayBuffer) => Array.from(new Uint8Array(buffer), byte => byte.toString(16).padStart(2, "0")).join("");

type NativeActor = SigninPrincipal & { idToken?: string };
type MobileActor = Pick<SigninPrincipal, "userId" | "tenantId" | "orgRole"> & { mobileSession: string };
export type TankActor = NativeActor | MobileActor;

export function serviceCall(path: string) {
  return path === "/v1/trigger-signin/config" || path === "/v1/mobile/session/exchange" ||
    path === "/v1/mobile/session/resolve" || path === "/v1/workspace/registration";
}

export function makeTankFetch(env: TankSettings, actor: TankActor | null, standalone = false) {
  return async (input: RequestInfo | URL, init: RequestInit = {}) => {
    const redirect = standalone && (init.redirect ?? (input instanceof Request ? input.redirect : undefined)) === "error" ? "error" : "manual";
    const request = new Request(input, { ...init, redirect, cache: "no-store" });
    const url = new URL(request.url);
    const configured = [env.TANK_URL, env.TANK_URL_US, env.TANK_URL_ZA];
    if (!configured.some(base => base && new URL(base).origin === url.origin))
      throw new Error("Tank transport unavailable");
    if (!standalone || env.TANK_ACCESS_CLIENT_ID || env.TANK_ACCESS_CLIENT_SECRET) {
      if (url.protocol !== "https:" || !env.TANK_ACCESS_CLIENT_ID || !env.TANK_ACCESS_CLIENT_SECRET)
        throw new Error("Tank transport unavailable");
      request.headers.set("CF-Access-Client-Id", env.TANK_ACCESS_CLIENT_ID);
      request.headers.set("CF-Access-Client-Secret", env.TANK_ACCESS_CLIENT_SECRET);
    }
    request.headers.delete("X-Tervory-User-Assertion");
    const userCall = !serviceCall(url.pathname);
    if (userCall && !actor && request.headers.has("x-tank-key") && ["x-tervory-user", "x-tervory-admin", "x-tervory-role"].some(name => request.headers.get(name)))
      throw new Error("Trigger sign-in required");
    if (actor && userCall) {
      if (!env.TANK_WORKSPACE_ASSERTION_KEY || ("expiresAt" in actor && actor.expiresAt <= Date.now())) throw new Error("Tank identity unavailable");
      for (const [name, value] of [["x-tervory-user", actor.userId], ["x-tervory-tenant", actor.tenantId]]) {
        const supplied = request.headers.get(name);
        if (supplied && supplied !== value) throw new Error("Tank identity mismatch");
        request.headers.set(name, value);
      }
      if (actor.orgRole && actor.orgRole !== "member") request.headers.set("x-tervory-role", actor.orgRole);
      else request.headers.delete("x-tervory-role");
      if ("idToken" in actor && actor.idToken) {
        request.headers.set("x-trigger-signin-token", actor.idToken);
        request.headers.set("x-trigger-signin-org", actor.orgId);
      }
      if ("mobileSession" in actor) {
        request.headers.delete("x-trigger-signin-token");
        request.headers.delete("x-trigger-signin-org");
        request.headers.set("x-mobile-session", actor.mobileSession);
      }
      const body = await request.arrayBuffer();
      const payload = { v: 1, aud: "tank-workspace", tenant_id: actor.tenantId, user_id: actor.userId,
        role: actor.orgRole ?? "member", iat: Math.floor(Date.now() / 1000),
        nonce: crypto.randomUUID(), method: request.method, target: url.pathname + url.search,
        body_sha256: hex(await crypto.subtle.digest("SHA-256", body)) };
      const encoded = btoa(JSON.stringify(payload)).replaceAll("+", "-").replaceAll("/", "_").replace(/=+$/, "");
      const key = await crypto.subtle.importKey("raw", bytes.encode(env.TANK_WORKSPACE_ASSERTION_KEY), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
      const signature = hex(await crypto.subtle.sign("HMAC", key, bytes.encode("tervory-user-v1\n" + encoded)));
      request.headers.set("X-Tervory-User-Assertion", encoded + "." + signature);
      return fetch(new Request(request.url, { method: request.method, headers: request.headers, redirect,
        signal: request.signal, cache: "no-store", body: ["GET", "HEAD"].includes(request.method) ? undefined : body }));
    }
    // Public protocol and mobile sign-in calls have no verified Workspace session yet.
    return fetch(request);
  };
}
