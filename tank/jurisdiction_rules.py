"""Store checkout jurisdiction rules, shared reference data maintained by the founder."""
from __future__ import annotations

from datetime import date
from typing import Literal
from uuid import UUID

from access import Body, origin, parse
from command import identity
from fastapi import APIRouter, HTTPException, Request
from ffl_dealers import STATES, caller, db
from pydantic import Field, HttpUrl, field_validator, model_validator
from tenant_db import tenant_scope

router = APIRouter(prefix="/v1/access/jurisdiction-rules")


class Jurisdiction(Body):
    state: str
    city: str = ""

    @field_validator("state")
    @classmethod
    def known_state(cls, value: str) -> str:
        if value not in STATES:
            raise ValueError("state")
        return value

    @field_validator("city")
    @classmethod
    def city_key(cls, value: str) -> str:
        return " ".join(value.split()).lower()


class Rule(Jurisdiction):
    regulated_class: str = Field(min_length=1)
    rule: Literal["allowed", "not_allowed", "allowed_with_conditions"]
    conditions: str | None = None
    citation_url: HttpUrl
    as_of: date
    confirmed_by: str
    confirmed_on: date

    @model_validator(mode="after")
    def cited(self):
        origin(str(self.citation_url), allow_nondefault_port=True)
        if (not self.regulated_class.strip() or not self.confirmed_by.strip()
                or max(self.as_of, self.confirmed_on) > date.today()):
            raise ValueError("citation")
        if (self.rule == "allowed_with_conditions") != (self.conditions is not None):
            raise ValueError("conditions")
        if self.conditions is not None and not self.conditions.strip():
            raise ValueError("conditions")
        return self


class RuleSet(Body):
    rules: list[Rule] = Field(min_length=1)


class Lookup(Jurisdiction):
    city: str
    tenant_id: UUID | None = None
    regulated_classes: list[str] = Field(min_length=1)

    @model_validator(mode="after")
    def complete_destination(self):
        if not self.city or any(not code.strip() for code in self.regulated_classes):
            raise ValueError("destination_or_class")
        return self


@router.post("")
async def save_rules(request: Request):
    actor = await identity(request)
    if not actor.founder:
        raise HTTPException(403, "founder_only")
    batch = await parse(request, RuleSet, limit=400_000)
    async with db().acquire() as conn, conn.transaction():
        await conn.executemany("""
            INSERT INTO tank.jurisdiction_rules AS current_rule
                (state,city,regulated_class,rule,conditions,citation_url,as_of,confirmed_by,confirmed_on,saved_by)
            VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)
            ON CONFLICT (state,city,regulated_class) DO UPDATE SET
                condition_version=current_rule.condition_version + CASE WHEN
                    (current_rule.rule,current_rule.conditions,current_rule.citation_url,current_rule.as_of)
                    IS DISTINCT FROM (excluded.rule,excluded.conditions,excluded.citation_url,excluded.as_of)
                    THEN 1 ELSE 0 END,
                rule=excluded.rule, conditions=excluded.conditions, citation_url=excluded.citation_url,
                as_of=excluded.as_of, confirmed_by=excluded.confirmed_by, confirmed_on=excluded.confirmed_on,
                saved_by=excluded.saved_by
        """, [(r.state, r.city, r.regulated_class, r.rule, r.conditions, str(r.citation_url), r.as_of,
               r.confirmed_by, r.confirmed_on, actor.user_id) for r in batch.rules])
    return {"saved": len(batch.rules)}


@router.post("/lookup")
async def lookup(request: Request):
    query = await parse(request, Lookup)
    actor = await caller(request, query.tenant_id, room_allowed=True)
    with tenant_scope(actor.tenant_id):
        async with db().acquire() as conn:
            rows = await conn.fetch("""
                SELECT DISTINCT ON (regulated_class) regulated_class, city, rule, conditions, condition_id,
                    condition_version, citation_url, as_of
                FROM tank.jurisdiction_rules
                WHERE state=$1 AND city IN ('',$2) AND regulated_class=ANY($3::text[])
                ORDER BY regulated_class, (city <> '') DESC
            """, query.state, query.city, query.regulated_classes)
    found = {row["regulated_class"]: dict(row) for row in rows}
    return {"items": [found.get(code, {"regulated_class": code, "rule": "unknown"})
                      for code in sorted(set(query.regulated_classes))]}
