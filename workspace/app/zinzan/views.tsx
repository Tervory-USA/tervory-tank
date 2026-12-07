// Zin.Zan console screens, drawn from Figma page 20 frame E (approved 25 Nov 2026):
// Orders 770:739 / 770:1035, Order detail 770:882 / 770:1117, Dot analytics 770:954 / 770:1167.
// Data arrives as props from Tank (page.tsx files); nothing here fetches or holds sample data.
import Link from "next/link";
import { NoReplySetting } from "./no-reply";
import {
  COUNT_KEYS, EZ_CHECK_URL, LICENCE_ICON, WORDS, canResend, formatCount, formatDate, formatDateTime,
  formatDuration, licenceState, premisesLine, replyHours, stateLaw, statusLabel,
  type Analytics, type Counts, type Grouping, type OrdersData, type Transfer,
} from "./model";

export type FormAction = (form: FormData) => void | Promise<void>;
export type ConsoleActions = { confirm: FormAction; resend: FormAction; saveHours: FormAction };

function Icon({ src, size }: { src: string; size: number }) {
  return <img className="zz-icon" src={src} width={size} height={size} alt="" aria-hidden="true" />;
}

export function SectionTabs({ current }: { current: "orders" | "analytics" }) {
  return (
    <nav className="zz-sections" aria-label="Zin.Zan">
      <Link href="/zinzan" className={current === "orders" ? "zz-section on" : "zz-section"} aria-current={current === "orders" ? "page" : undefined}>{WORDS.orders}</Link>
      <Link href="/zinzan/analytics" className={current === "analytics" ? "zz-section on" : "zz-section"} aria-current={current === "analytics" ? "page" : undefined}>{WORDS.dotAnalytics}</Link>
    </nav>
  );
}

export function TransferPill({ transfer }: { transfer: Transfer }) {
  return <span className={`zz-pill zz-pill-${transfer.status}`}>{statusLabel(transfer.status, replyHours(transfer))}</span>;
}

export function StateLawFlag() {
  return <span className="zz-flag"><Icon src="/zinzan/flag.svg" size={14} />{WORDS.flag}</span>;
}

function Licence({ transfer }: { transfer: Transfer }) {
  const state = licenceState(transfer);
  return <span className="zz-licence"><Icon src={LICENCE_ICON[state]} size={16} />{WORDS.licence[state]}</span>;
}

function ResendForm({ transfer, action, wide }: { transfer: Transfer; action: FormAction; wide?: boolean }) {
  return (
    <form action={action} className={wide ? "zz-resend-form wide" : "zz-resend-form"}>
      <input type="hidden" name="id" value={transfer.id} />
      <button type="submit" className="zz-resend"><Icon src="/zinzan/resend.svg" size={14} />{WORDS.resend}</button>
    </form>
  );
}

const detailHref = (transfer: Transfer) => `/zinzan/orders/${encodeURIComponent(transfer.id)}`;

export type ConsoleNotice = "refused" | "unavailable" | null;

// The store console (videos, add-ons, dot analytics) lives on the Zin.Zan edge; Tank gives a
// one-use link (route.ts in ./console). It opens in a new tab.
export function StoreConsole({ notice }: { notice: ConsoleNotice }) {
  return (
    <div className="zz-console">
      <form method="post" action="/zinzan/console" target="_blank">
        <button type="submit" className="zz-console-open">Open store console</button>
      </form>
      {notice === "refused" && <p className="zz-console-problem" role="alert">Only an owner or admin of this workspace can open the store console.</p>}
      {notice === "unavailable" && <p className="zz-console-problem" role="alert">The store console could not be opened. Try again in a minute.</p>}
      {notice === null && <p>Videos, regulated-brand add-ons and dot analytics for your store. Opens in a new tab.</p>}
    </div>
  );
}

export function OrdersView({ page, actions, notice = null }: { page: OrdersData; actions: ConsoleActions; notice?: ConsoleNotice }) {
  const transfers = page.transfers;
  const hours = page.no_reply_hours;
  return (
    <div className="zz">
      <h1 className="zz-title">{WORDS.orders}</h1>
      <SectionTabs current="orders" />
      <StoreConsole notice={notice} />
      {hours !== null && <NoReplySetting hours={hours} action={actions.saveHours} />}
      <div className="zz-key">
        <p>{WORDS.keyMatched}</p>
        <p>{WORDS.keyConfirmed}</p>
      </div>
      <table className="zz-table zz-orders">
        <thead>
          <tr>{WORDS.columns.map(name => <th key={name} scope="col">{name}</th>)}<td /></tr>
        </thead>
        <tbody>
          {transfers.map(transfer => (
            <tr key={transfer.id}>
              <th scope="row" className="zz-order">
                <Link href={detailHref(transfer)}>{transfer.order_reference}</Link>
                {stateLaw(transfer) !== null && <StateLawFlag />}
              </th>
              <td>{transfer.buyer.name}</td>
              <td>{transfer.dealer.name}</td>
              <td><Licence transfer={transfer} /></td>
              <td><TransferPill transfer={transfer} /></td>
              <td className="zz-muted">{formatDate(transfer.created_at)}</td>
              <td>{canResend(transfer) && <ResendForm transfer={transfer} action={actions.resend} />}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <ul className="zz-cards">
        {transfers.map(transfer => (
          <li key={transfer.id} className="zz-card">
            <div className="zz-card-row">
              <Link className="zz-card-order" href={detailHref(transfer)}>{transfer.order_reference}</Link>
              <TransferPill transfer={transfer} />
            </div>
            {stateLaw(transfer) !== null && <StateLawFlag />}
            <p className="zz-card-names">{transfer.buyer.name} · {transfer.dealer.name}</p>
            <div className="zz-card-row">
              <Licence transfer={transfer} />
              <span className="zz-muted">{formatDate(transfer.created_at)}</span>
            </div>
            {canResend(transfer) && <ResendForm transfer={transfer} action={actions.resend} wide />}
          </li>
        ))}
      </ul>
    </div>
  );
}

export function OrderDetailView({ transfer, actions }: { transfer: Transfer; actions: ConsoleActions }) {
  const state = licenceState(transfer);
  const law = stateLaw(transfer);
  return (
    <div className="zz">
      <SectionTabs current="orders" />
      <Link href="/zinzan" className="zz-back"><Icon src="/zinzan/back.svg" size={18} />{WORDS.orders}</Link>
      <div className="zz-heading">
        <h1 className="zz-title">{WORDS.orderTitle(transfer.order_reference)}</h1>
        <TransferPill transfer={transfer} />
        {law !== null && <StateLawFlag />}
      </div>
      <div className="zz-sections-grid">
        {law !== null && (
          <section className="zz-box" aria-labelledby="zz-state-law">
            <h2 id="zz-state-law">{WORDS.stateLaw}</h2>
            <div><StateLawFlag /></div>
            <p>{WORDS.stateLawBody(law)}</p>
          </section>
        )}
        <section className="zz-box" aria-labelledby="zz-licence">
          <h2 id="zz-licence">{WORDS.licenceCheck}</h2>
          <Licence transfer={transfer} />
          {state === "matched" && transfer.licence_matched_on && (
            <p className="zz-muted">{WORDS.matchedBody(formatDate(transfer.licence_matched_on))}</p>
          )}
          {state !== "ezcheck" && (
            <>
              <p>{WORDS.ezPending}</p>
              <div className="zz-ez">
                <a className="zz-ez-link" href={EZ_CHECK_URL} target="_blank" rel="noopener noreferrer">
                  <Icon src="/zinzan/external.svg" size={16} />{WORDS.openEzCheck}
                </a>
                <form action={actions.confirm}>
                  <input type="hidden" name="id" value={transfer.id} />
                  <button type="submit" className="zz-button secondary">{WORDS.checkedIt}</button>
                </form>
              </div>
            </>
          )}
        </section>
        <section className="zz-box" aria-labelledby="zz-transfer">
          <h2 id="zz-transfer">{WORDS.transferRequest}</h2>
          <p className="zz-event"><span>{WORDS.requestSent}</span><span className="zz-muted">{formatDateTime(transfer.created_at)}</span></p>
          {transfer.status === "no_reply" && (
            <p className="zz-event"><span>{WORDS.noReplyEvent(replyHours(transfer))}</span><span className="zz-muted">{formatDateTime(transfer.reply_by)}</span></p>
          )}
          {canResend(transfer) && (
            <form action={actions.resend}>
              <input type="hidden" name="id" value={transfer.id} />
              <button type="submit" className="zz-button primary">{WORDS.resendRequest}</button>
            </form>
          )}
        </section>
        <section className="zz-box" aria-labelledby="zz-buyer">
          <h2 id="zz-buyer">{WORDS.buyer}</h2>
          {[transfer.buyer.name, transfer.buyer.email, transfer.buyer.phone, transfer.buyer.home_address]
            .filter(Boolean).map((line, index) => <p key={index}>{line}</p>)}
        </section>
        <section className="zz-box" aria-labelledby="zz-dealer">
          <h2 id="zz-dealer">{WORDS.dealer}</h2>
          <p>{transfer.dealer.name}</p>
          {premisesLine(transfer.dealer.premises) && <p>{premisesLine(transfer.dealer.premises)}</p>}
          <p>{WORDS.fflLine(transfer.dealer.licence_number)}</p>
        </section>
      </div>
    </div>
  );
}

function value(counts: Counts | null, index: number): string {
  if (!counts) return WORDS.noData;
  if (index === COUNT_KEYS.length) return formatDuration(counts.first_tap_to_order_ms);
  return formatCount(counts[COUNT_KEYS[index]]);
}

export function AnalyticsView({ data, by }: { data: Analytics | null; by: Grouping }) {
  const rows = data?.rows ?? [];
  return (
    <div className="zz">
      <h1 className="zz-title">{WORDS.dotAnalytics}</h1>
      <SectionTabs current="analytics" />
      <nav className="zz-tabs" aria-label={WORDS.dotAnalytics}>
        <Link href="/zinzan/analytics" className={by === "video" ? "zz-tab on" : "zz-tab"} aria-current={by === "video" ? "page" : undefined}>{WORDS.byVideo}</Link>
        <Link href="/zinzan/analytics?by=product" className={by === "product" ? "zz-tab on" : "zz-tab"} aria-current={by === "product" ? "page" : undefined}>{WORDS.byProduct}</Link>
      </nav>
      <ul className="zz-tiles">
        {WORDS.metrics.map((metric, index) => {
          const shown = value(data?.totals ?? null, index);
          return (
            <li key={metric} className="zz-tile">
              <span className="zz-metric">{metric}</span>
              <span className={shown === WORDS.noData ? "zz-value none" : "zz-value"}>{shown}</span>
            </li>
          );
        })}
      </ul>
      <div className={rows.length ? "zz-per" : "zz-per empty"}>
        <table className="zz-table zz-analytics">
          <thead>
            <tr>
              {by === "video" ? <th scope="col">{WORDS.video}</th> : <td />}
              {WORDS.metrics.map(metric => <th key={metric} scope="col">{metric}</th>)}
            </tr>
          </thead>
          <tbody>
            {rows.map(row => (
              <tr key={row.key}>
                <th scope="row">{row.key}</th>
                {WORDS.metrics.map((metric, index) => <td key={metric}>{value(row, index)}</td>)}
              </tr>
            ))}
          </tbody>
        </table>
        {!rows.length && <p className="zz-empty">{WORDS.noData}</p>}
      </div>
    </div>
  );
}
