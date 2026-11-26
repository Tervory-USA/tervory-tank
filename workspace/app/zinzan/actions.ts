"use server";

// Each action asks Tank, then the page reloads from Tank. A refusal leaves the page showing
// what Tank holds; the frames have no error wording, so none is added here.
import { revalidatePath } from "next/cache";
import { isTransferId } from "./model";
import { consoleIdentity, zinzanTank } from "./tank";

async function onOrder(form: FormData, run: (id: string) => Promise<unknown>): Promise<void> {
  const id = String(form.get("id") ?? "");
  if (!isTransferId(id)) return;
  await run(id).catch(() => undefined);
  revalidatePath("/zinzan");
  revalidatePath(`/zinzan/orders/${id}`);
}

export async function confirmEzCheck(form: FormData): Promise<void> {
  const actor = await consoleIdentity();
  await onOrder(form, id => zinzanTank.confirmEzCheck(actor, id));
}

export async function resendTransfer(form: FormData): Promise<void> {
  const actor = await consoleIdentity();
  await onOrder(form, id => zinzanTank.resend(actor, id));
}

export async function saveNoReplyHours(form: FormData): Promise<void> {
  await zinzanTank.saveNoReplyHours(await consoleIdentity(), form.get("hours")).catch(() => undefined);
  revalidatePath("/zinzan");
}
