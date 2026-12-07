"""Amazon public product-page adapter (no login, no captcha bypass, no retry on 503).

约束见 ``docs/ecommerce-monitoring.md`` 第 2.1 节：
- 只访问公开商品页；robots.txt disallow 的路径直接跳过并记录原因；
- 上游 503/疑似验证码时抛出可熔断错误，由服务层当日熔断，本适配器不重试；
- 429 与网络超时按统一重试策略最多重试 2 次（带退避），最终仍失败才映射错误；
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
from app.http_client import _backoff
from app.models.ecommerce import EcommerceSnapshot

logger = logging.getLogger("app.adapters.amazon_page")

ROBOTS_TTL_SECONDS = 24 * 60 * 60
MAX_RETRIES = 2
PRODUCT_PATH_TEMPLATE = "/dp/{asin}"
CAPTCHA_MARKERS = (
    "api-services-support@amazon.com",
    "to discuss automated access",
    "enter the characters you see below",
)
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0 Safari/537.36"
)


class RobotsCache:
    """进程级 robots.txt 缓存：按 base URL 保存解析结果，默认 24 小时。"""

    def __init__(self, *, ttl_seconds: int = ROBOTS_TTL_SECONDS) -> None:
        self._ttl_seconds = ttl_seconds
        self._entries: dict[str, tuple[RobotFileParser, float]] = {}

    def get(self, base_url: str) -> RobotFileParser | None:
        entry = self._entries.get(base_url)
        if entry is None:
            return None
        parser, fetched_at = entry
        if time.monotonic() - fetched_at >= self._ttl_seconds:
            return None
        return parser

    def set(self, base_url: str, parser: RobotFileParser) -> None:
        self._entries[base_url] = (parser, time.monotonic())


class AmazonPageAdapter:
    """Fetch one public Amazon product page per call; only 429/timeouts retry."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        base_url: str = "https://www.amazon.com",
        robots_cache: RobotsCache | None = None,
    ) -> None:
        self._client = client
        self._base_url = base_url.rstrip("/")
        self._robots_cache = robots_cache if robots_cache is not None else RobotsCache()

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
        """GET the product page; retry only 429 and network failures.

        503 与验证码页面是熔断触发条件，重试只会加剧上游压力，因此立即上抛。
        """
        url = self._product_url(asin)
        headers = {"User-Agent": USER_AGENT, "Accept-Language": "en-US"}
        for attempt in range(MAX_RETRIES + 1):
            try:
                response = await self._client.get(url, headers=headers)
            except httpx.TimeoutException as exc:
                if attempt >= MAX_RETRIES:
                    raise ApiError(
                        504,
                        ErrorCode.UPSTREAM_UNAVAILABLE,
                        "Amazon product page request timed out",
                    ) from exc
            except httpx.TransportError as exc:
                if attempt >= MAX_RETRIES:
                    raise ApiError(
                        502,
                        ErrorCode.UPSTREAM_UNAVAILABLE,
                        "Amazon product page request failed",
                    ) from exc
            else:
                if response.status_code == 429:
                    if attempt >= MAX_RETRIES:
                        raise ApiError(
                            503,
                            ErrorCode.UPSTREAM_RATE_LIMITED,
                            "Amazon rate limited the product page request",
                            upstream_status=429,
                        )
                    await response.aclose()
                else:
                    return self._checked_response(response)
            await _backoff(attempt)
        raise RuntimeError("retry loop exhausted without returning a response")

    @staticmethod
    def _checked_response(response: httpx.Response) -> httpx.Response:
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
        """Return a cached robots parser, or None when unavailable.

        robots.txt 本身抓取失败按 fail-open 处理并告警：文档只要求
        ``disallow`` 的路径跳过，未要求 robots 不可达时拒绝抓取。
        """
        cached = self._robots_cache.get(self._base_url)
        if cached is not None:
            return cached

        robots_url = f"{self._base_url}/robots.txt"
        try:
            response = await self._client.get(robots_url, headers={"User-Agent": USER_AGENT})
            response.raise_for_status()
        except httpx.HTTPError as exc:
            logger.warning("robots.txt fetch failed; proceeding fail-open", exc_info=exc)
            return None

        parser = RobotFileParser()
        parser.parse(response.text.splitlines())
        self._robots_cache.set(self._base_url, parser)
        return parser
