#!/usr/bin/env python3
"""Live checks for Tiger, Market Lab, Base, Radix, Tisan, Trigger and Autumbra against the deployed Tank (founder rule: every product
passes its live check on one of the founder's own companies before its brain is switched on).

  product_live_check.py tiger --tenant UUID --url https://customnation.co.za/...
  product_live_check.py market-lab --tenant UUID [--feeds id,id]
  product_live_check.py base --tenant UUID --list BATCH [--sample 5] [--engine ffl]
  product_live_check.py radix --tenant UUID --domain tervory.com --founder USER
  product_live_check.py tisan --tenant UUID --site SLUG --founder USER
  product_live_check.py trigger --tenant UUID --founder USER --widget-key tb1... --widget-origin https://store
  product_live_check.py autumbra --tenant UUID --domain tervory.com --founder USER

Tiger: makes sure the tenant watches the named public product page (it adds a 15-minute watch
with every alert on if none exists, and leaves it as the standing check), then waits for a
completed read newer than the start and requires a product name, a price with a currency and a
stock state. Market Lab: starts a feed refresh for the tenant, waits for it to finish, and
requires at least one feed On (or every named feed On) with stored rows.

Base runs a small sample of the named FFL list again and requires every record finished with at
least one verified field. Radix runs a passive scan of the proven domain and requires a completed
scan with its findings. Tisan requires the site's reviewed build to answer on its preview address,
packages it for the client's own hosting and downloads the package intact. Trigger requires the
Google profile and Facebook page connected with live choices from Google and Meta, and the store's
chat widget answering its origin with the privacy notice on. Autumbra requires the domain's
Cloudflare edge connected, the client's Enforce room running and the watch reporting no
unavailable checks. --founder is a founder sign-in user id (the founder corridors need it).

It uses the Workspace service key against TANK_URL (default https://tank.tervory.com). It never
prints the key, and it writes one JSON result. Exit 0 = passed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

# Run as a script, Python puts this directory first on sys.path; the tests add it too.
from engine_live_proof import TANK, Fetch, fetch, reason_of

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

BASE_WAIT_S = 45 * 60
REGION = "us-east"
EDGE_PURPOSE = "Autumbra Cloudflare edge"
Download = Callable[[str, dict[str, str]], tuple[int, bytes]]


def _domain(value: str) -> str:
    value = value.strip().lower()
    if not re.fullmatch(r"(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", value):
        raise argparse.ArgumentTypeError("a domain such as tervory.com is required")
    return value


def _slug(value: str) -> str:
    if not re.fullmatch(r"[a-z0-9-]{1,100}", value):
        raise argparse.ArgumentTypeError("a site slug such as my-site is required")
    return value


def _user(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_:.@-]{1,200}", value):
        raise argparse.ArgumentTypeError("a sign-in user id is required")
    return value


def _widget_key(value: str) -> str:
    if not re.fullmatch(r"tb1\.(us-east|za)\.[0-9a-f]{32}\.rk_pub_[0-9a-f]{48}", value):
        raise argparse.ArgumentTypeError("the store's public chat widget key (tb1.…) is required")
    return value


def _origin(value: str) -> str:
    if not re.fullmatch(r"https://[a-z0-9.-]+(:[0-9]{1,5})?", value):
        raise argparse.ArgumentTypeError("an https origin such as https://store.example is required")
    return value


def watch_artifact(domain: str) -> str:
    """The artifact Radix records for a site root (agents/radix/passive_store.py watch_artifact)."""
    return "sha256:" + hashlib.sha256(f"https://{domain}/".encode("ascii")).hexdigest()


def base(call: Fetch, tenant: str, batch: str, *, sample: int = 5, engine: str = "",
         today: Callable[[], str] = lambda: datetime.now(timezone.utc).date().isoformat(),
         clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep,
         wait_s: float = BASE_WAIT_S) -> dict:
    """Run a few rows of the named list again; one run per day (same request id), so a retry never pays twice."""
    status, rows = call("GET", f"/v1/base/records?tenant_id={tenant}&batch={_quote(batch)}&limit={sample}", None)
    if status != 200 or not isinstance(rows, list):
        return {"passed": False, "reason": f"list unavailable ({status}) {reason_of(rows)}".strip()}
    raws = [row["raw"] for row in rows if isinstance(row, dict) and isinstance(row.get("raw"), dict) and row["raw"]]
    if not raws:
        return {"passed": False, "reason": f"the list {batch!r} has no records for this tenant"}
    day = today()
    label = f"Live check {day}"
    request_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"tervory-live-check/base/{tenant}/{batch}/{day}"))
    status, body = call("POST", "/v1/base/run", {"request_id": request_id, "tenant_id": tenant, "batch": label,
                                                 "records": raws, **({"engine": engine} if engine else {})})
    if status not in {200, 202}:
        return {"passed": False, "reason": f"run not started ({status}) {reason_of(body)}".strip()}
    deadline = clock() + wait_s
    last = "not listed yet"
    while True:
        status, batches = call("GET", f"/v1/base/batches?tenant_id={tenant}", None)
        row = next((item for item in batches if isinstance(item, dict) and item.get("batch") == label), None) \
            if status == 200 and isinstance(batches, list) else None
        if row is not None:
            last = f"{row.get('done', 0)} of {row.get('total', 0)} done, {row.get('failed', 0)} failed"
            if int(row.get("pending") or 0) == 0 and int(row.get("total") or 0) > 0:
                break
        if clock() >= deadline:
            return {"passed": False, "batch": label, "reason": f"run did not finish within {int(wait_s // 60)} minutes ({last})"}
        sleep(POLL_S)
    done, total, failed = int(row.get("done") or 0), int(row.get("total") or 0), int(row.get("failed") or 0)
    if failed or done != total:
        return {"passed": False, "batch": label, "reason": f"{failed} of {total} records failed", "done": done}
    while True:
        status, page = call("GET", f"/v1/base-product/records?tenant_id={tenant}&batch={_quote(label)}&metric=verified&limit=1", None)
        verified = int(page.get("total") or 0) if status == 200 and isinstance(page, dict) else 0
        if verified:
            return {"passed": True, "batch": label, "records": total, "verified": verified,
                    "with_site": row.get("with_site"), "with_email": row.get("with_email")}
        if clock() >= deadline:
            return {"passed": False, "batch": label, "records": total,
                    "reason": "no record has a verified website, phone or email" if status == 200 else f"results unavailable ({status})"}
        sleep(POLL_S)


def radix(call: Fetch, tenant: str, domain: str) -> dict:
    """A passive scan of the site root; Tank's corridor waits for it (up to six minutes)."""
    target = f"https://{domain}/"
    status, body = call("POST", "/v1/radix/passive/scans",
                        {"tenant_id": tenant, "target": target, "artifact": watch_artifact(domain)})
    if status == 403 and reason_of(body) == "domain proof required":
        return {"passed": False, "domain": domain,
                "reason": f"domain proof required: publish the TXT record _tervory-verify.{domain} that Radix issued"}
    if status != 200 or not isinstance(body, dict):
        return {"passed": False, "domain": domain, "reason": f"scan failed ({status}) {reason_of(body)}".strip()}
    findings = body.get("findings")
    if body.get("status") != "complete" or not body.get("scan_id") or not body.get("completed_at") or not isinstance(findings, list):
        return {"passed": False, "domain": domain, "reason": f"scan not complete ({body.get('status')})"}
    return {"passed": True, "domain": domain, "scan_id": body["scan_id"], "findings": len(findings),
            "high": body.get("high"), "critical": body.get("critical"), "gate_allowed": body.get("allowed")}


def download(key: str, headers: dict[str, str]) -> Download:
    """Binary GET on Tank (the handover package), same address rules and no redirects."""
    base_url = (os.environ.get("TANK_URL") or TANK).rstrip("/")
    if not re.fullmatch(r"https://[a-z0-9.-]+\.tervory\.com", base_url):
        raise SystemExit("TANK_URL must be an https://*.tervory.com address")

    def get(path: str, extra: dict[str, str]) -> tuple[int, bytes]:
        return page(base_url + path, {**headers, **extra, "X-Tank-Key": key})
    return get


def page(url: str, headers: dict[str, str] | None = None) -> tuple[int, bytes]:
    import urllib.error
    import urllib.request

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None
    request = urllib.request.Request(url, headers=headers or {}, method="GET")
    try:
        with urllib.request.build_opener(NoRedirect).open(request, timeout=60) as response:
            return response.status, response.read(200_000_001)
    except urllib.error.HTTPError as exc:
        return exc.code, b""
    except (urllib.error.URLError, OSError, ValueError):
        return 0, b""


def tisan(call: Fetch, get: Download, tenant: str, site: str, *,
          visit: Callable[[str], tuple[int, bytes]] = page) -> dict:
    """The reviewed build answers on its preview address and hands over intact for the client's host."""
    status, body = call("GET", f"/v1/tisan/handover/history?tenant_id={tenant}&slug={site}", None)
    if status != 200 or not isinstance(body, dict):
        return {"passed": False, "site": site, "reason": f"handover history unavailable ({status}) {reason_of(body)}".strip()}
    reviewed = body.get("reviewed")
    if not isinstance(reviewed, dict) or not isinstance(reviewed.get("build"), int):
        return {"passed": False, "site": site, "reason": "no build has been published to its preview address yet"}
    build, preview = reviewed["build"], str(reviewed.get("url") or "")
    if not preview.startswith("https://"):
        return {"passed": False, "site": site, "build": build, "reason": "the reviewed build has no https preview address"}
    status, _ = visit(preview)
    if status != 200:
        return {"passed": False, "site": site, "build": build, "preview": preview,
                "reason": f"the preview address answered {status or 'nothing'}"}
    status, made = call("POST", "/v1/tisan/handover/create", {"tenant_id": tenant, "slug": site, "build": build})
    if status != 200 or not isinstance(made, dict) or not made.get("sha256"):
        return {"passed": False, "site": site, "build": build, "reason": f"handover not packaged ({status}) {reason_of(made)}".strip()}
    status, data = get(f"/v1/tisan/handover/download?tenant_id={tenant}&slug={site}&build={build}", {})
    if status != 200 or not data.startswith(b"\x1f\x8b"):
        return {"passed": False, "site": site, "build": build, "reason": f"handover download failed ({status})"}
    if hashlib.sha256(data).hexdigest() != made["sha256"]:
        return {"passed": False, "site": site, "build": build, "reason": "the downloaded package does not match its fingerprint"}
    return {"passed": True, "site": site, "build": build, "preview": preview, "files": made.get("files"),
            "bytes": len(data), "sha256": made["sha256"]}


def trigger(call: Fetch, widget: Fetch) -> dict:
    """Google profile and Facebook page connected with live choices; the store's chat widget answers."""
    gaps = []
    status, body = call("GET", "/v1/command/trigger/console/marketing/channels", None)
    if status != 200 or not isinstance(body, dict):
        return {"passed": False, "reason": f"channels unavailable ({status}) {reason_of(body)}".strip()}
    google, facebook = body.get("gbp") or {}, body.get("facebook") or {}
    if google.get("status") != "connected" or not google.get("location"):
        gaps.append("Google profile not connected to a location")
    elif not google.get("choices"):
        gaps.append("Google did not answer for the connected profile")
    if facebook.get("status") != "connected" or not facebook.get("page_id"):
        gaps.append("Facebook page not connected")
    elif not facebook.get("choices"):
        gaps.append("Meta did not answer for the connected page")
    status, config = widget("POST", "/v1/bot/widget/config", {})
    if status != 200 or not isinstance(config, dict):
        gaps.append(f"store widget refused ({status})")
    else:
        if config.get("enabled") is not True:
            gaps.append("store widget switched off")
        if config.get("capture") is not True:
            gaps.append("store widget has no privacy notice")
    result = {"google": google.get("location_title"), "facebook": facebook.get("page_name"),
              "widget_available_now": isinstance(config, dict) and config.get("available")}
    if gaps:
        return {"passed": False, "reason": "; ".join(gaps), **result}
    return {"passed": True, **result}


def autumbra(call: Fetch, tenant: str, domain: str) -> dict:
    """Cloudflare edge for the domain connected, the client's Enforce room running, the watch healthy."""
    gaps = []
    status, vault = call("GET", f"/v1/vaults/ghost.vault/plugins?tenant_id={tenant}", None)
    if status != 200 or not isinstance(vault, dict):
        return {"passed": False, "reason": f"connections unavailable ({status}) {reason_of(vault)}".strip()}
    edges = [row for row in vault.get("secrets") or [] if isinstance(row, dict) and row.get("purpose") == EDGE_PURPOSE]
    if not any(row.get("zone_name") == domain for row in edges):
        gaps.append(f"Cloudflare edge for {domain} not connected" + (
            f" (connected: {', '.join(sorted(str(row.get('zone_name')) for row in edges))})" if edges else ""))
    status, rooms = call("GET", "/v1/ghost/autumbra/enforce/list", None)
    state = None
    if status == 200 and isinstance(rooms, dict):
        if isinstance(rooms.get("rooms"), list):
            state = next((row.get("state") for row in rooms["rooms"] if isinstance(row, dict) and row.get("tenant_id") == tenant), None)
            if state != "created":
                gaps.append(f"Enforce room {state or 'missing'}")
        else:
            state = next((row.get("status") for row in rooms.get("items") or []
                          if isinstance(row, dict) and row.get("summary") == tenant), None)
            if not str(state or "").startswith("running"):
                gaps.append(f"Enforce room {state or 'missing'}")
    else:
        gaps.append(f"Enforce rooms unavailable ({status})")
    status, watch = call("GET", "/v1/ghost/incidents", None)
    monitor = watch.get("monitor") if status == 200 and isinstance(watch, dict) else None
    if not isinstance(monitor, dict):
        gaps.append(f"watch unavailable ({status})")
    elif monitor.get("running") is not True or int(monitor.get("unavailable_checks") or 0):
        gaps.append(f"watch not healthy ({int(monitor.get('unavailable_checks') or 0)} checks unavailable)")
    result = {"domain": domain, "enforce_room": state,
              "open_incidents": len(watch.get("incidents") or []) if isinstance(watch, dict) else None}
    if gaps:
        return {"passed": False, "reason": "; ".join(gaps), **result}
    return {"passed": True, **result}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="product", required=True)
    one = sub.add_parser("tiger")
    one.add_argument("--tenant", type=_uuid, required=True)
    one.add_argument("--url", type=_https, required=True)
    two = sub.add_parser("market-lab")
    two.add_argument("--tenant", type=_uuid, required=True)
    two.add_argument("--feeds", default="")
    three = sub.add_parser("base")
    three.add_argument("--tenant", type=_uuid, required=True)
    three.add_argument("--list", required=True)
    three.add_argument("--sample", type=int, choices=range(1, 26), default=5, metavar="1-25")
    three.add_argument("--engine", default="")
    four = sub.add_parser("radix")
    five = sub.add_parser("tisan")
    six = sub.add_parser("trigger")
    seven = sub.add_parser("autumbra")
    for each in (four, five, six, seven):
        each.add_argument("--tenant", type=_uuid, required=True)
        each.add_argument("--founder", type=_user, required=True)
    for each in (four, seven):
        each.add_argument("--domain", type=_domain, required=True)
    five.add_argument("--site", type=_slug, required=True)
    six.add_argument("--widget-key", type=_widget_key, required=True)
    six.add_argument("--widget-origin", type=_origin, required=True)
    parser.add_argument("--output", default="")
    args = parser.parse_args(argv)
    if args.product == "base" and not re.fullmatch(r"[^\x00-\x1f]{1,120}", args.list):
        parser.error("--list is the name of the Base list (batch)")
    if args.product == "base" and args.engine and not re.fullmatch(r"[a-z0-9_.-]{1,80}", args.engine):
        parser.error("--engine is an engine id such as ffl")
    key = os.environ.get("TANK_API_KEY", "")
    if not key:
        print("TANK_API_KEY is not set; the live check cannot call Tank.")
        return 2
    signed_in = {}
    if args.product in {"radix", "tisan", "trigger", "autumbra"}:
        # The founder corridors: tenant, home region and a founder's sign-in id, as the Workspace sends them.
        signed_in = {"X-Tervory-Tenant": args.tenant, "X-Tervory-Home-Region": REGION, "X-Tervory-User": args.founder,
                     "X-Tervory-Admin": args.founder}
        signed_in |= {"radix": {"X-Tervory-Squad": "radix", "X-Tervory-Region": REGION},
                      "autumbra": {"X-Tervory-Squad": "ghost"}}.get(args.product, {})
    call = fetch(key, headers=signed_in)
    if args.product == "tiger":
        result = tiger(call, args.tenant, args.url)
    elif args.product == "market-lab":
        feeds = [item.strip() for item in args.feeds.split(",") if item.strip()]
        if any(not re.fullmatch(r"[a-z0-9_]{1,64}", feed) for feed in feeds):
            parser.error("feeds are source ids such as sec_edgar,uspto")
        result = market_lab(call, args.tenant, feeds)
    elif args.product == "base":
        result = base(call, args.tenant, args.list, sample=args.sample, engine=args.engine)
    elif args.product == "radix":
        result = radix(call, args.tenant, args.domain)
    elif args.product == "tisan":
        result = tisan(call, download(key, signed_in), args.tenant, args.site)
    elif args.product == "trigger":
        # The public widget corridor takes the store's public key and origin, never the service key.
        result = trigger(call, fetch(args.widget_key, credential_header="X-Bot-Key",
                                     headers={"Origin": args.widget_origin}))
    else:
        result = autumbra(call, args.tenant, args.domain)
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
