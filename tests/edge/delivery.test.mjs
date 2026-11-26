import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { readFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import path from "node:path";

const root = fileURLToPath(new URL("../../", import.meta.url));
const require = createRequire(path.join(root, "workspace/package.json"));
const { Miniflare, convertV4MiniflareOptions } = require("miniflare");
const { build } = require("esbuild");

test("queue resources declare explicit retention and a bounded dead-letter policy without enabling routes", async () => {
  const config = JSON.parse((await readFile(path.join(root, "workspace/wrangler.jsonc"), "utf8")).replace(/^\s*\/\/.*$/gm, ""));
  const resources = JSON.parse(await readFile(path.join(root, "workspace/edge/queues.json"), "utf8"));
  assert.equal(config.workers_dev, false); assert.equal(config.preview_urls, false);
  assert.equal(config.routes, undefined);
  const consumer = config.queues.consumers[0];
  assert.equal(consumer.max_retries, 3); assert.equal(consumer.max_concurrency, 10);
  assert.equal(consumer.dead_letter_queue, "workspace-waiting-dead-letters");
  assert.equal(resources.queues.find(row => row.queue_name === consumer.queue).settings.message_retention_period, 86400);
  assert.equal(resources.queues.find(row => row.queue_name === consumer.dead_letter_queue).settings.message_retention_period, 1209600);
});

test("the production consumer sends repeated delivery failures to Miniflare's dead-letter queue with only the opaque ID", async () => {
  const bundled = await build({ stdin: { contents: `
    import { consume } from "./workspace/edge/delivery.ts";
    export class UnavailableTenant {
      constructor(state) { this.state = state; }
      async fetch(request) {
        const count = await this.state.storage.get("attempts") ?? 0;
        if (new URL(request.url).pathname === "/count") return Response.json(count);
        await this.state.storage.put("attempts", count + 1);
        return new Response(null, { status: 503 });
      }
    }
    export default {
      queue: consume,
      async fetch(request, env) {
        if (new URL(request.url).pathname === "/attempts") return env.WORKSPACE_TENANTS.get(env.WORKSPACE_TENANTS.idFromName("unavailable-test-tenant")).fetch("https://tenant/count");
        const id = env.WORKSPACE_TENANTS.idFromName("unavailable-test-tenant").toString() + "." + crypto.randomUUID();
        await env.WORKSPACE_WORK.send({ id }); return Response.json({ id });
      }
    };`, resolveDir: root }, bundle: true, write: false, format: "esm", platform: "neutral" });
  const simulator = new Miniflare(convertV4MiniflareOptions({ workers: [
    { name: "delivery", modules: true, script: bundled.outputFiles[0].text, compatibilityDate: "2026-11-23",
      durableObjects: { WORKSPACE_TENANTS: { className: "UnavailableTenant", useSQLite: true } },
      queueProducers: { WORKSPACE_WORK: "failing-deliveries" },
      queueConsumers: { "failing-deliveries": { maxBatchSize: 1, maxBatchTimeout: 0, maxRetries: 3, retryDelay: 0, deadLetterQueue: "failed-deliveries" } } },
    { name: "dead-letters", modules: true, script: `const received = []; export default {
      async queue(batch) { for (const message of batch.messages) { received.push(message.body); message.ack(); } },
      async fetch() { return Response.json(received); }
    };`, compatibilityDate: "2026-11-23", queueConsumers: { "failed-deliveries": { maxBatchSize: 1, maxBatchTimeout: 0 } } },
  ] }));
  try {
    const envelope = await (await simulator.dispatchFetch("https://delivery.test/")).json();
    assert.match(envelope.id, /^[a-f0-9]{64}\.[a-f0-9-]{36}$/);
    const receiver = await simulator.getWorker("dead-letters");
    let received = [];
    const deadline = Date.now() + 10000;
    while (!received.length && Date.now() < deadline) {
      received = await (await receiver.fetch("https://dead-letters.test/")).json();
      if (!received.length) await new Promise(resolve => setTimeout(resolve, 50));
    }
    assert.deepEqual(received, [envelope]);
    assert.deepEqual(Object.keys(received[0]), ["id"]);
    assert.equal(await (await simulator.dispatchFetch("https://delivery.test/attempts")).json(), 4);
  } finally { await simulator.dispose(); }
});

test("server actions retain only structured business payloads and keep their existing errors", async () => {
  const bundled = await build({ entryPoints: [path.join(root, "workspace/edge/action.ts")], bundle: true, write: false, format: "esm", platform: "node" });
  const { waitingAction } = await import(`data:text/javascript;base64,${Buffer.from(bundled.outputFiles[0].text).toString("base64")}`);
  const symbol = Symbol.for("__cloudflare-context__");
  const previous = globalThis[symbol];
  const intents = [];
  const observation = { unavailable: true, defer: async intent => { intents.push(intent); } };
  globalThis[symbol] = { env: {}, ctx: { workspaceEdge: observation } };
  try {
    const failure = new TypeError("The request could not be confirmed. Check its status before trying again.");
    await assert.rejects(waitingAction("/api/edge/actions/trigger/confirm", JSON.stringify({ thread: "work", card: "work", action: "confirm" }),
      async () => { throw failure; }, "application/json"), error => error === failure);
    assert.equal(intents.length, 1);
    assert.deepEqual([...intents[0].headers.keys()], ["content-type"]);
    assert.deepEqual(await intents[0].json(), { thread: "work", card: "work", action: "confirm" });
    observation.denied = true;
    await assert.rejects(waitingAction("/api/edge/actions/trigger/confirm", "{}", async () => { throw failure; }, "application/json"), error => error === failure);
    assert.equal(intents.length, 1, "an access denial must never enqueue business work");
    observation.denied = false;
    observation.defer = async () => { throw new Error("Waiting storage unavailable"); };
    await assert.rejects(waitingAction("/api/edge/actions/trigger/confirm", "{}", async () => { throw failure; }, "application/json"), error => error === failure);
    delete globalThis[symbol];
    await assert.rejects(waitingAction("/api/edge/actions/trigger/confirm", "{}", async () => { throw failure; }, "application/json"), error => error === failure);
    assert.equal(intents.length, 1, "ordinary Node actions must keep their existing behavior");
  } finally { if (previous === undefined) delete globalThis[symbol]; else globalThis[symbol] = previous; }
});
