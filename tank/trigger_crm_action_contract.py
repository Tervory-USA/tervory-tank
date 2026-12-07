"""Trigger CRM record actions: send, record a payment, convert, delete. Payload only, no runtime imports.

Pinned BottleCRM v1.39.0 (ops/trigger-crm/openapi-cd7c12a.yml):
- send:    POST /api/invoices/{id}/send/ and /api/invoices/estimates/{id}/send/ (email to the client)
- payment: POST /api/invoices/{id}/payments/ (records money the client already received; Tervory moves none)
- convert: POST /api/invoices/estimates/{id}/convert/ (estimate becomes an invoice)
- delete:  DELETE /api/<resource>/{id}/; invoices have no delete upstream, so an invoice is cancelled
           (POST /api/invoices/{id}/cancel/) and keeps its number and history.
"""
from __future__ import annotations

from datetime import date
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator
from trigger_crm_schema import Resource

Action = Literal['send', 'payment', 'convert', 'delete']
ALLOWED = {'send': {'invoices', 'estimates'}, 'payment': {'invoices'}, 'convert': {'estimates'},
           'delete': {'leads', 'contacts', 'estimates', 'invoices', 'companies', 'opportunities'}}


class Payment(BaseModel):
    model_config = ConfigDict(extra='forbid')
    amount: str = Field(pattern=r'^\d{1,10}(?:\.\d{1,2})?$')
    payment_date: date
    payment_method: Literal['CASH', 'CHECK', 'CREDIT_CARD', 'BANK_TRANSFER', 'PAYPAL', 'STRIPE', 'OTHER']
    reference_number: str = Field(default='', max_length=100)
    notes: str = Field(default='', max_length=2000)

    @model_validator(mode='after')
    def positive(self):
        if float(self.amount) <= 0:
            raise ValueError('amount')
        return self


class CRMAction(BaseModel):
    model_config = ConfigDict(extra='forbid')
    action: Action
    resource: Resource
    record_id: UUID
    payment: Payment | None = None

    @model_validator(mode='after')
    def fits(self):
        if self.resource not in ALLOWED[self.action]:
            raise ValueError('action_resource')
        if (self.action == 'payment') != (self.payment is not None):
            raise ValueError('payment')
        return self


def upstream_call(args: CRMAction) -> tuple[str, str]:
    """(method, suffix) appended to the record's fixed path."""
    if args.action == 'delete':
        return ('POST', 'cancel/') if args.resource == 'invoices' else ('DELETE', '')
    return 'POST', {'send': 'send/', 'payment': 'payments/', 'convert': 'convert/'}[args.action]
