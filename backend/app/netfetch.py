"""Fetching user-supplied URLs safely (image URLs, website inspector, webhooks).

Blocks private, loopback, link-local and reserved addresses on every hop, so FontLens
can't be used to reach internal services (SSRF), and caps size and time.
"""
from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urljoin, urlsplit

import httpx

UA = "FontLensBot/1.0 (+https://fontlens.app/bot)"


class FetchError(Exception):
    pass


def check_url(url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise FetchError("Enter a full http:// or https:// address.")
    if parts.username or parts.password:
        raise FetchError("Addresses with a username or password aren't supported.")
    host = parts.hostname
    try:
        infos = socket.getaddrinfo(host, parts.port or (443 if parts.scheme == "https" else 80), proto=socket.IPPROTO_TCP)
    except socket.gaierror as e:
        raise FetchError(f"Couldn't find {host}.") from e
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global or ip.is_multicast:
            raise FetchError("That address points to a private network, which FontLens can't fetch.")
    return url


def fetch(url: str, *, max_bytes: int, timeout: float = 10.0, accept: str = "*/*", method: str = "GET",
          json: dict | None = None, content: bytes | None = None, headers: dict | None = None) -> httpx.Response:
    """Follows up to 5 redirects, re-checking each hop. Returns the final response with content read."""
    h = {"User-Agent": UA, "Accept": accept, **(headers or {})}
    with httpx.Client(timeout=timeout, follow_redirects=False) as client:
        for _ in range(6):
            check_url(url)
            with client.stream(method, url, headers=h, json=json, content=content) as r:
                if r.is_redirect and method == "GET":
                    url = urljoin(url, r.headers.get("location", ""))
                    continue
                size = int(r.headers.get("content-length") or 0)
                if size > max_bytes:
                    raise FetchError("too_large")
                chunks, total = [], 0
                for chunk in r.iter_bytes():
                    total += len(chunk)
                    if total > max_bytes:
                        raise FetchError("too_large")
                    chunks.append(chunk)
                r._content = b"".join(chunks)  # noqa: SLF001 - make .content/.text usable after the stream closes
                r.final_url = url
                return r
    raise FetchError("Too many redirects.")
