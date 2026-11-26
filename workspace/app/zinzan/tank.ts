import "server-only";
// The console reads and writes only through Tank (founder rule), as the signed-in tenant.
// Transfers: the FFL transfer-request routes (prompt 3, codex/ffl-nearest-dealer) on Tank's
// access layer. Dot analytics: tank/zinzan_console.py.
import { accessRequest, type AccessIdentity } from "@/lib/tank";
import { currentTenant } from "@/lib/tenant";
import { isTransferId, noReplyHours, type Analytics, type Grouping, type Transfer, type TransferPage } from "./model";

export async function consoleIdentity(): Promise<AccessIdentity> {
  const tenant = await currentTenant();
  return { tenantId: tenant.tenantId, userId: tenant.userId };
}

export const zinzanTank = {
  transfers: (actor: AccessIdentity) => accessRequest<TransferPage>(actor, "ffl/transfers"),
  transfer(actor: AccessIdentity, id: string) {
    if (!isTransferId(id)) throw new Error("Unknown order.");
    return accessRequest<Transfer & { no_reply_hours: number }>(actor, `ffl/transfers/${id}`);
  },
  confirmEzCheck(actor: AccessIdentity, id: string) {
    if (!isTransferId(id)) throw new Error("Unknown order.");
    return accessRequest<Transfer>(actor, `ffl/transfers/${id}/ezcheck`, {});
  },
  resend(actor: AccessIdentity, id: string) {
    if (!isTransferId(id)) throw new Error("Unknown order.");
    return accessRequest<Transfer>(actor, `ffl/transfers/${id}/resend`, {});
  },
  saveNoReplyHours(actor: AccessIdentity, value: unknown) {
    const hours = noReplyHours(value);
    if (hours === null) throw new Error("Choose a whole number of hours.");
    return accessRequest<{ no_reply_hours: number }>(actor, "ffl/settings", { no_reply_hours: hours });
  },
  analytics: (actor: AccessIdentity, by: Grouping) => accessRequest<Analytics>(actor, `zinzan/analytics?by=${by}`),
};
