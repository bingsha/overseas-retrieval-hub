"""Amazon public product-page adapter (no login, no captcha bypass, no retry on 503).

约束见 ``docs/ecommerce-monitoring.md`` 第 2.1 节与 ``docs/amazon-price-hardening.md``：
- 只访问公开商品页；robots.txt disallow 的路径直接跳过并记录原因；
- 只有「HTTP 200 + 未命中拦截特征 + 存在 productTitle」才算有效商品页；
- 页面 ASIN 与请求 ASIN 不符、币种非 USD、响应超字节上限一律拒绝，不给错价；
- 503/拦截页抛出可熔断错误（``access_blocked``），本适配器不重试；
- 429 与网络超时在总预算内最多重试 2 次（带退避）；
- 解析细节全部委托给纯函数模块 ``amazon_parse``。
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import UTC, datetime
from urllib.robotparser import RobotFileParser

import httpx

from app.adapters.amazon_parse import page_asin_signals, parse_product_page
from app.errors import ApiError, ErrorCode
from app.http_client import _backoff
from app.models.ecommerce import EcommerceSnapshot

logger = logging.getLogger("app.adapters.amazon_page")

ROBOTS_TTL_SECONDS = 24 * 60 * 60
MAX_RETRIES = 2
PRODUCT_PATH_TEMPLATE = "/dp/{asin}"
PRODUCT_TITLE_RE = re.compile(r'id=["\']productTitle["\']', re.IGNORECASE)
# 拦截特征：验证码、自动化访问声明与 Continue shopping 中间页。
INTERCEPTION_MARKERS = (
    "to continue, please click the continue shopping",
    "/errors_page/validatecaptcha",
    "api-services-support@amazon.com",
    "to discuss automated access",
    "enter the characters you see below",
)
INTERCEPTION_SCAN_CHARS = 20_000
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0 Safari/537.36"
)
# 单独保存时钟引用，测试可只替换本模块预算时钟而不影响全局 time/asyncio。
_monotonic = time.monotonic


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
        max_bytes: int = 2_000_000,
        timeout_seconds: float = 20.0,
        robots_cache: RobotsCache | None = None,
    ) -> None:
        self._client = client
        self._base_url = base_url.rstrip("/")
        self._max_bytes = max_bytes
        self._timeout_seconds = timeout_seconds
        self._robots_cache = robots_cache if robots_cache is not None else RobotsCache()

    async def fetch(self, *, marketplace: str, asin: str) -> EcommerceSnapshot:
        now = datetime.now(UTC)
        html = await self.fetch_page_html(marketplace=marketplace, asin=asin)
        self._ensure_page_asin(html, asin)
        snapshot = parse_product_page(
            html,
            asin=asin,
            source_url=self.product_url(asin),
            captured_at=now,
            fetched_at=now,
        )
        if snapshot.page_price is not None and (
            snapshot.currency != "USD" or snapshot.field_status.get("currency") == "partial"
        ):
            logger.warning(
                "amazon page price currency is missing, non-USD, or conflicting",
                extra={
                    "asin": asin,
                    "currency": snapshot.currency,
                    "currency_status": snapshot.field_status.get("currency"),
                },
            )
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                "amazon page price currency is missing, non-USD, or conflicting",
            )
        return snapshot

    async def fetch_page_html(self, *, marketplace: str, asin: str) -> str:
        """Fetch a validated product page and return its HTML body.

        listing 变体矩阵与单品快照共用这里的 robots、页面有效性与字节/耗时约束。
        """
        if marketplace != "amazon_us":
            raise ApiError(
                400,
                ErrorCode.INVALID_REQUEST,
                f"unsupported marketplace: {marketplace}; expected amazon_us",
            )

        deadline = _monotonic() + self._timeout_seconds
        try:
            robots = await self._load_robots(deadline=deadline)
            if robots is not None and not robots.can_fetch(USER_AGENT, self.product_url(asin)):
                logger.warning(
                    "robots.txt disallows product page; skipping fetch",
                    extra={"path": PRODUCT_PATH_TEMPLATE.format(asin=asin)},
                )
                raise ApiError(
                    503,
                    ErrorCode.ROBOTS_BLOCKED,
                    "robots.txt disallows fetching this path",
                )

            html = await self._get_product_html(asin, deadline=deadline)
        except httpx.InvalidURL as exc:
            logger.error("Amazon base URL is invalid")
            raise ApiError(
                503,
                ErrorCode.SERVER_MISCONFIGURED,
                "Amazon base URL is invalid",
            ) from exc
        self._ensure_product_page(html)
        return html

    def product_url(self, asin: str) -> str:
        return f"{self._base_url}{PRODUCT_PATH_TEMPLATE.format(asin=asin)}"

    async def _get_product_html(self, asin: str, *, deadline: float) -> str:
        """GET the product page; retry only 429 and network failures within budget.

        503 与拦截页是熔断触发条件，重试只会加剧上游压力，因此立即上抛。
        """
        url = self.product_url(asin)
        headers = {"User-Agent": USER_AGENT, "Accept-Language": "en-US"}
        for attempt in range(MAX_RETRIES + 1):
            remaining = deadline - _monotonic()
            if remaining <= 0:
                raise ApiError(
                    504,
                    ErrorCode.UPSTREAM_UNAVAILABLE,
                    "Amazon product page time budget exhausted",
                )
            try:
                async with self._client.stream(
                    "GET", url, headers=headers, timeout=remaining
                ) as response:
                    status = response.status_code
                    if status == 429:
                        if attempt >= MAX_RETRIES:
                            raise ApiError(
                                503,
                                ErrorCode.UPSTREAM_RATE_LIMITED,
                                "Amazon rate limited the product page request",
                                upstream_status=429,
                            )
                    elif status == 200:
                        return await self._read_limited(response, deadline=deadline)
                    else:
                        self._raise_for_status(status)
            except httpx.DecodingError as exc:
                raise ApiError(
                    502,
                    ErrorCode.PARSE_FAILED,
                    "amazon product page could not be decoded",
                ) from exc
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
            except httpx.HTTPError as exc:
                raise ApiError(
                    502,
                    ErrorCode.UPSTREAM_UNAVAILABLE,
                    "Amazon product page request failed",
                ) from exc
            await _backoff(attempt)
        raise RuntimeError("retry loop exhausted without returning a response")

    async def _read_limited(self, response: httpx.Response, *, deadline: float) -> str:
        """Read the body under a hard byte cap and the total time budget.

        超过字节上限即失败，不截断；慢速滴流响应也必须在预算耗尽时停止，
        否则单次请求会远超 ``HTTP_TIMEOUT_SECONDS``。
        """
        chunks: list[bytes] = []
        total = 0
        iterator = response.aiter_bytes()
        while True:
            remaining = deadline - _monotonic()
            if remaining <= 0:
                raise ApiError(
                    504,
                    ErrorCode.UPSTREAM_UNAVAILABLE,
                    "Amazon product page time budget exhausted while reading",
                )
            try:
                chunk = await asyncio.wait_for(iterator.__anext__(), timeout=remaining)
            except StopAsyncIteration:
                break
            except TimeoutError as exc:
                raise ApiError(
                    504,
                    ErrorCode.UPSTREAM_UNAVAILABLE,
                    "Amazon product page time budget exhausted while reading",
                ) from exc
            total += len(chunk)
            if total > self._max_bytes:
                raise ApiError(
                    502,
                    ErrorCode.PARSE_FAILED,
                    f"Amazon product page exceeds the {self._max_bytes}-byte limit",
                )
            chunks.append(chunk)
        body = b"".join(chunks)
        try:
            return body.decode(response.charset_encoding or "utf-8", errors="replace")
        except LookupError:
            return body.decode("utf-8", errors="replace")

    def _ensure_product_page(self, html: str) -> None:
        """A 200 response is only a product page when both checks pass."""
        lowered = html[:INTERCEPTION_SCAN_CHARS].lower()
        if any(marker in lowered for marker in INTERCEPTION_MARKERS):
            logger.warning("amazon returned an interstitial or captcha page")
            raise ApiError(
                503,
                ErrorCode.ACCESS_BLOCKED,
                "amazon returned an interstitial or captcha page",
            )
        if PRODUCT_TITLE_RE.search(html) is None:
            logger.warning("amazon page lacks productTitle; treated as invalid")
            raise ApiError(
                503,
                ErrorCode.ACCESS_BLOCKED,
                "amazon page is not a valid product page",
            )

    @staticmethod
    def _ensure_page_asin(html: str, asin: str) -> None:
        """Reject redirects and parent pages: every page signal must match the request."""
        requested = asin.strip().upper()
        signals = page_asin_signals(html)
        if not signals or any(signal != requested for signal in signals):
            logger.warning(
                "amazon page ASIN mismatch or missing",
                extra={"asin": requested, "page_asins": signals},
            )
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                "amazon page ASIN does not match the requested ASIN",
            )

    @staticmethod
    def _raise_for_status(status: int) -> None:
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

    async def _load_robots(self, *, deadline: float) -> RobotFileParser | None:
        """Return a cached robots parser, or None when unavailable.

        robots.txt 本身抓取失败按 fail-open 处理并告警：文档只要求
        ``disallow`` 的路径跳过，未要求 robots 不可达时拒绝抓取。
        """
        cached = self._robots_cache.get(self._base_url)
        if cached is not None:
            return cached

        remaining = deadline - _monotonic()
        if remaining <= 0:
            logger.warning("time budget exhausted before robots.txt; proceeding fail-open")
            return None

        robots_url = f"{self._base_url}/robots.txt"
        try:
            response = await self._client.get(
                robots_url,
                headers={"User-Agent": USER_AGENT},
                timeout=remaining,
            )
            response.raise_for_status()
        except httpx.HTTPError as exc:
            logger.warning("robots.txt fetch failed; proceeding fail-open", exc_info=exc)
            return None

        parser = RobotFileParser()
        parser.parse(response.text.splitlines())
        self._robots_cache.set(self._base_url, parser)
        return parser
