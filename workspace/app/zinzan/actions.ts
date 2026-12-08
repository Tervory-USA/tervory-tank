"use server";

// Each action asks Tank, then the page reloads from Tank. A refusal leaves the page showing
// what Tank holds; the frames have no error wording, so none is added here.
import { revalidatePath } from "next/cache";
import { isTransferId } from "./model";
import { consoleIdentity, storeActor, zinzanTank } from "./tank";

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

const SHOP = /^[a-z0-9][a-z0-9-]{0,60}\.myshopify\.com$/;
const CLAIM = /^[A-Za-z0-9_-]{16,128}$/;
export type ShopifyClaim = "done" | "expired" | "member" | "error";

// The Zin.Zan Shopify app sends the merchant to /zinzan/connect after install with the shop and
// a one-use claim code. Tank, as the store's owner, finishes the connection.
export async function connectShopify(shop: unknown, claim: unknown): Promise<ShopifyClaim> {
  const store = typeof shop === "string" ? shop.toLowerCase() : "";
  const code = typeof claim === "string" ? claim : "";
  if (!SHOP.test(store) || !CLAIM.test(code)) return "expired";
  try {
    const actor = await storeActor();
    if (!actor) return "member";
    const status = await zinzanTank.claimShop(actor, store, code);
    if (status >= 200 && status < 300) return "done";
    return status === 410 || status === 422 ? "expired" : status === 403 ? "member" : "error";
  } catch {
    return "error";
  }
}
