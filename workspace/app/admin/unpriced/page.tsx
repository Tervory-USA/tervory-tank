import { auth } from "@/lib/trigger-signin";
import { noCostWords } from "@/lib/no-cost";
import { notFound } from "next/navigation";
import { isFounder, readUnpricedCalls } from "@/lib/admin";
import { dateLabel } from "../../base/display";
import { edgeContext } from "../../../edge/runtime";
import { LastSeenData, UnavailableState } from "../../edge-unavailable";

export const dynamic = "force-dynamic";
export default async function UnpricedPage({ searchParams }: { searchParams: Promise<Record<string, string | string[] | undefined>> }) {
  const { userId } = await auth();
  if (!userId || !isFounder(userId)) notFound();
  const filters = await searchParams;
  const query = new URLSearchParams();
  for (const key of ["tenant_id", "days", "day", "task", "agent", "offset"]) {
    if (typeof filters[key] === "string") query.set(key, filters[key]);
  }
  const offset = Math.max(0, Number(query.get("offset")) || 0);
  let data: Awaited<ReturnType<typeof readUnpricedCalls>>;
  try { data = await readUnpricedCalls(userId, query); }
  catch (error) {
    if (!edgeContext()) throw error;
    return <UnavailableState screen="/admin/unpriced" />;
  }
  const next = new URLSearchParams(query);
  next.set("offset", String(offset + data.rows.length));
  // The latest call this view loaded, whatever order the source returns.
  const time = (value: string) => { const parsed = Date.parse(value.replace(" ", "T")); return Number.isFinite(parsed) ? parsed : -Infinity; };
  const last = data.rows.reduce<(typeof data.rows)[number] | undefined>((latest, row) => !latest || time(row.ts) > time(latest.ts) ? row : latest, undefined);
  return <section><LastSeenData data={{ screen: "/admin/unpriced", last: last ? { when: dateLabel(last.ts), account: last.tenant_id,
    work: `${last.agent} · ${last.task_type}`, provider: last.vendor || "Processing", cost: noCostWords(last), receipt: last.id } : null }} />
    <a href="/admin">Back to the founder console</a><h1>Unpriced calls</h1>
    <p>These calls are excluded from recorded spend and savings. Setting a price affects new calls only.</p>
    <p>{data.total} {data.total === 1 ? "call" : "calls"}. {data.rows.length > 0 && <>Showing {offset + 1}–{offset + data.rows.length}.</>}</p>
    <table><thead><tr><th>When</th><th>Account</th><th>Work</th><th>Provider</th><th>Cost</th><th>Receipt</th></tr></thead>
      <tbody>{data.rows.map(row => <tr key={row.id}><td>{dateLabel(row.ts)}</td><td>{row.tenant_id}</td><td>{row.agent} · {row.task_type}</td><td>{row.vendor || "Processing"}</td><td>{noCostWords(row)}</td><td>{row.id}</td></tr>)}</tbody></table>
    {!data.rows.length && <p>No unpriced calls match this period.</p>}
    {offset + data.rows.length < data.total && <a href={`/admin/unpriced?${next}`}>Next page</a>}
  </section>;
}
