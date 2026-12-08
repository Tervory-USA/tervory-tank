import { getCloudflareContext } from "@opennextjs/cloudflare";

import type { SiteDb } from "./site-db";

type Env = { SITE_DB?: SiteDb };

/** The site's D1 database, or null when the site runs without one (then forms answer 503). */
export async function siteDb(): Promise<SiteDb | null> {
  try {
    const { env } = await getCloudflareContext({ async: true });
    return (env as Env).SITE_DB ?? null;
  } catch {
    return null;
  }
}
