"""CourtListener v4 citation lookup. Only reporter strings leave the box."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import json
import os

import httpx

from agents.zenas.pool.adapters.cases import CourtListenerAdapter, skip_reason
from agents.zenas.pool.adapters.courtlistener_bulk import api_block_reason, api_min_interval, open_api_budget
from agents.zenas.pool.http import USER_AGENT, retry_after_seconds

BASE = "https://www.courtlistener.com/api/rest/v4/"
UNAVAILABLE = "independent check unavailable"


class LookupUnavailable(Exception):
    pass


class CitationLookup:
    def __init__(self, http, budget, *, sleep=asyncio.sleep):
        self.http = http
        self.budget = budget
        self.sleep = sleep

    async def request(self, method, url, **kwargs):
        for attempt in range(3):
            now = datetime.now(timezone.utc)
            if await api_block_reason(self.budget, now):
                raise LookupUnavailable()
            await self.sleep(api_min_interval())
            await self.budget.record(datetime.now(timezone.utc))
            response = await self.http.request(method, url, **kwargs)
            if response.status_code != 429:
                response.raise_for_status()
                return response
            delay = retry_after_seconds(response.headers.get("Retry-After"), max_wait=None)
            data = response.json()
            until = data.get("wait_until") or data.get("wait_util")
            if until:
                delay = max(delay, (datetime.fromisoformat(until) - now).total_seconds())
            if attempt == 2 or delay > 60:
                break
            await self.sleep(max(delay, 2**attempt))
        raise LookupUnavailable()

    async def lookup(self, citations):
        text = "\n".join(dict.fromkeys(citations))
        if len(text) > 64000:
            raise LookupUnavailable()
        response = await self.request("POST", BASE + "citation-lookup/", data={"text": text})
        rows = response.json()
        if not isinstance(rows, list):
            raise LookupUnavailable()
        return rows

    async def opinion(self, cluster_id, citation, name=""):
        """Search metadata carries the adapter's docket, commercial and court filters."""
        from agents.zenas.pool.case_references import case_name_matches

        if cluster_id is not None and (type(cluster_id) is not int or cluster_id <= 0):
            return None
        query = f"cluster_id:{cluster_id}" if cluster_id else f'citation:"{citation}"'
        search = await self.request("GET", BASE + "search/", params={"type": "o", "q": query})
        for row in search.json().get("results", []):
            if cluster_id is None and citation not in row.get("citation", []):
                continue
            if cluster_id is not None and row.get("cluster_id") != cluster_id:
                continue
            if not case_name_matches(name, row.get("caseName", "")) or skip_reason(row):
                continue
            async def get(url):
                return (await self.request("GET", url)).content

            # A dissent or concurrence cannot silently stand in for the majority.
            opinions = [item for item in row.get("opinions", [])
                        if item.get("type") in (None, "", "010combined", "015unamimous", "020lead",
                                                   "lead-opinion", "combined-opinion", "unanimous-opinion")]
            body = await CourtListenerAdapter()._opinion_text(get, {"opinions": opinions})
            if body:
                return json.dumps({**row, "citations": [citation], "plain_text": body}).encode()
        return None


@asynccontextmanager
async def open_lookup():
    token = os.environ.get("COURTLISTENER_API_TOKEN")
    if not token:
        yield None
        return
    budget = await open_api_budget()
    try:
        async with httpx.AsyncClient(headers={"Authorization": f"Token {token}", "User-Agent": USER_AGENT},
                                     timeout=15) as http:
            yield CitationLookup(http, budget)
    finally:
        await budget.aclose()



async def ingest_opinion(store, blob):
    from datetime import date
    from agents.zenas.pool.catalogue import CATALOGUE
    from agents.zenas.pool.ingest import ingest_snapshot
    source = next(item for item in CATALOGUE if item.source_id == "courtlistener")
    await ingest_snapshot(store, source, [blob], on=date.today(), region=store.home_region)
