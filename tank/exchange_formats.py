"""Streaming interchange codecs. Binary inputs are seekable upload spools."""

import codecs
import csv
import io
import json
import zipfile
from collections import Counter
from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal
from itertools import chain
from tempfile import TemporaryFile

import ijson
import openpyxl
import vobject
from charset_normalizer import from_bytes
from openpyxl.xml import DEFUSEDXML


def _csv_encoding(source):
    sample = source.read(65536)
    source.seek(0)
    for mark, codec in (
        (codecs.BOM_UTF32_LE, "utf-32"),
        (codecs.BOM_UTF32_BE, "utf-32"),
        (codecs.BOM_UTF16_LE, "utf-16"),
        (codecs.BOM_UTF16_BE, "utf-16"),
        (codecs.BOM_UTF8, "utf-8-sig"),
    ):
        if sample.startswith(mark):
            return codec
    if b"\0" not in sample:
        decoder = codecs.getincrementaldecoder("utf-8")()
        try:
            for chunk in iter(lambda: source.read(65536), b""):
                decoder.decode(chunk)
            decoder.decode(b"", final=True)
            return "utf-8"
        except UnicodeDecodeError as exc:
            sample = sample + exc.object
        finally:
            source.seek(0)
    guess = from_bytes(sample).best()
    if guess is None:
        raise ValueError("CSV encoding is ambiguous")
    return guess.encoding


def _delimiter(sample):
    first = sample.splitlines()[0] if sample else ""
    candidates = list(
        dict.fromkeys(
            [
                ",",
                "\t",
                ";",
                "|",
                *[c for c in first if not c.isalnum() and c not in '"\r\n_'],
            ]
        )
    )
    scores = []
    for delimiter in candidates:
        try:
            rows = csv.reader(io.StringIO(sample), delimiter=delimiter)
            widths = Counter(len(row) for row in rows if row)
            if widths:
                width, same = widths.most_common(1)[0]
                if width > 1:
                    scores.append(
                        (
                            (same / widths.total(), same, -candidates.index(delimiter)),
                            delimiter,
                        )
                    )
        except csv.Error:
            continue
    return max(scores)[1] if scores else ","


def _dicts(rows):
    iterator = iter(rows)
    header = next(iterator, ())
    fields = [str(value).strip() if value is not None else "" for value in header]
    if not fields or not all(fields) or len(set(fields)) != len(fields):
        raise ValueError("Missing or duplicate column name")
    for values in iterator:
        if not values:
            continue
        if len(values) != len(fields):
            yield None, "Column count differs from the header"
        else:
            yield dict(zip(fields, values, strict=True)), None


def _cards(text):
    for card in vobject.readComponents(text, allowQP=True):
        if card.name != "VCARD":
            yield None, "Expected a contact card"
            continue
        name = card.contents.get("n")
        data = {}
        if name:
            data.update(
                first_name=str(name[0].value.given), last_name=str(name[0].value.family)
            )
        for prop, field in (
            ("email", "email"),
            ("tel", "phone"),
            ("org", "organization"),
            ("note", "description"),
        ):
            if prop in card.contents:
                value = card.contents[prop][0].value
                data[field] = " ".join(value) if isinstance(value, list) else value
        yield data, None


@contextmanager
def read_rows(source, fmt, *, encoding=None, delimiter=None, expanded_limit=None):
    source.seek(0)
    if fmt in {"csv", "vcf"}:
        codec = encoding or (_csv_encoding(source) if fmt == "csv" else "utf-8-sig")
        stream = io.TextIOWrapper(source, encoding=codec, newline="")
        try:
            if fmt == "vcf":
                yield {"encoding": codec}, _cards(stream)
            else:
                sample = stream.read(65536)
                stream.seek(0)
                sep = delimiter or _delimiter(sample)
                yield (
                    {"encoding": codec, "delimiter": sep},
                    _dicts(csv.reader(stream, delimiter=sep, strict=True)),
                )
        finally:
            stream.detach()
    elif fmt == "xlsx":
        if not DEFUSEDXML:
            raise RuntimeError("Spreadsheet XML protection is unavailable")
        with zipfile.ZipFile(source) as archive:
            if (
                expanded_limit
                and sum(member.file_size for member in archive.infolist())
                > expanded_limit
            ):
                raise ValueError("Expanded spreadsheet exceeds upload limit")
        source.seek(0)
        book = openpyxl.load_workbook(
            source, read_only=True, data_only=False, keep_links=False
        )
        try:

            def sheets():
                for sheet in book.worksheets:
                    sheet.reset_dimensions()
                    yield from _dicts(sheet.values)

            yield {"sheets": book.sheetnames}, sheets()
        finally:
            book.close()
    elif fmt == "json":

        def objects():
            events = ijson.parse(source, use_float=True)
            if next(events, None) != ("", "start_array", None):
                raise ValueError("Expected a JSON array")
            for value in ijson.items(
                chain([("", "start_array", None)], events), "item"
            ):
                yield (
                    (value, None)
                    if isinstance(value, dict)
                    else (None, "Expected an object")
                )

        yield {}, objects()
    else:
        raise ValueError("Unsupported format")


def scalar(value):
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    return value


def _cell(value):
    if isinstance(value, (dict, list)):
        value = json.dumps(value, ensure_ascii=False)
    if isinstance(value, str) and (
        value.lstrip()[:1] in {"=", "+", "-", "@"}
        or value.startswith(("\t", "\n", "\r"))
    ):
        return "'" + value
    return value


def _vcard(row):
    card = vobject.vCard()
    given, family = row.get("first_name") or "", row.get("last_name") or ""
    card.add("n").value = vobject.vcard.Name(family=family, given=given)
    card.add("fn").value = " ".join(filter(None, (given, family)))
    for prop, field in (
        ("email", "email"),
        ("tel", "phone"),
        ("org", "organization"),
        ("note", "description"),
    ):
        if row.get(field):
            card.add(prop).value = [row[field]] if prop == "org" else row[field]
    return card.serialize().encode()


def encode_rows(rows, fields, fmt):
    if fmt == "csv":
        buf = io.StringIO(newline="")
        writer = csv.writer(buf)
        for values in chain(
            [fields], ([row.get(key) for key in fields] for row in rows)
        ):
            writer.writerow([_cell(value) for value in values])
            yield buf.getvalue().encode()
            buf.seek(0)
            buf.truncate()
    elif fmt == "json":
        yield b"["
        for index, row in enumerate(rows):
            yield (b"," if index else b"") + json.dumps(
                row, default=scalar, allow_nan=False, ensure_ascii=False
            ).encode()
        yield b"]"
    elif fmt == "vcf":
        for row in rows:
            yield _vcard(row)
    elif fmt == "xlsx":
        with TemporaryFile() as out:
            book = openpyxl.Workbook(write_only=True)
            sheet = book.create_sheet()
            sheet.append([_cell(key) for key in fields])
            for count, row in enumerate(rows, 1):
                if (count - 1) % 1048575 == 0 and count > 1:
                    # One header per sheet, within Excel's physical row count.
                    sheet = book.create_sheet()
                    sheet.append([_cell(key) for key in fields])
                sheet.append([_cell(row.get(key)) for key in fields])
            book.save(out)
            out.seek(0)
            yield from iter(lambda: out.read(65536), b"")
    else:
        raise ValueError("Unsupported format")
