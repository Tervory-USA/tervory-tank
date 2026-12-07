import { confirmEzCheck, resendTransfer, saveNoReplyHours } from "./actions";
import { consoleIdentity, zinzanTank } from "./tank";
import { OrdersView, type ConsoleNotice } from "./views";

export const dynamic = "force-dynamic";

export default async function ZinzanOrdersPage({ searchParams }: { searchParams: Promise<{ console?: string }> }) {
  const page = await zinzanTank.orders(await consoleIdentity());
  const reason = (await searchParams).console;
  const notice: ConsoleNotice = reason === "refused" || reason === "unavailable" ? reason : null;
  return <OrdersView page={page} notice={notice} actions={{ confirm: confirmEzCheck, resend: resendTransfer, saveHours: saveNoReplyHours }} />;
}
