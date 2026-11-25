import { createHash } from "node:crypto";
import { mkdirSync, realpathSync } from "node:fs";
import { isIP } from "node:net";
import { isAbsolute, join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import site from "../../../lib/enquiry-site.json";

const refused = (status: number) => Response.json({ ok: false }, { status });
const maxBytes = 65536;

async function fields(request: Request) {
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
  return new URLSearchParams(Buffer.concat(chunks).toString("utf8"));
}

export async function POST(request: Request): Promise<Response> {
  if (request.headers.get("content-type")?.split(";")[0] !== "application/x-www-form-urlencoded")
    return refused(415);
  const form = await fields(request);
  if (!form || form.get("website")) return refused(400);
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

  // The operator mounts a private, persistent volume outside the served project.
  const root = process.env.TISAN_ENQUIRY_DIR;
  if (!root || !isAbsolute(root)) return refused(503);
  // Enable only behind an exclusive ingress which overwrites X-Real-IP.
  const peer =
    process.env.TISAN_CONTACT_TRUST_PROXY === "1" ? request.headers.get("x-real-ip") : null;
  const bucket = createHash("sha256")
    .update(site.id + "/" + (peer && isIP(peer) ? peer : "direct"))
    .digest("hex");
  let db: DatabaseSync | undefined;
  try {
    const mounted = realpathSync(root);
    const project = realpathSync(process.cwd());
    if (mounted === project || mounted.startsWith(project + "/")) return refused(503);
    const directory = join(mounted, site.id);
    mkdirSync(directory, { recursive: true, mode: 0o700 });
    db = new DatabaseSync(join(directory, "enquiries.sqlite"));
    db.exec(`PRAGMA busy_timeout=1000; PRAGMA synchronous=FULL;
      CREATE TABLE IF NOT EXISTS enquiries (submission TEXT PRIMARY KEY, name TEXT NOT NULL,
        email TEXT NOT NULL, message TEXT NOT NULL, received INTEGER NOT NULL);
      CREATE TABLE IF NOT EXISTS visits (bucket TEXT NOT NULL, received INTEGER NOT NULL);
      CREATE INDEX IF NOT EXISTS visits_received ON visits(received);
      BEGIN IMMEDIATE;`);
    const old = db.prepare("SELECT name,email,message FROM enquiries WHERE submission=?").get(id);
    if (old) {
      if (old.name !== name || old.email !== email || old.message !== message) return refused(409);
    } else {
      const now = Date.now();
      db.prepare("DELETE FROM visits WHERE received <= ?").run(now - 600000);
      const limits = db
        .prepare("SELECT count(*) AS site, count(CASE WHEN bucket=? THEN 1 END) AS ip FROM visits")
        .get(bucket)!;
      if (Number(limits.ip) >= 10 || Number(limits.site) >= 100) return refused(429);
      db.prepare("INSERT INTO visits VALUES (?,?)").run(bucket, now);
      db.prepare("INSERT INTO enquiries VALUES (?,?,?,?,?)").run(id, name, email, message, now);
    }
    db.exec("COMMIT");
    return Response.json({ ok: true }, { status: 202 });
  } catch {
    return refused(503);
  } finally {
    db?.close();
  }
}
