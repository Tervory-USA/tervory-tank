#!/usr/bin/env python3
"""Publish one build-history run: R2 (Tank drains it into tank.training_pairs) and the private
Hugging Face dataset Tervory-AI/tervory-build-history. Standard library only.

R2: bucket tervory-uploads, key us-east/<platform tenant>/training/build-history/<run>/<part>,
the same place Tank's storage (tank/storage.py) reads with its UPLOADS credentials.
HF: one commit per run under data/<run>/, through the Hub's commit API (plain JSONL parts under
8 MiB need no LFS). A refused HF token is reported by status code; R2 still holds the run.

Usage: publish.py --dir DIR --run RUN [--hf-repo Tervory-AI/tervory-build-history]
Environment: R2_ACCOUNT_ID, R2_ACCESS_KEY_ID_UPLOADS, R2_SECRET_ACCESS_KEY_UPLOADS, and
HF_TOKEN (or HF_TOKEN=... inside SERVER_SETTINGS, or HF_INFERENCE_TOKEN as the last try).
No value is ever printed.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

PLATFORM = "00000000-0000-0000-0000-000000000001"
BUCKET = "tervory-uploads"
RUN = re.compile(r"[0-9]{8}T[0-9]{4}Z-[0-9]+")


def r2_put(account: str, access: str, secret: str, key: str, data: bytes, *, opener=urllib.request.urlopen) -> int:
    host = f"{account}.r2.cloudflarestorage.com"
    path = "/" + BUCKET + "/" + urllib.parse.quote(key, safe="/~")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    digest = hashlib.sha256(data).hexdigest()
    headers = {"host": host, "x-amz-content-sha256": digest, "x-amz-date": stamp}
    names = ";".join(sorted(headers))
    canonical = "\n".join(("PUT", path, "", "".join(f"{k}:{headers[k]}\n" for k in sorted(headers)), names, digest))
    scope = f"{stamp[:8]}/auto/s3/aws4_request"
    message = f"AWS4-HMAC-SHA256\n{stamp}\n{scope}\n{hashlib.sha256(canonical.encode()).hexdigest()}"
    signing = ("AWS4" + secret).encode()
    for part in (stamp[:8], "auto", "s3", "aws4_request"):
        signing = hmac.new(signing, part.encode(), hashlib.sha256).digest()
    signature = hmac.new(signing, message.encode(), hashlib.sha256).hexdigest()
    headers["authorization"] = f"AWS4-HMAC-SHA256 Credential={access}/{scope}, SignedHeaders={names}, Signature={signature}"
    request = urllib.request.Request(f"https://{host}{path}", data=data, method="PUT",
                                     headers={k: v for k, v in headers.items() if k != "host"})
    try:
        with opener(request, timeout=300) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code


def hf_token() -> tuple[str, str]:
    if os.environ.get("HF_TOKEN"):
        return os.environ["HF_TOKEN"], "HF_TOKEN"
    for line in os.environ.get("SERVER_SETTINGS", "").splitlines():
        name, sep, value = line.strip().partition("=")
        if sep and name.strip() == "HF_TOKEN" and value.strip():
            return value.strip(), "SERVER_SETTINGS HF_TOKEN"
    if os.environ.get("HF_INFERENCE_TOKEN"):
        return os.environ["HF_INFERENCE_TOKEN"], "HF_INFERENCE_TOKEN"
    return "", ""


def hf_commit(repo: str, token: str, files: dict[str, bytes], summary: str, *, opener=urllib.request.urlopen) -> int:
    lines = [json.dumps({"key": "header", "value": {"summary": summary}})]
    for path, data in files.items():
        lines.append(json.dumps({"key": "file", "value": {"path": path, "encoding": "base64",
                                                           "content": base64.b64encode(data).decode()}}))
    body = ("\n".join(lines) + "\n").encode()
    request = urllib.request.Request(f"https://huggingface.co/api/datasets/{repo}/commit/main", data=body, method="POST",
                                     headers={"Authorization": f"Bearer {token}", "Content-Type": "application/x-ndjson",
                                              "User-Agent": "tervory-build-history"})
    try:
        with opener(request, timeout=600) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dir", type=Path, required=True)
    parser.add_argument("--run", required=True)
    parser.add_argument("--hf-repo", default="Tervory-AI/tervory-build-history")
    args = parser.parse_args(argv)
    if not RUN.fullmatch(args.run):
        print("::error::run must look like 20261214T2030Z-123", file=sys.stderr)
        return 1
    parts = sorted(args.dir.glob("part-*.jsonl"))
    summary = json.loads((args.dir / "summary.json").read_text()) if (args.dir / "summary.json").is_file() else {}
    result = {"run": args.run, "parts": len(parts), "records": summary.get("records", 0), "r2": "skipped", "hf": "skipped"}

    account = os.environ.get("R2_ACCOUNT_ID", "")
    access = os.environ.get("R2_ACCESS_KEY_ID_UPLOADS", "")
    secret = os.environ.get("R2_SECRET_ACCESS_KEY_UPLOADS", "")
    if account and access and secret:
        codes = [r2_put(account, access, secret, f"us-east/{PLATFORM}/training/build-history/{args.run}/{p.name}", p.read_bytes())
                 for p in parts]
        result["r2"] = "ok" if all(c in (200, 201) for c in codes) else f"refused {sorted(set(codes))}"
    else:
        result["r2"] = "no R2 credentials"

    token, where = hf_token()
    if token and parts:
        # One commit per part keeps each request small enough for the Hub.
        codes = []
        for p in parts:
            codes.append(hf_commit(args.hf_repo, token, {f"data/{args.run}/{p.name}": p.read_bytes()},
                                   f"Build history {args.run} {p.name}"))
            if codes[-1] not in (200, 201):
                break
        if codes and codes[-1] in (200, 201):
            codes.append(hf_commit(args.hf_repo, token, {f"data/{args.run}/summary.json": json.dumps(
                summary, indent=2, sort_keys=True).encode()}, f"Build history {args.run}: {result['records']} records"))
        result["hf"] = f"ok ({where})" if codes and all(c in (200, 201) for c in codes) else f"refused {codes[-1] if codes else '-'} ({where})"
    elif not token:
        result["hf"] = "no HF token"
    print(json.dumps(result, sort_keys=True))
    out = os.environ.get("GITHUB_STEP_SUMMARY")
    if out:
        with open(out, "a") as handle:
            handle.write("## Build history\n\n| | |\n|---|---|\n" + "".join(
                f"| {k} | {v} |\n" for k, v in result.items()) + "\n| by task | " +
                ", ".join(f"{k} {v}" for k, v in sorted(summary.get("by_task", {}).items())) + " |\n| redactions | " +
                ", ".join(f"{k} {v}" for k, v in sorted(summary.get("counts", {}).items())) + " |\n")
    return 0 if result["r2"] == "ok" or str(result["hf"]).startswith("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
