import { isModelPreviewPage, modelPreviewPolicy } from "./model-preview-policy";
import securityHeaders from "./security-headers.json";
import { makeTankFetch, type TankSettings } from "./tank-transport";
import next from "../.open-next/worker.js";
import { registrationHeaders } from "./registration";
import { requestPrincipal } from "./principal";
import { coldStartScreens, waitingContract } from "./contracts";
import { readLastSeen, unavailableDocument } from "./unavailable";
import { WorkspaceState, type WaitingWork } from "./state";
import type { SigninPrincipal } from "../lib/trigger-signin-principal";
import type { EdgeObservation } from "./runtime";
import { bodyBytes, InputError } from "../lib/route-input";
import { readEvents } from "../app/chats/contract";
import { productHostRewritePath } from "../lib/product-hosts";
import { stageUpload, type StagedBody } from "./upload";
import { TenantQueue } from "./tenant-queue";
import { consume } from "./delivery";
import { serveRigModel } from "./rig-models.mjs";

export { WorkspaceState, TenantQueue };

type Stub = { fetch(input: string, init?: RequestInit): Promise<Response> };
type Namespace = { idFromName(name: string): { toString(): string }; idFromString(id: string): unknown; get(id: unknown): Stub };
export type EdgeEnv = TankSettings & {
  WORKSPACE_STATE: Namespace;
  WORKSPACE_TENANTS: Namespace;
  WORKSPACE_UPLOADS: {
    put(key: string, value: ArrayBuffer): Promise<unknown>;
    get(key: string): Promise<{ body: ReadableStream<Uint8Array>; arrayBuffer(): Promise<ArrayBuffer> } | null>;
    delete(key: string): Promise<void>;
    createMultipartUpload(key: string): Promise<{ uploadPart(part: number, body: ArrayBuffer): Promise<{ partNumber: number; etag: string }>; complete(parts: { partNumber: number; etag: string }[]): Promise<unknown>; abort(): Promise<void> }>;
  };
  WORKSPACE_WORK: { send(body: { id: string }): Promise<void> };
  /** Rig's bucket; read only under its shared approved-model prefix (edge/rig-models.mjs). */
  RIG_MODELS?: { get(key: string): Promise<{ body: ReadableStream<Uint8Array>; size: number } | null> };
  CLIENT_SIGNON_INGRESS_KEY?: string;
  TRIGGER_SIGNIN_WORKSPACE_SECRET?: string;
  TRIGGER_SIGNIN_ORG_TENANTS?: string;
};
type Context = { waitUntil(promise: Promise<unknown>): void; passThroughOnException(): void; props?: unknown; workspaceEdge?: EdgeObservation };
type FetchHandler = (request: Request, env: EdgeEnv, ctx: Context) => Promise<Response>;
const privateHeaders = { "cache-control": "private, no-store" };
const waiting = () => Response.json({ error: "Queued", code: "edge_waiting" }, { status: 409, headers: privateHeaders });
const digest = async (value: string) => Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(value))), n => n.toString(16).padStart(2, "0")).join("");
const bodyDigest = async (body: ArrayBuffer) => Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", body)), n => n.toString(16).padStart(2, "0")).join("");
const stateFor = (env: EdgeEnv, scope: string) => env.WORKSPACE_STATE.get(env.WORKSPACE_STATE.idFromName(scope));
const tenantFor = (env: EdgeEnv, tenantKey: string) => env.WORKSPACE_TENANTS.get(env.WORKSPACE_TENANTS.idFromName(tenantKey));
const notify = (env: EdgeEnv, tenantKey: string, scope: string, id: string) => tenantFor(env, tenantKey).fetch("https://tenant/notify", { method: "POST", body: JSON.stringify({ scope, id }) });

function privateRead(request: Request) {
  const path = new URL(request.url).pathname;
  return request.method === "GET" && !["/cli/device", "/api/health"].includes(path) && !/^\/(?:_next|api\/(?:auth|trigger-signin|mobile)|sign-in|sign-up|mobile|oauth|mcp|v1|\.well-known)(?:\/|$)/.test(path)
    && !/\.(?:png|svg|ico|js|css|woff2?|ttf|webmanifest)$/.test(path);
}

async function saveWaiting(request: Request, payload: ArrayBuffer | StagedBody, scope: string, tenantKey: string, env: EdgeEnv) {
  const url = new URL(request.url);
  const id = request.headers.get("idempotency-key") ?? crypto.randomUUID();
  if (!/^[a-f0-9-]{36}$/i.test(id)) throw new Error("Invalid submission identifier");
  const staged = !(payload instanceof ArrayBuffer);
  const contentDigest = staged ? payload.digest : await bodyDigest(payload);
  const object = staged ? payload.object : `${scope}/${id}/${crypto.randomUUID()}`;
  const stub = stateFor(env, scope);
  // An immutable blob is shared only by duplicate notifications of this item.
  let queuedId = id;
  const previous = await stub.fetch(`https://state/work/${id}`);
  if (!previous.ok) {
    if (!staged) await env.WORKSPACE_UPLOADS.put(object, payload);
    const thread = /^\/chats\/api\/threads\/([\w-]+)/.exec(url.pathname)?.[1] ?? request.headers.get("x-workspace-thread");
    const returnTo = url.pathname.startsWith("/chats/") ? (thread && /^[a-f0-9-]{36}$/i.test(thread) ? `/chats?thread=${thread}` : "/chats")
      : url.pathname.includes("/actions/trigger/") ? "/trigger" : url.pathname.includes("/actions/vaults/") ? ({ base: "/base", lab: "/market-lab", tiger: "/tiger", zenas: "/zenas" }[url.pathname.split("/")[5]] ?? "/tasks")
      : url.pathname === "/api/base" ? "/data" : url.pathname === "/api/chat" ? "/chats" : url.pathname.startsWith("/market-lab/") ? "/market-lab" : url.pathname === "/api/tasks" ? "/tasks" : "/settings/paid-steps";
    let label = "";
    try { label = decodeURIComponent(request.headers.get("x-workspace-label") ?? url.searchParams.get("name") ?? "").replace(/[\x00-\x1f\x7f]/g, "").slice(0, 160); } catch { /* Optional user-supplied display metadata only. */ }
    const result = await stub.fetch("https://state/work", { method: "POST", body: JSON.stringify({ id, tenantKey, object, path: url.pathname + url.search,
      digest: contentDigest, fingerprint: await digest(JSON.stringify([request.method, url.pathname + url.search, contentDigest])), returnTo, label, method: request.method, contentType: request.headers.get("content-type") ?? "application/json", createdAt: Date.now(), state: "waiting", notified: false } satisfies WaitingWork) });
    if (!result.ok) {
      if ([409, 413].includes(result.status)) await env.WORKSPACE_UPLOADS.delete(object);
      throw new Error("Waiting storage unavailable");
    }
    const saved = await result.json() as WaitingWork;
    queuedId = saved.id;
    if (saved.object !== object) await env.WORKSPACE_UPLOADS.delete(object);
  } else if (staged) {
    const saved = await previous.json() as WaitingWork;
    if (saved.object !== object) await env.WORKSPACE_UPLOADS.delete(object);
  }
  // A failed notification leaves the durable waiting record intact. A later
  // user request can still list it; sending never means executing the action.
  try { await notify(env, tenantKey, scope, queuedId); } catch { /* Kept in the durable outbox; listing retries notification. */ }
}

/** Exported for workerd tests; production always uses the signed OIDC resolver. */
export function createEdgeHandler(fetchNext: FetchHandler, resolve: typeof requestPrincipal = requestPrincipal) {
  const handle: FetchHandler = async (incoming, env, ctx) => {
    const url = new URL(incoming.url);
    const headers = new Headers(incoming.headers);
    registrationHeaders(incoming, headers, env.CLIENT_SIGNON_INGRESS_KEY);
    if (waitingContract(incoming.method, url.pathname) && !headers.has("idempotency-key")) headers.set("idempotency-key", crypto.randomUUID());
    // Host routing follows the actual Worker request, never an attacker-supplied
    // proxy header. Middleware's existing product map and rewrites stay intact.
    headers.set("x-forwarded-host", url.host);
    headers.set("x-forwarded-proto", url.protocol.slice(0, -1));
    headers.set("host", url.host);
    let request = new Request(incoming, { headers });
    const principal: SigninPrincipal | null = await resolve(request, env);
    const tankFetch = makeTankFetch(env, principal);
    const scope = principal ? await digest(JSON.stringify([principal.tenantId, principal.userId])) : null;
    const tenantKey = principal ? await digest(principal.tenantId) : null;
    if (url.pathname === "/api/edge/work") {
      if (!scope) return new Response(null, { status: 401, headers: privateHeaders });
      if (request.method !== "GET") return new Response(null, { status: 405, headers: privateHeaders });
      const response = await stateFor(env, scope).fetch("https://state/work");
      const pending = await stateFor(env, scope).fetch("https://state/outbox");
      const items = await pending.json() as { id: string }[];
      ctx.waitUntil(Promise.all(items.map(item => notify(env, tenantKey!, scope, item.id))).catch(() => undefined));
      return response;
    }
    const resend = /^\/api\/edge\/work\/([a-f0-9-]{36})\/resend$/.exec(url.pathname);
    if (resend) {
      if (!scope) return new Response(null, { status: 401, headers: privateHeaders });
      if (request.method !== "POST" || request.headers.get("origin") !== url.origin) return new Response(null, { status: 403, headers: privateHeaders });
      const stub = stateFor(env, scope);
      // The tenant's own controller limits dispatch; no shared queue backlog
      // or another tenant's failures can hold this permit.
      const controller = tenantFor(env, tenantKey!);
      const permitBody = JSON.stringify({ scope, id: resend[1] });
      const permitted = await controller.fetch("https://tenant/permit", { method: "POST", body: permitBody });
      if (!permitted.ok) return waiting();
      // A cookie proves identity, not current membership. Resolve access through
      // Tank now, before claiming or executing any deferred business request.
      let access: Response;
      try { access = await fetchNext(new Request(new URL("/api/edge/access", url), { headers: request.headers }), env, { waitUntil: promise => ctx.waitUntil(promise), passThroughOnException: () => ctx.passThroughOnException(), props: ctx.props, workspaceEdge: { unavailable: false, tankFetch } }); }
      catch { await controller.fetch("https://tenant/release", { method: "POST", body: permitBody }); return waiting(); }
      if (!access.ok) { await controller.fetch("https://tenant/release", { method: "POST", body: permitBody }); return access; }
      const claimed = await stub.fetch(`https://state/claim/${resend[1]}`, { method: "POST" });
      if (!claimed.ok) { await controller.fetch("https://tenant/release", { method: "POST", body: permitBody }); return waiting(); }
      let streaming = false;
      try {
      const item = await claimed.json() as WaitingWork;
      if (!waitingContract(item.method, new URL(item.path, url).pathname)) return new Response(null, { status: 400, headers: privateHeaders });
      const payload = await env.WORKSPACE_UPLOADS.get(item.object);
      if (!payload) return waiting();
      const replayHeaders = new Headers(request.headers);
      replayHeaders.set("content-type", item.contentType);
      // Task submission's existing exclusive claim is deliberately irreversible
      // after an unknown result. An explicit user resend is a new proposal
      // intent; it must never reopen that original claim or bypass Confirm.
      const attemptKey = new URL(item.path, url).pathname === "/api/tasks" ? crypto.randomUUID() : item.id;
      replayHeaders.set("idempotency-key", attemptKey);
      replayHeaders.delete("content-length");
      // Only this explicit, current authenticated user request can resend.
      // The exclusive claim is never released on an uncertain outcome.
      const replayContext: Context = { waitUntil: promise => ctx.waitUntil(promise), passThroughOnException: () => ctx.passThroughOnException(),
        props: ctx.props, workspaceEdge: { unavailable: false, tankFetch, idempotencyKey: attemptKey } };
      let result: Response;
      try { result = await fetchNext(new Request(new URL(item.path, url), { method: item.method, headers: replayHeaders, body: payload.body }), env, replayContext); }
      catch { return waiting(); }
      if (result.ok && result.body && result.headers.get("content-type")?.includes("text/event-stream")) {
        const [downstream, evidence] = result.body.tee();
        streaming = true;
        ctx.waitUntil((async () => {
          let done = false, failed = false;
          try {
            await readEvents(evidence, event => { if (event.type === "done") done = true; if (event.type === "error") failed = true; });
            if (done && !failed) {
              await stub.fetch(`https://state/complete/${item.id}`, { method: "POST" });
              await env.WORKSPACE_UPLOADS.delete(item.object);
            }
          } catch { /* Outcome remains unknown: never release the exclusive claim. */ }
          finally { await controller.fetch("https://tenant/release", { method: "POST", body: permitBody }); }
        })());
        return new Response(downstream, { status: result.status, headers: result.headers });
      }
      if (result.ok && !result.headers.get("content-type")?.includes("text/event-stream")) {
        await stub.fetch(`https://state/complete/${item.id}`, { method: "POST" });
        await env.WORKSPACE_UPLOADS.delete(item.object);
      }
      return result;
      } finally {
        if (!streaming) await controller.fetch("https://tenant/release", { method: "POST", body: permitBody });
      }
    }
    const observation: EdgeObservation = { unavailable: false, tankFetch, idempotencyKey: headers.get("idempotency-key") ?? undefined };
    if (scope && tenantKey && request.method === "POST" && request.headers.get("origin") === url.origin) {
      observation.defer = async intent => {
        if (!waitingContract(intent.method, new URL(intent.url).pathname)) throw new Error("Unknown workspace endpoint.");
        const safeHeaders = new Headers(intent.headers);
        safeHeaders.set("idempotency-key", observation.idempotencyKey ?? crypto.randomUUID());
        const retained = new Request(intent, { headers: safeHeaders });
        const payload = await stageUpload(retained, scope, env, new URL(intent.url).pathname.includes("/vaults/") ? 32 * 1024 * 1024 + 256000 : 6 * 1024 * 1024);
        await saveWaiting(retained, payload, scope, tenantKey, env);
      };
    }
    const context: Context = { waitUntil: promise => ctx.waitUntil(promise), passThroughOnException: () => ctx.passThroughOnException(), props: ctx.props, workspaceEdge: observation };
    const cacheable = !!scope && privateRead(request);
    const key = cacheable ? await digest(JSON.stringify([url.origin, url.pathname, url.search,
      request.headers.get("rsc"), request.headers.get("next-router-state-tree"), request.headers.get("next-url"), request.headers.get("accept")])) : null;
    const contract = waitingContract(request.method, url.pathname);
    const queueable = !!scope && !!contract && request.headers.get("origin") === url.origin;
    if (queueable && !/^[a-f0-9-]{36}$/i.test(headers.get("idempotency-key") ?? "")) return Response.json({ error: "Reload the workspace before submitting this task." }, { status: 400, headers: privateHeaders });
    if (queueable && request.headers.has("idempotency-key")) {
      const existing = await stateFor(env, scope!).fetch(`https://state/work/${request.headers.get("idempotency-key")}`);
      if (existing.ok) return waiting();
    }
    let payload: ArrayBuffer | StagedBody | undefined;
    if (queueable) {
      // Buffer only the explicitly supported business payloads, never cookies,
      // bearer headers, Next action closures, OAuth exchanges, or vault settings.
      const length = Number(request.headers.get("content-length"));
      const vaultUpload = /^\/api\/edge\/actions\/vaults\/(?:base|lab|tiger|zenas)\/files$/.test(url.pathname);
      const streamUpload = url.pathname === "/api/base" || url.pathname === "/market-lab/files" || vaultUpload;
      const limit = url.pathname === "/api/base" ? 81 * 1024 * 1024 : streamUpload ? 32 * 1024 * 1024 + 256000 : 6 * 1024 * 1024;
      if (length > limit) return new Response(null, { status: 413, headers: privateHeaders });
      try {
        if (streamUpload) {
          payload = await stageUpload(request, scope!, env, limit);
          if (payload.size > 6 * 1024 * 1024) {
            // Avoid entering the Node CSV parser while Tank is down. The body
            // is already retained durably, with bounded multipart memory.
            let available = false;
            try { available = (await tankFetch(new URL("/health", env.TANK_URL), { signal: AbortSignal.timeout(30000), redirect: "manual" })).ok; }
            catch { /* Keep the staged input waiting. */ }
            if (!available) { await saveWaiting(request, payload, scope!, tenantKey!, env); return waiting(); }
          }
          const saved = await env.WORKSPACE_UPLOADS.get(payload.object);
          if (!saved) throw new Error("Waiting storage unavailable");
          request = new Request(request, { body: saved.body });
        } else payload = new Uint8Array(await bodyBytes(request.clone(), limit)).buffer;
      }
      catch (error) {
        if (error instanceof InputError) return Response.json({ error: error.message }, { status: error.status, headers: privateHeaders });
        throw error;
      }
      const contentDigest = payload instanceof ArrayBuffer ? await bodyDigest(payload) : payload.digest;
      const pending = await stateFor(env, scope!).fetch(`https://state/pending/${await digest(JSON.stringify([request.method, url.pathname + url.search, contentDigest]))}`);
      if (pending.ok) {
        if (!(payload instanceof ArrayBuffer)) await env.WORKSPACE_UPLOADS.delete(payload.object);
        return waiting();
      }
    }
    let response: Response;
    try { response = await fetchNext(request, env, context); }
    catch (error) {
      observation.unavailable = true;
      if (!cacheable && !queueable) throw error;
      response = new Response(null, { status: 502 });
    }
    // Authorization failures are never converted into stale private content or
    // queued mutations. A valid cookie is not a substitute for backend grants.
    if (observation.denied || [401, 403, 404].includes(response.status)) {
      if (cacheable && key) await stateFor(env, scope!).fetch(`https://state/snapshot/${key}`, { method: "DELETE" }).catch(() => undefined);
      if (payload && !(payload instanceof ArrayBuffer)) await env.WORKSPACE_UPLOADS.delete(payload.object);
      return response;
    }
    if (queueable && payload && (response.status >= 500 || observation.unavailable)) {
      try { await saveWaiting(request, payload, scope!, tenantKey!, env); }
      catch { return response; }
      return waiting();
    }
    if (queueable && payload && response.ok && response.body && response.headers.get("content-type")?.includes("text/event-stream")) {
      const [downstream, evidence] = response.body.tee();
      const retained = payload;
      ctx.waitUntil((async () => {
        let done = false, failed = false;
        try { await readEvents(evidence, event => { if (event.type === "done") done = true; if (event.type === "error") failed = true; }); }
        catch { failed = true; }
        if (!done || failed) await saveWaiting(request, retained, scope!, tenantKey!, env);
        else if (!(retained instanceof ArrayBuffer)) await env.WORKSPACE_UPLOADS.delete(retained.object);
      })());
      return new Response(downstream, { status: response.status, headers: response.headers });
    }
    if (payload && !(payload instanceof ArrayBuffer)) await env.WORKSPACE_UPLOADS.delete(payload.object);
    if (!cacheable || !key) return response;
    const type = response.headers.get("content-type") ?? "";
    if (!/text\/html|text\/x-component|application\/json/.test(type) && response.status < 500) return response;
    // Consume bounded presentation bodies so an outage discovered during RSC
    // rendering/body delivery is known before choosing the user's last view.
    let body: ArrayBuffer;
    try { body = await response.arrayBuffer(); }
    catch {
      observation.unavailable = true;
      response = new Response(null, { status: 502, headers: response.headers });
      body = new ArrayBuffer(0);
    }
    const screen = productHostRewritePath(url.host, url.pathname) ?? url.pathname;
    const approved = request.headers.has("rsc") ? undefined : coldStartScreens.find(path => path === screen);
    // A complete render of these screens always carries its last-seen block; any
    // other 200 page (an error boundary or fallback) is never kept as the last view.
    const incomplete = !!approved && response.ok && /text\/html/.test(type) && !readLastSeen(new TextDecoder().decode(body), approved);
    const failed = observation.unavailable || response.status >= 500 || incomplete;
    const stub = stateFor(env, scope!);
    if (failed) {
      const last = await stub.fetch(`https://state/snapshot/${key}`).catch(() => null);
      if (approved) {
        // The approved unavailable state, with this user's own last view greyed.
        const seen = last?.ok ? readLastSeen(await last.text(), approved) : null;
        return new Response(unavailableDocument(approved, seen), { headers: { ...privateHeaders, "content-type": "text/html; charset=utf-8" } });
      }
      if (last?.ok) return last;
    } else if (response.ok && body.byteLength <= 2 * 1024 * 1024 && !response.headers.has("set-cookie")) {
      const saved = await stub.fetch(`https://state/snapshot/${key}`, { method: "PUT", headers: response.headers, body }).catch(() => null);
      // A cache failure must not turn a healthy page into an outage.
      if (!saved?.ok) return new Response(body, { status: response.status, headers: response.headers });
    }
    const resultHeaders = new Headers(response.headers);
    resultHeaders.set("cache-control", "private, no-store");
    return new Response(body, { status: response.status, headers: resultHeaders });
  };
  return async (request: Request, env: EdgeEnv, ctx: Context) => {
    // Public, content-addressed Rig models: no sign-in, no Next.js, cached at the edge.
    const model = await serveRigModel(request, env, ctx).catch(() => new Response(null, { status: 502, headers: { "cache-control": "no-store" } }));
    if (model) return model;
    const response = await handle(request, env, ctx).catch(() => new Response(null, { status: 500 }));
    const result = new Response(response.body, response);
    for (const [name, value] of Object.entries(securityHeaders)) result.headers.set(name, value);
    if (isModelPreviewPage(new URL(request.url).pathname)) result.headers.set("Content-Security-Policy", modelPreviewPolicy);
    if (new URL(request.url).pathname === "/cli/device") {
      result.headers.set("Referrer-Policy", "no-referrer");
      result.headers.set("Cache-Control", "no-store");
    }
    return result;
  };
}

export default {
  fetch: createEdgeHandler((request, env, ctx) => next.fetch(request, env, ctx)),
  queue: consume,
};
