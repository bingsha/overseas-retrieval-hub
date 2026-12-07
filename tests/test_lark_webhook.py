"""飞书 webhook 适配器测试：成功提交、errcode 非 0、HTTP 失败与 URL 脱敏。"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import httpx
import pytest

from app.adapters.lark_webhook import LarkWebhookClient
from app.errors import ApiError

if TYPE_CHECKING:
    from collections.abc import Callable

WEBHOOK = "https://open.feishu.cn/open-apis/bot/v2/hook/x"
CARD = {"header": {"title": {"tag": "plain_text", "content": "test"}}, "elements": []}


def _client(handler: Callable[[httpx.Request], httpx.Response]) -> LarkWebhookClient:
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return LarkWebhookClient(http, webhook_url=WEBHOOK)


async def test_send_posts_interactive_card() -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json={"code": 0, "msg": "success"})

    await _client(handler).send(CARD)

    assert len(captured) == 1
    assert str(captured[0].url) == WEBHOOK
    body = captured[0].read().decode()
    assert '"msg_type":"interactive"' in body.replace(" ", "")
    assert "test" in body


async def test_send_accepts_errcode_envelope() -> None:
    client = _client(lambda _request: httpx.Response(200, json={"errcode": 0, "errmsg": "ok"}))

    await client.send(CARD)


async def test_send_raises_when_errcode_non_zero() -> None:
    client = _client(
        lambda _request: httpx.Response(200, json={"code": 19021, "msg": "sign match fail"})
    )

    with pytest.raises(ApiError) as exc_info:
        await client.send(CARD)

    assert exc_info.value.status_code == 502
    assert "19021" in exc_info.value.message


async def test_send_raises_on_http_error() -> None:
    client = _client(lambda _request: httpx.Response(500, text="boom"))

    with pytest.raises(ApiError):
        await client.send(CARD)


async def test_webhook_url_never_logged(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)

    client = _client(lambda _request: httpx.Response(200, json={"code": 0}))
    await client.send(CARD)

    failing = _client(lambda _request: httpx.Response(500, text="boom"))
    with pytest.raises(ApiError):
        await failing.send(CARD)

    assert WEBHOOK not in caplog.text
    assert "open.feishu.cn" not in caplog.text
