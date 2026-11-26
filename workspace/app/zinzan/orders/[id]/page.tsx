import { notFound } from "next/navigation";
import { confirmEzCheck, resendTransfer, saveNoReplyHours } from "../../actions";
import { isTransferId } from "../../model";
import { consoleIdentity, zinzanTank } from "../../tank";
import { OrderDetailView } from "../../views";

export const dynamic = "force-dynamic";

export default async function ZinzanOrderPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  if (!isTransferId(id)) notFound();
  const transfer = await zinzanTank.transfer(await consoleIdentity(), id).catch(() => null);
  if (!transfer) notFound();
  return <OrderDetailView transfer={transfer} hours={transfer.no_reply_hours}
    actions={{ confirm: confirmEzCheck, resend: resendTransfer, saveHours: saveNoReplyHours }} />;
}
