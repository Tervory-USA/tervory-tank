"""Anonymous public GETs, bounded bodies, pinned DNS, manual checked redirects."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import ipaddress
import os
import re
import socket
import ssl
from urllib.parse import urljoin, urlsplit

import certifi
import httpx
from base_public_http import blocked_reason, host_state

USER_AGENT = "Tervory Base Tag Lens/1.0 (+https://tervory.com)"
TIMEOUT = 10
MAX_BYTES = 2_000_000  # Existing Tank public_get bound; fail closed, never truncate evidence.
MAX_REDIRECTS = 20  # HTTPX's existing default.


class PublicReadError(ValueError):
    pass


def public_url(value):
    try:
        parsed = urlsplit(value)
        host = (parsed.hostname or "").encode("idna").decode("ascii").lower().rstrip(".")
        if (parsed.scheme not in {"http", "https"} or parsed.username or parsed.password or
                parsed.port not in (None, 443 if parsed.scheme == "https" else 80) or
                not host or "." not in host or "\\" in value or any(ord(c) < 33 for c in value) or
                not re.fullmatch(r"[a-z0-9.-]+", host) or
                any(not part or len(part) > 63 or part.startswith("-") or part.endswith("-") for part in host.split(".")) or
                host.endswith((".localhost", ".local", ".internal", ".test", ".invalid")) or
                re.search(r"/(?:login|signin|sign-in|account|auth)(?:/|$)", parsed.path, re.I)):
            raise ValueError()
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            address = None
        if address and (not address.is_global or address.is_multicast):
            raise ValueError()
        return parsed, host
    except (ValueError, UnicodeError):
        raise PublicReadError("Public company domain required; private or authenticated addresses are refused.") from None


def domain_name(value):
    if not isinstance(value, str):
        raise PublicReadError("Public company domain required; private or authenticated addresses are refused.")
    value = value.strip()
    parsed, host = public_url(value if "://" in value else "https://" + value)
    if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
        raise PublicReadError("Provide a company domain, without a path, query or fragment.")
    return host


@asynccontextmanager
async def local_slot(host):
    state = host_state("https://" + host)
    async with state.lock:
        await asyncio.sleep(max(0, state.next_read - asyncio.get_running_loop().time()))
        try:
            yield
        finally:
            state.next_read = asyncio.get_running_loop().time() + 1


async def resolve(host, port):
    answers = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    addresses = list(dict.fromkeys(answer[4][0] for answer in answers))
    if not addresses or any(not ipaddress.ip_address(ip).is_global or ipaddress.ip_address(ip).is_multicast for ip in addresses):
        raise PublicReadError("Private address refused.")
    return addresses[0]


class PublicTLS(ssl.SSLContext):
    """Keep certificate/hostname verification when an HTTP proxy tunnels to a pinned IP.

    HTTPX honours sni_hostname directly; its CONNECT tunnel currently passes the
    URL's IP to wrap_bio instead. Map ONLY that pinned address back to its checked
    public hostname. Verification remains mandatory on both paths.
    """
    def __new__(cls, host, address):
        return super().__new__(cls, ssl.PROTOCOL_TLS_CLIENT)

    def __init__(self, host, address):
        self.public_host, self.public_address = host, address
        if os.environ.get("SSL_CERT_FILE"):
            self.load_verify_locations(cafile=os.environ["SSL_CERT_FILE"])
        elif os.environ.get("SSL_CERT_DIR"):
            self.load_verify_locations(capath=os.environ["SSL_CERT_DIR"])
        else:
            self.load_verify_locations(cafile=certifi.where())

    def wrap_bio(self, incoming, outgoing, server_side=False, server_hostname=None, session=None):
        if server_hostname == self.public_address:
            server_hostname = self.public_host
        return super().wrap_bio(incoming, outgoing, server_side=server_side, server_hostname=server_hostname, session=session)


class PublicReader:
    def __init__(self, *, slot=local_slot, resolver=resolve, transport=None):
        self.slot, self.resolver, self.transport = slot, resolver, transport

    async def _request(self, url):
        parsed, host = public_url(url)
        # The pool-backed slot serializes Tag Lens reads across workers and restarts.
        async with self.slot(host):
            async with asyncio.timeout(TIMEOUT):
                address = await self.resolver(host, 443 if parsed.scheme == "https" else 80)
                if not ipaddress.ip_address(address).is_global or ipaddress.ip_address(address).is_multicast:
                    raise PublicReadError("Private address refused.")
                target = httpx.URL(url).copy_with(host=address, fragment=None)
                # A fresh anonymous client for every hop: no shared cookies, keys or auth.
                # Preserve the environment proxy; Host and SNI retain the public hostname.
                async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False, transport=self.transport, verify=PublicTLS(host, address)) as client:
                    async with client.stream("GET", target, headers={"Host": host, "User-Agent": USER_AGENT,
                                             "Accept": "text/html, application/javascript, text/javascript"},
                                             extensions={"sni_hostname": host}) as response:
                        body = bytearray()
                        async for chunk in response.aiter_bytes():
                            body.extend(chunk)
                            if len(body) > MAX_BYTES:
                                raise PublicReadError("Public file exceeds the reader's size bound.")
                        return response.status_code, response.headers, body.decode("utf-8", errors="replace")

    async def get(self, url, *, container=False):
        seen = set()
        try:
            for _ in range(MAX_REDIRECTS + 1):
                parsed, host = public_url(url)
                if container and (parsed.scheme != "https" or host != "www.googletagmanager.com" or parsed.path != "/gtm.js" or
                                  not re.fullmatch(r"id=GTM-[A-Z0-9]+", parsed.query)):
                    raise PublicReadError("Container redirect outside the public GTM endpoint refused.")
                if url in seen:
                    raise PublicReadError("Public page redirect loop.")
                seen.add(url)
                status, headers, text = await self._request(url)
                if status in (301, 302, 303, 307, 308) and headers.get("location"):
                    url = urljoin(url, headers["location"])
                    continue
                if reason := blocked_reason(status, headers, text):
                    raise PublicReadError("Public read blocked: " + reason + ".")
                if status != 200:
                    raise PublicReadError("Public file unavailable (HTTP " + str(status) + ").")
                content_type = headers.get("content-type", "").split(";", 1)[0].lower()
                accepted = {"text/javascript", "application/javascript", "application/x-javascript", "text/plain"} if container else {"text/html", "application/xhtml+xml"}
                if content_type not in accepted:
                    raise PublicReadError("Public file has an unsupported content type.")
                return text, url
            raise PublicReadError("Public page redirected too many times.")
        except PublicReadError:
            raise
        except (httpx.HTTPError, TimeoutError, OSError):
            # Never persist exception strings: URLs and transport diagnostics can contain secrets.
            raise PublicReadError("Public read failed or exceeded the 10-second timeout.") from None
