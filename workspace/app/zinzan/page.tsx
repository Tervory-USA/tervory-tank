import { confirmEzCheck, resendTransfer, saveNoReplyHours } from "./actions";
import { consoleIdentity, zinzanTank } from "./tank";
import { OrdersView } from "./views";
import type { TransferPage } from "./model";

export const dynamic = "force-dynamic";

export default async function ZinzanOrdersPage() {
  let page: TransferPage | null = null;
  try {
    page = await zinzanTank.transfers(await consoleIdentity());
  } catch {
    page = null;
  }
  return <OrdersView page={page} actions={{ confirm: confirmEzCheck, resend: resendTransfer, saveHours: saveNoReplyHours }} />;
}
