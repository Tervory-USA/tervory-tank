// Figma-only values copied from the approved frames; never imported by Workspace production code.
// The frames leave the client's own data empty, so these rows do too.
import type { AlertKind, AlertRow } from "../../workspace/app/tiger/model";
import { ALERT_KINDS } from "../../workspace/app/tiger/model";
import type { RadixRecord, RadixReport } from "../../workspace/app/radix/records-model";

const kinds = Object.keys(ALERT_KINDS) as AlertKind[];
export const alerts: AlertRow[] = kinds.map((kind, index) => ({
  id: `frame-${index}`, when: null, product: "Fieldlight desk lamp", url: "", reason: null, store: "North shop",
  kind, label: ALERT_KINDS[kind], before: null, now: null, change: "", today: false,
}));

const scanId = "00000000-0000-4000-8000-000000000001";
const reportId = "00000000-0000-4000-8000-000000000002";
export const records: RadixRecord[] = [
  { kind: "scan", scanId, target: null, completed: null },
  { kind: "report", scanId: reportId, target: null, completed: null },
];

const finding = { title: "", severity: null, explanation: null, remediation: null, evidence: "" };
export const reports: Record<string, RadixReport> = {
  scan: { kind: "scan", scanId: "", target: null, completed: null, complete: true, findings: [finding] },
  report: { kind: "report", scanId: "", target: null, completed: null, complete: true, findings: [finding] },
};
