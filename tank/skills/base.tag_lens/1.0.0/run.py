"""Skala entry point and local batch command for the immutable Tag Lens package."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import sys


def _package():
    name = "tervory_base_tag_lens_1_0_0"
    if name not in sys.modules:
        path = Path(__file__).with_name("tag_lens")
        spec = importlib.util.spec_from_file_location(name, path / "__init__.py", submodule_search_locations=[str(path)])
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            sys.modules.pop(name, None)
            raise
    return sys.modules[name]


def service(ctx):
    # Context comes from Skala's authenticated route, never from input JSON.
    # Reuse Tank's tenant-aware pool; Base room/Tiger can supply their existing pool.
    pool = getattr(ctx, "pool", None)
    if pool is None:
        from main import pool as tank_pool
        pool = tank_pool()
    return _package().TagLens(pool, ctx.tenant_id)


async def get_tracking_fingerprint(domain, *, ctx):
    return await service(ctx).get_tracking_fingerprint(domain)


async def run(payload, ctx):
    api = _package()
    operation = payload.get("operation", "scan")
    if "tenant_id" in payload:
        raise ValueError("Tenant identity comes from the authenticated context.")
    if operation == "parse":
        # Explicit offline mode for saved public files; it performs no I/O.
        return api.fingerprint(api.domain_name(payload["domain"]), payload.get("html", ""), payload.get("containers", []),
                               checked_at=payload.get("checked_at") or api.datetime.now(api.timezone.utc).isoformat())
    if operation not in {"scan", "enqueue", "resume", "latest"}:
        raise ValueError("Unknown Tag Lens operation.")
    if operation == "latest":
        domain = api.domain_name(payload["domain"])
        return await service(ctx).get_tracking_fingerprint(domain)
    if operation == "resume":
        return await service(ctx).resume(payload["run_id"])
    if "csv" in payload:
        domains = api.domains_from_csv(payload["csv"])
    else:
        domains = payload.get("domains", [payload["domain"]] if "domain" in payload else [])
        if not isinstance(domains, list):
            raise ValueError("Provide a list of company domains.")
        domains = [api.domain_name(domain) for domain in domains]
    if not domains:
        raise ValueError("Provide at least one company domain.")
    client = service(ctx)
    run_id = await client.enqueue(domains, payload.get("run_id"))
    if operation == "enqueue":
        return await client.store.status(run_id)
    return await client.resume(run_id)


async def _cli():
    import argparse
    import json
    import os
    import uuid
    import asyncpg
    parser = argparse.ArgumentParser(description="Read public company tracking tags into Base's existing store.")
    parser.add_argument("domains", nargs="*")
    parser.add_argument("--csv", type=Path)
    parser.add_argument("--tenant", required=True, type=uuid.UUID)
    parser.add_argument("--run-id", type=uuid.UUID)
    parser.add_argument("--resume", type=uuid.UUID)
    args = parser.parse_args()
    if not os.environ.get("DATABASE_URL"):
        parser.exit(2, "DATABASE_URL is missing; no public reads were started.\n")
    api = _package()
    domains = api.domains_from_csv(args.csv.read_text()) if args.csv else args.domains
    async with asyncpg.create_pool(os.environ["DATABASE_URL"]) as pool:
        client = api.TagLens(pool, args.tenant)
        run_id = str(args.resume) if args.resume else await client.enqueue(domains, args.run_id)
        print(json.dumps({"run_id": run_id}), flush=True)
        result = await client.resume(run_id)
        for record in result["records"]:
            print(json.dumps(record), flush=True)


if __name__ == "__main__":
    import asyncio
    asyncio.run(_cli())
