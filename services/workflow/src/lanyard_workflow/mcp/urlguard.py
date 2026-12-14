"""The URL guard for MCP servers an admin registers (SPEC-32 section 1, ADR-0050; Loopwix
`url.ts` and `ssrf.ts`).

Checked when a connection is saved and before **every** call:

- HTTPS only in production;
- no credentials or fragments in the URL, and only the default or a numbered port;
- after DNS resolution, every address must be public: private, loopback, link-local (the cloud
  metadata address 169.254.169.254 among them), carrier-grade NAT, unique-local, multicast,
  reserved and IPv4-mapped forms of those are refused, IPv4 and IPv6;
- `MCP_ALLOW_PRIVATE_HOSTS` names internal hosts allowed outside production (the fake Orbit
  server); in production the list is ignored.

DNS rebinding: a name could resolve to a public address for the check and a private one for the
connection. Without a proxy, `GuardedBackend` resolves once, checks the addresses and connects to
**that** address; TLS still uses the original host name (SNI) and the `Host` header stays the
URL's. With Squid's MCP port (`MCP_HTTPS_PROXY`, production) the proxy resolves and refuses
private destinations by IP after its own resolution, so the check it applies is on the address
it connects to. The MCP-calling containers have no outside DNS there, so the guard does not
resolve: it refuses literal private addresses and internal-only names (`check_proxied_host`).

Redirects: the MCP SDK's transports follow a redirect only within the endpoint's origin, so a
redirect to another host is never followed; a same-origin redirect reconnects through the same
guarded backend, which checks again.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import Iterable
from typing import Any
from urllib.parse import urlsplit

import httpcore2
import httpx2


class UrlRefused(ValueError):  # noqa: N818 - reads as a refusal
    """The URL may not be used for an MCP server; the message says why, in plain words."""


IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address

_CGNAT = ipaddress.ip_network("100.64.0.0/10")


def address_allowed(address: IPAddress) -> bool:
    """Only globally routable unicast addresses."""
    if isinstance(address, ipaddress.IPv6Address):
        mapped = address.ipv4_mapped or address.sixtofour
        if mapped is not None and not address_allowed(mapped):
            return False
    if address.is_multicast or address.is_unspecified:
        return False
    if isinstance(address, ipaddress.IPv4Address) and address in _CGNAT:
        return False
    return bool(address.is_global)


def host_of(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


def check_url_shape(url: str, *, production: bool) -> None:
    """What can be judged without DNS."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise UrlRefused("The address is not a valid URL.") from None
    if parts.scheme not in ("https", "http"):
        raise UrlRefused("The address must start with https://.")
    if parts.scheme == "http" and production:
        raise UrlRefused("Only https:// servers can be connected in production.")
    if not parts.hostname:
        raise UrlRefused("The address has no host.")
    if parts.username or parts.password:
        raise UrlRefused("Put credentials in the sign-in, never in the address.")
    if parts.fragment:
        raise UrlRefused("The address may not have a #fragment.")
    if port is not None and not 1 <= port <= 65535:
        raise UrlRefused("The port is not valid.")


def _literal(host: str) -> IPAddress | None:
    try:
        return ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return None


async def resolve(host: str, port: int) -> list[IPAddress]:
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror:
        raise UrlRefused(f"The server name {host} does not resolve.") from None
    found: list[IPAddress] = []
    for info in infos:
        address = ipaddress.ip_address(info[4][0])
        if address not in found:
            found.append(address)
    if not found:
        raise UrlRefused(f"The server name {host} does not resolve.")
    return found


async def vetted_addresses(host: str, port: int, *, private_hosts: Iterable[str]) -> list[str]:
    """The addresses a connection to `host` may use; refuses when any is not public."""
    if host.lower() in set(private_hosts):
        return [host]
    literal = _literal(host)
    addresses = [literal] if literal is not None else await resolve(host, port)
    refused = [a for a in addresses if not address_allowed(a)]
    if refused:
        raise UrlRefused(
            f"{host} points to a private or internal address; only public servers can be connected."
        )
    return [str(a) for a in addresses]


_INTERNAL_SUFFIXES = (".localhost", ".local", ".internal", ".home.arpa")


def check_proxied_host(host: str, *, private_hosts: Iterable[str]) -> None:
    """The host check when Squid's MCP port carries the call: no DNS here.

    The MCP-calling containers sit on internal networks with no outside DNS, so a lookup here
    can never succeed; Squid resolves the name itself and refuses a private destination by the
    address it connects to (`deploy/egress/squid.conf`, `to_private`). What can be judged from
    the name alone is still refused here: a literal private address, and names that can only be
    internal (one label, `localhost`, the reserved internal suffixes).
    """
    name = host.lower().rstrip(".")
    if name in set(private_hosts):
        return
    literal = _literal(name)
    if literal is not None:
        if not address_allowed(literal):
            raise UrlRefused(
                f"{host} is a private or internal address; only public servers can be connected."
            )
        return
    if "." not in name or name == "localhost" or name.endswith(_INTERNAL_SUFFIXES):
        raise UrlRefused(f"{host} is an internal name; only public servers can be connected.")


async def check_url(
    url: str, *, production: bool, private_hosts: Iterable[str], proxied: bool = False
) -> None:
    """The full check: shape, then the host.

    Direct (no proxy): every resolved address must be public. Proxied (`MCP_HTTPS_PROXY`):
    the name is checked without DNS and Squid checks the address it resolves (ADR-0050)."""
    check_url_shape(url, production=production)
    parts = urlsplit(url)
    if proxied:
        check_proxied_host(parts.hostname or "", private_hosts=private_hosts)
        return
    port = parts.port or (443 if parts.scheme == "https" else 80)
    await vetted_addresses(parts.hostname or "", port, private_hosts=private_hosts)


class GuardedBackend(httpcore2.AsyncNetworkBackend):
    """Resolves once, checks every address, connects to a vetted one (no DNS rebinding).

    httpcore passes the original host to `start_tls` as the server name, so certificates are
    checked for the name in the URL, and the `Host` header is the URL's.
    """

    def __init__(self, private_hosts: Iterable[str]) -> None:
        self._inner = httpcore2.AnyIOBackend()
        self._private = frozenset(h.lower() for h in private_hosts)

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore2.AsyncNetworkStream:
        try:
            addresses = await vetted_addresses(host, port, private_hosts=self._private)
        except UrlRefused as error:
            raise httpcore2.ConnectError(str(error)) from None
        last: Exception | None = None
        for address in addresses:
            try:
                return await self._inner.connect_tcp(
                    address,
                    port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except (httpcore2.ConnectError, httpcore2.ConnectTimeout) as error:
                last = error
        assert last is not None  # noqa: S101 - addresses is never empty
        raise last

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore2.AsyncNetworkStream:
        raise httpcore2.ConnectError("unix sockets are not MCP servers")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


def guarded_transport(
    *, proxy: str | None, private_hosts: Iterable[str]
) -> httpx2.AsyncHTTPTransport:
    """The transport every MCP request uses: Squid's MCP port when set, else the pinned
    backend. Environment proxies are never read: the fixed allow-list proxy is not for MCP."""
    if proxy:
        return httpx2.AsyncHTTPTransport(proxy=proxy, trust_env=False)
    transport = httpx2.AsyncHTTPTransport(trust_env=False)
    transport._pool = httpcore2.AsyncConnectionPool(
        ssl_context=httpx2.create_ssl_context(trust_env=False),
        http1=True,
        http2=False,
        network_backend=GuardedBackend(private_hosts),
    )
    return transport


__all__ = [
    "GuardedBackend",
    "UrlRefused",
    "address_allowed",
    "check_proxied_host",
    "check_url",
    "check_url_shape",
    "guarded_transport",
    "host_of",
    "vetted_addresses",
]
