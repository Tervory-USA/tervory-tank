"""tax.sales_use: estimate sales tax and check registration thresholds from Tank's cited reference data."""

from __future__ import annotations

import importlib.util
from datetime import date
from pathlib import Path
from typing import Any

RULE_FIELDS = "id,country,state,county,city,class_code,target,tax_type,rate,payer,start_date,end_date,form_line,source_url,source_date,item_cap"
THRESHOLD_FIELDS = "state,start_date,end_date,amount,transactions,combine,counts,period,source_url,source_date"


def _pure() -> Any:
    path = Path(__file__).with_name("pure.py")
    spec = importlib.util.spec_from_file_location("tax_sales_use_pure", path)
    if spec is None or spec.loader is None:
        raise RuntimeError("tax.sales_use logic is missing")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _pool(ctx: Any) -> Any:
    pool = getattr(ctx, "pool", None)
    if pool is None:
        from main import pool as tank_pool
        pool = tank_pool()
    return pool


def _plain(row: Any) -> dict:
    return {k: (v.isoformat() if isinstance(v, date) else (str(v) if v is not None and k in ("rate", "amount", "item_cap") else v))
            for k, v in dict(row).items()}


async def run(payload: dict, ctx: Any) -> dict:
    payload = dict(payload or {})
    operation = payload.get("operation", "estimate")
    # Reference data is public and the same for every tenant; inline data is used for offline evals.
    if operation == "estimate" and "rules" not in payload:
        state = str((payload.get("ship_to") or {}).get("state") or "")
        async with _pool(ctx).acquire() as conn:
            rows = await conn.fetch(
                f"SELECT {RULE_FIELDS} FROM tank.tax_rules WHERE country='US' AND lower(state)=lower($1)", state)
        payload["rules"] = [_plain(r) for r in rows]
    if operation == "nexus" and "thresholds" not in payload:
        async with _pool(ctx).acquire() as conn:
            rows = await conn.fetch(f"SELECT {THRESHOLD_FIELDS} FROM tank.tax_nexus_thresholds")
        payload["thresholds"] = [_plain(r) for r in rows]
    return _pure().run(payload)
