// The Worker (edge/worker.mjs) answers as server.mjs does. Part 1 calls the
// handler directly with stand-in bindings; part 2 runs the real static export
// and a local R2 bucket under `wrangler dev`. Needs `npm run build` first.
import { spawn, spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import { existsSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";
import worker, { storeAddress } from "./edge/worker.mjs";

function assert(condition, message) {
  if (!condition) throw new Error(message);
}
if (!existsSync("out/index.html")) throw new Error("Run npm run build before this check.");

function memoryBucket() {
  const objects = new Map();
  return {
    objects,
    async head(key) { return objects.has(key) ? {} : null; },
    async get(key) { return objects.has(key) ? { json: async () => JSON.parse(objects.get(key)) } : null; },
    async put(key, value, options) {
      if (options?.onlyIf?.etagDoesNotMatch === "*" && objects.has(key)) return null;
      objects.set(key, value);
      return {};
    },
  };
}
const failing = { head: async () => null, get: async () => null, put: async () => { throw new Error("unavailable"); } };
const assets = { fetch: async request => new URL(request.url).pathname === "/internal/ammosync.html"
  ? new Response("<html></html>", { headers: { "content-type": "text/html" } }) : new Response(null, { status: 404 }) };

// Part 1: the handler.
const bucket = memoryBucket();
assert((await storeAddress(bucket, "  ada@example.com  ")).stored === true, "a valid address was not stored");
assert([...bucket.objects.values()].some(value => JSON.parse(value).email === "ada@example.com"), "the address was not written");
assert((await storeAddress(bucket, "ada@example.com")).stored === true, "an address already on file was reported as dropped");
assert(bucket.objects.size === 1, "a repeated address was written twice");
const bad = await storeAddress(bucket, "not-an-email");
assert(bad.status === 400 && bad.stored === false, "an invalid address was accepted");
const lost = await storeAddress(failing, "lost@example.com");
assert(lost.status === 500 && lost.stored === false, "a failed write reported success");

const env = { ASSETS: assets, RELEASE_SIGNUPS: memoryBucket() };
const www = await worker.fetch(new Request("https://www.tervory.com/rig?x=1"), env);
assert(www.status === 308 && www.headers.get("location") === "https://tervory.com/rig?x=1", "www is not redirected to the apex");
const failed = await worker.fetch(new Request("https://tervory.com/api/release-notice", { method: "POST",
  headers: { accept: "application/json", "content-type": "application/json" }, body: JSON.stringify({ email: "lost@example.com" }) }),
  { ASSETS: assets, RELEASE_SIGNUPS: failing });
assert(failed.status === 500 && (await failed.json()).stored === false, "a failed write returned success");
const big = await worker.fetch(new Request("https://tervory.com/api/release-notice", { method: "POST",
  headers: { accept: "application/json", "content-type": "application/json" }, body: JSON.stringify({ email: "a".repeat(5000) }) }), env);
assert(big.status === 400, "an oversized body was not rejected");
const put = await worker.fetch(new Request("https://tervory.com/", { method: "PUT" }), env);
assert(put.status === 405 && (await put.text()) === "Method not allowed", "a non-GET page request was not refused");
const internal = await worker.fetch(new Request("https://tervory.com/internal/ammosync"), env);
assert(internal.status === 200 && internal.headers.get("x-robots-tag") === "noindex, nofollow", "/internal is missing noindex");
const missing = await worker.fetch(new Request("https://tervory.com/no-such-page"), env);
assert(missing.status === 404 && (await missing.text()) === "Not found", "a missing page is not the plain Not found");

// Part 2: the real export and a local bucket under wrangler dev.
const port = await new Promise((resolve, reject) => {
  const server = createServer();
  server.once("error", reject);
  server.listen(0, "127.0.0.1", () => { const { port: free } = server.address(); server.close(() => resolve(free)); });
});
const state = mkdtempSync(join(tmpdir(), "tervory-site-worker-"));
const wrangler = join("node_modules", ".bin", "wrangler");
let logs = "";
const child = spawn(wrangler, ["dev", "--local", "--ip", "127.0.0.1", "--port", String(port), "--persist-to", state,
  "--show-interactive-dev-session=false", "--live-reload=false"], { stdio: ["ignore", "pipe", "pipe"],
  env: { ...process.env, WRANGLER_SEND_METRICS: "false", XDG_CONFIG_HOME: process.env.XDG_CONFIG_HOME ?? join(state, "config") } });
child.stdout.on("data", chunk => { logs += chunk.toString(); });
child.stderr.on("data", chunk => { logs += chunk.toString(); });
const base = `http://127.0.0.1:${port}`;
try {
  const started = Date.now();
  for (;;) {
    try { await fetch(`${base}/`); break; }
    catch {
      if (child.exitCode !== null || Date.now() - started > 120000) throw new Error(`wrangler dev did not start\n${logs.slice(-3000)}`);
      await new Promise(resolve => setTimeout(resolve, 250));
    }
  }
  const home = await fetch(`${base}/`);
  const homeText = await home.text();
  assert(home.status === 200 && homeText === readFileSync("out/index.html", "utf8"), "the homepage is not the exported page, byte for byte");
  assert(homeText.includes("Get early access") && homeText.includes("Join the list"), "served homepage is missing the form");
  const rig = await fetch(`${base}/rig`);
  assert(rig.status === 200 && (await rig.text()) === readFileSync("out/rig.html", "utf8"), "/rig is not the exported page");
  for (const path of ["/robots.txt", "/sitemap.xml"]) {
    const response = await fetch(`${base}${path}`);
    assert(response.status === 200 && (await response.text()) === readFileSync(`out${path}`, "utf8"), `${path} is not the exported file`);
  }
  const image = await fetch(`${base}/brand/base-on-light.png`);
  const bytes = Buffer.from(await image.arrayBuffer());
  assert(image.status === 200 && bytes.equals(readFileSync("out/brand/base-on-light.png")), "image bytes were changed");
  const hidden = await fetch(`${base}/internal/ammosync.html`);
  assert(hidden.status === 200 && hidden.headers.get("x-robots-tag") === "noindex, nofollow", "/internal is missing noindex");
  const notFound = await fetch(`${base}/no-such-page`);
  assert(notFound.status === 404 && (await notFound.text()) === "Not found", "a missing page is not the plain Not found");

  const json = await fetch(`${base}/api/release-notice`, { method: "POST",
    headers: { accept: "application/json", "content-type": "application/json" }, body: JSON.stringify({ email: "grace@example.com" }) });
  assert(json.status === 200 && (await json.json()).stored === true, "JSON submit did not confirm the write");
  const again = await fetch(`${base}/api/release-notice`, { method: "POST",
    headers: { accept: "application/json", "content-type": "application/json" }, body: JSON.stringify({ email: "grace@example.com" }) });
  assert(again.status === 200 && (await again.json()).stored === true, "an address already on file was reported as dropped");
  const html = await fetch(`${base}/api/release-notice`, { method: "POST",
    headers: { accept: "text/html", "content-type": "application/x-www-form-urlencoded" }, body: "email=nope" });
  const htmlText = await html.text();
  assert(html.status === 400 && htmlText.includes("That address was not saved."), "an invalid form post was not rejected");
  assert(!htmlText.includes("We'll email this address when we release."), "a dropped form post showed success");
  const form = await fetch(`${base}/api/release-notice`, { method: "POST",
    headers: { accept: "text/html", "content-type": "application/x-www-form-urlencoded" }, body: "email=june@example.com" });
  const formText = await form.text();
  assert(form.status === 200 && formText.includes("We'll email this address when we release."), "a stored form post did not confirm");
  assert(form.headers.get("x-robots-tag") === "noindex, nofollow", "the result page is missing noindex");
  const get = await fetch(`${base}/api/release-notice`, { headers: { accept: "text/html" } });
  assert(get.status === 405 && !(await get.text()).includes("We'll email"), "GET was treated as a submit");

} finally {
  child.kill("SIGTERM");
  await new Promise(resolve => { if (child.exitCode !== null) resolve(); else child.once("exit", resolve); setTimeout(resolve, 10000); });
}
// After wrangler dev stops: the addresses are in its local bucket, one object each.
for (const email of ["grace@example.com", "june@example.com"]) {
  const key = `release-signups/${createHash("sha256").update(email).digest("hex")}.json`;
  const read = spawnSync(wrangler, ["r2", "object", "get", `site-release-signups/${key}`, "--local", "--persist-to", state, "--pipe"],
    { encoding: "utf8", env: { ...process.env, WRANGLER_SEND_METRICS: "false", XDG_CONFIG_HOME: process.env.XDG_CONFIG_HOME ?? join(state, "config") } });
  assert(read.status === 0, `could not read the local bucket: ${read.stderr.slice(-500)}`);
  assert(JSON.parse(read.stdout).email === email, "the bucket does not hold the stored address");
}
for (const email of ["grace@example.com", "june@example.com"]) assert(!logs.includes(email), "the Worker log contains an address");
rmSync(state, { recursive: true, force: true });
console.log("Worker check passed.");
