import site from "./enquiry-site.json";
import { admit, readBody, senderBucket, type SiteDb } from "./site-db";

const refused = (status: number) => Response.json({ ok: false }, { status });
const maxBytes = 65536;

type Saved = { name: string; email: string; message: string };

/** A contact enquiry, saved in the site's own D1 database. The site's owner replies. */
export async function handle(request: Request, db: SiteDb | null): Promise<Response> {
  if (request.headers.get("content-type")?.split(";")[0] !== "application/x-www-form-urlencoded")
    return refused(415);
  const text = await readBody(request, maxBytes);
  if (text === null) return refused(400);
  const form = new URLSearchParams(text);
  if (form.get("website")) return refused(400);
  const id = form.get("submission") || "";
  const name = form.get("name")?.trim();
  const email = form.get("email")?.trim();
  const message = form.get("message")?.trim();
  if (
    !/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i.test(id) ||
    !name ||
    name.length > 120 ||
    !email ||
    email.length > 254 ||
    !/^\S+@[^\s@]+\.[^\s@]+$/.test(email) ||
    !message ||
    message.length > 8000
  )
    return refused(400);
  if (!db) return refused(503);
  const same = (row: Saved | null) =>
    row !== null && row.name === name && row.email === email && row.message === message;
  const find = () =>
    db
      .prepare("SELECT name, email, message FROM enquiries WHERE submission=?")
      .bind(id)
      .first<Saved>();
  try {
    const old = await find();
    if (old) return same(old) ? Response.json({ ok: true }, { status: 202 }) : refused(409);
    const now = Date.now();
    if (!(await admit(db, "contact", await senderBucket(request, site.id, "contact"), now)))
      return refused(429);
    await db
      .prepare(
        "INSERT INTO enquiries (submission, name, email, message, received) VALUES (?,?,?,?,?) " +
          "ON CONFLICT DO NOTHING",
      )
      .bind(id, name, email, message, now)
      .run();
    return same(await find()) ? Response.json({ ok: true }, { status: 202 }) : refused(409);
  } catch {
    return refused(503);
  }
}
