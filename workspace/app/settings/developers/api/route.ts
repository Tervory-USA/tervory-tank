import { json, MONEY, readJson, Refused, settingsProxy, tank, UUID } from "@/lib/settings-api";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

// Tank for developers, for a tenant admin: list, make, re-budget and revoke keys, and read a
// key's receipts. A new key comes back once, in the POST answer, and is never stored here.
// 404 from Tank means the door is not switched on (DEVELOPER_DOOR_ENABLED).
function keyId(value: unknown): string {
  if (typeof value !== "string" || !UUID.test(value)) throw new Refused(422);
  return value;
}
function budget(value: unknown): string {
  const text = typeof value === "number" ? value.toFixed(2) : value;
  if (typeof text !== "string" || !MONEY.test(text) || Number(text) <= 0 || Number(text) > 100000) throw new Refused(422);
  return text;
}

export function GET(request: Request) {
  return settingsProxy(request, async identity => {
    const receipts = new URL(request.url).searchParams.get("receipts");
    if (receipts === null) return tank(identity, "developer/keys", { signal: request.signal });
    return tank(identity, `developer/keys/${keyId(receipts)}/receipts?limit=50`, { signal: request.signal });
  });
}

export function POST(request: Request) {
  return settingsProxy(request, async identity => {
    const input = await readJson(request);
    const name = typeof input.name === "string" ? input.name.trim() : "";
    if (!name || name.length > 100) return json({}, 422);
    return tank(identity, "developer/keys", { method: "POST", body: JSON.stringify({ name, monthly_budget_usd: budget(input.monthly_budget_usd) }) });
  });
}

export function PUT(request: Request) {
  return settingsProxy(request, async identity => {
    const input = await readJson(request);
    return tank(identity, `developer/keys/${keyId(input.key_id)}/budget`, { method: "PUT", body: JSON.stringify({ monthly_budget_usd: budget(input.monthly_budget_usd) }) });
  });
}

export function DELETE(request: Request) {
  return settingsProxy(request, async identity => {
    const input = await readJson(request);
    return tank(identity, `developer/keys/${keyId(input.key_id)}`, { method: "DELETE" });
  });
}
