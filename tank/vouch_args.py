"""Vouch's Command/MCP argument models. No imports from command, so command_tools can load them early."""
from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

AGENT = r"^[a-z0-9][a-z0-9._-]{0,63}$"
VENDOR = r"^[a-z0-9][a-z0-9.-]{0,252}$"


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ListPurchases(Strict):
    agent: str | None = Field(default=None, pattern=AGENT)
    state: Literal["approved", "held", "refused", "paid", "cancelled"] | None = None
    limit: int = Field(default=100, ge=1, le=500)


class ListAgents(Strict):
    pass


class AskArgs(Strict):
    agent: str = Field(pattern=AGENT)
    vendor: str = Field(pattern=VENDOR)
    amount_usd: Decimal = Field(gt=0, le=1000000, decimal_places=2)
    purpose: str = Field(min_length=1, max_length=500)


class ReceiptArgs(Strict):
    purchase_id: uuid.UUID
    paid_usd: Decimal = Field(ge=0, le=1000000, decimal_places=2)
    reference: str = Field(min_length=1, max_length=200)


class PurchaseArgs(Strict):
    purchase_id: uuid.UUID


class DecideArgs(Strict):
    purchase_id: uuid.UUID
    decision: Literal["approve", "approve_vendor", "refuse", "freeze"]
    note: str = Field(default="", max_length=500)


class AgentSetArgs(Strict):
    agent: str = Field(pattern=AGENT)
    monthly_budget_usd: Decimal = Field(gt=0, le=1000000, decimal_places=2)
    auto_approve_usd: Decimal = Field(ge=0, le=1000000, decimal_places=2)
    skill_level: int = Field(default=0, ge=0, le=3)
    vendors: list[str] = Field(default_factory=list, max_length=200)


class FreezeArgs(Strict):
    agent: str = Field(pattern=AGENT)
    frozen: bool
