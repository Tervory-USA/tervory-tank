import type { TigerAlert, TigerObservation, TigerWatch } from "@/lib/tank";
import { everyLabel, stockLabel } from "../prices/format";
import type { ReadStatus } from "./copy";

export type Section = "overview" | "alerts" | "watch" | "history";

export const SECTIONS: { id: Section; label: string }[] = [
  { id: "overview", label: "Overview" },
  { id: "alerts", label: "Alerts" },
  { id: "watch", label: "Watch list" },
  { id: "history", label: "History" },
];

/** The approved alert history page (Figma 751:9 / 751:45). */
export const ALERT_HISTORY = "/tiger/alerts";

export type ProductRow = {
  id: string;
  name: string | null;
  store: string;
  path: string;
  url: string;
  price: string | null;
  stock: string | null;
  checked: string | null;
  attemptedAt: string | null;
  reason: string | null;
  status: ReadStatus;
  every: string | null;
  alertOn: string;
  live: boolean;
  /** Card controls. Off keeps every value; only checks and alerts stop. */
  enabled: boolean;
  everyValue: string;
  thresholdPercent: string;
  alerts: Record<AlertKind, boolean>;
};

export type ReadRow = { id: string; when: string | null; product: string | null; url: string; price: string | null; stock: string | null; reason: string | null };
export type AlertKind = "price" | "stock" | "new_product" | "below_cost" | "market_gap";
/** The watch's switch for each alert kind, as Tiger stores it. */
export const ALERT_SWITCH: Record<AlertKind, "alert_price" | "alert_stock" | "alert_new_product" | "alert_below_cost" | "alert_market_gap"> = {
  price: "alert_price",
  stock: "alert_stock",
  new_product: "alert_new_product",
  below_cost: "alert_below_cost",
  market_gap: "alert_market_gap",
};

/** Alert history headings, in the approved order. */
export const ALERT_KINDS: Record<AlertKind, string> = {
  price: "Price change",
  stock: "Stock change",
  new_product: "New product",
  below_cost: "Below cost",
  market_gap: "Market gap",
};
export type AlertRow = {
  id: string;
  when: string | null;
  product: string | null;
  url: string;
  reason: string | null;
  store: string;
  kind: AlertKind | null;
  label: string;
  before: string | null;
  now: string | null;
  change: string;
  today: boolean;
  live?: boolean;
};
export type TigerData = {
  receipts?: import("@/lib/tank").TigerSavings[];
  example: boolean;
  refreshed: string;
  watchedCount: number;
  changesToday: number;
  products: ProductRow[];
  reads: ReadRow[];
  alerts: AlertRow[];
  listNote: string | null;
};

export type SearchHit = {
  query: string;
  products: ProductRow[];
  reads: ReadRow[];
  alerts: AlertRow[];
  total: number;
};

const LEGACY_UNREAD = /\bcan['’]?t read\b/i;

/** No watched pages yet. Counts stay at zero and no sample rows are shown. */
export function emptyData(): TigerData {
  return {
    example: false,
    refreshed: "",
    watchedCount: 0,
    changesToday: 0,
    products: [],
    reads: [],
    alerts: [],
    listNote: null,
  };
}

export function sectionFrom(value: string | undefined): Section {
  const found = SECTIONS.find((item) => item.id === value);
  return found ? found.id : "overview";
}

function blob(parts: Array<string | null | undefined>): string {
  return parts.filter(Boolean).join(" ").toLowerCase();
}

export function searchTiger(data: TigerData, raw: string): SearchHit | null {
  const query = raw.trim();
  const q = query.toLowerCase();
  if (!q) return null;
  const products = data.products.filter((row) => blob([row.name, row.store, row.path, row.stock, row.price, row.status, row.reason]).includes(q));
  const reads = data.reads.filter((row) => blob([row.product, row.url, row.price, row.stock, row.when, row.reason]).includes(q));
  const alerts = data.alerts.filter((row) => blob([row.product, row.store, row.label, row.before, row.now, row.change, row.when]).includes(q));
  return { query, products, reads, alerts, total: products.length + reads.length + alerts.length };
}

function hostOf(url: string): string {
  try {
    return new URL(url).host;
  } catch {
    return url;
  }
}

function pathOf(url: string): string {
  try {
    const parsed = new URL(url);
    return `${parsed.host}${parsed.pathname}`.replace(/\/$/, "");
  } catch {
    return url;
  }
}

function validPrice(value: string | number | null): boolean {
  return value != null && String(value).trim() !== "" && Number.isFinite(Number(value)) && Number(value) >= 0;
}

function currencyCode(value: string | null): string | null {
  const code = (value ?? "").trim().toUpperCase();
  return /^[A-Z]{3}$/.test(code) ? code : null;
}

function priceText(price: string | number | null, currency: string | null): string | null {
  const code = currencyCode(currency);
  if (!validPrice(price) || !code) return null;
  const body = Number(price).toFixed(2);
  return code === "USD" ? `$${body}` : `${code} ${body}`;
}

function stockText(value: string | null): string | null {
  if (!value || LEGACY_UNREAD.test(value)) return null;
  return stockLabel(value.replace(/[_\s-]/g, ""));
}

function whenLabel(ts: string): string | null {
  if (!ts) return null;
  const date = new Date(ts);
  if (Number.isNaN(date.getTime())) return null;
  const formatted = new Intl.DateTimeFormat("en-US", {
    month: "short", day: "numeric", hour: "numeric", minute: "2-digit", timeZone: "UTC",
  }).format(date);
  return `${formatted} UTC`;
}

function pageUrl(value: string): string {
  try {
    const parsed = new URL(value);
    return ["http:", "https:"].includes(parsed.protocol) ? value : "";
  } catch {
    return "";
  }
}

function productName(value: string | null | undefined): string | null {
  const name = value?.trim();
  return name && !/^untitled\s+page$/i.test(name) ? name : null;
}

function lastName(rows: TigerObservation[]): string | null {
  for (const row of [...rows].sort((a, b) => (b.ts ?? "").localeCompare(a.ts ?? ""))) {
    const name = productName(row.product_name) ?? productName(row.last_product_name);
    if (name) return name;
  }
  return null;
}

function latestByUrl(rows: TigerObservation[]): Map<string, TigerObservation> {
  const found = new Map<string, TigerObservation>();
  for (const row of rows) {
    const current = found.get(row.url);
    if (!current || row.ts > current.ts) found.set(row.url, row);
  }
  return found;
}

function latestAlert(alerts: TigerAlert[], url: string): TigerAlert | null {
  const rows = alerts.filter((row) => row.url === url).sort((a, b) => b.ts.localeCompare(a.ts));
  return rows[0] ?? null;
}

function failureReason(obs: TigerObservation | undefined): string | null {
  if (!obs) return null;
  if (!pageUrl(obs.url)) return "the page link wasn't recorded";
  if (!whenLabel(obs.ts)) return "the attempt time wasn't recorded";
  const method = (obs.method ?? "").trim().toLowerCase();
  if (["blocked", "robots", "captcha"].includes(method)) return "the store blocked automated checks";
  if (["error", "timeout"].includes(method)) return "the page didn't load";
  if (!productName(obs.product_name) || obs.issue === "missing_name") return "the product name wasn't found on the page";
  if ((["none", "unread"].includes(method) && obs.issue !== "missing_currency")
      || LEGACY_UNREAD.test(method) || !validPrice(obs.price) || !stockText(obs.availability)) {
    return obs.issue === "missing_currency" ? "the currency wasn't found on the page" : "the page layout changed";
  }
  if (!currencyCode(obs.currency)) return "the currency wasn't found on the page";
  return null;
}

function statusFor(obs: TigerObservation | undefined, alert: TigerAlert | null, reason: string | null): ReadStatus {
  if (!obs || reason) return "Not checked";
  if (alert?.kind === "price") return "Price changed";
  if (alert?.kind === "stock") return "Stock changed";
  return "Read";
}

/** The exact change line Tiger's alert email sends (agents/tiger/alert_email.py letter_for). */
function alertMessage(kind: string, before: string | null, after: string | null, name: string | null, down: boolean): string {
  if (kind === "price") return `Price went ${down ? "down" : "up"} from ${before} to ${after}`;
  if (kind === "stock") return `Stock changed from ${before} to ${after}.`;
  if (kind === "new_product") return `New product listed: ${name}`;
  if (kind === "below_cost") return `Competitor price ${after} is below your cost ${before}`;
  return "All watched competitors are out of stock. You are in stock.";
}

function isToday(ts: string, now: Date): boolean {
  const date = new Date(ts);
  if (Number.isNaN(date.getTime())) return false;
  return date.toISOString().slice(0, 10) === now.toISOString().slice(0, 10);
}

export function fromTiger(
  watches: TigerWatch[],
  observations: TigerObservation[],
  alerts: TigerAlert[],
  now = new Date(),
  unavailableUrls: ReadonlySet<string> = new Set(),
): TigerData {
  const latest = latestByUrl(observations);
  const products: ProductRow[] = watches.map((watch) => {
    const obs = latest.get(watch.url);
    const alert = latestAlert(alerts, watch.url);
    const url = pageUrl(watch.url);
    const every = typeof watch.every === "string" && watch.every.trim() ? everyLabel(watch.every) : null;
    const reason = !url ? "the page link wasn't recorded"
      : unavailableUrls.has(watch.url) ? "the latest check couldn't be loaded"
      : !every ? "the check interval wasn't recorded" : failureReason(obs);
    const status = statusFor(obs, alert, reason);
    return {
      id: watch.id,
      name: lastName(observations.filter((row) => row.url === watch.url)),
      store: url ? hostOf(url) : "",
      path: url ? pathOf(url) : "",
      url,
      price: obs && !reason ? priceText(obs.price, obs.currency) : null,
      stock: obs && !reason ? stockText(obs.availability) : null,
      checked: obs ? whenLabel(obs.ts) : null,
      attemptedAt: obs && whenLabel(obs.ts) ? obs.ts : null,
      reason,
      status,
      every,
      alertOn: alertSummary(alertsOf(watch), watch.enabled !== false),
      live: true,
      enabled: watch.enabled !== false,
      everyValue: typeof watch.every === "string" ? watch.every : "",
      thresholdPercent: thresholdPercent(watch.threshold),
      alerts: alertsOf(watch),
    };
  });
  const reads: ReadRow[] = [...observations]
    .sort((a, b) => (b.ts ?? "").localeCompare(a.ts ?? ""))
    .slice(0, 40)
    .map((row) => {
      const reason = failureReason(row);
      return {
        id: row.id, when: whenLabel(row.ts), url: pageUrl(row.url),
        product: productName(row.product_name) ?? productName(row.last_product_name)
          ?? lastName(observations.filter((item) => item.url === row.url && item.ts <= row.ts)),
        price: reason ? null : priceText(row.price, row.currency),
        stock: reason ? null : stockText(row.availability), reason,
      };
    });
  const alertRows: AlertRow[] = [...alerts]
    .sort((a, b) => (b.ts ?? "").localeCompare(a.ts ?? ""))
    .map((alert) => {
      const related = observations.filter((row) => row.url === alert.url && row.ts <= alert.ts);
      const source = [...related].sort((a, b) => b.ts.localeCompare(a.ts))[0];
      const currency = source?.currency ?? null;
      const money = ["price", "below_cost"].includes(alert.kind);
      const before = money ? priceText(alert.before, currency) : alert.kind === "stock" ? stockText(alert.before) : null;
      const after = money ? priceText(alert.after, currency) : alert.kind === "stock" ? stockText(alert.after) : null;
      const product = alert.kind === "new_product" ? productName(alert.after) : lastName(related);
      const reason = !pageUrl(alert.url) ? "the page link wasn't recorded"
        : !whenLabel(alert.ts) ? "the attempt time wasn't recorded"
        : !product ? "the product name wasn't found on the page"
        : !(Object.hasOwn(ALERT_KINDS, alert.kind)) || (["price", "stock", "below_cost"].includes(alert.kind) && (!before || !after))
          ? "the alert details weren't recorded"
        : null;
      const message = reason ? null : alertMessage(alert.kind, before, after, product, Number(alert.after) < Number(alert.before));
      return {
        id: alert.id, when: whenLabel(alert.ts), url: pageUrl(alert.url), reason,
        product, store: pageUrl(alert.url) ? hostOf(alert.url) : "",
        kind: Object.hasOwn(ALERT_KINDS, alert.kind) ? alert.kind as AlertKind : null,
        label: Object.hasOwn(ALERT_KINDS, alert.kind) ? ALERT_KINDS[alert.kind as AlertKind] : "",
        before: reason ? null : before, now: reason ? null : after,
        change: reason ? `Not checked — ${reason}` : message!,
        today: !reason && isToday(alert.ts, now), live: true,
      };
    });
  const newest = observations.map((row) => row.ts).filter((ts) => whenLabel(ts)).sort().at(-1);
  return {
    example: false,
    refreshed: newest ? whenLabel(newest)! : "",
    watchedCount: products.length,
    changesToday: alertRows.filter((row) => row.today).length,
    products,
    reads,
    alerts: alertRows,
    listNote: null,
  };
}

/** Missing switches read as on, matching Tiger's column defaults. */
export function alertsOf(watch: Partial<Record<(typeof ALERT_SWITCH)[AlertKind], boolean>>): Record<AlertKind, boolean> {
  return Object.fromEntries((Object.keys(ALERT_SWITCH) as AlertKind[])
    .map((kind) => [kind, watch[ALERT_SWITCH[kind]] !== false])) as Record<AlertKind, boolean>;
}

/** "Price change, Stock change" in the approved order; "Off" when the watch is switched off. */
export function alertSummary(alerts: Record<AlertKind, boolean>, enabled: boolean): string {
  if (!enabled) return "Off";
  const on = (Object.keys(ALERT_KINDS) as AlertKind[]).filter((kind) => alerts[kind]);
  if (!on.length) return "No alerts";
  if (on.length === Object.keys(ALERT_KINDS).length) return "All alerts";
  return on.map((kind) => ALERT_KINDS[kind]).join(", ");
}

/** Tiger stores a fraction of the last price (0.05 = 5%); the card shows a percent. */
export function thresholdPercent(value: unknown): string {
  const number = Number(value);
  if (!Number.isFinite(number) || number <= 0) return "0";
  return String(Math.round(number * 10000) / 100);
}
