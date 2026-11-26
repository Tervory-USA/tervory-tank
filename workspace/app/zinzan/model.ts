// Zin.Zan console (Figma page 20, frame E, approved 25 Nov 2026). Pure logic and the
// approved wording only; no imports, so unit tests and the browser proof load it as is.

/** Every visible word on the console, character for character from the page 20 wording table. */
export const WORDS = {
  orders: "Orders",
  dotAnalytics: "Dot analytics",
  noReplySetting: (hours: number) => `Dealer no-reply time: ${hours} hours`,
  change: "Change",
  keyMatched: "Matched our records: the licence number is on our copy of ATF's FFL list.",
  keyConfirmed: "Confirmed in FFL eZ Check: you checked it in ATF's FFL eZ Check.",
  columns: ["Order", "Buyer", "Dealer", "Licence check", "Transfer", "Sent"] as const,
  licence: { matched: "Matched our records", ezcheck: "Confirmed in FFL eZ Check", not_found: "Not on our records" },
  status: { requested: "Request sent", accepted: "Dealer accepted", declined: "Dealer declined" },
  noReply: (time: string) => `No reply after ${time}`,
  noReplyEvent: (hours: number) => `No reply after ${hours} hours`,
  flag: "Check state law",
  resend: "Resend",
  orderTitle: (order: string) => `Order ${order}`,
  stateLaw: "State law",
  stateLawBody: (state: string) => `This item needs state registration in ${state}, or ${state}'s rule for it isn't on our records yet. Check the law before you ship.`,
  licenceCheck: "Licence check",
  matchedBody: (date: string) => `The licence number matched our copy of ATF's FFL list on ${date}.`,
  ezPending: "Not yet confirmed in FFL eZ Check.",
  openEzCheck: "Open FFL eZ Check",
  checkedIt: "I checked it in FFL eZ Check",
  transferRequest: "Transfer request",
  requestSent: "Request sent",
  resendRequest: "Resend request",
  buyer: "Buyer",
  dealer: "Dealer",
  fflLine: (licence: string) => `FFL ${licence}`,
  byVideo: "By video",
  byProduct: "By product",
  metrics: ["Views", "Dots shown", "Taps", "Adds to cart", "Checkouts", "Orders", "First tap to order"] as const,
  video: "Video",
  noData: "No data",
} as const;

export const EZ_CHECK_URL = "https://fflezcheck.atf.gov";

// Contract of the FFL transfer-request routes in Tank (prompt 3, branch codex/ffl-nearest-dealer).
export type TransferStatus = "requested" | "accepted" | "declined" | "no_reply";
export type Transfer = {
  id: string;
  order_ref: string;
  status: TransferStatus;
  sent_at: string;
  decided_at: string | null;
  no_reply_at: string | null;
  buyer: { name: string; email: string; phone: string; home_address: string };
  dealer: { name: string; premises_address: string; licence_number: string };
  licence: { on_record: boolean; matched_on: string | null; ezcheck_at: string | null };
  state_law: { state: string } | null;
};
export type TransferPage = { transfers: Transfer[]; no_reply_hours: number };

// Contract of Tank's /v1/access/zinzan/analytics (tank/zinzan_console.py).
export type Grouping = "video" | "product";
export type Counts = {
  views: number; dots_shown: number; taps: number; adds_to_cart: number; checkouts: number; orders: number;
  first_tap_to_order_ms: number | null;
};
export type Analytics = { by: Grouping; totals: Counts; rows: (Counts & { key: string })[] };
export const COUNT_KEYS = ["views", "dots_shown", "taps", "adds_to_cart", "checkouts", "orders"] as const;

export type LicenceState = keyof typeof WORDS.licence;

export function licenceState(transfer: Pick<Transfer, "licence">): LicenceState {
  if (transfer.licence.ezcheck_at) return "ezcheck";
  return transfer.licence.on_record ? "matched" : "not_found";
}

export const LICENCE_ICON: Record<LicenceState, string> = {
  matched: "/zinzan/licence-records.svg",
  ezcheck: "/zinzan/licence-ezcheck.svg",
  not_found: "/zinzan/licence-none.svg",
};

export function statusLabel(status: TransferStatus, noReplyHours: number): string {
  return status === "no_reply" ? WORDS.noReply(`${noReplyHours} hours`) : WORDS.status[status];
}

/** Resend is drawn for a declined request and for one with no reply. */
export function canResend(status: TransferStatus): boolean {
  return status === "declined" || status === "no_reply";
}

const UTC_DATE = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
const UTC_TIME = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", hour12: false, timeZone: "UTC" });

export function formatDate(iso: string): string {
  const at = new Date(iso);
  return Number.isNaN(at.getTime()) ? "" : UTC_DATE.format(at);
}

export function formatDateTime(iso: string): string {
  const at = new Date(iso);
  return Number.isNaN(at.getTime()) ? "" : `${UTC_DATE.format(at)}, ${UTC_TIME.format(at)}`;
}

/** Whole numbers with digit grouping; never words. */
export function formatCount(value: number): string {
  return Math.max(0, Math.trunc(value)).toLocaleString("en-US");
}

/** Minutes and seconds (m:ss), or the approved "No data" until a tap has led to an order. */
export function formatDuration(ms: number | null): string {
  if (ms === null || !Number.isFinite(ms) || ms < 0) return WORDS.noData;
  const seconds = Math.round(ms / 1000);
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
}

export function grouping(value: string | string[] | undefined): Grouping {
  return value === "product" ? "product" : "video";
}

export const NO_REPLY_HOURS = { min: 1, max: 720 } as const;

/** The no-reply time the client may set, in whole hours; null when it isn't one. */
export function noReplyHours(value: unknown): number | null {
  const text = typeof value === "string" ? value.trim() : typeof value === "number" ? String(value) : "";
  if (!/^\d{1,3}$/.test(text)) return null;
  const hours = Number(text);
  return hours >= NO_REPLY_HOURS.min && hours <= NO_REPLY_HOURS.max ? hours : null;
}

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
export const isTransferId = (value: unknown): value is string => typeof value === "string" && UUID.test(value);
