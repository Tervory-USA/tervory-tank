"""The smallest S3 client the database guard needs: GET and conditional PUT of one small object.

Cloudflare R2 speaks S3 with AWS Signature Version 4 (region "auto"). R2 honours If-Match and
If-None-Match on PutObject and answers 412 when the condition fails, which is what makes the
database lease safe: two servers can never both win the same write.

Standard library only (the database image installs no Python packages). Never logs a key,
a signature or an object body.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import hmac
import http.client
import os
import ssl
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Callable
from urllib.parse import quote, urlsplit


class R2Error(RuntimeError):
    """Safe to show: names only, never a credential or a response body."""


class PreconditionFailed(R2Error):
    """The object changed since it was read (HTTP 412): someone else wrote it."""


@dataclass(frozen=True)
class Response:
    status: int
    body: bytes
    etag: str


Send = Callable[[str, str, str, dict[str, str], bytes], Response]


def _sign(key: bytes, text: str) -> bytes:
    return hmac.new(key, text.encode(), hashlib.sha256).digest()


class Bucket:
    """One bucket on one S3 endpoint. endpoint is https://<account>.r2.cloudflarestorage.com in
    production; the CI drill points it at a local S3 server with its own certificate."""

    def __init__(self, endpoint: str, bucket: str, access_key: str, secret_key: str, *,
                 region: str = "auto", send: Send | None = None,
                 clock: Callable[[], _dt.datetime] | None = None) -> None:
        parts = urlsplit(endpoint)
        if parts.scheme != "https" or not parts.hostname or parts.path not in ("", "/"):
            raise R2Error("the database backup endpoint is not an https origin")
        if not bucket or not access_key or not secret_key:
            raise R2Error("the database backup bucket or its key is missing")
        self.scheme, self.host = parts.scheme, parts.netloc
        self.bucket, self.region = bucket, region
        self._access, self._secret = access_key, secret_key
        self._send = send or self._http
        self._clock = clock or (lambda: _dt.datetime.now(_dt.timezone.utc))

    # ------------------------------------------------------------------ requests
    def get(self, key: str) -> Response | None:
        response = self._request("GET", key, b"", {})
        if response.status == 404:
            return None
        if response.status != 200:
            raise R2Error(f"reading {key} failed (HTTP {response.status})")
        return response

    def put(self, key: str, body: bytes, *, if_match: str = "", if_none_match: bool = False) -> str:
        headers = {"content-type": "application/json"}
        if if_match:
            headers["if-match"] = if_match
        if if_none_match:
            headers["if-none-match"] = "*"
        response = self._request("PUT", key, body, headers)
        if response.status == 412:
            raise PreconditionFailed(f"{key} changed since it was read")
        if response.status not in (200, 201):
            raise R2Error(f"writing {key} failed (HTTP {response.status})")
        return response.etag

    # ------------------------------------------------------------------ signing
    def _request(self, method: str, key: str, body: bytes, headers: dict[str, str]) -> Response:
        now = self._clock()
        stamp, day = now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y%m%d")
        path = "/" + quote(self.bucket, safe="") + "/" + quote(key, safe="/-_.~")
        payload = hashlib.sha256(body).hexdigest()
        signed = {**{k.lower(): v for k, v in headers.items()}, "host": self.host,
                  "x-amz-content-sha256": payload, "x-amz-date": stamp}
        names = sorted(signed)
        canonical = "\n".join([method, path, "", "".join(f"{n}:{signed[n].strip()}\n" for n in names),
                               ";".join(names), payload])
        scope = f"{day}/{self.region}/s3/aws4_request"
        to_sign = "\n".join(["AWS4-HMAC-SHA256", stamp, scope, hashlib.sha256(canonical.encode()).hexdigest()])
        key_bytes = _sign(_sign(_sign(_sign(("AWS4" + self._secret).encode(), day), self.region), "s3"),
                          "aws4_request")
        signature = hmac.new(key_bytes, to_sign.encode(), hashlib.sha256).hexdigest()
        signed["authorization"] = (f"AWS4-HMAC-SHA256 Credential={self._access}/{scope}, "
                                   f"SignedHeaders={';'.join(names)}, Signature={signature}")
        return self._send(method, self.scheme, path, signed, body)

    def _http(self, method: str, scheme: str, path: str, headers: dict[str, str], body: bytes) -> Response:
        host = headers["host"]
        if scheme != "https":
            raise R2Error("the database backup endpoint must be https")
        # A CA file only in the CI drill's local S3 server, which has its own certificate.
        context = ssl.create_default_context(cafile=os.environ.get("PGBACKREST_REPO1_STORAGE_CA_FILE") or None)
        opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=context))
        request = urllib.request.Request(f"https://{host}{path}", data=body or None, headers=headers, method=method)
        try:
            try:
                answer = opener.open(request, timeout=20)
            except urllib.error.HTTPError as refused:  # 404 and 412 are answers, not transport errors
                answer = refused
            with answer:
                data = answer.read(1 << 20)
                etag = answer.headers.get("etag", "") or ""
                status = answer.status if hasattr(answer, "status") and answer.status else answer.code
        except (OSError, http.client.HTTPException):
            raise R2Error("the database backup bucket is unreachable") from None
        return Response(status, data, etag)


def from_environment(environ: dict[str, str] | None = None) -> Bucket:
    """The bucket of the database stanza, from the very settings pgBackRest reads, so the lease
    always sits beside the backups it guards."""
    env = os.environ if environ is None else environ
    host = env.get("PGBACKREST_REPO1_S3_ENDPOINT", "").strip()
    if not host or "/" in host or "@" in host:
        raise R2Error("PGBACKREST_REPO1_S3_ENDPOINT is missing or invalid")
    port = env.get("PGBACKREST_REPO1_STORAGE_PORT", "").strip()
    endpoint = f"https://{host}" + (f":{port}" if port and port != "443" else "")
    return Bucket(endpoint, env.get("PGBACKREST_REPO1_S3_BUCKET", ""), env.get("PGBACKREST_REPO1_S3_KEY", ""),
                  env.get("PGBACKREST_REPO1_S3_KEY_SECRET", ""),
                  region=env.get("PGBACKREST_REPO1_S3_REGION", "auto"))
