import { RecordIcon, RecordPage } from "../record-page";
import type { AlertKind, AlertRow } from "./model";

const ICONS: Record<AlertKind, string> = {
  price: "/tiger/alerts/credit-card.svg",
  stock: "/tiger/alerts/layers-3.svg",
  new_product: "/tiger/alerts/shopping-bag.svg",
  below_cost: "/tiger/alerts/triangle-alert.svg",
  market_gap: "/tiger/alerts/list.svg",
};

function AlertCard({ row }: { row: AlertRow }) {
  const body = (
    <>
      <span className="rp-icon-box">{row.kind ? <RecordIcon src={ICONS[row.kind]} /> : null}</span>
      <h2 className="rp-alert-kind">{row.label}</h2>
      <p className="rp-alert-item">{[row.product, row.store].filter(Boolean).join(" · ")}</p>
      <p className="rp-alert-message">{row.change}</p>
    </>
  );
  // Each alert opens the product page where Tiger confirmed the change.
  return row.url
    ? <a className="rp-alert" href={row.url} target="_blank" rel="noreferrer" data-alert-kind={row.kind ?? ""}>{body}</a>
    : <div className="rp-alert" data-alert-kind={row.kind ?? ""}>{body}</div>;
}

/** Tiger alert history (Figma 751:9 at 1440, 751:45 at 375). Rows are the signed-in tenant's own alerts. */
export function AlertHistory({ rows }: { rows: AlertRow[] }) {
  return (
    <RecordPage home="/tiger" label="Tiger">
      <p className="rp-product">Tiger</p>
      <h1 className="rp-title">Alert history</h1>
      <ul className="rp-alerts">
        {rows.map((row) => <li key={row.id}><AlertCard row={row} /></li>)}
      </ul>
    </RecordPage>
  );
}
