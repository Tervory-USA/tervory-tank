"""Print the start of official sales tax rate files so their layouts can be checked. Writes nothing."""
import html
import io
import re
import sys
import zipfile

import httpx

URLS = sys.argv[1:]


def show(url, body, ctype, mode=""):
    print(f"=== {url} {ctype} {len(body)} bytes")
    name = url.lower().split("?")[0]
    if mode.startswith("links="):
        text = body.decode("utf-8", errors="replace")
        print("links:", sorted(set(h for h in re.findall(r'href="([^"]+)"', text) if re.search(mode[6:], h, re.I)))[:200])
        return
    if mode.startswith("grep="):
        text = body.decode("utf-8", errors="replace")
        text = re.sub(r"<(script|style)\b.*?</\1>", " ", text, flags=re.S | re.I)
        text = html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text)))
        for match in list(re.finditer(mode[5:], text, re.I))[:25]:
            print("...", text[max(0, match.start() - 300):match.end() + 500])
        return
    if mode.startswith("lines="):
        found = [line for line in body.decode("utf-8", errors="replace").splitlines() if re.search(mode[6:], line)]
        print(len(found), "lines")
        print("\n".join(found[:600]))
        return
    if mode == "text":
        text = body.decode("utf-8", errors="replace")
        text = re.sub(r"<(script|style)\b.*?</\1>", " ", text, flags=re.S | re.I)
        print(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text))[:9000])
        return
    try:
        if name.endswith(".zip") or body[:2] == b"PK" and not name.endswith(".xlsx"):
            z = zipfile.ZipFile(io.BytesIO(body))
            print("zip:", z.namelist()[:20])
            first = next((n for n in z.namelist() if n.lower().endswith((".csv", ".txt"))), z.namelist()[0])
            if first.lower().endswith((".csv", ".txt")):
                print(z.read(first)[:3000].decode("latin-1"))
            return
        if mode.startswith("rows="):
            import openpyxl
            book = openpyxl.load_workbook(io.BytesIO(body), read_only=True, data_only=True)
            found = [r for s in book.worksheets for r in s.iter_rows(values_only=True) if re.search(mode[5:], str(r))]
            print(len(found), "rows")
            for r in found[:300]:
                print(r)
            return
        if name.endswith((".xlsx", ".xlsm")) or "spreadsheet" in ctype:
            import openpyxl
            book = openpyxl.load_workbook(io.BytesIO(body), read_only=True, data_only=True)
            for sheet in book.worksheets[:3]:
                print("sheet:", sheet.title)
                for i, row in enumerate(sheet.iter_rows(values_only=True)):
                    print(row)
                    if i > 25:
                        break
            return
        if name.endswith(".pdf") or body[:4] == b"%PDF":
            import pypdf
            reader = pypdf.PdfReader(io.BytesIO(body))
            print("pages:", len(reader.pages))
            text = "\n".join(page.extract_text() or "" for page in reader.pages[:2])
            print(text[:4000])
            return
        text = body.decode("utf-8", errors="replace")
        if "html" in ctype:
            links = sorted(set(re.findall(r'href="([^"]*(?:csv|xls|txt|pdf|zip|rate|Rate)[^"]*)"', text, re.I)))
            print("links:", links[:150])
            tables = re.findall(r"<table\b.*?</table>", text, re.S | re.I)
            print("tables:", len(tables))
            if tables:
                print(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " | ", tables[0]))[:3000])
            return
        print(text[:3000] if "json" not in ctype else text[:40000])
        if name.endswith(".csv"):
            print("...", text[len(text) // 2:len(text) // 2 + 3000])
    except Exception as error:
        print("could not read:", type(error).__name__, error)


with httpx.Client(timeout=120, follow_redirects=True, headers={"User-Agent": "Tervory/1.0 (+https://tervory.com)"}) as client:
    for url in URLS:
        url, _, mode = url.partition("#")
        try:
            r = client.get(url)
            show(url, r.content, r.headers.get("content-type", "") + f" status={r.status_code}", mode)
        except Exception as error:
            print(f"=== {url} failed: {type(error).__name__} {error}")
