import { createHash } from "node:crypto";
import { mkdirSync, realpathSync } from "node:fs";
import { isIP } from "node:net";
import { isAbsolute, join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import site from "../../../lib/enquiry-site.json";
import { checkQuote } from "../../quote/fields";

const refused = (status: number) => Response.json({ ok: false }, { status });
const maxBytes = 262144;

async function body(request: Request): Promise<unknown> {
  const reader = request.body?.getReader();
  if (!reader) return null;
  const chunks: Uint8Array[] = [];
  let bytes = 0;
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    bytes += value.byteLength;
    if (bytes > maxBytes) {
      await reader.cancel();
      return null;
    }
    chunks.push(value);
  }
  try {
    return JSON.parse(Buffer.concat(chunks).toString("utf8"));
  } catch {
    return null;
  }
}

/**
 * A shopper's quote request, saved on the site's own host beside its contact enquiries.
 * The site's owner replies; nothing here sends email, takes payment or calls Tervory.
 */
export async function POST(request: Request): Promise<Response> {
  if (request.headers.get("content-type")?.split(";")[0] !== "application/json")
    return refused(415);
  const input = await body(request);
  if (!input || typeof input !== "object" || (input as { website?: unknown }).website)
    return refused(400);
  const quote = checkQuote(input);
  if (!quote) return refused(400);

  // The operator mounts a private, persistent volume outside the served project.
  const root = process.env.TISAN_ENQUIRY_DIR;
  if (!root || !isAbsolute(root)) return refused(503);
  // Enable only behind an exclusive ingress which overwrites X-Real-IP.
  const peer =
    process.env.TISAN_CONTACT_TRUST_PROXY === "1" ? request.headers.get("x-real-ip") : null;
  const bucket = createHash("sha256")
    .update(site.id + "/quote/" + (peer && isIP(peer) ? peer : "direct"))
    .digest("hex");
  const saved = JSON.stringify({ contact: quote.contact, items: quote.items });
  let db: DatabaseSync | undefined;
  try {
    const mounted = realpathSync(root);
    const project = realpathSync(process.cwd());
    if (mounted === project || mounted.startsWith(project + "/")) return refused(503);
    const directory = join(mounted, site.id);
    mkdirSync(directory, { recursive: true, mode: 0o700 });
    db = new DatabaseSync(join(directory, "quotes.sqlite"));
    db.exec(`PRAGMA busy_timeout=1000; PRAGMA synchronous=FULL;
      CREATE TABLE IF NOT EXISTS quotes (submission TEXT PRIMARY KEY, request TEXT NOT NULL,
        received INTEGER NOT NULL);
      CREATE TABLE IF NOT EXISTS visits (bucket TEXT NOT NULL, received INTEGER NOT NULL);
      CREATE INDEX IF NOT EXISTS visits_received ON visits(received);
      BEGIN IMMEDIATE;`);
    const old = db.prepare("SELECT request FROM quotes WHERE submission=?").get(quote.submission);
    if (old) {
      if (old.request !== saved) return refused(409);
    } else {
      const now = Date.now();
      db.prepare("DELETE FROM visits WHERE received <= ?").run(now - 600000);
      const limits = db
        .prepare("SELECT count(*) AS site, count(CASE WHEN bucket=? THEN 1 END) AS ip FROM visits")
        .get(bucket)!;
      if (Number(limits.ip) >= 10 || Number(limits.site) >= 100) return refused(429);
      db.prepare("INSERT INTO visits VALUES (?,?)").run(bucket, now);
      db.prepare("INSERT INTO quotes VALUES (?,?,?)").run(quote.submission, saved, now);
    }
    db.exec("COMMIT");
    return Response.json({ ok: true }, { status: 202 });
  } catch {
    return refused(503);
  } finally {
    db?.close();
  }
}
