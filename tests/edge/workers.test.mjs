import test from "node:test";
import assert from "node:assert/strict";
import { randomBytes, randomUUID, createHash } from "node:crypto";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import path from "node:path";

const root = fileURLToPath(new URL("../../", import.meta.url));
const require = createRequire(path.join(root, "workspace/package.json"));
const { Miniflare, Log, LogLevel, convertV4MiniflareOptions } = require("miniflare");
const { encode } = require("next-auth/jwt");
const { SignJWT, jwtVerify } = require("jose");
process.env.XDG_CONFIG_HOME = path.join(root, ".tmp/config");
process.env.WRANGLER_SEND_METRICS = "false";
const { unstable_getMiniflareWorkerOptions } = require("wrangler");

const tenants = { "1001": "10000000-0000-4000-8000-000000000001", "1002": "10000000-0000-4000-8000-000000000002" };
let mf;
let signingKey;
let upstreamCalls = 0;
let online = false;
const writes = [];
const paths = new Set();
const revoked = new Set();
const brokenStreams = new Set();

async function controllerFor(org = "1001") {
  const namespace = await mf.getDurableObjectNamespace("WORKSPACE_TENANTS");
  const key = createHash("sha256").update(tenants[org]).digest("hex");
  return namespace.get(namespace.idFromName(key));
}
async function receiptFor(user, org, id) {
  const controller = await controllerFor(org);
  const scope = createHash("sha256").update(JSON.stringify([tenants[org], user])).digest("hex");
  const receipt = await controller.fetch(`https://tenant/receipt/${scope}/${id}`);
  assert.equal(receipt.status, 200);
  return (await receipt.json()).id;
}
async function awaitTenantPace(org = "1001") {
  const controller = await controllerFor(org);
  const pace = await (await controller.fetch("https://tenant/pace")).json();
  const remaining = pace.nextDispatch - Date.now();
  if (remaining > 0) await new Promise(resolve => setTimeout(resolve, remaining + 20));
}

async function session(user = "edge-user", org = "1001", expired = false) {
  const expiresAt = Date.now() + (expired ? -60000 : 3600000);
  // Test-only issuer/audience. Values are generated in memory, never printed,
  // serialized into fixtures, written to disk, or accepted by real sign-in.
  const idToken = await new SignJWT({ sub: user, org }).setProtectedHeader({ alg: "HS256" })
    .setIssuer("https://oidc.workspace-edge-tests.invalid").setAudience("urn:workspace-edge:test-only")
    .setExpirationTime(Math.floor(expiresAt / 1000)).sign(new TextEncoder().encode(signingKey));
  return encode({ secret: signingKey, maxAge: expired ? -60 : 3600, token: { idToken,
    iss: "https://oidc.workspace-edge-tests.invalid", aud: "urn:workspace-edge:test-only",
    principal: { userId: user, orgId: org, tenantId: tenants[org], orgRole: "org:admin", expiresAt },
    signinClaims: { sub: user, exp: Math.floor(expiresAt / 1000),
      "urn:zitadel:iam:user:resourceowner:id": org,
      "urn:zitadel:iam:org:project:roles": { org_admin: { [org]: "edge-tests.invalid" } } },
  } });
}

function request(url, cookie, options = {}) {
  return mf.dispatchFetch(url, { redirect: "manual", ...options, headers: { host: new URL(url).host, ...(cookie ? { cookie: `__Secure-tervory-session-token=${cookie}` } : {}), ...options.headers } });
}

async function assertOk(response) {
  if (response.status !== 200) {
    const text = await response.clone().text();
    const error = text.match(/(?:Type|Reference|Syntax|Range)?Error: ([^<\n]+)/)?.[1] ?? text.match(/<h1[^>]*>([^<]+)/)?.[1] ?? "No runtime error title";
    assert.equal(response.status, 200, error.replace(/[A-Za-z0-9_-]{32,}/g, "[redacted]").slice(0, 300));
  }
  assert.equal(response.status, 200);
}

test.before(async () => {
  signingKey = randomBytes(48).toString("base64url");
  const { workerOptions: sourceOptions } = unstable_getMiniflareWorkerOptions(path.join(root, "workspace/wrangler.jsonc"));
  // Wrangler's local bundle contains a single ESM module; its source-tree
  // glob rules do not apply to the bundled entry supplied to workerd.
  const { modulesRules, ...workerOptions } = sourceOptions;
  mf = new Miniflare(convertV4MiniflareOptions({ ...workerOptions, rootPath: root, modules: true,
    scriptPath: path.join(root, ".tmp/edge-bundle/worker.js"),
    log: new Log(LogLevel.ERROR),
    handleStructuredLogs: entry => {
      console.error(JSON.stringify(entry).replace(/[A-Za-z0-9_-]{32,}/g, "[redacted]").slice(0, 1200));
    },
    bindings: { ...workerOptions.bindings,
      TRIGGER_SIGNIN_WORKSPACE_SECRET: signingKey, TANK_API_KEY: signingKey,
      TANK_URL: "https://tank.workspace-edge-tests.invalid", TANK_REGION: "us-east",
      TRIGGER_SIGNIN_ISSUER: "https://auth.tervory.com",
      TRIGGER_SIGNIN_CLIENT_ID: "edge-tests", TRIGGER_SIGNIN_WORKSPACE_CLIENT_ID: "edge-tests",
      TRIGGER_SIGNIN_PROJECT_ID: "edge-tests", TRIGGER_SIGNIN_ORG_TENANTS: JSON.stringify(tenants),
      TERVORY_ADMIN_USER_IDS: "edge-founder", NEXTAUTH_URL: "https://app.tervory.com",
    },
    outboundService: async request => {
      upstreamCalls++;
      if (!online) throw new Error("Offline test upstream");
      const url = new URL(request.url);
      paths.add(`${request.method} ${url.pathname}`);
      const directory = /^\/v1\/tenants\/([^/]+)\/home$/.exec(url.pathname);
      if (directory) return Response.json({ tenant_id: directory[1], home_region: "us-east" });
      if (url.pathname === "/v1/models") return Response.json([]);
      if (url.pathname === "/v1/command/tools") {
        const identity = await jwtVerify(request.headers.get("x-trigger-signin-token"), new TextEncoder().encode(signingKey),
          { issuer: "https://oidc.workspace-edge-tests.invalid", audience: "urn:workspace-edge:test-only" });
        assert.equal(identity.payload.sub, request.headers.get("x-tervory-user"));
        assert.equal(tenants[identity.payload.org], request.headers.get("x-tervory-tenant"));
        return Response.json([], { status: revoked.has(identity.payload.sub) ? 403 : 200 });
      }
      if (url.pathname === "/health") return Response.json({ ok: true });
      if (url.pathname === "/v1/case-studies/ensure") return Response.json({});
      // Each user's own dashboard source: the approved unavailable state may
      // only ever show what that same user was last shown.
      if (url.pathname === "/v1/dashboards/client") {
        const tenant = url.searchParams.get("tenant_id");
        return Response.json({ jobs_done: 1234, granted_squads: [], recent: [
          { id: "job-1", title: `${tenant}:dealer list`, status: "done" }, { id: "job-2", title: `${tenant}:lease`, status: "running" }] });
      }
      if (url.pathname === "/v1/client-savings") {
        const totals = { spent: "1.00", would_have_cost: "9558.00", saved: "9557.00", work_count: 1, jobs_count: 1, free_count: 0,
          top_cost: "0", top_spent: "0", top_saved: "0", top_count: 0, quality_pending: null };
        return Response.json({ as_of: new Date().toISOString(), revision: "1", total: totals, month: totals, daily: [], members: [] });
      }
      if (url.pathname === "/v1/base-product/founder/unpriced") return Response.json({ total: 2, rows: [
        { id: "receipt-older", tenant_id: tenants["1002"], ts: "2026-11-01T10:00:00Z", agent: "base", task_type: "lookup", vendor: "", units: null, cost_status: "not_set" },
        { id: "receipt-latest", tenant_id: tenants["1001"], ts: "2026-11-20T10:00:00Z", agent: "tiger", task_type: "price_check", vendor: "edge-vendor", units: null, cost_status: "not_set" }] });
      if (url.pathname === "/v1/command/threads") {
        const tenant = request.headers.get("x-tervory-tenant"), user = request.headers.get("x-tervory-user");
        const identity = await jwtVerify(request.headers.get("x-trigger-signin-token"), new TextEncoder().encode(signingKey),
          { issuer: "https://oidc.workspace-edge-tests.invalid", audience: "urn:workspace-edge:test-only" });
        assert.equal(identity.payload.sub, user);
        assert.equal(tenants[identity.payload.org], tenant);
        if (revoked.has(user)) return Response.json({}, { status: 403 });
        if (request.method === "POST") {
          writes.push({ tenant, user, key: request.headers.get("idempotency-key") });
          return Response.json({ thread_id: randomUUID() });
        }
        return Response.json([{ thread_id: "20000000-0000-4000-8000-000000000001", title: `${tenant}:${user}:private chat`,
          created_at: new Date().toISOString(), updated_at: new Date().toISOString(), spent_usd: 0, saved_usd: 0 }]);
      }
      if (request.method === "POST" && url.pathname === "/v1/market-lab/ask") {
        const body = await request.json();
        writes.push({ tenant: body.tenant_id, key: request.headers.get("idempotency-key"), room: "market-lab" });
        return Response.json({ answer: "Stored source result" });
      }
      if (request.method === "POST" && /^\/v1\/vaults\/(?:base|lab|tiger|zenas)\.vault\/files$/.test(url.pathname)) {
        const identity = await jwtVerify(request.headers.get("x-trigger-signin-token"), new TextEncoder().encode(signingKey),
          { issuer: "https://oidc.workspace-edge-tests.invalid", audience: "urn:workspace-edge:test-only" });
        assert.equal(tenants[identity.payload.org], url.searchParams.get("tenant_id"));
        writes.push({ tenant: tenants[identity.payload.org], key: request.headers.get("idempotency-key"), room: "market-lab" });
        assert((await request.arrayBuffer()).byteLength > 4);
        return Response.json({ ok: true });
      }
      if (request.method === "POST" && url.pathname === "/v1/command/trigger/console/propose") {
        writes.push({ key: request.headers.get("idempotency-key"), room: "trigger" });
        return Response.json({ thread_id: randomUUID(), card: { card_id: randomUUID(), status: "proposed" } });
      }
      if (request.method === "POST" && (/^\/v1\/command\/threads\/[\w-]+\/(?:turn|attachments|actions)$/.test(url.pathname) || /^\/v1\/command\/cards\/[\w-]+$/.test(url.pathname))) {
        const tenant = request.headers.get("x-tervory-tenant"), user = request.headers.get("x-tervory-user");
        const identity = await jwtVerify(request.headers.get("x-trigger-signin-token"), new TextEncoder().encode(signingKey),
          { issuer: "https://oidc.workspace-edge-tests.invalid", audience: "urn:workspace-edge:test-only" });
        assert.equal(identity.payload.sub, user);
        assert.equal(tenants[identity.payload.org], tenant);
        if (revoked.has(user)) return Response.json({}, { status: 403 });
        writes.push({ tenant, user, key: request.headers.get("idempotency-key") });
        if (url.pathname.endsWith("/turn")) return new Response(brokenStreams.has(user)
          ? 'event: token\ndata: {"text":"Partial response"}\n\nevent: error\ndata: {}\n\n'
          : 'event: done\ndata: {}\n\n', { headers: { "content-type": "text/event-stream" } });
        if (url.pathname.endsWith("/attachments")) return Response.json({ attachment_id: randomUUID(), size: (await request.arrayBuffer()).byteLength, model_readable: false });
        return Response.json({ card_id: randomUUID(), kind: "paid_run", summary: "Confirm", status: "confirmed" });
      }
      return Response.json({}, { status: 503 });
    },
  }));
  await mf.ready;
});

test.after(async () => { await mf?.dispose(); signingKey = undefined; });

test("a cold isolate recognizes an existing signed session before initializing Next", async () => {
  const response = await request("https://app.tervory.com/api/edge/work", await session("cold-user"));
  await assertOk(response);
  assert.deepEqual(await response.json(), []);
  assert.equal(upstreamCalls, 0);
});

test("Workers assets and existing public sign-in load without contacting Tank", async () => {
  const before = upstreamCalls;
  const asset = await request("https://app.tervory.com/brand/tervory-logo-reversed.png");
  assert.equal(asset.status, 200);
  assert((await asset.arrayBuffer()).byteLength > 0);
  const response = await request("https://app.tervory.com/sign-in");
  await assertOk(response);
  assert((await response.text()).includes("Trigger sign-in"));
  assert.equal(upstreamCalls, before);
});

test("OIDC sessions remain signed in on a cold Worker while Tank is unreachable", async () => {
  const cookie = await session();
  const response = await request("https://app.tervory.com/api/auth/session", cookie);
  await assertOk(response);
  const result = await response.json();
  assert.equal(result.principal.userId, "edge-user");
  assert.equal(result.principal.tenantId, tenants["1001"]);
  const expired = await request("https://app.tervory.com/chats", await session("edge-user", "1001", true));
  assert.equal(expired.status, 307);
  const missing = await request("https://app.tervory.com/api/edge/work");
  assert.equal(missing.status, 401);
});

test("chunked session cookies preserve identity; corrupt or mismatched sessions cannot read private state", async () => {
  const cookie = await session("chunk-user", "1001");
  const middle = Math.floor(cookie.length / 2);
  const chunked = `__Secure-tervory-session-token.0=${cookie.slice(0, middle)}; __Secure-tervory-session-token.1=${cookie.slice(middle)}`;
  const response = await mf.dispatchFetch("https://app.tervory.com/api/auth/session", { redirect: "manual", headers: { host: "app.tervory.com", cookie: chunked } });
  await assertOk(response);
  assert.equal((await response.json()).principal.userId, "chunk-user");
  const corrupt = await request("https://app.tervory.com/api/edge/work", cookie.slice(0, 50) + "!" + cookie.slice(51));
  assert.equal(corrupt.status, 401);
});

test("approved cold dashboard fallback stays HTTP 200", async () => {
  const response = await request("https://app.tervory.com/", await session());
  assert.equal(response.status, 200);
  assert((await response.text()).includes("Your workspace is unavailable. Please try again."));
});

function lastSeenIn(html) {
  const found = /<script type="application\/json" id="workspace-last-seen"[^>]*>([^<]*)<\/script>/.exec(html);
  return found ? JSON.parse(found[1]) : null;
}

test("approved unavailable states without a last view show only the approved status", async () => {
  online = false;
  const founder = await session("edge-founder");
  for (const [page, message] of [["/", "Your workspace is unavailable. Please try again."], ["/control", "Your workspace is unavailable. Please try again."],
    ["/admin/unpriced", "The console could not be loaded. Please try again."]]) {
    const response = await request(`https://app.tervory.com${page}`, await session(`cold-${page.length}`));
    if (page !== "/") { assert(response.status < 500); continue; }
    await assertOk(response);
    const body = await response.text();
    assert(body.includes(`<div class="eu-status" role="status"><img src="/edge-states/cloud-off.svg" width="24" height="24" alt=""><p>${message}</p></div>`));
    assert(!body.includes('class="eu-cached"'));
    const founderView = await request(`https://app.tervory.com${page}`, founder);
    await assertOk(founderView);
    const founderBody = await founderView.text();
    assert(founderBody.includes(message));
  }
  const unpriced = await (await request("https://app.tervory.com/admin/unpriced", founder)).text();
  for (const heading of ["When", "Account", "Work", "Provider", "Cost", "Receipt"]) assert(unpriced.includes(`<h2>${heading}</h2><p></p>`));
  for (const name of ["cloud-off", "status-dot", "clock-3", "monitor", "layers-3", "hard-drive", "credit-card", "receipt"]) {
    const asset = await request(`https://app.tervory.com/edge-states/${name}.svg`);
    assert.equal(asset.status, 200); assert((await asset.text()).includes("<svg"));
  }
});

test("Workspace home: Tank unreachable shows the approved state with this user's own last data, greyed", async () => {
  const a = await session("home-user", "1001"), b = await session("home-user", "1002");
  online = true;
  const liveA = await request("https://app.tervory.com/", a), liveB = await request("https://app.tervory.com/", b);
  await assertOk(liveA); await assertOk(liveB);
  const seenA = lastSeenIn(await liveA.text());
  assert.deepEqual(seenA, { screen: "/", jobsDone: "1,234", saved: "$9,557", recent: [
    { title: `${tenants["1001"]}:dealer list`, status: "Ready" }, { title: `${tenants["1001"]}:lease`, status: "In progress" }] });
  online = false;
  const down = await request("https://app.tervory.com/", a);
  await assertOk(down);
  const body = await down.text();
  assert(body.includes("Your workspace is unavailable. Please try again."));
  assert(body.includes('<p class="eu-label">Jobs done this month</p><p class="eu-value">1,234</p>'));
  assert(body.includes('<p class="eu-label">You saved</p><p class="eu-value">$9,557</p>'));
  assert(body.includes(`<p class="eu-title">${tenants["1001"]}:dealer list</p><img src="/edge-states/status-dot.svg" width="10" height="10" alt=""><p class="eu-state">Ready</p>`));
  assert(body.includes(`<p class="eu-state">In progress</p>`));
  assert(!body.includes(tenants["1002"]), "another tenant's last view never appears");
  const otherUser = await (await request("https://app.tervory.com/", await session("home-neighbour", "1001"))).text();
  assert(!otherUser.includes("dealer list") && !otherUser.includes('class="eu-cached"'));
  assert((await (await request("https://app.tervory.com/", b)).text()).includes(`${tenants["1002"]}:dealer list`));
});

test("Unpriced: Tank unreachable shows the six approved headings with the latest call the founder last saw", async () => {
  const founder = await session("edge-founder", "1001");
  online = true;
  const live = await request("https://app.tervory.com/admin/unpriced", founder);
  await assertOk(live);
  const seen = lastSeenIn(await live.text());
  assert.equal(seen.last.receipt, "receipt-latest"); assert.equal(seen.last.account, tenants["1001"]);
  assert.equal(seen.last.work, "tiger · price_check"); assert.equal(seen.last.provider, "edge-vendor"); assert.equal(seen.last.cost, "price not set");
  online = false;
  const down = await request("https://app.tervory.com/admin/unpriced", founder);
  await assertOk(down);
  const body = await down.text();
  assert(body.includes("The console could not be loaded. Please try again."));
  assert(body.includes(`<h2>When</h2><p>${seen.last.when}</p>`));
  assert(body.includes(`<h2>Account</h2><p>${tenants["1001"]}</p>`));
  assert(body.includes("<h2>Work</h2><p>tiger · price_check</p>"));
  assert(body.includes("<h2>Provider</h2><p>edge-vendor</p>"));
  assert(body.includes("<h2>Cost</h2><p>price not set</p>"));
  assert(body.includes("<h2>Receipt</h2><p>receipt-latest</p>"));
  assert(!body.includes("receipt-older"));
});

const pages = [
  "/access", "/access/live/20000000-0000-4000-8000-000000000001", "/admin", "/admin/autumbra", "/admin/feeds", "/admin/ghost", "/admin/homes", "/admin/unpriced",
  "/autumbra", "/autumbra/receipts/weekly/10000000-0000-4000-8000-000000000001", "/autumbra/undo/20000000-0000-4000-8000-000000000001",
  "/base", "/billing", "/chats", "/chats/evidence/20000000-0000-4000-8000-000000000001", "/chats/evidence/20000000-0000-4000-8000-000000000001/20000000-0000-4000-8000-000000000002",
  "/cli/sign-ins", "/control", "/control/signups", "/data", "/ledger", "/market-lab", "/market-lab/briefs", "/market-lab/briefs/20000000-0000-4000-8000-000000000001",
  "/market-lab/calibration", "/market-lab/sources/20000000-0000-4000-8000-000000000001", "/matters", "/mobile/bridge", "/mobile/callback", "/mobile/signed-out",
  "/moot", "/moot/20000000-0000-4000-8000-000000000001", "/onboarding", "/prices", "/radix", "/review", "/rig", "/rig/admin", "/rig/admin/three-d",
  "/settings/paid-steps", "/sign-in", "/sign-up", "/skala", "/skala/gold", "/tank", "/tank/moa", "/tank/proof", "/tasks", "/tiger", "/tisan", "/trigger", "/zenas", "/zenas/feeds",
];
for (const page of pages) test(`Tank connection failure: ${page} has no 5xx page`, async () => {
  online = false;
  const cookie = await session("edge-founder");
  const response = await request(`https://app.tervory.com${page}`, cookie);
  if (response.status >= 500) await assertOk(response);
  assert(response.status < 500, `${page}: ${response.status}`);
  assert(!response.headers.get("location")?.includes("/sign-in"), `${page}: signed-in identity was lost`);
  const body = await response.text();
  assert(!body.includes(signingKey) && !body.includes(cookie), "authentication values must never enter presentation bodies");
  assert(!body.includes("<h1>Workspace setup</h1>"), `${page}: sign-in configuration depended on Tank`);
});

for (const operation of ["turn", "attachments", "paid-step"]) test(`waiting ${operation} is retained and only the owner's explicit resend dispatches it once`, async () => {
  const thread = "20000000-0000-4000-8000-000000000001";
  const pathname = operation === "paid-step" ? `/chats/api/cards/${thread}` : `/chats/api/threads/${thread}/${operation}${operation === "attachments" ? "?name=edge-file.bin" : ""}`;
  const cookie = await session(`queue-${operation}`, "1001");
  const id = randomUUID();
  const body = operation === "attachments" ? new Uint8Array([1, 2, 3, 4]) : JSON.stringify(operation === "turn" ? { text: "Offline request", attachments: [] } : { action: "confirm" });
  online = false;
  const queued = await request(`https://app.tervory.com${pathname}`, cookie, { method: "POST", body, headers: {
    origin: "https://app.tervory.com", "idempotency-key": id, "x-workspace-thread": thread,
    "content-type": operation === "attachments" ? "application/octet-stream" : "application/json",
  } });
  assert.equal(queued.status, 409);
  assert.equal((await queued.json()).code, "edge_waiting");
  const scope = createHash("sha256").update(JSON.stringify([tenants["1001"], `queue-${operation}`])).digest("hex");
  const worker = await mf.getWorker();
  const ticket = await receiptFor(`queue-${operation}`, "1001", id);
  const before = writes.length;
  online = true;
  await worker.queue("workspace-waiting-work", [{ id: randomUUID(), timestamp: new Date(), attempts: 2, body: { id: ticket } }]);
  assert.equal(writes.length, before);
  await awaitTenantPace();
  const recovered = await request(`https://app.tervory.com/api/edge/work/${id}/resend`, cookie, { method: "POST", headers: { origin: "https://app.tervory.com" } });
  await assertOk(recovered);
  const result = await recovered.text();
  if (operation === "turn") assert(result.includes("event: done"));
  if (operation === "attachments") assert.equal(JSON.parse(result).size, 4);
  assert.equal(writes.length, before + 1);
  assert.equal(writes.at(-1).key, id);
  assert.equal((await request(`https://app.tervory.com/api/edge/work/${id}/resend`, cookie, { method: "POST", headers: { origin: "https://app.tervory.com" } })).status, 409);
  assert.equal(writes.length, before + 1);
});

test("Base's existing 80 MB file limit is retained in bounded R2 multipart staging during an outage", async () => {
  online = false;
  const cookie = await session("large-upload-user");
  const bytes = new Uint8Array(80 * 1024 * 1024).fill(0x61);
  bytes.set(new TextEncoder().encode("name\n"));
  const form = new FormData();
  form.set("batch", "edge-large-batch");
  form.set("preview", "false"); form.set("file", new Blob([bytes], { type: "text/csv" }), "edge.csv");
  // Encode with Node's matching FormData implementation before crossing the
  // simulator boundary (its undici version otherwise stringifies FormData).
  const wire = new Request("https://app.tervory.com/api/base", { method: "POST", body: form });
  const encoded = await wire.arrayBuffer();
  const response = await request(wire.url, cookie, { method: "POST", body: encoded, headers: {
    origin: "https://app.tervory.com", "content-type": wire.headers.get("content-type"), "idempotency-key": randomUUID(),
  } });
  assert.equal(response.status, 409); assert.equal((await response.json()).code, "edge_waiting");
  const waiting = await (await request("https://app.tervory.com/api/edge/work", cookie)).json();
  assert.equal(waiting.length, 1); assert.equal(waiting[0].state, "waiting");
  const bucket = await mf.getR2Bucket("WORKSPACE_UPLOADS");
  const scope = createHash("sha256").update(JSON.stringify([tenants["1001"], "large-upload-user"])).digest("hex");
  const objects = await bucket.list({ prefix: `${scope}/upload/` });
  assert.equal(objects.objects.length, 1);
  assert.equal(objects.objects[0].size, encoded.byteLength);
});

test("product host rewrites and canonical redirects use the actual host", async () => {
  online = false;
  const cookie = await session();
  const base = await request("https://base.tervory.com/", cookie);
  await assertOk(base);
  const body = await base.text();
  assert(body.includes("Base"));
  assert(!body.includes("Your workspace is unavailable. Please try again."));
  const spoof = await request("https://app.tervory.com/", cookie, { headers: { "x-forwarded-host": "base.tervory.com" } });
  assert((await spoof.text()).includes("Your workspace is unavailable. Please try again."));
  const moot = await request("https://app.tervory.com/moot", cookie);
  assert.equal(moot.status, 308);
  assert.equal(moot.headers.get("location"), "https://zenas.tervory.com/moot");
});

test("last successful chat data is isolated by user AND tenant across an outage", async () => {
  const a = await session("cache-user", "1001"), b = await session("cache-user", "1002"), other = await session("other-user", "1001");
  online = true;
  const aLive = await request("https://app.tervory.com/chats", a), bLive = await request("https://app.tervory.com/chats", b);
  if (aLive.status !== 200) console.error("Mock upstream paths", [...paths]);
  await assertOk(aLive); await assertOk(bLive);
  const aBody = await aLive.text(), bBody = await bLive.text();
  assert(aBody.includes(`${tenants["1001"]}:cache-user:private chat`));
  assert(bBody.includes(`${tenants["1002"]}:cache-user:private chat`));
  online = false;
  const aStale = await request("https://app.tervory.com/chats", a), bStale = await request("https://app.tervory.com/chats", b);
  assert.equal(await aStale.text(), aBody);
  assert.equal(await bStale.text(), bBody);
  const fresh = await request("https://app.tervory.com/chats", other);
  await assertOk(fresh);
  const freshBody = await fresh.text();
  assert(!freshBody.includes(`${tenants["1001"]}:cache-user:private chat`));
  assert(!freshBody.includes(`${tenants["1002"]}:cache-user:private chat`));
});

test("RSC navigation preserves each tenant's own last data", async () => {
  const a = await session("rsc-user", "1001"), b = await session("rsc-user", "1002");
  online = true;
  const options = { headers: { rsc: "1" } };
  async function navigation(cookie) {
    let target = "https://app.tervory.com/chats";
    for (let hop = 0; hop < 3; hop++) {
      const response = await request(target, cookie, options);
      if (response.status !== 307) return response;
      // Next 16 canonicalizes the RSC cache-busting parameter before rendering.
      const next = new URL(response.headers.get("location"), target);
      assert.equal(next.origin, "https://app.tervory.com"); assert.equal(next.pathname, "/chats");
      target = next.href;
    }
    assert.fail("RSC navigation did not finish its canonical redirect");
  }
  const liveA = await navigation(a), liveB = await navigation(b);
  await assertOk(liveA); await assertOk(liveB);
  assert.match(liveA.headers.get("content-type"), /text\/x-component/);
  const bodyA = await liveA.text(), bodyB = await liveB.text();
  assert(bodyA.includes(`${tenants["1001"]}:rsc-user:private chat`));
  assert(bodyB.includes(`${tenants["1002"]}:rsc-user:private chat`));
  online = false;
  assert.equal(await (await navigation(a)).text(), bodyA);
  assert.equal(await (await navigation(b)).text(), bodyB);
});

test("an interrupted chat stream retains the intent without blindly executing it again", async () => {
  const user = "interrupted-user", cookie = await session(user), id = randomUUID();
  brokenStreams.add(user); online = true;
  const response = await request("https://app.tervory.com/chats/api/threads/20000000-0000-4000-8000-000000000001/turn", cookie,
    { method: "POST", headers: { origin: "https://app.tervory.com", "content-type": "application/json", "idempotency-key": id },
      body: JSON.stringify({ text: "An interrupted turn", attachments: [] }) });
  await assertOk(response);
  assert((await response.text()).includes("event: error"));
  let list = [];
  for (let retry = 0; retry < 20 && !list.length; retry++) {
    list = await (await request("https://app.tervory.com/api/edge/work", cookie)).json();
    if (!list.length) await new Promise(resolve => setTimeout(resolve, 20));
  }
  assert.equal(list.length, 1); assert.equal(list[0].id, id);
  const before = writes.length, ticket = await receiptFor(user, "1001", id);
  const worker = await mf.getWorker();
  await worker.queue("workspace-waiting-work", [{ id: randomUUID(), timestamp: new Date(), attempts: 1, body: { id: ticket } }]);
  assert.equal(writes.length, before);
  brokenStreams.delete(user);
});

test("an upstream access denial invalidates the private last-view snapshot", async () => {
  const user = "denied-cache-user", cookie = await session(user);
  online = true;
  const live = await request("https://app.tervory.com/chats", cookie);
  assert((await live.text()).includes(`${tenants["1001"]}:${user}:private chat`));
  revoked.add(user);
  const denied = await request("https://app.tervory.com/chats", cookie);
  assert(!(await denied.text()).includes(`${tenants["1001"]}:${user}:private chat`));
  online = false;
  const unavailable = await request("https://app.tervory.com/chats", cookie);
  await assertOk(unavailable);
  assert(!(await unavailable.text()).includes(`${tenants["1001"]}:${user}:private chat`));
  revoked.delete(user);
});

for (const kind of ["ask", "files"]) test(`Market Lab ${kind} survives its room outage and requires an explicit current-user resend`, async () => {
  online = false;
  const cookie = await session(`market-${kind}`), id = randomUUID();
  let body, contentType;
  if (kind === "ask") { body = JSON.stringify({ question: "Stored source question" }); contentType = "application/json"; }
  else {
    const form = new FormData(); form.set("file", new Blob([new Uint8Array([1, 2, 3, 4])]), "source.bin");
    const encoded = new Request("https://app.tervory.com/market-lab/files", { method: "POST", body: form });
    body = await encoded.arrayBuffer(); contentType = encoded.headers.get("content-type");
  }
  const queued = await request(`https://app.tervory.com/market-lab/${kind}`, cookie, { method: "POST", body,
    headers: { origin: "https://app.tervory.com", "idempotency-key": id, "content-type": contentType } });
  assert.equal(queued.status, 409); assert.equal((await queued.json()).code, "edge_waiting");
  assert.equal((await (await request("https://app.tervory.com/api/edge/work", cookie)).json()).length, 1);
  online = true;
  await awaitTenantPace();
  const before = writes.length;
  await assertOk(await request(`https://app.tervory.com/api/edge/work/${id}/resend`, cookie,
    { method: "POST", headers: { origin: "https://app.tervory.com" } }));
  assert.equal(writes.length, before + 1); assert.equal(writes.at(-1).key, id);
});

for (const action of ["trigger/propose", "trigger/confirm", "vaults/base/files", "vaults/lab/files", "vaults/tiger/files", "vaults/zenas/files"]) test(`structured server-action recovery: ${action}`, async () => {
  online = false;
  const cookie = await session(`action-${action.replaceAll("/", "-")}`), id = randomUUID();
  let body, contentType;
  if (action.startsWith("vaults/")) {
    const form = new FormData(); form.set("file", new Blob([new Uint8Array([1, 2, 3, 4])]), "source.bin");
    const encoded = new Request("https://app.tervory.com/", { method: "POST", body: form });
    body = await encoded.arrayBuffer(); contentType = encoded.headers.get("content-type");
  } else {
    const item = "20000000-0000-4000-8000-000000000001";
    body = JSON.stringify(action.endsWith("confirm") ? { thread: item, card: item, action: "confirm" } : { tool: "trigger.post.approve", arguments: { post_id: item } });
    contentType = "application/json";
  }
  const response = await request(`https://app.tervory.com/api/edge/actions/${action}`, cookie, { method: "POST", body,
    headers: { origin: "https://app.tervory.com", "content-type": contentType, "idempotency-key": id } });
  assert.equal(response.status, 409); assert.equal((await response.json()).code, "edge_waiting");
  const listing = await (await request("https://app.tervory.com/api/edge/work", cookie)).json();
  assert.equal(listing.length, 1); assert.equal(listing[0].id, id);
  assert(!JSON.stringify(listing).includes(cookie), "session values must never enter waiting metadata");
  online = true;
  await awaitTenantPace();
  const before = writes.length;
  await assertOk(await request(`https://app.tervory.com/api/edge/work/${id}/resend`, cookie,
    { method: "POST", headers: { origin: "https://app.tervory.com" } }));
  assert.equal(writes.length, before + 1); assert.equal(writes.at(-1).key, id);
});

test("duplicate queue deliveries never replay an unsupported action; explicit recovery executes once", async () => {
  online = false;
  const cookie = await session("queue-user", "1001"), other = await session("queue-user", "1002"), sameTenant = await session("queue-neighbour", "1001");
  const id = randomUUID();
  const init = { method: "POST", headers: { origin: "https://app.tervory.com", "content-type": "application/json", "idempotency-key": id }, body: JSON.stringify({ title: "Offline chat" }) };
  const first = await request("https://app.tervory.com/chats/api/threads", cookie, init);
  assert.equal(first.status, 409); assert.equal((await first.json()).code, "edge_waiting");
  assert.equal((await request("https://app.tervory.com/chats/api/threads", cookie, init)).status, 409);
  const list = await (await request("https://app.tervory.com/api/edge/work", cookie)).json();
  assert.equal(list.length, 1); assert.equal(list[0].id, id);
  assert.deepEqual(await (await request("https://app.tervory.com/api/edge/work", other)).json(), []);
  assert.deepEqual(await (await request("https://app.tervory.com/api/edge/work", sameTenant)).json(), []);
  assert.equal((await request(`https://app.tervory.com/api/edge/work/${id}/resend`, other, { method: "POST", headers: { origin: "https://app.tervory.com" } })).status, 409);
  const scope = createHash("sha256").update(JSON.stringify([tenants["1001"], "queue-user"])).digest("hex");
  const worker = await mf.getWorker();
  const ticket = await receiptFor("queue-user", "1001", id);
  online = true;
  const before = writes.length;
  for (let delivery = 0; delivery < 2; delivery++) await worker.queue("workspace-waiting-work", [{ id: randomUUID(), timestamp: new Date(), attempts: delivery + 1, body: { id: ticket } }]);
  assert.equal(writes.length, before);
  await awaitTenantPace();
  const recovered = await request(`https://app.tervory.com/api/edge/work/${id}/resend`, cookie, { method: "POST", headers: { origin: "https://app.tervory.com" } });
  await assertOk(recovered);
  assert.equal(writes.length, before + 1);
  assert.equal(writes.at(-1).tenant, tenants["1001"]); assert.equal(writes.at(-1).user, "queue-user"); assert.equal(writes.at(-1).key, id);
  assert.equal((await request(`https://app.tervory.com/api/edge/work/${id}/resend`, cookie, { method: "POST", headers: { origin: "https://app.tervory.com" } })).status, 409);
  await worker.queue("workspace-waiting-work", [{ id: randomUUID(), timestamp: new Date(), attempts: 3, body: { id: ticket } }]);
  assert.equal(writes.length, before + 1);
  assert.deepEqual(await (await request("https://app.tervory.com/api/edge/work", cookie)).json(), []);
});

test("one tenant's flood is paced privately while another tenant can dispatch immediately", async () => {
  online = false;
  const a = await session("flood-user", "1001"), b = await session("timely-user", "1002");
  const ids = Array.from({ length: 24 }, () => randomUUID());
  for (const id of ids) {
    const response = await request("https://app.tervory.com/chats/api/threads", a, { method: "POST",
      headers: { origin: "https://app.tervory.com", "content-type": "application/json", "idempotency-key": id },
      body: JSON.stringify({ title: id }) });
    assert.equal(response.status, 409);
  }
  const id = randomUUID();
  assert.equal((await request("https://app.tervory.com/chats/api/threads", b, { method: "POST",
    headers: { origin: "https://app.tervory.com", "content-type": "application/json", "idempotency-key": id },
    body: JSON.stringify({ title: "Independent work" }) })).status, 409);
  const aController = await controllerFor("1001");
  const pace = await (await aController.fetch("https://tenant/pace")).json();
  assert(pace.pending > 0, "the flooding tenant must still have a backlog");
  online = true;
  revoked.add("flood-user");
  await awaitTenantPace("1001");
  const failing = Promise.all(ids.map(id => request(`https://app.tervory.com/api/edge/work/${id}/resend`, a,
    { method: "POST", headers: { origin: "https://app.tervory.com" } })));
  const before = writes.length, start = Date.now();
  const result = await request(`https://app.tervory.com/api/edge/work/${id}/resend`, b,
    { method: "POST", headers: { origin: "https://app.tervory.com" } });
  await assertOk(result);
  assert(Date.now() - start < 1500, "another tenant's backlog must not gate dispatch");
  assert.equal(writes.length, before + 1);
  assert.equal(writes.at(-1).tenant, tenants["1002"]);
  const failures = await failing;
  assert(failures.some(response => response.status === 403), "the other tenant's active access failures must be exercised");
  assert(failures.every(response => response.status < 500));
  revoked.delete("flood-user");
  assert.equal((await (await request("https://app.tervory.com/api/edge/work", a)).json()).length, ids.length);
});

test("forged and cross-tenant delivery tickets cannot notify or execute another tenant's work", async () => {
  online = false;
  const cookie = await session("forgery-user", "1002"), id = randomUUID();
  assert.equal((await request("https://app.tervory.com/chats/api/threads", cookie, { method: "POST",
    headers: { origin: "https://app.tervory.com", "content-type": "application/json", "idempotency-key": id },
    body: JSON.stringify({ title: "Private waiting work" }) })).status, 409);
  const ticket = await receiptFor("forgery-user", "1002", id);
  const ns = await mf.getDurableObjectNamespace("WORKSPACE_TENANTS");
  const aId = ns.idFromName(createHash("sha256").update(tenants["1001"]).digest("hex")).toString();
  const bScope = createHash("sha256").update(JSON.stringify([tenants["1002"], "forgery-user"])).digest("hex");
  const before = writes.length;
  const controller = await controllerFor("1001");
  assert.equal((await controller.fetch("https://tenant/permit", { method: "POST", body: JSON.stringify({ scope: bScope, id }) })).status, 404);
  const worker = await mf.getWorker();
  for (const envelope of [{ id: `${aId}.${ticket.split(".")[1]}` }, { id: `${ticket.split(".")[0]}.${randomUUID()}` },
    { id: ticket, tenant: tenants["1001"] }, { id }]) {
    const result = await worker.queue("workspace-waiting-work", [{ id: randomUUID(), timestamp: new Date(), attempts: 1, body: envelope }]);
    assert.equal(result.outcome, "ok");
  }
  assert.equal(writes.length, before);
  const list = await (await request("https://app.tervory.com/api/edge/work", cookie)).json();
  assert.equal(list.length, 1); assert.equal(list[0].state, "waiting");
});

test("manual recovery rechecks current upstream access and cannot execute after revocation", async () => {
  online = false;
  const user = "revoked-user", cookie = await session(user), id = randomUUID();
  assert.equal((await request("https://app.tervory.com/chats/api/threads", cookie, { method: "POST",
    headers: { origin: "https://app.tervory.com", "content-type": "application/json", "idempotency-key": id },
    body: JSON.stringify({ title: "Revoked before recovery" }) })).status, 409);
  revoked.add(user); online = true;
  await awaitTenantPace();
  const before = writes.length;
  const result = await request(`https://app.tervory.com/api/edge/work/${id}/resend`, cookie,
    { method: "POST", headers: { origin: "https://app.tervory.com" } });
  assert.equal(result.status, 403);
  assert.equal(writes.length, before);
  revoked.delete(user);
});
