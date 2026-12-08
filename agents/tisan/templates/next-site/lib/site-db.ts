/** The part of Cloudflare D1 the site uses (binding SITE_DB, see wrangler.jsonc). */
export type Statement = {
  bind(...values: unknown[]): Statement;
  first<T = Record<string, unknown>>(): Promise<T | null>;
  run(): Promise<{ meta: { changes: number } }>;
};
export type SiteDb = {
  prepare(query: string): Statement;
  batch(statements: Statement[]): Promise<{ meta: { changes: number } }[]>;
};

/** Cloudflare sets CF-Connecting-IP on every request it serves; a client cannot replace it. */
export async function senderBucket(request: Request, siteId: string, form: string) {
  const peer = request.headers.get("cf-connecting-ip") || "direct";
  const bytes = new TextEncoder().encode(`${siteId}/${form}/${peer}`);
  const digest = await crypto.subtle.digest("SHA-256", bytes);
  return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, "0")).join("");
}

export const WINDOW_MS = 600000;
export const PER_SENDER = 10;
export const PER_SITE = 100;

/**
 * Count one accepted request against the sender and the site, atomically.
 * Returns false when either limit for the last ten minutes is already reached.
 */
export async function admit(db: SiteDb, form: string, bucket: string, now: number) {
  const since = now - WINDOW_MS;
  const [, counted] = await db.batch([
    db.prepare("DELETE FROM visits WHERE form=? AND received <= ?").bind(form, since),
    db
      .prepare(
        "INSERT INTO visits (form, bucket, received) SELECT ?1, ?2, ?3 WHERE " +
          "(SELECT count(*) FROM visits WHERE form=?1 AND bucket=?2) < ?4 AND " +
          "(SELECT count(*) FROM visits WHERE form=?1) < ?5",
      )
      .bind(form, bucket, now, PER_SENDER, PER_SITE),
  ]);
  return counted.meta.changes === 1;
}

/** Read a request body of at most maxBytes, or null. */
export async function readBody(request: Request, maxBytes: number): Promise<string | null> {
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
  const all = new Uint8Array(bytes);
  let at = 0;
  for (const chunk of chunks) {
    all.set(chunk, at);
    at += chunk.byteLength;
  }
  try {
    return new TextDecoder("utf-8", { fatal: true }).decode(all);
  } catch {
    return null;
  }
}
