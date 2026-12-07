/**
 * Quote request fields, limits and wording. Limits match Tisan's quote store
 * (agents/tisan/quotes.py); wording follows the J4 quote page (docs/figma/tisan-quote).
 */
export type ItemType = "product" | "service";
export type ReplyMethod = "email" | "phone";
export type QuoteItem = { type: ItemType; description: string; quantity: number; notes?: string };
export type QuoteContact = {
  name: string;
  email: string;
  phone?: string;
  company?: string;
  reply_method: ReplyMethod;
};
export type QuoteRequest = { submission: string; contact: QuoteContact; items: QuoteItem[] };

export const LIMITS = {
  name: 120,
  email: 254,
  phone: 40,
  company: 120,
  description: 240,
  notes: 2000,
  quantity: 10000,
  items: 100,
} as const;

export const WORDS = {
  title: "Request a quote",
  contact: "Contact",
  items: "Items",
  name: "Name",
  email: "Email",
  phone: "Phone",
  company: "Company",
  reply: "Reply method",
  type: "Type",
  product: "Product",
  service: "Service",
  description: "Description",
  quantity: "Quantity",
  notes: "Notes",
  item: (n: number) => `Item ${n}`,
  add: "Add another item",
  remove: "Remove this item",
  send: "Send request",
  sending: "Sending request…",
  retry: "Try again",
  privacy: "Privacy",
  invalid: {
    name: "Enter your name using 120 characters or fewer.",
    email: "Enter a valid email address.",
    phone: "Enter a phone number so we can reply by phone.",
    description: "Enter a product or service using 240 characters or fewer.",
    quantity: "Enter a whole quantity of 1 or more.",
  },
  sent: {
    heading: "Request sent",
    body: (shop: string) =>
      shop ? `Your quote request has been sent to ${shop}.` : "Your quote request has been sent.",
  },
  failed: {
    heading: "Your request could not be sent",
    body: "Your details are still here. Try again.",
  },
  limited: {
    heading: "Please wait a moment",
    body: "Too many requests were sent from here. Try again in a few minutes.",
  },
} as const;

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;
const EMAIL = /^\S+@[^\s@]+\.[^\s@]+$/;
// Control characters (other than tab and newline in notes) are refused, as in the store.
const CONTROL = /[\u0000-\u0008\u000b-\u001f\u007f-\u009f]/;
const LINE_CONTROL = /[\u0000-\u001f\u007f-\u009f]/;

function text(value: unknown, limit: number, { required = false, lines = false } = {}) {
  if (value === undefined || value === null || value === "") return required ? null : undefined;
  if (typeof value !== "string") return null;
  const cleaned = value.trim();
  if (!cleaned) return required ? null : undefined;
  if (cleaned.length > limit || (lines ? CONTROL : LINE_CONTROL).test(cleaned)) return null;
  return cleaned;
}

/** The checked request, or null. The same rules run in the browser and on the server. */
export function checkQuote(input: unknown): QuoteRequest | null {
  if (!input || typeof input !== "object") return null;
  const raw = input as Record<string, unknown>;
  if (typeof raw.submission !== "string" || !UUID.test(raw.submission)) return null;
  const contact = raw.contact as Record<string, unknown> | undefined;
  if (!contact || typeof contact !== "object") return null;
  const name = text(contact.name, LIMITS.name, { required: true });
  const email = text(contact.email, LIMITS.email, { required: true });
  const phone = text(contact.phone, LIMITS.phone);
  const company = text(contact.company, LIMITS.company);
  const reply = contact.reply_method;
  if (!name || !email || !EMAIL.test(email) || phone === null || company === null) return null;
  if (reply !== "email" && reply !== "phone") return null;
  if (reply === "phone" && !phone) return null;
  if (!Array.isArray(raw.items) || raw.items.length < 1 || raw.items.length > LIMITS.items)
    return null;
  const items: QuoteItem[] = [];
  for (const entry of raw.items) {
    if (!entry || typeof entry !== "object") return null;
    const item = entry as Record<string, unknown>;
    const description = text(item.description, LIMITS.description, { required: true });
    const notes = text(item.notes, LIMITS.notes, { lines: true });
    const quantity = item.quantity;
    if (item.type !== "product" && item.type !== "service") return null;
    if (!description || notes === null) return null;
    if (
      typeof quantity !== "number" ||
      !Number.isInteger(quantity) ||
      quantity < 1 ||
      quantity > LIMITS.quantity
    )
      return null;
    items.push({ type: item.type, description, quantity, ...(notes ? { notes } : {}) });
  }
  return {
    submission: raw.submission,
    contact: {
      name,
      email,
      ...(phone ? { phone } : {}),
      ...(company ? { company } : {}),
      reply_method: reply,
    },
    items,
  };
}

export type Outcome = "idle" | "sending" | "sent" | "failed" | "limited";

/** "sent" only when the route acknowledged a saved request. */
export function outcomeOf(status: number, ok: boolean): Exclude<Outcome, "idle" | "sending"> {
  if (ok) return "sent";
  if (status === 429) return "limited";
  return "failed";
}
