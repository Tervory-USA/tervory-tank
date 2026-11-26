#!/usr/bin/env node
// Creates the Cloudflare resources one Worker environment binds, with wrangler,
// from the names in workspace/wrangler.jsonc and the retention in
// workspace/edge/queues.json. Safe to repeat: existing queues get their declared
// retention again; existing buckets are left as they are. Durable Objects are
// created by the config's migrations on deploy. Uses the CLOUDFLARE_API_TOKEN and
// CLOUDFLARE_ACCOUNT_ID the caller already has in its environment.
//
//   node scripts/edge_provision.mjs staging|production [--plan]
import { spawnSync } from "node:child_process";
import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const workspace = fileURLToPath(new URL("../workspace/", import.meta.url));
const target = process.argv[2];
const planOnly = process.argv.includes("--plan");
const config = JSON.parse(readFileSync(path.join(workspace, "wrangler.jsonc"), "utf8").replace(/^\s*\/\/.*$/gm, ""));
const env = config.env?.[target];
if (!env) { console.error(`usage: edge_provision.mjs ${Object.keys(config.env ?? {}).join("|")} [--plan]`); process.exit(2); }
const retention = new Map(JSON.parse(readFileSync(path.join(workspace, "edge/queues.json"), "utf8")).queues
  .map(row => [row.queue_name, row.settings.message_retention_period]));

const queues = [...new Set([
  ...(env.queues?.producers ?? []).map(row => row.queue),
  ...(env.queues?.consumers ?? []).flatMap(row => [row.queue, row.dead_letter_queue].filter(Boolean)),
])];
const buckets = [...new Set((env.r2_buckets ?? []).map(row => row.bucket_name))];
for (const queue of queues) if (!Number.isInteger(retention.get(queue))) {
  console.error(`edge/queues.json declares no retention for ${queue}`);
  process.exit(1);
}
if (env.kv_namespaces?.length || env.d1_databases?.length) {
  console.error("This environment binds KV or D1; add their creation here before deploying.");
  process.exit(1);
}

const wrangler = path.join(workspace, "node_modules/.bin/wrangler");
const run = args => spawnSync(wrangler, args, { cwd: workspace, stdio: ["ignore", "pipe", "pipe"], encoding: "utf8",
  env: { ...process.env, WRANGLER_SEND_METRICS: "false" } });
const must = args => {
  const result = run(args);
  if (result.status !== 0) {
    console.error(`wrangler ${args.slice(0, 3).join(" ")} failed:\n${(result.stderr || result.stdout).slice(-2000)}`);
    process.exit(1);
  }
};

for (const queue of queues) {
  const seconds = String(retention.get(queue));
  if (planOnly) { console.log(`queue ${queue}: retention ${seconds}s`); continue; }
  const exists = run(["queues", "info", queue]).status === 0;
  must(["queues", exists ? "update" : "create", queue, "--message-retention-period-secs", seconds]);
  console.log(`queue ${queue}: ${exists ? "exists, retention set" : "created"} (${seconds}s)`);
}
for (const bucket of buckets) {
  if (planOnly) { console.log(`bucket ${bucket}`); continue; }
  if (run(["r2", "bucket", "info", bucket]).status === 0) { console.log(`bucket ${bucket}: exists`); continue; }
  must(["r2", "bucket", "create", bucket]);
  console.log(`bucket ${bucket}: created`);
}
