// Explicit, read-only signed-in check. Never invoked by a workflow.
import { readFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { performance } from "node:perf_hooks";

async function check() {
  const env = process.env;
  if (env.CI || env.GITHUB_ACTIONS || env.CLIENT_SIGNON_LIVE_ENABLED !== "true") {
    process.stdout.write("Client sign-on live check is disabled.\n");
    return;
  }
  const org = env.CLIENT_SIGNON_TEST_ORGANISATION;
  const store = env.CLIENT_SIGNON_TEST_STORE;
  const state = env.CLIENT_SIGNON_TEST_SESSION_FILE;
  if (!org || !store || !state) throw Error("settings");
  const { request } = createRequire(new URL("../tests/browser/package.json", import.meta.url))("playwright");
  const origin = "https://app.tervory.com";
  const storage = JSON.parse(await readFile(state, "utf8"));
  const client = await request.newContext({ baseURL: origin, storageState: storage });
  const timings = {};
  async function read(path, step) {
    const start = performance.now();
    const reply = await client.get(path, { maxRedirects: 0 });
    timings[step] = Math.round(performance.now() - start);
    if (!reply.ok() || new URL(reply.url()).origin !== origin || !reply.headers()["content-type"]?.includes("application/json")) throw Error(step);
    return reply.json();
  }
  try {
    const context = await read("/api/workspace/signon/context", "context");
    if (context.organisation !== org || context.store !== store || context.connection !== "connected") throw Error("identity");
    const products = await read("/api/workspace/signon/products", "products");
    if (!products.products?.some(product => product.active) || context.catalogue !== "done") throw Error("readiness");
    console.log(JSON.stringify({ result: "passed", coverage: ["organisation", "products", "store", "catalogue"], milliseconds: timings }));
  } finally { await client.dispose(); }
}

check().catch(() => { console.error("Client sign-on live check failed."); process.exitCode = 1; });
