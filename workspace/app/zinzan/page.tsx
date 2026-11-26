import { confirmEzCheck, resendTransfer, saveNoReplyHours } from "./actions";
import { consoleIdentity, zinzanTank } from "./tank";
import { OrdersView } from "./views";

export const dynamic = "force-dynamic";

export default async function ZinzanOrdersPage() {
  const page = await zinzanTank.orders(await consoleIdentity());
  return <OrdersView page={page} actions={{ confirm: confirmEzCheck, resend: resendTransfer, saveHours: saveNoReplyHours }} />;
}
