import "server-only";
// The console reads and writes only through Tank (founder rule), as the signed-in tenant.
// Transfers: Tank's FFL transfer-request routes (tank/ffl_transfers.py, PR #882).
// Dot analytics and the dealer no-reply time: tank/zinzan_console.py.
import { accessRequest, type AccessIdentity } from "@/lib/tank";
import { currentTenant } from "@/lib/tenant";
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
};
