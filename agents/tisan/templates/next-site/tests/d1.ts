import { readFileSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";

import type { SiteDb, Statement } from "../lib/site-db";

/** A local stand-in for the site's D1 database: node:sqlite with the site's own migrations. */
export function localD1(): SiteDb & { raw: DatabaseSync } {
  const raw = new DatabaseSync(":memory:");
  raw.exec(readFileSync(new URL("../migrations/0001_site.sql", import.meta.url), "utf8"));
  const statement = (query: string, values: unknown[] = []): Statement => ({
    bind: (...next: unknown[]) => statement(query, next),
    first: async <T>() => (raw.prepare(query).get(...(values as never[])) as T | undefined) ?? null,
    run: async () => ({
      meta: { changes: Number(raw.prepare(query).run(...(values as never[])).changes) },
    }),
  });
  return {
    raw,
    prepare: (query) => statement(query),
    batch: async (statements) => {
      raw.exec("BEGIN IMMEDIATE");
      try {
        const results = [];
        for (const s of statements) results.push(await s.run());
        raw.exec("COMMIT");
        return results;
      } catch (error) {
        raw.exec("ROLLBACK");
        throw error;
      }
    },
  };
}
