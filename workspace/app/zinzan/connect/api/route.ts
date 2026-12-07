import { json, readJson, settingsProxy, tank } from "@/lib/settings-api";

export const dynamic = "force-dynamic";

// The Zin.Zan Shopify app sends the merchant here after install (tervory-zinzan #55) with the
// shop and a one-use claim code. Tank, as the store's owner, finishes the connection.
const SHOP = /^[a-z0-9][a-z0-9-]{0,60}\.myshopify\.com$/;
const CLAIM = /^[A-Za-z0-9_-]{16,128}$/;

export function POST(request: Request): Promise<Response> {
  return settingsProxy(request, async identity => {
    const body = await readJson(request);
    const shop = typeof body.shop === "string" ? body.shop.toLowerCase() : "";
    const claim = typeof body.claim === "string" ? body.claim : "";
    if (!SHOP.test(shop) || !CLAIM.test(claim)) return json({}, 422);
    return tank(identity, "access/zinzan/shopify/claim", { method: "POST", body: JSON.stringify({ shop, claim }) });
  });
}
