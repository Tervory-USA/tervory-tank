"use server";

import { revalidatePath } from "next/cache";
import { consoleIdentity, zinzanTank } from "./tank";

export async function confirmEzCheck(form: FormData): Promise<void> {
  const id = String(form.get("id") ?? "");
  await zinzanTank.confirmEzCheck(await consoleIdentity(), id);
  revalidatePath("/zinzan");
  revalidatePath(`/zinzan/orders/${id}`);
}

export async function resendTransfer(form: FormData): Promise<void> {
  const id = String(form.get("id") ?? "");
  await zinzanTank.resend(await consoleIdentity(), id);
  revalidatePath("/zinzan");
  revalidatePath(`/zinzan/orders/${id}`);
}

export async function saveNoReplyHours(form: FormData): Promise<void> {
  await zinzanTank.saveNoReplyHours(await consoleIdentity(), form.get("hours"));
  revalidatePath("/zinzan");
}
