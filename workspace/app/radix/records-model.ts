/** Radix findings-and-reports rows. Pure: safe for client and server components. */
export type RadixRecordKind = "scan" | "report";
export type RadixRecord = { kind: RadixRecordKind; scanId: string; target: string | null; completed: string | null };
export type RadixFinding = { title: string; severity: string | null; explanation: string | null; remediation: string | null; evidence: string };
export type RadixReport = RadixRecord & { complete: boolean; findings: RadixFinding[] };

export const RECORDS_PAGE = "/radix/reports";
export const RECORD_TYPE: Record<RadixRecordKind, string> = { scan: "Radix · Scan results", report: "Report" };
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export const isScanId = (value: unknown): value is string => typeof value === "string" && UUID.test(value);
export const reportPage = (scanId: string) => `${RECORDS_PAGE}/${scanId}`;
/** The existing tenant-scoped evidence download (app/chats/api/[...path]). */
export const evidencePath = (scanId: string, ordinal: number) => `/chats/api/radix/reports/${scanId}/evidence/${ordinal}`;

const text = (value: unknown): string | null => typeof value === "string" && value.trim() ? value.trim() : null;

export function completedLabel(value: unknown): string | null {
  if (typeof value !== "string" || !value) return null;
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return null;
  const formatted = new Intl.DateTimeFormat("en-US", {
    month: "short", day: "numeric", year: "numeric", hour: "numeric", minute: "2-digit", timeZone: "UTC",
  }).format(date);
  return `${formatted} UTC`;
}

export function toRecord(value: unknown): RadixRecord | null {
  if (!value || typeof value !== "object") return null;
  const row = value as Record<string, unknown>;
  if ((row.kind !== "scan" && row.kind !== "report") || !isScanId(row.scan_id)) return null;
  return { kind: row.kind, scanId: row.scan_id.toLowerCase(), target: text(row.target), completed: completedLabel(row.completed_at) };
}

export function toReport(value: unknown): RadixReport | null {
  const record = toRecord(value);
  if (!record) return null;
  const row = value as Record<string, unknown>;
  if (!Array.isArray(row.findings)) return null;
  const findings = row.findings.map((item, ordinal) => {
    const finding = (item && typeof item === "object" ? item : {}) as Record<string, unknown>;
    return {
      title: text(finding.title) ?? "", severity: text(finding.severity), explanation: text(finding.explanation),
      remediation: text(finding.remediation), evidence: evidencePath(record.scanId, ordinal),
    };
  });
  return { ...record, complete: row.status === "complete", findings };
}
