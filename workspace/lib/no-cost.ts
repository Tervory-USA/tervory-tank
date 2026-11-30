// A model run whose cost is not set shows the founder's words, never a price, a zero or
// "free" (founder decision, 29 Nov 2026). A vendor fee without a price is not a model run
// and keeps its own wording. Tank marks vendor rows by `vendor` or a `vendor:` model name.
export const AI_WAS_USED = "AI was used";

type CostRow = { vendor?: string | null; model?: string | null };

export function isVendorRow(row: CostRow): boolean {
  return Boolean(row.vendor) || String(row.model ?? "").startsWith("vendor:");
}

// The words shown in place of a cost that is not set.
export function noCostWords(row: CostRow): string {
  return isVendorRow(row) ? "price not set" : AI_WAS_USED;
}
