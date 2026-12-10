"""SSRF 防护单元测试：公网校验、端口/协议约束与解析固定。"""

from __future__ import annotations

import socket

import pytest

from app.errors import ApiError
from app.url_guard import resolve_public_target, validate_fetch_url

PUBLIC_V4 = "93.184.216.34"
PUBLIC_V6 = "2606:4700:4700::1111"


def test_validate_normalises_default_path_and_scheme() -> None:
    assert validate_fetch_url(" HTTPS://Example.com ") == "https://example.com/"
    assert validate_fetch_url("http://example.com:80/a?b=1") == "http://example.com/a?b=1"


@pytest.mark.parametrize(
    "url",
    [
        "",
        "example.com/post",
        "ftp://example.com/post",
        "http://127.0.0.1/",
        "http://10.0.0.1/",
        "http://169.254.169.254/latest/meta-data/",
        "http://100.64.0.1/admin",
        "http://[::1]/",
        "http://[::ffff:127.0.0.1]/",
        "https://example.com:8443/",
        "https://user:pass@example.com/",
        "https:///missing-host",
    ],
)
def test_validate_rejects_unsafe_urls(url: str) -> None:
    with pytest.raises(ApiError) as excinfo:
        validate_fetch_url(url)

    assert excinfo.value.status_code == 400
    assert excinfo.value.code == "invalid_request"


async def test_resolve_pins_first_public_address(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_resolve(_host: str, _port: int) -> list[str]:
        return [PUBLIC_V4, "93.184.216.35"]

    monkeypatch.setattr("app.url_guard._resolve_addresses", fake_resolve)

    target = await resolve_public_target("https://example.com/post?q=1")

    assert target.address == PUBLIC_V4
    assert target.host == "example.com"
    assert target.port == 443
    assert target.url == f"https://{PUBLIC_V4}/post?q=1"
    assert target.host_header() == "example.com"


async def test_resolve_rejects_non_public_resolution(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_resolve(_host: str, _port: int) -> list[str]:
        return [PUBLIC_V4, "10.0.0.5"]

    monkeypatch.setattr("app.url_guard._resolve_addresses", fake_resolve)

    with pytest.raises(ApiError) as excinfo:
        await resolve_public_target("https://example.com/post")

    assert excinfo.value.status_code == 400
    assert "publicly routable" in excinfo.value.message


async def test_resolve_handles_ipv6_literal() -> None:
    target = await resolve_public_target(f"https://[{PUBLIC_V6}]/post")

    assert target.address == PUBLIC_V6
    assert target.url == f"https://[{PUBLIC_V6}]/post"
    assert target.host_header() == f"[{PUBLIC_V6}]"


async def test_resolve_rejects_non_public_ipv6_literal() -> None:
    with pytest.raises(ApiError) as excinfo:
        await resolve_public_target("http://[2001:db8::1]/")

    assert excinfo.value.status_code == 400
    assert excinfo.value.code == "invalid_request"


async def test_dns_failure_is_upstream_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_getaddrinfo(*_args: object, **_kwargs: object) -> list[object]:
        raise socket.gaierror("not found")

    monkeypatch.setattr("app.url_guard.socket.getaddrinfo", fake_getaddrinfo)

    with pytest.raises(ApiError) as excinfo:
        await resolve_public_target("https://example.invalid/post")

    assert excinfo.value.status_code == 502
    assert excinfo.value.code == "upstream_unavailable"
