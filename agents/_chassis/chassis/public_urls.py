"""Tiger's public-address check, shared by rooms accepting client feed URLs."""
import os
import ipaddress
import socket
from urllib.parse import urlparse

import httpx

CRAWLER_PROXY = "http://crawler-egress:3128"


def is_public_url(url: str) -> bool:
    if not isinstance(url, str):
        return False
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return False
    if parsed.scheme not in {"http", "https"}:
        return False
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host or host == "localhost" or host.endswith((".localhost", ".internal", ".local")):
        return False
    if _is_ip(host):
        return not _blocked_address(host)
    if "." not in host:
        return False
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return False
    if not infos:
        return False
    for info in infos:
        try:
            address = info[4][0]
        except (IndexError, TypeError):
            return False
        if _blocked_address(address):
            return False
    return True


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def _blocked_address(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return True
    return (not ip.is_global or ip.is_multicast or ip.is_unspecified or ip.is_reserved
            or getattr(ip, "ipv4_mapped", None) is not None or "%" in address)


def check_url(url: str) -> str:
    text = url.strip()
    if len(text) > 2000:
        raise ValueError("url is too long")
    if not is_public_url(text):
        raise ValueError("url not allowed")
    return text

class _RoomProxyTransport(httpx.AsyncHTTPTransport):
    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        # Legacy room clients pin the IP and pass the verified TLS name separately.
        # Only the proxy transport restores that name. The proxy resolves, checks
        # and dials one public address and applies the per-host request budget.
        hostname = request.extensions.get("sni_hostname")
        if hostname and _is_ip(request.url.host):
            if (_blocked_address(request.url.host) or not isinstance(hostname, str)
                    or hostname != request.headers.get("host") or _is_ip(hostname)):
                raise httpx.InvalidURL("url not allowed")
            request = httpx.Request(request.method, request.url.copy_with(host=hostname),
                                    headers=request.headers, stream=request.stream,
                                    extensions=request.extensions)
        return await super().handle_async_request(request)


def room_http_client() -> httpx.AsyncClient:
    mounts = {}
    if os.environ.get("HTTPS_PROXY") == CRAWLER_PROXY:
        mounts["https://"] = _RoomProxyTransport(proxy=CRAWLER_PROXY)
    return httpx.AsyncClient(timeout=60, mounts=mounts)
