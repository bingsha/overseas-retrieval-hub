"""SSRF guard for the outbound fetch endpoint.

``/v1/fetch`` is a controlled network egress. The rules below follow
``docs/architecture.md`` 第 7 节:

- 只允许 http/https 与 80/443 端口，拒绝带用户名/密码的 URL；
- 每次 DNS 解析后校验全部地址，私网、回环、链路本地、保留地址一律拒绝；
- 连接时直接使用已校验的 IP（TLS 仍用原主机名做 SNI，Host 头保留原域名），
  避免“校验后重新解析”的 DNS rebinding 窗口；
- 重定向由抓取适配器逐跳调用本模块复检，不交给 httpx 自动跟随。
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from dataclasses import dataclass
from urllib.parse import SplitResult, urlsplit, urlunsplit

from app.errors import ApiError, ErrorCode

ALLOWED_SCHEMES = frozenset({"http", "https"})
DEFAULT_PORTS = {"http": 80, "https": 443}
ALLOWED_PORTS = frozenset({80, 443})
# Python 3.12 的 ``is_global`` 尚不把 CGNAT 段判为非公网（3.13 起修复），
# 这里显式拒绝以覆盖 requires-python >= 3.12 的部署。
CGNAT_NETWORK = ipaddress.ip_network("100.64.0.0/10")


@dataclass(frozen=True)
class PinnedTarget:
    """已校验的目标：请求打到 ``url``，但 Host/SNI 仍用 ``host``。"""

    url: str
    scheme: str
    host: str
    port: int
    address: str

    def host_header(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        if self.port == DEFAULT_PORTS[self.scheme]:
            return host
        return f"{host}:{self.port}"


def validate_fetch_url(raw_url: str, *, allowed_ports: frozenset[int] = ALLOWED_PORTS) -> str:
    """Reject syntactically unsafe URLs without doing DNS work.

    Used before cache lookups so an invalid URL never hits the cache; the
    adapter still runs :func:`resolve_public_target` before every request.
    """
    normalised = raw_url.strip()
    if not normalised:
        raise ApiError(400, ErrorCode.INVALID_REQUEST, "invalid request parameter: url")
    parts = _split(normalised)
    scheme, host, port = _require_target(parts, allowed_ports=allowed_ports)
    literal = _ip_literal(host)
    if literal is not None:
        _ensure_global(literal)
    return _logical_url(scheme, host, port, parts)


async def resolve_public_target(
    raw_url: str,
    *,
    allowed_ports: frozenset[int] = ALLOWED_PORTS,
) -> PinnedTarget:
    """Resolve the host and return a target pinned to a validated public IP."""
    parts = _split(raw_url.strip())
    scheme, host, port = _require_target(parts, allowed_ports=allowed_ports)

    literal = _ip_literal(host)
    if literal is not None:
        _ensure_global(literal)
        address = str(literal)
    else:
        addresses = await _resolve_addresses(host, port)
        if not addresses:
            raise ApiError(
                502,
                ErrorCode.UPSTREAM_UNAVAILABLE,
                "target host did not resolve to any address",
            )
        for candidate in addresses:
            _ensure_global(ipaddress.ip_address(candidate))
        address = addresses[0]

    pinned_netloc = f"[{address}]" if ":" in address else address
    if port != DEFAULT_PORTS[scheme]:
        pinned_netloc = f"{pinned_netloc}:{port}"
    pinned_url = urlunsplit((scheme, pinned_netloc, parts.path or "/", parts.query, ""))
    return PinnedTarget(
        url=pinned_url,
        scheme=scheme,
        host=host,
        port=port,
        address=address,
    )


async def _resolve_addresses(host: str, port: int) -> list[str]:
    """Resolve ``host`` to unique addresses; DNS failures become upstream errors."""
    try:
        infos = await asyncio.to_thread(
            socket.getaddrinfo,
            host,
            port,
            type=socket.SOCK_STREAM,
        )
    except socket.gaierror as exc:
        raise ApiError(
            502,
            ErrorCode.UPSTREAM_UNAVAILABLE,
            "target host did not resolve",
        ) from exc

    addresses: list[str] = []
    for info in infos:
        address = str(info[4][0])
        if address not in addresses:
            addresses.append(address)
    return addresses


def _split(raw_url: str) -> SplitResult:
    try:
        return urlsplit(raw_url)
    except ValueError as exc:
        raise ApiError(400, ErrorCode.INVALID_REQUEST, "url is malformed") from exc


def _require_target(parts: SplitResult, *, allowed_ports: frozenset[int]) -> tuple[str, str, int]:
    scheme = parts.scheme.lower()
    if scheme not in ALLOWED_SCHEMES:
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "url scheme must be http or https",
        )
    if parts.username or parts.password:
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "url must not contain username or password",
        )
    host = parts.hostname
    if not host:
        raise ApiError(400, ErrorCode.INVALID_REQUEST, "url must include a host")
    try:
        port = parts.port or DEFAULT_PORTS[scheme]
    except ValueError as exc:
        raise ApiError(400, ErrorCode.INVALID_REQUEST, "url port is invalid") from exc
    if port not in allowed_ports:
        allowed = ", ".join(str(value) for value in sorted(allowed_ports))
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            f"url port must be one of: {allowed}",
        )
    return scheme, host, port


def _ip_literal(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        return None


def _ensure_global(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> None:
    candidate = address
    if isinstance(candidate, ipaddress.IPv6Address) and candidate.ipv4_mapped is not None:
        candidate = candidate.ipv4_mapped
    if candidate in CGNAT_NETWORK or not candidate.is_global:
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "target address is not publicly routable",
        )


def _logical_url(scheme: str, host: str, port: int, parts: SplitResult) -> str:
    netloc = f"[{host}]" if ":" in host else host
    if port != DEFAULT_PORTS[scheme]:
        netloc = f"{netloc}:{port}"
    return urlunsplit((scheme, netloc, parts.path or "/", parts.query, ""))
