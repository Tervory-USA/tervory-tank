#!/usr/bin/env node
// Edge smoke checks for the Workspace Worker while Tank is unreachable.
// Copied from tervory-workspace scripts/edge_smoke.mjs (14 Dec 2026) so Tank can deploy its Workspace mirror.
//
//   node ops/workspace_edge_smoke.mjs --local      build output under `wrangler dev`, signed in and signed out
//   node ops/workspace_edge_smoke.mjs <base-url>   a deployed Worker (staging workers.dev), signed out
//
// Local mode points TANK_URL at an .invalid host, so every Tank call fails. Its
// sign-in values are test-only: a random key generated in memory for this run,
// written to a private temporary file that wrangler reads and that is deleted on
// exit. They are never printed and are accepted by no real sign-in. A deployed
// Worker is only ever checked signed out; no real credential is used here.
import { spawn } from "node:child_process";
import { randomBytes } from "node:crypto";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("../", import.meta.url));
const workspace = path.join(root, "workspace");
const require = createRequire(path.join(workspace, "package.json"));

// The approved unavailable wording, read from the source the Worker renders.
const contracts = await readFile(path.join(workspace, "edge/contracts.ts"), "utf8");
const wording = name => {
  const prefix = `export const ${name} = "`;
  const start = contracts.indexOf(prefix);
  const end = start < 0 ? -1 : contracts.indexOf('";', start + prefix.length);
  const found = end < 0 ? "" : contracts.slice(start + prefix.length, end);
  if (!found || /["\n]/.test(found)) throw new Error(`edge/contracts.ts no longer exports ${name}`);
  return found;
};
const coldStartMessage = wording("coldStartMessage");
const unpricedColdStartMessage = wording("unpricedColdStartMessage");

// Model and hosting provider names never appear on a Tervory page.
const providerNames = /\b(?:OpenAI|Anthropic|Claude|ChatGPT|GPT-\d|Gemini|Mistral|Llama|DeepSeek|Qwen|Groq|Cohere|Perplexity|OpenRouter|LiteLLM|Together AI|Fireworks AI|xAI|Grok|Hostinger|Hetzner|Coolify)\b/;

const screens = [
  { path: "/", message: coldStartMessage },
  { path: "/control", message: coldStartMessage },
  { path: "/admin/unpriced", message: unpricedColdStartMessage },
  { path: "/chats" },
];

const failures = [];
const fail = message => { failures.push(message); console.error(`FAIL ${message}`); };
const pass = message => console.log(`ok   ${message}`);

async function get(base, pathname, cookie) {
  const headers = { accept: "text/html" };
  if (cookie) headers.cookie = `__Secure-tervory-session-token=${cookie}`;
  const response = await fetch(new URL(pathname, base), { redirect: "manual", headers, signal: AbortSignal.timeout(60000) });
  return { status: response.status, location: response.headers.get("location") ?? "", body: await response.text() };
}

function common(label, result, hidden = []) {
  if (result.status >= 500) return fail(`${label}: HTTP ${result.status}`);
  const name = providerNames.exec(result.body);
  if (name) return fail(`${label}: shows a provider name (${name[0]})`);
  if (hidden.some(value => value && result.body.includes(value))) return fail(`${label}: a sign-in value entered the page`);
  return true;
}

async function signedOut(base) {
  for (const { path: pathname } of screens) {
    const result = await get(base, pathname);
    const label = `signed out ${pathname}`;
    if (!common(label, result)) continue;
    const toSignIn = result.status >= 300 && result.status < 400 && new URL(result.location, base).pathname.startsWith("/sign-in");
    if (result.status === 200 || toSignIn) pass(`${label}: ${result.status}${toSignIn ? " to sign-in" : ""}`);
    else fail(`${label}: HTTP ${result.status} ${result.location}`);
  }
  const signIn = await get(base, "/sign-in");
  if (common("signed out /sign-in", signIn)) {
    if (signIn.status === 200) pass("signed out /sign-in: 200");
    else fail(`signed out /sign-in: HTTP ${signIn.status}`);
  }
}

async function signedIn(base, cookie, hidden) {
  for (const { path: pathname, message } of screens) {
    const result = await get(base, pathname, cookie);
    const label = `signed in ${pathname}`;
    if (!common(label, result, hidden)) continue;
    if (result.status !== 200) { fail(`${label}: HTTP ${result.status} ${result.location}`); continue; }
    // Sign-in settings come from the Worker, so a Tank outage never asks for setup.
    if (result.body.includes("<h1>Workspace setup</h1>")) { fail(`${label}: sign-in depended on Tank`); continue; }
    if (message && !(result.body.includes(message) && result.body.includes('role="status"'))) {
      fail(`${label}: the approved unavailable state is missing`);
      continue;
    }
    pass(`${label}: 200${message ? ` "${message}"` : ""}`);
  }
}

async function freePort() {
  return await new Promise((resolve, reject) => {
    const server = createServer();
    server.once("error", reject);
    server.listen(0, "127.0.0.1", () => { const { port } = server.address(); server.close(() => resolve(port)); });
  });
}

async function local() {
  const { encode } = require("next-auth/jwt");
  const { SignJWT } = require("jose");
  const key = randomBytes(48).toString("base64url");
  const org = "1001", tenant = "10000000-0000-4000-8000-000000000001", user = "edge-smoke-founder";
  const issuer = "https://oidc.edge-smoke.invalid", audience = "urn:workspace-edge:smoke-only";
  const settings = {
    TRIGGER_SIGNIN_WORKSPACE_SECRET: key, TANK_API_KEY: key,
    TANK_URL: "https://tank.edge-smoke.invalid", TANK_REGION: "us-east",
    TRIGGER_SIGNIN_ISSUER: "https://auth.tervory.com", TRIGGER_SIGNIN_CLIENT_ID: "edge-smoke",
    TRIGGER_SIGNIN_WORKSPACE_CLIENT_ID: "edge-smoke", TRIGGER_SIGNIN_PROJECT_ID: "edge-smoke",
    TRIGGER_SIGNIN_ORG_TENANTS: JSON.stringify({ [org]: tenant }),
    TERVORY_ADMIN_USER_IDS: user, NEXTAUTH_URL: "https://app.tervory.com",
  };
  const dir = await mkdtemp(path.join(tmpdir(), "edge-smoke-"));
  const envFile = path.join(dir, "smoke.env");
  // Single-quoted .env values are literal; none of these contain a single quote.
  await writeFile(envFile, Object.entries(settings).map(([name, value]) => `${name}='${value}'`).join("\n") + "\n", { mode: 0o600 });
  const port = await freePort();
  const wrangler = path.join(workspace, "node_modules/.bin/wrangler");
  const child = spawn(wrangler, ["dev", "--local", "--ip", "127.0.0.1", "--port", String(port), "--env-file", envFile,
    // The Worker sees the production origin, as it does on its route.
    "--local-upstream", "app.tervory.com", "--upstream-protocol", "https",
    "--persist-to", path.join(dir, "state"), "--show-interactive-dev-session=false", "--live-reload=false"], {
    cwd: workspace, stdio: ["ignore", "pipe", "pipe"],
    env: { ...process.env, WRANGLER_SEND_METRICS: "false", XDG_CONFIG_HOME: process.env.XDG_CONFIG_HOME ?? path.join(root, ".tmp/config") },
  });
  let log = "";
  const keep = chunk => { log = (log + chunk.toString()).slice(-20000); };
  child.stdout.on("data", keep); child.stderr.on("data", keep);
  const base = `http://127.0.0.1:${port}`;
  try {
    const deadline = Date.now() + 180000;
    for (;;) {
      if (child.exitCode !== null) throw new Error("wrangler dev exited before it was ready");
      try { await fetch(`${base}/sign-in`, { redirect: "manual", signal: AbortSignal.timeout(5000) }); break; }
      catch { if (Date.now() > deadline) throw new Error("wrangler dev was not ready within 3 minutes"); }
      await new Promise(resolve => setTimeout(resolve, 1000));
    }
    const expiresAt = Date.now() + 3600000;
    const idToken = await new SignJWT({ sub: user, org }).setProtectedHeader({ alg: "HS256" })
      .setIssuer(issuer).setAudience(audience).setExpirationTime(Math.floor(expiresAt / 1000)).sign(new TextEncoder().encode(key));
    const cookie = await encode({ secret: key, maxAge: 3600, token: { idToken, iss: issuer, aud: audience,
      principal: { userId: user, orgId: org, tenantId: tenant, orgRole: "org:admin", expiresAt },
      signinClaims: { sub: user, exp: Math.floor(expiresAt / 1000), "urn:zitadel:iam:user:resourceowner:id": org,
        "urn:zitadel:iam:org:project:roles": { org_admin: { [org]: "edge-smoke.invalid" } } } } });
    await signedIn(base, cookie, [key, cookie]);
    await signedOut(base);
  } catch (error) {
    fail(error.message);
    console.error(log.split(key).join("[redacted]").replace(/[A-Za-z0-9_-]{40,}/g, "[redacted]").slice(-4000));
  } finally {
    child.kill("SIGTERM");
    await new Promise(resolve => { if (child.exitCode !== null) resolve(); else child.once("exit", resolve); setTimeout(resolve, 10000); });
    await rm(dir, { recursive: true, force: true });
  }
}

const target = process.argv[2];
if (target === "--local") await local();
else if (target && /^https:\/\//.test(target)) await signedOut(target);
else { console.error("usage: edge_smoke.mjs --local | https://<worker address>"); process.exit(2); }
if (failures.length) { console.error(`${failures.length} smoke check(s) failed`); process.exit(1); }
console.log("All smoke checks passed.");
