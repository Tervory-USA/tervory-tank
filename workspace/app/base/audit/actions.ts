"use server";

import { redirect } from "next/navigation";
import { isFounder } from "@/lib/admin";
import { baseAuditRequest } from "@/lib/tank";
import { currentTenant } from "@/lib/tenant";
import { detail, id, MAX_CSV_BYTES, newSeed, pageHref } from "./audit";

async function founderTenant() {
  const tenant = await currentTenant();
  if (!isFounder(tenant.userId)) throw new Error("founder only");
  return tenant;
}

/** Draw 200 verified records from a finished campaign. Tank saves the seed, so a repeat returns the same audit. */
export async function drawAudit(form: FormData): Promise<void> {
  const campaign = id(String(form.get("campaign") ?? ""));
  if (!campaign) redirect(pageHref({ error: "Choose a campaign first." }));
  let target: string;
  try {
    const tenant = await founderTenant();
    const response = await baseAuditRequest(tenant.tenantId, tenant.userId, `campaigns/${campaign}/audits`,
      undefined, { seed: newSeed() });
    const body: unknown = await response.json().catch(() => null);
    if (!response.ok) {
      target = pageHref({ campaign, error: detail(body, "The audit could not be drawn. Nothing was saved.") });
    } else {
      const audit = id(String((body as { id?: unknown } | null)?.id ?? ""));
      target = pageHref({ campaign, audit, notice: "200 records drawn. Download the sheet, mark each one, then upload it." });
    }
  } catch {
    target = pageHref({ campaign, error: "Base is unavailable. Nothing was saved." });
  }
  redirect(target);
}

/** Save the checked sheet: only the verdict cells may differ from the downloaded one (Tank checks this). */
export async function reviewAudit(form: FormData): Promise<void> {
  const campaign = id(String(form.get("campaign") ?? ""));
  const audit = id(String(form.get("audit") ?? ""));
  if (!campaign || !audit) redirect(pageHref({ error: "Choose an audit first." }));
  const file = form.get("sheet");
  if (!(file instanceof File) || file.size === 0) redirect(pageHref({ campaign, audit, error: "Choose the checked CSV file." }));
  if (file.size > MAX_CSV_BYTES) redirect(pageHref({ campaign, audit, error: "That file is too large for one audit sheet." }));
  let target: string;
  try {
    const tenant = await founderTenant();
    const csv = await file.text();
    const response = await baseAuditRequest(tenant.tenantId, tenant.userId, `campaigns/${campaign}/audits/${audit}/review`,
      undefined, { csv });
    const body: unknown = await response.json().catch(() => null);
    target = response.ok
      ? pageHref({ campaign, audit, notice: "Verdicts saved. The source scores have been updated." })
      : pageHref({ campaign, audit, error: detail(body, "The sheet could not be saved. Nothing was changed.") });
  } catch {
    target = pageHref({ campaign, audit, error: "Base is unavailable. Nothing was changed." });
  }
  redirect(target);
}
