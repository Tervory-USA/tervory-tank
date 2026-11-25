import { triggerIdentity } from "@/lib/trigger";
import { activeTenant } from "@/lib/tenant";
import { CommandRequestError, commandRequest } from "@/lib/tank";
import { isScanId, toRecord, toReport, type RadixRecord, type RadixReport } from "./records-model";

async function identity() {
  try {
    return await triggerIdentity(await activeTenant());
  } catch {
    return null;
  }
}

/** The signed-in tenant's own completed scans and reports. Tank scopes the rows by the session tenant. */
export async function loadRecords(): Promise<RadixRecord[]> {
  const signedIn = await identity();
  if (!signedIn) return [];
  try {
    const data = await (await commandRequest(signedIn, "radix/reports/completed")).json();
    const rows: unknown[] = Array.isArray(data?.records) ? data.records : [];
    return rows.map(toRecord).filter((row): row is RadixRecord => row !== null);
  } catch {
    return [];
  }
}

/** One private report, or null when the session tenant does not own a completed scan with this id. */
export async function loadReport(scanId: string): Promise<RadixReport | null> {
  if (!isScanId(scanId)) return null;
  const signedIn = await identity();
  if (!signedIn) return null;
  try {
    return toReport(await (await commandRequest(signedIn, `radix/reports/${scanId.toLowerCase()}`)).json());
  } catch (error) {
    if (error instanceof CommandRequestError) return null;
    throw error;
  }
}
