"use server";

import { redirect } from "next/navigation";
import { createTigerWatch, deleteTigerWatch, updateTigerWatch } from "@/lib/tank";
import { currentTenant } from "@/lib/tenant";
import { EVERY_OPTIONS } from "./copy";
import { ALERT_SWITCH, type AlertKind } from "./model";

const EVERY = new Set<string>(EVERY_OPTIONS.map((item) => item.value));

function back(message: string): string {
  return `/tiger?tab=watch&notice=${encodeURIComponent(message)}`;
}

function plainError(err: unknown): string {
  const text = err instanceof Error ? err.message : "";
  const detail = /"detail"\s*:\s*"([^"]+)"/.exec(text)?.[1] ?? text;
  if (detail.includes("not signed in") || detail.includes("Trigger sign-in required")) return "Sign in to add a product.";
  if (detail.includes("already watched") || text.includes(" 409")) return "That page is already on the watch list.";
  if (detail.includes("url not allowed") || detail.includes("url is too long")) return "That address cannot be checked. Use a public page.";
  if (detail.includes("every must")) return "Choose how often to check.";
  if (text.includes(" 503") || detail.toLowerCase().includes("unreachable")) return "Tiger is not reachable right now.";
  if (detail.includes("threshold")) return "Enter a price move from 0 to 100 percent.";
  if (text.includes(" 404")) return "That product is already gone.";
  return "That could not be saved. Try again.";
}

export async function addProduct(formData: FormData): Promise<void> {
  const url = String(formData.get("url") ?? "").trim();
  const label = String(formData.get("label") ?? "").trim();
  const every = String(formData.get("every") ?? "").trim();

  if (!url) redirect(back("Enter the product page link."));
  if (!/^https?:\/\//i.test(url) || url.length > 2000) redirect(back("The address needs to be a public http or https page."));
  if (label.length > 200) redirect(back("The name is too long."));
  if (!EVERY.has(every)) redirect(back("Choose how often to check."));
  try {
    const tenant = await currentTenant();
    await createTigerWatch(tenant.tenantId, { url, label, every, threshold: 0, ...switches(formData) });
  } catch (err) {
    redirect(back(plainError(err)));
  }
  redirect("/tiger?tab=watch");
}

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** The five alert checkboxes, named by alert kind. An unticked box is off. */
function switches(formData: FormData): Record<(typeof ALERT_SWITCH)[AlertKind], boolean> {
  return Object.fromEntries((Object.keys(ALERT_SWITCH) as AlertKind[])
    .map((kind) => [ALERT_SWITCH[kind], formData.get(kind) === "on"])) as Record<(typeof ALERT_SWITCH)[AlertKind], boolean>;
}

/** Card controls. Off keeps the interval, threshold and alert choices. */
export async function updateProduct(formData: FormData): Promise<void> {
  const id = String(formData.get("id") ?? "").trim();
  const every = String(formData.get("every") ?? "").trim();
  const percent = Number(String(formData.get("threshold") ?? "0").trim() || "0");
  if (!UUID.test(id)) redirect(back("That product is already gone."));
  if (!EVERY.has(every)) redirect(back("Choose how often to check."));
  if (!Number.isFinite(percent) || percent < 0 || percent > 100) redirect(back("Enter a price move from 0 to 100 percent."));
  try {
    const tenant = await currentTenant();
    await updateTigerWatch(tenant.tenantId, id, {
      enabled: formData.get("enabled") === "on", every, threshold: Math.round(percent * 100) / 10000, ...switches(formData),
    });
  } catch (err) {
    redirect(back(plainError(err)));
  }
  redirect(back("Saved."));
}

export async function removeProduct(formData: FormData): Promise<void> {
  const id = String(formData.get("id") ?? "").trim();
  if (!UUID.test(id)) {
    redirect(back("That product is already gone."));
  }
  try {
    const tenant = await currentTenant();
    await deleteTigerWatch(tenant.tenantId, id);
  } catch (err) {
    redirect(back(plainError(err)));
  }
  redirect("/tiger?tab=watch");
}
