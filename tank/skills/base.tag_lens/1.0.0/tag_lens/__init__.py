"""Tenant-bound, code-only Tag Lens collection and Tiger read API."""
from __future__ import annotations

import csv
from datetime import datetime, timezone
import io

from .parser import fingerprint
from .public_http import PublicReadError, PublicReader, domain_name
from .store import BaseStore


def domains_from_csv(text):
    rows = list(csv.reader(io.StringIO(text.lstrip("\ufeff"))))
    if not rows:
        return []
    header = [cell.strip().lower() for cell in rows[0]]
    column = next((header.index(name) for name in ("domain", "website") if name in header), None)
    if column is not None:
        rows = rows[1:]
    elif any(len(row) != 1 for row in rows if row):
        raise ValueError("CSV needs a domain or website column, or one domain per row.")
    else:
        column = 0
    values = []
    for row in rows:
        if not row or all(not cell.strip() for cell in row):
            continue
        if len(row) <= column or not row[column].strip():
            raise ValueError("CSV row is missing its company domain.")
        values.append(domain_name(row[column]))
    return list(dict.fromkeys(values))


class TagLens:
    def __init__(self, pool, tenant_id, *, reader=None, now=None):
        self.store = BaseStore(pool, tenant_id)
        self.reader = reader or PublicReader(slot=self.store.host_slot)
        self.now = now or (lambda: datetime.now(timezone.utc).isoformat())

    async def collect(self, domain):
        domain = domain_name(domain)
        checked_at = self.now()
        notes, containers = [], []
        try:
            homepage, url = await self.reader.get("https://" + domain + "/")
        except PublicReadError as error:
            record = fingerprint(domain, "", checked_at=checked_at)
            record["notes"] = ["Homepage: " + str(error)]
            return record
        first = fingerprint(domain, homepage, checked_at=checked_at, homepage_url=url)
        # Only IDs seen on the homepage. No linked pages, nested fetches, custom
        # tagging endpoints, analytics beacons, browser execution or model calls.
        for ident in first["gtm_ids"]:
            try:
                body, _ = await self.reader.get("https://www.googletagmanager.com/gtm.js?id=" + ident, container=True)
                containers.append(body)
            except PublicReadError as error:
                notes.append(ident + ": " + str(error))
        record = fingerprint(domain, homepage, containers, checked_at=checked_at, homepage_url=url)
        record["notes"].extend(notes)
        return record

    async def enqueue(self, domains, run_id=None):
        return await self.store.enqueue(domains, run_id)

    async def resume(self, run_id):
        while await self.store.step(run_id, self.collect):
            pass
        return await self.store.status(run_id)

    async def get_tracking_fingerprint(self, domain):
        return await self.store.get_tracking_fingerprint(domain)

    async def scan(self, domains, run_id=None):
        return await self.resume(await self.enqueue(domains, run_id))
