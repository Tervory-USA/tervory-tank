#!/usr/bin/env python3
"""Live checks for Tiger and Market Lab against the deployed Tank (founder rule: every product
passes its live check on one of the founder's own companies before its brain is switched on).

  product_live_check.py tiger --tenant UUID --url https://customnation.co.za/...
  product_live_check.py market-lab --tenant UUID [--feeds id,id]

Tiger: makes sure the tenant watches the named public product page (it adds a 15-minute watch
with every alert on if none exists, and leaves it as the standing check), then waits for a
completed read newer than the start and requires a product name, a price with a currency and a
stock state. Market Lab: starts a feed refresh for the tenant, waits for it to finish, and
requires at least one feed On (or every named feed On) with stored rows.

It uses the Workspace service key against TANK_URL (default https://tank.tervory.com). It never
prints the key, and it writes one JSON result. Exit 0 = passed.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

# Run as a script, Python puts this directory first on sys.path; the tests add it too.
from engine_live_proof import Fetch, fetch, reason_of

POLL_S = 30
TIGER_WAIT_S = 25 * 60
MARKET_WAIT_S = 60 * 60
READ_FAILURES = {"none", "unread", "timeout", "blocked"}


def _uuid(value: str) -> str:
    return str(uuid.UUID(value))


def _https(value: str) -> str:
    if not re.fullmatch(r"https://[^\s/?#]+[^\s]*", value) or len(value) > 2000:
        raise argparse.ArgumentTypeError("a public https page is required")
    return value


def _when(value: object) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def tiger(call: Fetch, tenant: str, url: str, *, clock: Callable[[], float] = time.monotonic,
          sleep: Callable[[float], None] = time.sleep, now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
          wait_s: float = TIGER_WAIT_S) -> dict:
    started = now()
    status, body = call("GET", f"/v1/tiger/watchlist?tenant_id={tenant}", None)
    if status != 200 or not isinstance(body, dict) or not isinstance(body.get("watches"), list):
        return {"passed": False, "reason": f"watch list unavailable ({status}) {reason_of(body)}".strip()}
    watch = next((row for row in body["watches"] if isinstance(row, dict) and row.get("url") == url), None)
    if watch is None:
        status, watch = call("POST", "/v1/tiger/watchlist", {
            "tenant_id": tenant, "url": url, "label": "Live check", "every": "15m", "threshold": 0,
            "alert_price": True, "alert_stock": True, "alert_new_product": True, "alert_below_cost": True,
            "alert_market_gap": True, "enabled": True, "engine": ""})
        if status not in {200, 201} or not isinstance(watch, dict):
            return {"passed": False, "reason": f"could not add the watch ({status}) {reason_of(watch)}".strip()}
    elif watch.get("enabled") is not True:
        return {"passed": False, "reason": "the live-check page is watched but switched off"}
    deadline = clock() + wait_s
    query = f"/v1/tiger/observations?tenant_id={tenant}&url={_quote(url)}"
    last = "no read yet"
    while True:
        status, body = call("GET", query, None)
        rows = body.get("observations") if isinstance(body, dict) else None
        if status == 200 and isinstance(rows, list):
            fresh = [row for row in rows if isinstance(row, dict) and (_when(row.get("ts")) or started) > started]
            for row in sorted(fresh, key=lambda item: str(item.get("ts")), reverse=True):
                problems = _tiger_problems(row)
                if not problems:
                    return {"passed": True, "url": url, "read_at": row.get("ts"), "method": row.get("method"),
                            "price": str(row.get("price")), "currency": row.get("currency"),
                            "availability": row.get("availability")}
                last = "latest read: " + ", ".join(problems)
                break
        else:
            last = f"reads unavailable ({status})"
        if clock() >= deadline:
            return {"passed": False, "url": url, "reason": f"no complete read within {int(wait_s // 60)} minutes; {last}"}
        sleep(POLL_S)


def _tiger_problems(row: dict) -> list[str]:
    problems = []
    if str(row.get("method") or "none") in READ_FAILURES:
        problems.append("page not read")
    if not str(row.get("product_name") or "").strip():
        problems.append("no product name")
    try:
        price = float(row.get("price"))
        if not price >= 0:
            raise ValueError
    except (TypeError, ValueError):
        problems.append("no price")
    if not re.fullmatch(r"[A-Z]{3}", str(row.get("currency") or "")):
        problems.append("no currency")
    if not str(row.get("availability") or "").strip():
        problems.append("no stock state")
    return problems


def _quote(value: str) -> str:
    from urllib.parse import quote
    return quote(value, safe="")


def market_lab(call: Fetch, tenant: str, feeds: list[str], *, clock: Callable[[], float] = time.monotonic,
               sleep: Callable[[float], None] = time.sleep, wait_s: float = MARKET_WAIT_S) -> dict:
    status, body = call("POST", "/v1/market-lab/refresh", {"tenant_id": tenant})
    if status != 200:
        return {"passed": False, "reason": f"refresh not started ({status}) {reason_of(body)}".strip()}
    deadline = clock() + wait_s
    while True:
        status, body = call("POST", "/v1/market-lab/overview", {"tenant_id": tenant})
        if status == 200 and isinstance(body, dict) and body.get("refresh_status") not in {"queued", "running"}:
            break
        if clock() >= deadline:
            return {"passed": False, "reason": f"refresh did not finish within {int(wait_s // 60)} minutes ({status})"}
        sleep(POLL_S)
    if body.get("refresh_status") != "done":
        return {"passed": False, "reason": f"refresh ended {body.get('refresh_status')}"}
    rows = [row for row in body.get("feeds") or [] if isinstance(row, dict)]
    on = {str(row.get("id")) for row in rows if row.get("state") == "on" and int(row.get("rows") or 0) > 0}
    missing = [feed for feed in feeds if feed not in on]
    if not on or missing:
        reason = "no feed stored rows" if not on else "not on: " + ", ".join(missing)
        notes = {str(row.get("id")): str(row.get("note") or "") for row in rows if str(row.get("id")) in missing}
        return {"passed": False, "reason": reason, "notes": notes, "on": sorted(on)}
    return {"passed": True, "on": sorted(on), "on_count": len(on)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="product", required=True)
    one = sub.add_parser("tiger")
    one.add_argument("--tenant", type=_uuid, required=True)
    one.add_argument("--url", type=_https, required=True)
    two = sub.add_parser("market-lab")
    two.add_argument("--tenant", type=_uuid, required=True)
    two.add_argument("--feeds", default="")
    parser.add_argument("--output", default="")
    args = parser.parse_args(argv)
    key = os.environ.get("TANK_API_KEY", "")
    if not key:
        print("TANK_API_KEY is not set; the live check cannot call Tank.")
        return 2
    call = fetch(key)
    if args.product == "tiger":
        result = tiger(call, args.tenant, args.url)
    else:
        feeds = [item.strip() for item in args.feeds.split(",") if item.strip()]
        if any(not re.fullmatch(r"[a-z0-9_]{1,64}", feed) for feed in feeds):
            parser.error("feeds are source ids such as sec_edgar,uspto")
        result = market_lab(call, args.tenant, feeds)
    result = {"product": args.product, **result}
    text = json.dumps(result, indent=2, sort_keys=True)
    print(text)
    if args.output:
        Path(args.output).write_text(text + "\n")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(f"## {args.product} live check: {'passed' if result['passed'] else 'failed'}\n\n```json\n{text}\n```\n")
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
