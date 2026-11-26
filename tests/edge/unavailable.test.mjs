import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import path from "node:path";

const root = fileURLToPath(new URL("../../", import.meta.url));
const require = createRequire(path.join(root, "workspace/package.json"));
const { build } = require("esbuild");

async function load() {
  const bundled = await build({ stdin: { contents: `
    export { lastSeen } from "./workspace/app/control/last-seen.ts";
    export { readLastSeen, lastSeenJson, unavailableMarkup } from "./workspace/edge/unavailable.ts";`, resolveDir: root },
  bundle: true, write: false, format: "esm", platform: "neutral", alias: { "@": path.join(root, "workspace") } });
  return import(`data:text/javascript;base64,${Buffer.from(bundled.outputFiles[0].text).toString("base64")}`);
}

const days = values => values.map((value, index) => ({ day: `2026-11-${String(index + 1).padStart(2, "0")}`, value }));
const view = {
  data: { skills: [{ last_eval_score: 0.9, eval_threshold: 0.8 }, { last_eval_score: 0.5, eval_threshold: 0.8 }] },
  signups: { total: 1214, thisWeek: 31, days: days([1, 2, 4]) },
  paying: { total: 9, thisWeek: 2, days: days([0, 0, 1]) },
  activity: { delivered: 4812, codePercent: 71, spent: 212.4, work: days([1, 3, 2]), spend: days([1, 1, 1]) },
  models: [{ taskType: "market_research", taskLabel: "market research", monthlySaving: 409.6 }],
  checks: 26, now: Date.parse("2026-11-03T12:00:00Z"), paused: false, workersPaused: false,
};

test("founder control keeps the figures and rows it showed for its approved unavailable state", async () => {
  const { lastSeen, lastSeenJson, readLastSeen, unavailableMarkup } = await load();
  const seen = lastSeen(view);
  assert.deepEqual(seen.metrics.map(row => [row.label, row.value, row.note]), [
    ["Sign-ups", "1,214", "+31 this week"], ["Paying clients", "9", "+2 this week"],
    ["Work done today", "4,812", "71% by code, no model"], ["Spent this month", "$212.40", ""]]);
  assert.equal(seen.metrics[0].points, "0,28 60,20 120,4");
  assert.deepEqual(seen.needs, { total: 3, items: [
    { text: "1 skills passed their tests", actions: ["Approve all"] },
    { text: "Cheaper model proven for market research · saves $410/mo", actions: ["Switch", "Later"] },
    { text: "Daily check: 26 examples", actions: ["Start"] }] });
  // The page stores it as JSON; the Worker reads it back from that user's own stored page.
  const page = `<main><script type="application/json" id="workspace-last-seen">${lastSeenJson(seen)}</script></main>`;
  const read = readLastSeen(page, "/control");
  assert.deepEqual(read, seen);
  assert.equal(readLastSeen(page, "/"), null, "a stored view is only ever reused for its own screen");
  const markup = unavailableMarkup("/control", read);
  assert(markup.includes('<p role="status">') === false);
  assert(markup.includes('<div class="eu-status" role="status"><img src="/edge-states/cloud-off.svg" width="24" height="24" alt=""><p>Your workspace is unavailable. Please try again.</p></div>'));
  assert(markup.includes('<p class="eu-label">Sign-ups</p><p class="eu-value">1,214</p><div class="eu-sub"><p>+31 this week</p><span></span><svg'));
  assert(markup.includes('<polyline points="0,28 60,20 120,4"'));
  assert(markup.includes('<div class="eu-needs-head"><h2>Needs you</h2><span></span><p>3</p></div>'));
  assert(markup.includes('<p>Cheaper model proven for market research · saves $410/mo</p><span class="eu-action">Switch</span><span class="eu-action eu-secondary">Later</span>'));
  assert(markup.includes('<p class="eu-label">Spent this month</p><p class="eu-value">$212.40</p><div class="eu-sub"><span></span>'));
});

test("stored values are data only: markup and script breakouts are escaped", async () => {
  const { lastSeenJson, readLastSeen, unavailableMarkup } = await load();
  const hostile = { screen: "/", jobsDone: "1", saved: "$1", recent: [{ title: "</script><img src=x onerror=alert(1)>", status: "Ready" }] };
  const json = lastSeenJson(hostile);
  assert(!json.includes("<") && !json.includes(">"));
  const read = readLastSeen(`<script type="application/json" id="workspace-last-seen">${json}</script>`, "/");
  assert.equal(read.recent[0].title, hostile.recent[0].title);
  const markup = unavailableMarkup("/", read);
  assert(!markup.includes("<img src=x") && markup.includes("&#60;/script&#62;&#60;img src=x onerror=alert(1)&#62;"));
  assert.equal(readLastSeen('<script type="application/json" id="workspace-last-seen">{not json</script>', "/"), null);
  const control = readLastSeen(`<script type="application/json" id="workspace-last-seen">${JSON.stringify({ screen: "/control", metrics: [{ label: "Sign-ups", value: "1", note: "", points: '0,1" onload="x' }], needs: { total: 0, items: [] } })}</script>`, "/control");
  assert.equal(control.metrics[0].points, null);
});
