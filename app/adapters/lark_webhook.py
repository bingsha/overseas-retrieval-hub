"""Lark (Feishu) incoming webhook client for e-commerce alert cards.

Webhook 地址只从环境变量读取，日志不打印完整 URL（查询串可能含 token）。
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

from app.errors import ApiError, ErrorCode

logger = logging.getLogger("app.adapters.lark_webhook")


class LarkWebhookClient:
    def __init__(self, client: httpx.AsyncClient, *, webhook_url: str) -> None:
        self._client = client
        self._webhook_url = webhook_url
        # httpx 的 INFO 日志会打印完整请求 URL，而 webhook URL 本身即凭据；
        # 构造本客户端时收紧该 logger，避免 token 落盘。
        logging.getLogger("httpx").setLevel(logging.WARNING)

    async def send(self, card: dict[str, Any]) -> None:
        payload = {"msg_type": "interactive", "card": card}
        try:
            response = await self._client.post(self._webhook_url, json=payload)
        except httpx.TimeoutException as exc:
            raise ApiError(
                502,
                ErrorCode.UPSTREAM_UNAVAILABLE,
                "lark webhook request timed out",
            ) from exc
        except httpx.TransportError as exc:
            raise ApiError(
                502,
                ErrorCode.UPSTREAM_UNAVAILABLE,
                "lark webhook request failed",
            ) from exc

        if response.status_code != 200:
            raise ApiError(
                502,
                ErrorCode.UPSTREAM_UNAVAILABLE,
                f"lark webhook returned HTTP {response.status_code}",
                upstream_status=response.status_code,
            )

        try:
            body = response.json()
        except ValueError as exc:
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                "lark webhook returned a non-JSON response",
            ) from exc
        code = _response_code(body)
        if code not in (None, 0):
            raise ApiError(
                502,
                ErrorCode.UPSTREAM_UNAVAILABLE,
                f"lark webhook rejected the card: code={code}",
            )


def _response_code(body: object) -> int | None:
    if not isinstance(body, dict):
        return None
    for key in ("code", "errcode", "StatusCode"):
        value = body.get(key)
        if isinstance(value, int):
            return value
    return None
