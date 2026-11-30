import { listTigerAlerts, listTigerObservations, listTigerWatches, listTigerSavings, type TigerSavings } from "@/lib/tank";
import { currentTenant } from "@/lib/tenant";
import { emptyData, fromTiger, type TigerData } from "./model";

export type TigerLoad = { data: TigerData; notice: string | null };

// The History receipts load on their own: a failed or malformed savings answer is an empty
// receipts list, never a blank page. The table already has its empty state.
async function loadReceipts(tenantId: string): Promise<TigerSavings[]> {
  try {
    const saved = await listTigerSavings(tenantId);
    return Array.isArray(saved?.receipts) ? saved.receipts : [];
  } catch {
    return [];
  }
}

export async function loadTiger(): Promise<TigerLoad> {
  try {
    const tenant = await currentTenant();
    const [listed, alerted, receipts] = await Promise.all([
      listTigerWatches(tenant.tenantId),
      listTigerAlerts(tenant.tenantId),
      loadReceipts(tenant.tenantId),
    ]);
    const watches = Array.isArray(listed.watches) ? listed.watches : [];
    const alerts = Array.isArray(alerted.alerts) ? alerted.alerts : [];
    if (watches.length === 0 && alerts.length === 0) return { data: receipts.length ? {...emptyData(), receipts} : emptyData(), notice: null };
    const unavailableUrls = new Set<string>();
    const urls = [...new Set([...watches.map((watch) => watch.url), ...alerts.map((alert) => alert.url)])];
    const batches = await Promise.all(urls.map(async (url) => {
      try {
        const data = await listTigerObservations(tenant.tenantId, url);
        if (!Array.isArray(data.observations)) throw new Error("Missing check history");
        return data.observations;
      } catch {
        unavailableUrls.add(url);
        return [];
      }
    }));
    return { data: {...fromTiger(watches, batches.flat(), alerts, new Date(), unavailableUrls), receipts}, notice: null };
  } catch (err) {
    const text = err instanceof Error ? err.message : "";
    if (text.includes("not signed in") || text.includes("Trigger sign-in required")) return { data: emptyData(), notice: null };
    return { data: emptyData(), notice: "Tiger is not reachable right now. No products are shown." };
  }
}
