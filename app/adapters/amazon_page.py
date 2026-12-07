"""Amazon public product-page adapter (no login, no captcha bypass, no retry).

约束见 ``docs/ecommerce-monitoring.md`` 第 2.1 节：
- 只访问公开商品页；robots.txt disallow 的路径直接跳过并记录原因；
- 上游 503/疑似验证码时抛出可熔断错误，由服务层当日熔断，本适配器不重试；
- 解析细节全部委托给纯函数模块 ``amazon_parse``。
"""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime
from urllib.robotparser import RobotFileParser

import httpx

from app.adapters.amazon_parse import parse_product_page
from app.errors import ApiError, ErrorCode
from app.models.ecommerce import EcommerceSnapshot

logger = logging.getLogger("app.adapters.amazon_page")

ROBOTS_TTL_SECONDS = 24 * 60 * 60
PRODUCT_PATH_TEMPLATE = "/dp/{asin}"
CAPTCHA_MARKERS = (
    "api-services-support@amazon.com",
    "to discuss automated access",
    "captcha",
)
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0 Safari/537.36"
)


class AmazonPageAdapter:
    """Fetch one public Amazon product page per call, without retries."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        base_url: str = "https://www.amazon.com",
    ) -> None:
        self._client = client
        self._base_url = base_url.rstrip("/")
        self._robots_cache: tuple[RobotFileParser, float] | None = None

    async def fetch(self, *, marketplace: str, asin: str) -> EcommerceSnapshot:
        if marketplace != "amazon_us":
            raise ApiError(
                400,
                ErrorCode.INVALID_REQUEST,
                f"unsupported marketplace: {marketplace}; expected amazon_us",
            )

        robots = await self._load_robots()
        if robots is not None and not robots.can_fetch(USER_AGENT, self._product_url(asin)):
            logger.warning(
                "robots.txt disallows product page; skipping fetch",
                extra={"path": PRODUCT_PATH_TEMPLATE.format(asin=asin)},
            )
            raise ApiError(
                503,
                ErrorCode.ROBOTS_BLOCKED,
                "robots.txt disallows fetching this path",
            )

        now = datetime.now(UTC)
        response = await self._get_product_page(asin)
        return parse_product_page(
            response.text,
            asin=asin,
            source_url=self._product_url(asin),
            captured_at=now,
            fetched_at=now,
        )

    def _product_url(self, asin: str) -> str:
        return f"{self._base_url}{PRODUCT_PATH_TEMPLATE.format(asin=asin)}"

    async def _get_product_page(self, asin: str) -> httpx.Response:
        try:
            response = await self._client.get(
                self._product_url(asin),
                headers={"User-Agent": USER_AGENT, "Accept-Language": "en-US"},
            )
        except httpx.TimeoutException as exc:
            raise ApiError(
                504,
                ErrorCode.UPSTREAM_UNAVAILABLE,
                "Amazon product page request timed out",
            ) from exc
        except httpx.TransportError as exc:
            raise ApiError(
                502,
                ErrorCode.UPSTREAM_UNAVAILABLE,
                "Amazon product page request failed",
            ) from exc

        status = response.status_code
        if status == 200:
            body = response.text
            lowered = body[:20000].lower()
            if any(marker in lowered for marker in CAPTCHA_MARKERS):
                logger.warning("amazon returned a captcha-like page")
                raise ApiError(
                    503,
                    ErrorCode.UPSTREAM_UNAVAILABLE,
                    "amazon returned a captcha-like page",
                    upstream_status=503,
                )
            return response
        if status == 404:
            raise ApiError(
                404,
                ErrorCode.NOT_FOUND,
                "amazon product page not found",
                upstream_status=status,
            )
        if status == 503:
            logger.warning("amazon returned 503; treating as circuit-break trigger")
            raise ApiError(
                503,
                ErrorCode.UPSTREAM_UNAVAILABLE,
                "amazon returned 503 service unavailable",
                upstream_status=status,
            )
        raise ApiError(
            502,
            ErrorCode.UPSTREAM_UNAVAILABLE,
            f"amazon product page returned HTTP {status}",
            upstream_status=status,
        )

    async def _load_robots(self) -> RobotFileParser | None:
        """Return a robots parser cached for 24h, or None when unavailable.

        robots.txt 本身抓取失败按 fail-open 处理并告警：文档只要求
        ``disallow`` 的路径跳过，未要求 robots 不可达时拒绝抓取。
        """
        if self._robots_cache is not None:
            parser, fetched_at = self._robots_cache
            if time.monotonic() - fetched_at < ROBOTS_TTL_SECONDS:
                return parser

        robots_url = f"{self._base_url}/robots.txt"
        try:
            response = await self._client.get(robots_url, headers={"User-Agent": USER_AGENT})
            response.raise_for_status()
        except httpx.HTTPError as exc:
            logger.warning("robots.txt fetch failed; proceeding fail-open", exc_info=exc)
            return None

        parser = RobotFileParser()
        parser.parse(response.text.splitlines())
        self._robots_cache = (parser, time.monotonic())
        return parser
