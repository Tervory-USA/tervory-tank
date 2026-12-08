// Base case-study audit page: plain helpers (no I/O), shared by the page, its actions and node tests.

export const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
export const SAMPLE_SIZE = 200;
export const MAX_CSV_BYTES = 9_000_000;
export const FIELDS = ["website", "phone", "email"] as const;

export type Measurement = {
  sample_size: number; reviewed: number; correct: number; wrong: number; unsure: number; unreviewed: number;
  accuracy: number | null; confidence_interval: { lower: number; upper: number } | null;
};
export type AuditSummary = {
  id: string; seed: number; population_size: number; created_at: string; created_by: string;
  reviewed_at: string | null; reviewed_by: string | null; measurement: Measurement;
};
export type CampaignState = { state: string; status: string; records: number };
export type Campaign = {
  id: string; name: string; created_at: string; records: number; finished: boolean;
  states: CampaignState[]; audits: AuditSummary[];
};
export type Band = { min: number; max: number; count: number };
export type Histogram = { verified_records: number; bands: Band[]; missing_confidence: number;
  states: { state: string; verified_records: number; bands: Band[]; missing_confidence: number }[] };
export type FieldValue = { value?: unknown; verified?: boolean; source_url?: string };
export type AuditRecord = { record_id: string; name: string; state: string; licence_type: string;
  confidence: number | null; checked_at: string; fields: Record<string, FieldValue | undefined> };
export type Audit = AuditSummary & { campaign_id: string; population_sha256: string; records: AuditRecord[];
  verdicts: Record<string, string> };
export type Reliability = { source: string; field: string; correct: number; wrong: number; checked: number;
  accuracy: number | null; wilson_lower: number | null; audits: number };

export function id(value: string | string[] | undefined): string | null {
  const one = Array.isArray(value) ? value[0] : value;
  return one && UUID.test(one) ? one.toLowerCase() : null;
}

/** A fresh sampling seed. The seed is saved with the audit, so the same draw can be repeated. */
export function newSeed(random: () => number = Math.random): number {
  return Math.floor(random() * 2 ** 48);
}

export function percent(value: number | null | undefined): string {
  return value === null || value === undefined || !Number.isFinite(value) ? "—" : `${(value * 100).toFixed(1)}%`;
}

export function band(b: Band): string {
  return `${b.min}–${b.max}`;
}

export function day(value: string | null | undefined): string {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "—" : date.toISOString().slice(0, 10);
}

/** What the campaign can do next, in plain words. */
export function campaignStatus(campaign: Campaign): string {
  if (!campaign.states.length) return "No states";
  if (!campaign.finished) {
    const done = campaign.states.filter(s => s.status === "done" || s.status === "failed").length;
    return `Running: ${done} of ${campaign.states.length} states finished`;
  }
  const reviewed = campaign.audits.filter(a => a.reviewed_at).length;
  if (reviewed) return `Audited (${reviewed})`;
  return campaign.audits.length ? "Audit drawn, not reviewed" : "Ready to audit";
}

/** The headline of a reviewed sample: accuracy with its 95% Wilson interval. */
export function headline(m: Measurement): string {
  if (!m.reviewed) return `Not reviewed yet: ${m.sample_size} records to check.`;
  const interval = m.confidence_interval
    ? ` (95% interval ${percent(m.confidence_interval.lower)} to ${percent(m.confidence_interval.upper)})` : "";
  return `${percent(m.accuracy)} correct${interval}, from ${m.correct + m.wrong} decided records. `
    + `${m.unsure} unsure, ${m.unreviewed} not checked.`;
}

export function shown(field: FieldValue | undefined): string {
  if (!field || !field.verified) return "—";
  const value = field.value;
  if (typeof value === "string") return value;
  if (Array.isArray(value)) return value.filter(v => typeof v === "string").join(", ") || "—";
  return "—";
}

/** Tank's plain detail line, or a fallback. Never echoes HTML or a stack. */
export function detail(body: unknown, fallback: string): string {
  const raw = body && typeof body === "object" ? (body as { detail?: unknown }).detail : null;
  return typeof raw === "string" && raw.length <= 300 && !/[<>]/.test(raw) ? raw : fallback;
}

/** Only these query keys ever go back into the page address. */
export function pageHref(params: { campaign?: string | null; audit?: string | null; notice?: string; error?: string }): string {
  const query = new URLSearchParams();
  if (params.campaign) query.set("campaign", params.campaign);
  if (params.audit) query.set("audit", params.audit);
  if (params.notice) query.set("notice", params.notice.slice(0, 200));
  if (params.error) query.set("error", params.error.slice(0, 300));
  const text = query.toString();
  return `/base/audit${text ? `?${text}` : ""}`;
}
