import "server-only";
// The console reads and writes only through Tank (founder rule), as the signed-in tenant.
// Transfers: Tank's FFL transfer-request routes (tank/ffl_transfers.py, PR #882).
// Dot analytics and the dealer no-reply time: tank/zinzan_console.py.
import { accessRequest, commandRequest, type AccessIdentity } from "@/lib/tank";
import { activeTenant, currentTenant } from "@/lib/tenant";
import { triggerIdentity } from "@/lib/trigger";
import {
  isTransferId, noReplyHours,
  type Analytics, type ConsoleSettings, type Grouping, type OrdersData, type Transfer,
} from "./model";

export async function consoleIdentity(): Promise<AccessIdentity> {
  const tenant = await currentTenant();
  return { tenantId: tenant.tenantId, userId: tenant.userId };
}

function transferPath(id: string, action = ""): string {
  if (!isTransferId(id)) throw new Error("Unknown order.");
  return `ffl/transfers/${id}${action}`;
}

export const zinzanTank = {
  async orders(actor: AccessIdentity): Promise<OrdersData> {
    const [transfers, settings] = await Promise.allSettled([
      accessRequest<{ transfers: Transfer[] }>(actor, "ffl/transfers"),
      accessRequest<ConsoleSettings>(actor, "zinzan/settings"),
    ]);
    return {
      transfers: transfers.status === "fulfilled" ? transfers.value.transfers : [],
      no_reply_hours: settings.status === "fulfilled" ? settings.value.no_reply_hours : null,
    };
  },
  async transfer(actor: AccessIdentity, id: string): Promise<Transfer> {
    return (await accessRequest<{ transfer: Transfer }>(actor, transferPath(id))).transfer;
  },
  confirmEzCheck: (actor: AccessIdentity, id: string) => accessRequest<{ status: string }>(actor, transferPath(id, "/ezcheck"), {}),
  resend: (actor: AccessIdentity, id: string) => accessRequest<{ status: string }>(actor, transferPath(id, "/resend"), {}),
  saveNoReplyHours(actor: AccessIdentity, value: unknown) {
    const hours = noReplyHours(value);
    if (hours === null) throw new Error("Choose a whole number of hours.");
    return accessRequest<ConsoleSettings>(actor, "zinzan/settings", { no_reply_hours: hours });
  },
  analytics: (actor: AccessIdentity, by: Grouping) => accessRequest<Analytics>(actor, `zinzan/analytics?by=${by}`),
  // "Open store console": Tank makes a one-use, 60-second link to the console on the Zin.Zan
  // edge (Tank #1409); the sign-in rides in the link's fragment. Owners and admins only.
  async consoleLink(actor: StoreActor): Promise<{ status: number; url: string | null }> {
    const answer = await commandRequest(actor, "access/zinzan/console-link", { method: "POST", body: "{}" }, { passThroughErrors: true });
    if (!answer.ok) { await answer.body?.cancel().catch(() => {}); return { status: answer.status, url: null }; }
    const body: unknown = await answer.json();
    const url = body && typeof body === "object" ? (body as { url?: unknown }).url : null;
    return { status: answer.status, url: typeof url === "string" ? url : null };
  },
  // The Shopify app's one-use claim (tervory-zinzan #55, Tank #1442): 200 connected,
  // 410 claim_expired, 403 not an owner or admin, 409 Shopify refused, 422 bad input.
  async claimShop(actor: StoreActor, shop: string, claim: string): Promise<number> {
    const answer = await commandRequest(actor, "access/zinzan/shopify/claim", { method: "POST", body: JSON.stringify({ shop, claim }) }, { passThroughErrors: true });
    await answer.body?.cancel().catch(() => {});
    return answer.status;
  },
};

/** The signed-in user as Tank's command routes see them; tenantAdmin sends the org:admin role. */
export type StoreActor = AccessIdentity & { tenantAdmin?: boolean };

export async function storeActor(): Promise<StoreActor | null> {
  return triggerIdentity(await activeTenant());
}
