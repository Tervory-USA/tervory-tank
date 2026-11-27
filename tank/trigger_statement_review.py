"""Read-only comparison of incoming statement credits with existing CRM receivables."""

import asyncio
import csv
import re
from collections import Counter
from decimal import Decimal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from starlette.datastructures import UploadFile

from trigger_crm import upstream
from trigger_payee import Actor, bank_admin

router = APIRouter(prefix="/v1/trigger/crm/statements")
COLUMNS = ("reference", "amount", "currency")


def read_csv(source, columns):
    try:
        from exchange_formats import read_rows
    except ImportError:
        raise HTTPException(503) from None
    try:
        with read_rows(source, "csv") as (_, records):
            return [None if error or not all(col in row for col in columns.values())
                    else {field: row[col] for field, col in columns.items()} for row, error in records]
    except (ValueError, csv.Error, UnicodeError):
        raise HTTPException(422) from None


def money(value):
    if not isinstance(value, str) or not re.fullmatch(r"-?[0-9]+(?:\.[0-9]+)?", value):
        return None
    return Decimal(value)


async def invoices_by_reference(actor, references):
    invoices = {}
    offset = 0
    expected_count = None
    seen = set()
    while references:
        page = await upstream(actor, "invoices", params={"offset": offset, "limit": 100})
        rows = page.get("results")
        count = page.get("count")
        if (not isinstance(rows, list) or type(count) is not int or count < offset + len(rows)
                or (expected_count is not None and count != expected_count)):
            raise HTTPException(502)
        expected_count = count
        for invoice in rows:
            if not isinstance(invoice, dict) or not isinstance(invoice.get("id"), str):
                raise HTTPException(502)
            try:
                canonical_id = str(UUID(invoice["id"]))
            except ValueError:
                raise HTTPException(502) from None
            if canonical_id in seen:
                raise HTTPException(502)
            seen.add(canonical_id)
            ref = invoice.get("invoice_number")
            if isinstance(ref, str) and ref in references:
                # Two invoices with the same reference are ambiguous, regardless of amount.
                invoices[ref] = invoice if ref not in invoices else None
        offset += len(rows)
        if offset == count:
            break
        if not rows:
            raise HTTPException(502)
    return invoices


def compare(row, counts, invoices):
    if not isinstance(row, dict):
        return "invalid_row", None
    ref = row.get("reference")
    if not isinstance(ref, str) or not ref.strip():
        return "missing_reference", None
    if counts[ref] > 1 or (ref in invoices and invoices[ref] is None):
        return "ambiguous_reference", None
    invoice = invoices.get(ref)
    if invoice is None:
        return "unknown_reference", None
    if invoice.get("status") not in {"Sent", "Viewed", "Overdue", "Partially_Paid"}:
        return "invoice_not_open", None
    currency = row.get("currency")
    if not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency) or currency != invoice.get("currency"):
        return "currency_mismatch", None
    amount, due = money(row.get("amount")), money(invoice.get("amount_due"))
    if amount is None or due is None or amount <= 0 or due <= 0:
        return "invalid_amount", None
    if amount < due:
        return "partial", None
    if amount > due:
        return "overpaid", None
    return "exact", invoice["id"]


@router.post("/review")
async def review(request: Request, actor: Actor):
    actor = await bank_admin(actor)
    media_type = request.headers.get("content-type", "").partition(";")[0].lower()
    if media_type == "application/json":
        # Canonical rows after the data-exchange engine's field mapping.
        try:
            rows = await request.json()
        except ValueError:
            raise HTTPException(422) from None
        if not isinstance(rows, list):
            raise HTTPException(422)
    elif media_type == "multipart/form-data":
        async with request.form(max_files=1, max_fields=len(COLUMNS)) as form:
            upload = form.get("file")
            columns = {field: form.get(field, field) for field in COLUMNS}
            if (not isinstance(upload, UploadFile) or not all(isinstance(col, str) and col for col in columns.values())
                    or len(set(columns.values())) != len(columns)):
                raise HTTPException(422)
            rows = await asyncio.to_thread(read_csv, upload.file, columns)
    else:
        raise HTTPException(415)
    counts = Counter(row["reference"] for row in rows if isinstance(row, dict)
                     and isinstance(row.get("reference"), str) and row["reference"].strip())
    invoices = await invoices_by_reference(actor, counts)
    result = []
    for number, row in enumerate(rows, 1):
        reason, invoice_id = compare(row, counts, invoices)
        result.append({"row": number, "result": reason, "invoice_id": invoice_id})
    return {"rows": result}
