import { createElement } from "react";

/** Exact approved empty-state content, shared with the day-zero render check. */
export function EmptyBoard() {
  return createElement("section", { className: "task-empty" },
    createElement("h2", null, "No work yet"),
    createElement("p", null, "Queued · Running · Delivered · Unverified · Failed"));
}

export const STATUSES = ["queued", "running", "delivered", "unverified", "failed"] as const;
export type Status = typeof STATUSES[number];
export type Task = {
  id: string; title: string; task_type: string; status: Status;
  result: string | null; error: string | null; ledger_id: string | null; created_at: string;
  cost_usd: number | string | null; cost_pending: boolean; latency_ms: number | null;
  feedback: "accepted" | "rejected" | null; feedback_kind: string | null; feedback_note: string | null;
};

function isTask(value: unknown): value is Task {
  if (!value || typeof value !== "object") return false;
  const row = value as Record<string, unknown>;
  const text = (name: string) => row[name] === null || typeof row[name] === "string";
  return typeof row.id === "string" && typeof row.title === "string" && typeof row.task_type === "string"
    && STATUSES.includes(row.status as Status) && typeof row.created_at === "string"
    && ["result", "error", "ledger_id", "feedback_kind", "feedback_note"].every(text)
    && typeof row.cost_pending === "boolean" && (row.cost_usd === null || typeof row.cost_usd === "string" || typeof row.cost_usd === "number")
    && (row.latency_ms === null || typeof row.latency_ms === "number")
    && (row.feedback === null || row.feedback === "accepted" || row.feedback === "rejected");
}

/** Follow the tenant-scoped cursor to completion; never silently truncate at 50.
 * Commit the new board only after every page succeeds, preserving the previous
 * view on a transient failure. The wire cursor supplies its own stable position.
 */
export async function readBoard(fetchPage: typeof fetch): Promise<Task[]> {
  const rows: Task[] = [], cursors = new Set<string>(), ids = new Set<string>();
  let cursor: string | null = null;
  do {
    const query = new URLSearchParams({ limit: "50" });
    if (cursor) query.set("cursor", cursor);
    const response = await fetchPage(`/api/workspace/tasks?${query}`, { cache: "no-store" });
    if (!response.ok) throw new Error();
    const page: unknown = await response.json();
    if (!page || typeof page !== "object" || !("tasks" in page) || !Array.isArray(page.tasks)
      || !page.tasks.every(isTask) || !("next_cursor" in page)
      || !(page.next_cursor === null || (typeof page.next_cursor === "string" && page.next_cursor.length > 0))) throw new Error();
    for (const row of page.tasks) {
      if (ids.has(row.id)) throw new Error();
      ids.add(row.id); rows.push(row);
    }
    cursor = page.next_cursor;
    if (cursor && cursors.has(cursor)) throw new Error();
    if (cursor) cursors.add(cursor);
  } while (cursor);
  return rows;
}
