import site from "./enquiry-site.json";
import { admit, readBody, senderBucket, type SiteDb } from "./site-db";
import { checkQuote } from "../app/quote/fields";

const refused = (status: number) => Response.json({ ok: false }, { status });
const maxBytes = 262144;

/**
 * A shopper's quote request, saved in the site's own D1 database beside its contact enquiries.
 * The site's owner replies; nothing here sends email, takes payment or calls Tervory.
 */
export async function handle(request: Request, db: SiteDb | null): Promise<Response> {
  if (request.headers.get("content-type")?.split(";")[0] !== "application/json")
    return refused(415);
  const text = await readBody(request, maxBytes);
  let input: unknown = null;
  try {
    input = text === null ? null : JSON.parse(text);
  } catch {
    input = null;
  }
  if (!input || typeof input !== "object" || (input as { website?: unknown }).website)
    return refused(400);
  const quote = checkQuote(input);
  if (!quote) return refused(400);
  if (!db) return refused(503);
  const saved = JSON.stringify({ contact: quote.contact, items: quote.items });
  try {
    const old = await db
      .prepare("SELECT request FROM quotes WHERE submission=?")
      .bind(quote.submission)
      .first<{ request: string }>();
    if (old)
      return old.request === saved ? Response.json({ ok: true }, { status: 202 }) : refused(409);
    const now = Date.now();
    if (!(await admit(db, "quote", await senderBucket(request, site.id, "quote"), now)))
      return refused(429);
    await db
      .prepare(
        "INSERT INTO quotes (submission, request, received) VALUES (?,?,?) ON CONFLICT DO NOTHING",
      )
      .bind(quote.submission, saved, now)
      .run();
    const kept = await db
      .prepare("SELECT request FROM quotes WHERE submission=?")
      .bind(quote.submission)
      .first<{ request: string }>();
    if (!kept) return refused(503);
    return kept.request === saved ? Response.json({ ok: true }, { status: 202 }) : refused(409);
  } catch {
    return refused(503);
  }
}
