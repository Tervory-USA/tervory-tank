"""Read one existing filing receipt from the tenant's optional filing service, through its named sealed connection."""

from __future__ import annotations

import json
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

import access
import mcp_connections
from fastapi import APIRouter, HTTPException
from mcp_client import Refused
from pydantic import Field
from tax_routes import WorkspaceActor, transaction

router = APIRouter(prefix="/v1/access/tax")
SERVER = "https://mcp.avalara.com/returns"
READ_TOOL = "get_filings_returns"


class ProviderAccount(access.Body):
    connection_name: str = Field(min_length=1)
    company_id: int = Field(gt=0)
    provider_form_code: str = Field(min_length=1)


class ReceiptLookup(ProviderAccount):
    filing_return_id: int = Field(gt=0)


async def filings(actor, config, period_end, region):
    async with transaction(actor.tenant_id) as conn:
        matches = await conn.fetch(
            """SELECT name FROM tank.vault_items WHERE tenant_id=$1 AND vault='rig.vault'
            AND kind='connections' AND metadata->>'name'=$2 AND metadata->>'server_url'=$3""",
            actor.tenant_id,
            config.connection_name,
            SERVER,
        )
    if len(matches) != 1:
        raise HTTPException(409, "Filing connection unavailable")
    ident = str(UUID(matches[0]["name"]))
    row = await mcp_connections.connection(actor, "rig.vault", ident)
    if (
        row["metadata"].get("auth_type") != "token"
        or row["metadata"].get("server_url") != SERVER
    ):
        raise HTTPException(409, "Filing connection unavailable")

    async def gate():
        current = await mcp_connections.approved(SERVER)
        if current["allowed_tools"].get(READ_TOOL) != "read":
            raise Refused("provider unavailable")
        active = await mcp_connections.connection(actor, "rig.vault", ident)
        if (
            active["sealed"] != row["sealed"]
            or active["metadata"].get("server_url") != SERVER
        ):
            raise Refused("connection changed")

    row = {
        **row,
        "metadata": {**row["metadata"], "server_url": SERVER + "?tools=us-returns"},
    }
    arguments = {
        "company_id": config.company_id,
        "year": period_end.year,
        "month": period_end.month,
        "filing_return_id": config.filing_return_id,
        "form_code": config.provider_form_code,
        "country": "US",
        "credit_details": False,
    }
    if region:
        arguments["region"] = region
    try:
        result, secrets = await mcp_connections.authenticated(
            row, gate, lambda client: client.call(READ_TOOL, arguments)
        )
        if result.get("isError"):
            raise Refused("lookup refused")
        result = mcp_connections.redact(result, secrets)
        data = result.get("structuredContent")
        if data is None:
            data = json.loads(result["content"][0]["text"], parse_float=Decimal)
        return data
    except (Refused, TimeoutError, ValueError, KeyError, IndexError, TypeError):
        raise HTTPException(503, "Filing lookup unavailable") from None


def match_filed(data, config, start, end, region, amount):
    try:
        filings_data = data.get("data", data)
        filing_rows = filings_data.get("filings", filings_data)["value"]
        matches = []
        for filing in filing_rows:
            if filing["companyId"] != config.company_id:
                continue
            for group in filing["filingRegions"]:
                if group["country"] != "US" or (region and group["region"] != region):
                    continue
                for item in group["returns"]:
                    if (
                        str(item["id"]) != str(config.filing_return_id)
                        or item["taxFormCode"] != config.provider_form_code
                    ):
                        continue
                    if (
                        date.fromisoformat(item["startPeriod"][:10]) != start
                        or date.fromisoformat(item["endPeriod"][:10]) != end
                    ):
                        continue
                    if (
                        item["status"] != "FILED"
                        or Decimal(str(item["returnTaxSummary"]["remittanceAmount"]))
                        != amount
                    ):
                        continue
                    filed_at = datetime.fromisoformat(item["filedDate"])
                    if filed_at.tzinfo is None:
                        continue
                    matches.append(filed_at)
        if len(matches) == 1:
            return matches[0]
    except (KeyError, TypeError, ValueError, ArithmeticError, AttributeError):
        pass
    raise HTTPException(409, "matching filed return unconfirmed")


@router.post("/returns/{form}/{start}/{version}/avalara-receipt")
async def receipt(
    form: str, start: date, version: int, body: ReceiptLookup, actor: WorkspaceActor
):
    if not actor.tenant_admin:
        raise HTTPException(403, "tenant admin required")
    async with transaction(actor.tenant_id) as conn:
        # Resolve only an explicitly confirmed return. A query cannot submit or approve a filing.
        draft = await conn.fetchrow(
            """SELECT d.draft,d.period_end FROM tank.tax_returns d
            JOIN tank.tax_pack_confirmations c USING(tenant_id,form_code,period_start,currency,version)
            WHERE d.tenant_id=$1 AND d.form_code=$2 AND d.period_start=$3 AND d.version=$4 AND d.currency='USD'""",
            actor.tenant_id,
            form,
            start,
            version,
        )
        if not draft:
            raise HTTPException(409, "confirmed return required")
        expected_account = json.loads(draft["draft"]).get("provider")
        if expected_account != body.model_dump(exclude={"filing_return_id"}):
            raise HTTPException(409, "provider account differs from confirmed return")
        saved = await conn.fetchrow(
            """SELECT provider_id,filed_at,observed_at FROM tank.tax_provider_receipts
            WHERE tenant_id=$1 AND form_code=$2 AND period_start=$3 AND version=$4 AND currency='USD'""",
            actor.tenant_id,
            form,
            start,
            version,
        )
        if saved:
            return dict(saved)
        region = await conn.fetchval(
            "SELECT state FROM tank.tax_rules WHERE form_code=$1 ORDER BY id LIMIT 1",
            form,
        )
    data = await filings(actor, body, draft["period_end"], region)
    at = match_filed(
        data,
        body,
        start,
        draft["period_end"],
        region,
        Decimal(json.loads(draft["draft"])["amount"]),
    )
    async with transaction(actor.tenant_id) as conn:
        await conn.execute(
            """INSERT INTO tank.tax_provider_receipts
            (tenant_id,form_code,period_start,currency,version,provider_id,filed_at)
            VALUES($1,$2,$3,'USD',$4,$5,$6) ON CONFLICT DO NOTHING""",
            actor.tenant_id,
            form,
            start,
            version,
            str(body.filing_return_id),
            at,
        )
        saved = await conn.fetchrow(
            """SELECT provider_id,filed_at,observed_at FROM tank.tax_provider_receipts
            WHERE tenant_id=$1 AND form_code=$2 AND period_start=$3 AND version=$4 AND currency='USD'""",
            actor.tenant_id,
            form,
            start,
            version,
        )
    return dict(saved)
