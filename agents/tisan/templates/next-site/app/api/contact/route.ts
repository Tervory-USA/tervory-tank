import { handle } from "../../../lib/contact-store";
import { siteDb } from "../../../lib/cloudflare-db";

/** Saved in the site's own D1 database (lib/contact-store.ts). */
export async function POST(request: Request): Promise<Response> {
  return handle(request, await siteDb());
}
