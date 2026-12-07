import type { Metadata } from "next";
import Link from "next/link";
import { isFounder } from "@/lib/admin";
import { baseAuditRequest } from "@/lib/tank";
import { activeTenant } from "@/lib/tenant";
import { drawAudit, reviewAudit } from "./actions";
import {
  type Audit, type Campaign, type Histogram, type Reliability,
  band, campaignStatus, day, FIELDS, headline, id, pageHref, percent, shown,
} from "./audit";
import "./audit.css";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";
export const metadata: Metadata = { title: "Case-study audit · Base · Tervory" };

type Search = Promise<Record<string, string | string[] | undefined>>;
type Loaded<T> = { ok: true; data: T } | { ok: false };

async function read<T>(tenantId: string, userId: string, path: string, query?: URLSearchParams): Promise<Loaded<T>> {
  try {
    const response = await baseAuditRequest(tenantId, userId, path, query);
    if (!response.ok) return { ok: false };
    return { ok: true, data: (await response.json()) as T };
  } catch {
    return { ok: false };
  }
}

function text(value: string | string[] | undefined): string {
  const one = Array.isArray(value) ? value[0] : value;
  return (one ?? "").slice(0, 300);
}

export default async function BaseAuditPage({ searchParams }: { searchParams: Search }) {
  const params = await searchParams;
  const tenant = await activeTenant().catch(() => null);
  const shell = (body: React.ReactNode) => <main className="bau">
    <p className="bau-crumb"><Link href="/base">Base</Link> / Case-study audit</p>
    <h1>Case-study audit</h1>
    <p className="bau-lead">Check a random 200 of a finished campaign&apos;s verified records by hand. The share you mark correct, with its
      95% interval, is the accuracy a case study may quote. Your verdicts also score each source Base reads.</p>
    {body}
  </main>;
  if (!tenant) return shell(<p role="alert" className="bau-error">Sign in to your workspace to see this page.</p>);
  if (!isFounder(tenant.userId)) return shell(<p role="alert" className="bau-error">Only the founder can audit Base campaigns.</p>);

  const notice = text(params.notice);
  const error = text(params.error);
  const [campaigns, reliability] = await Promise.all([
    read<{ campaigns: Campaign[] }>(tenant.tenantId, tenant.userId, "campaigns"),
    read<{ scores: Reliability[] }>(tenant.tenantId, tenant.userId, "source-reliability"),
  ]);
  if (!campaigns.ok) {
    return shell(<div role="alert" className="bau-error"><p>Base could not list your campaigns. Nothing was changed.</p>
      <Link className="bau-secondary" href="/base/audit">Try again</Link></div>);
  }
  const list = campaigns.data.campaigns;
  const chosen = list.find(c => c.id === id(params.campaign)) ?? null;
  const auditId = chosen ? id(params.audit) : null;
  const [histogram, audit] = await Promise.all([
    chosen ? read<Histogram>(tenant.tenantId, tenant.userId, `campaigns/${chosen.id}/confidence-histogram`) : null,
    chosen && auditId ? read<Audit>(tenant.tenantId, tenant.userId, `campaigns/${chosen.id}/audits/${auditId}`) : null,
  ]);

  return shell(<>
    {notice && <p role="status" className="bau-notice">{notice}</p>}
    {error && <p role="alert" className="bau-error">{error}</p>}
    <div className="bau-layout">
      <section className="bau-card" aria-labelledby="bau-campaigns">
        <h2 id="bau-campaigns">Campaigns</h2>
        {list.length === 0
          ? <p className="bau-note">No campaigns yet. Start one from Base; when every state has finished, it can be audited here.</p>
          : <ul className="bau-list">{list.map(c => <li key={c.id}>
            <Link href={pageHref({ campaign: c.id })} aria-current={chosen?.id === c.id ? "page" : undefined}
              className={chosen?.id === c.id ? "bau-item bau-item-on" : "bau-item"}>
              <strong>{c.name}</strong>
              <span className="bau-meta">{c.records.toLocaleString("en-US")} records · {c.states.length} states · {day(c.created_at)}</span>
              <span className="bau-meta">{campaignStatus(c)}</span>
            </Link></li>)}</ul>}
      </section>

      <div className="bau-main">
        {!chosen
          ? <section className="bau-card"><p className="bau-note">{list.length ? "Choose a campaign to see its confidence spread and audits." : "Nothing to audit yet."}</p></section>
          : <>
            <section className="bau-card" aria-labelledby="bau-spread">
              <div className="bau-head">
                <h2 id="bau-spread">{chosen.name}</h2>
                <form action={drawAudit}>
                  <input type="hidden" name="campaign" value={chosen.id} />
                  <button className="bau-primary" type="submit" disabled={!chosen.finished}>Draw 200 records</button>
                </form>
              </div>
              {!chosen.finished && <p className="bau-note">An audit can be drawn once every state has finished.</p>}
              <h3>Confidence of verified records</h3>
              {!histogram || !histogram.ok
                ? <p role="alert" className="bau-error">The confidence spread could not be loaded.</p>
                : histogram.data.verified_records === 0
                  ? <p className="bau-note">No verified records yet. An audit needs at least 200.</p>
                  : <div className="bau-table"><table>
                    <caption className="bau-meta">{histogram.data.verified_records.toLocaleString("en-US")} verified records
                      {histogram.data.missing_confidence ? `, ${histogram.data.missing_confidence} without a confidence score` : ""}</caption>
                    <thead><tr><th scope="col">State</th>{histogram.data.bands.map(b => <th scope="col" key={b.min}>{band(b)}</th>)}</tr></thead>
                    <tbody>
                      <tr><th scope="row">All</th>{histogram.data.bands.map(b => <td key={b.min}>{b.count}</td>)}</tr>
                      {histogram.data.states.map(s => <tr key={s.state}><th scope="row">{s.state}</th>
                        {s.bands.map(b => <td key={b.min}>{b.count}</td>)}</tr>)}
                    </tbody></table></div>}
              <h3>Audits</h3>
              {chosen.audits.length === 0
                ? <p className="bau-note">No audit drawn yet.</p>
                : <ul className="bau-list">{chosen.audits.map(a => <li key={a.id}>
                  <Link href={pageHref({ campaign: chosen.id, audit: a.id })}
                    className={auditId === a.id ? "bau-item bau-item-on" : "bau-item"}>
                    <strong>{day(a.created_at)} · seed {a.seed}</strong>
                    <span className="bau-meta">{a.reviewed_at ? headline(a.measurement) : `Not reviewed · drawn from ${a.population_size.toLocaleString("en-US")} records`}</span>
                  </Link></li>)}</ul>}
            </section>

            {auditId && (!audit || !audit.ok
              ? <section className="bau-card"><p role="alert" className="bau-error">That audit could not be loaded.</p></section>
              : <AuditView audit={audit.data} campaign={chosen.id} />)}
          </>}

        <section className="bau-card" aria-labelledby="bau-sources">
          <h2 id="bau-sources">Source scores</h2>
          <p className="bau-note">From every reviewed audit: correct ÷ (correct + wrong) for each source and field, with the lower end of its 95% interval.</p>
          {!reliability.ok
            ? <p role="alert" className="bau-error">Source scores could not be loaded.</p>
            : reliability.data.scores.length === 0
              ? <p className="bau-note">No reviewed audit yet.</p>
              : <div className="bau-table"><table>
                <thead><tr><th scope="col">Source</th><th scope="col">Field</th><th scope="col">Checked</th><th scope="col">Correct</th><th scope="col">At least</th></tr></thead>
                <tbody>{reliability.data.scores.map(s => <tr key={`${s.source}:${s.field}`}>
                  <th scope="row">{s.source}</th><td>{s.field}</td><td>{s.checked}</td>
                  <td>{percent(s.accuracy)}</td><td>{percent(s.wilson_lower)}</td></tr>)}</tbody></table></div>}
        </section>
      </div>
    </div>
  </>);
}

function AuditView({ audit, campaign }: { audit: Audit; campaign: string }) {
  const m = audit.measurement;
  const download = `/base/download?${new URLSearchParams({ audit_id: audit.id, campaign_id: campaign })}`;
  return <section className="bau-card" aria-labelledby="bau-audit">
    <h2 id="bau-audit">Audit of {day(audit.created_at)}</h2>
    <p className="bau-headline">{headline(m)}</p>
    <dl className="bau-facts">
      <div><dt>Drawn from</dt><dd>{audit.population_size.toLocaleString("en-US")} verified records</dd></div>
      <div><dt>Seed</dt><dd className="bau-mono">{audit.seed}</dd></div>
      <div><dt>Population fingerprint</dt><dd className="bau-mono">{audit.population_sha256.slice(0, 16)}…</dd></div>
      <div><dt>Reviewed</dt><dd>{audit.reviewed_at ? `${day(audit.reviewed_at)}` : "Not yet"}</dd></div>
    </dl>
    <div className="bau-row">
      <a className="bau-secondary" href={download}>Download the sheet (CSV)</a>
    </div>
    {audit.reviewed_at
      ? <p className="bau-note">These verdicts are saved and cannot be changed. Draw a new audit to check again.</p>
      : <form className="bau-upload" action={reviewAudit}>
        <input type="hidden" name="campaign" value={campaign} />
        <input type="hidden" name="audit" value={audit.id} />
        <label htmlFor="bau-sheet">Checked sheet</label>
        <p className="bau-note">Mark every row&apos;s verdict column correct, wrong or unsure. You may also fill website_verdict,
          phone_verdict and email_verdict. Change nothing else.</p>
        <input id="bau-sheet" name="sheet" type="file" accept=".csv,text/csv" required />
        <button className="bau-primary" type="submit">Save verdicts</button>
      </form>}
    <h3>The 200 records</h3>
    <div className="bau-table bau-records"><table>
      <thead><tr><th scope="col">#</th><th scope="col">Name</th><th scope="col">State</th><th scope="col">Confidence</th>
        {FIELDS.map(f => <th scope="col" key={f}>{f[0].toUpperCase() + f.slice(1)}</th>)}<th scope="col">Verdict</th></tr></thead>
      <tbody>{audit.records.map((r, index) => <tr key={r.record_id}>
        <td>{index + 1}</td><th scope="row">{r.name}</th><td>{r.state}</td><td>{r.confidence ?? "—"}</td>
        {FIELDS.map(f => <td key={f} className="bau-cell">{shown(r.fields?.[f])}</td>)}
        <td>{audit.verdicts[r.record_id] ?? "—"}</td></tr>)}</tbody></table></div>
  </section>;
}
