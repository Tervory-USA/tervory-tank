import { json, MONEY, readJson, Refused, settingsProxy, tank, UUID } from "@/lib/settings-api";
import { commandRequest } from "@/lib/tank";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

// Vouch, for a tenant admin: each agent's limits, the purchases waiting for a person, and the
// last 31 days of purchases with their receipts. 404 from Tank means Vouch is not switched on.
const AGENT = /^[a-z0-9][a-z0-9._-]{0,63}$/;
const VENDOR = /^[a-z0-9][a-z0-9.-]{0,252}$/;
const DECISIONS = new Set(["approve", "approve_vendor", "refuse", "freeze"]);

function money(value: unknown, allowZero: boolean): string {
  const text = typeof value === "number" ? value.toFixed(2) : value;
  if (typeof text !== "string" || !MONEY.test(text) || Number(text) > 1000000 || (!allowZero && Number(text) <= 0)) throw new Refused(422);
  return text;
}
function agent(value: unknown): string {
  if (typeof value !== "string" || !AGENT.test(value)) throw new Refused(422);
  return value;
}

export function GET(request: Request) {
  return settingsProxy(request, async identity => {
    const after = new Date(Date.now() - 31 * 86400_000).toISOString();
    const read = (path: string) => commandRequest(identity, path, { signal: request.signal }, { passThroughErrors: true });
    const [agents, held, recent] = await Promise.all([
      read("vouch/agents"),
      read("vouch/purchases?state=held&limit=500"),
      read(`vouch/purchases?after=${encodeURIComponent(after)}&limit=500`),
    ]);
    const failed = [agents, held, recent].find(response => !response.ok);
    if (failed) {
      await Promise.all([agents, held, recent].map(response => response.body?.cancel().catch(() => {})));
      return json({}, failed.status);
    }
    return json({ agents: (await agents.json()).agents, held: (await held.json()).purchases, recent: (await recent.json()).purchases });
  });
}

export function PUT(request: Request) {
  return settingsProxy(request, async identity => {
    const input = await readJson(request, 16384);
    const name = agent(input.agent);
    if (input.op === "freeze") {
      if (typeof input.frozen !== "boolean") return json({}, 422);
      return tank(identity, `vouch/agents/${name}/frozen`, { method: "PUT", body: JSON.stringify({ frozen: input.frozen }) });
    }
    if (input.op !== "limits") return json({}, 422);
    const level = input.skill_level;
    if (typeof level !== "number" || !Number.isInteger(level) || level < 0 || level > 3) return json({}, 422);
    if (!Array.isArray(input.vendors) || input.vendors.length > 200) return json({}, 422);
    const vendors = input.vendors.map(v => typeof v === "string" ? v.trim().toLowerCase() : "");
    if (vendors.some(v => !VENDOR.test(v))) return json({}, 422);
    return tank(identity, `vouch/agents/${name}`, { method: "PUT", body: JSON.stringify({
      monthly_budget_usd: money(input.monthly_budget_usd, false), auto_approve_usd: money(input.auto_approve_usd, true),
      skill_level: level, vendors: Array.from(new Set(vendors)),
    }) });
  });
}

export function POST(request: Request) {
  return settingsProxy(request, async identity => {
    const input = await readJson(request);
    if (typeof input.purchase_id !== "string" || !UUID.test(input.purchase_id)) return json({}, 422);
    if (typeof input.decision !== "string" || !DECISIONS.has(input.decision)) return json({}, 422);
    const note = typeof input.note === "string" ? input.note.trim().slice(0, 500) : "";
    return tank(identity, `vouch/purchases/${input.purchase_id}/decision`, { method: "POST", body: JSON.stringify({ decision: input.decision, note }) });
  });
}
