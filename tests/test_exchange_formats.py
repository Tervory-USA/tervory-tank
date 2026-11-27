import io
import json
from pathlib import Path

import openpyxl
import pytest

from exchange_formats import encode_rows, read_rows
from exchange_registry import get_kind, suggest

FIX = Path(__file__).parent / "fixtures" / "exchange"
CONTACT = json.loads((FIX / "contact.json").read_text())


@pytest.mark.parametrize("fmt", ["csv", "json", "xlsx", "vcf"])
def test_format_round_trip(fmt):
    stream = io.BytesIO(b"".join(encode_rows([CONTACT], list(CONTACT), fmt)))
    with read_rows(stream, fmt) as (_, result):
        expected = (
            {**CONTACT, "phone": "'" + CONTACT["phone"]}
            if fmt in {"csv", "xlsx"}
            else CONTACT
        )
        assert list(result) == [(expected, None)]


@pytest.mark.parametrize("codec", ["utf-8", "utf-16", "utf-32"])
def test_csv_encoding_and_delimiter(codec):
    raw = (FIX / "contacts.psv").read_text().encode(codec)
    with read_rows(io.BytesIO(raw), "csv") as (meta, rows):
        row, error = next(rows)
        assert meta == {"encoding": codec, "delimiter": "|"}
        assert row["Surname"] == CONTACT["last_name"] and error is None
        assert "\n" in row["Description"]
        mapping = suggest(get_kind("contacts"), [row])
        assert mapping["Channel"] == "email"
        assert mapping["Surname"] == "last_name"


def test_spreadsheet_cells_are_literal():
    rows = json.loads((FIX / "spreadsheet.json").read_text())
    for fmt in ("csv", "xlsx"):
        out = b"".join(encode_rows(rows, ["text"], fmt))
        with read_rows(io.BytesIO(out), fmt) as (_, result):
            assert [r["text"] for r, _ in result] == ["'" + row["text"] for row in rows]
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.append(["text"])
    sheet.append([rows[0]["text"]])
    buf = io.BytesIO()
    book.save(buf)
    with read_rows(buf, "xlsx") as (_, result):
        assert next(result)[0] == rows[0]
