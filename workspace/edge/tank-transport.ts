import type { SigninPrincipal } from "../lib/trigger-signin-principal";

export type TankSettings = {
  TANK_URL?: string;
  TANK_URL_US?: string;
  TANK_URL_ZA?: string;
  TANK_API_KEY?: string;
  TANK_API_KEY_US?: string;
  TANK_API_KEY_ZA?: string;
  TANK_ACCESS_CLIENT_ID?: string;
  TANK_ACCESS_CLIENT_SECRET?: string;
};

const bytes = new TextEncoder();
const hex = (buffer: ArrayBuffer) => Array.from(new Uint8Array(buffer), byte => byte.toString(16).padStart(2, "0")).join("");

export function makeTankFetch(env: TankSettings, actor: SigninPrincipal | null) {
  return async (input: RequestInfo | URL, init: RequestInit = {}) => {
    const request = new Request(input, { ...init, redirect: "manual", cache: "no-store" });
    const url = new URL(request.url);
    const region = [
      [env.TANK_URL, env.TANK_API_KEY],
      [env.TANK_URL_US, env.TANK_API_KEY_US],
      [env.TANK_URL_ZA, env.TANK_API_KEY_ZA],
    ].find(([base]) => base && new URL(base).origin === url.origin);
    if (!region || url.protocol !== "https:" || !env.TANK_ACCESS_CLIENT_ID || !env.TANK_ACCESS_CLIENT_SECRET)
      throw new Error("Tank transport unavailable");

    request.headers.set("CF-Access-Client-Id", env.TANK_ACCESS_CLIENT_ID);
    request.headers.set("CF-Access-Client-Secret", env.TANK_ACCESS_CLIENT_SECRET);
    request.headers.delete("X-Tervory-User-Assertion");
    if (actor) {
      if (!region[1] || actor.expiresAt <= Date.now()) throw new Error("Tank identity unavailable");
      const body = await request.arrayBuffer();
      const payload = { v: 1, aud: "tank", tenant_id: actor.tenantId, user_id: actor.userId,
        role: actor.orgRole ?? "member", iat: Math.floor(Date.now() / 1000),
        nonce: crypto.randomUUID(), method: request.method, target: url.pathname + url.search,
        body_sha256: hex(await crypto.subtle.digest("SHA-256", body)) };
      const encoded = btoa(JSON.stringify(payload)).replaceAll("+", "-").replaceAll("/", "_").replace(/=+$/, "");
      const key = await crypto.subtle.importKey("raw", bytes.encode(region[1]), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
      const signature = hex(await crypto.subtle.sign("HMAC", key, bytes.encode("tervory-user-v1\n" + encoded)));
      request.headers.set("X-Tervory-User-Assertion", encoded + "." + signature);
      return fetch(new Request(request.url, { method: request.method, headers: request.headers, redirect: "manual",
        signal: request.signal, cache: "no-store", body: ["GET", "HEAD"].includes(request.method) ? undefined : body }));
    }
    // Public protocol and mobile sign-in calls have no verified Workspace session yet.
    return fetch(request);
  };
}
