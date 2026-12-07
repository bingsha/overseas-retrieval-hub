"""Daily e-commerce watchlist job.

运行方式（由 cron / systemd timer 触发，不进请求路径）::

    python -m app.jobs.ecommerce_watchlist

每次运行 = 一天：逐个 ASIN 采集 → 落快照 → 变更检测 → 飞书告警 → 每日汇总
→ 清理 90 天前的快照。采集复用 ``EcommerceService``，与 API 共享当日缓存，
因此同一 ASIN 当天不会重复直采上游。
"""

from __future__ import annotations

import asyncio
import logging
import re
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from app.adapters.amazon_page import RobotsCache
from app.adapters.lark_webhook import LarkWebhookClient
from app.config import get_settings
from app.errors import ApiError
from app.http_client import build_http_client
from app.logging_config import setup_logging
from app.models.ecommerce import EcommerceSnapshot
from app.services.ecommerce import CircuitBreaker, EcommerceService, build_ecommerce_service
from app.services.ecommerce_changes import detect_change
from app.services.ecommerce_notify import (
    build_change_card,
    build_daily_summary_card,
    build_no_data_card,
)
from app.services.watchlist import Watchlists, load_watchlists
from app.store.cache import CacheStore
from app.store.ecommerce_snapshots import SnapshotStore
from app.store.schema import init_db

ASIN_PATTERN = re.compile(r"^[A-Z0-9]{10}$")
RETENTION_DAYS = 90
ALERT_WINDOW = timedelta(hours=24)

logger = logging.getLogger("app.jobs.ecommerce_watchlist")


@dataclass(frozen=True)
class WatchlistRunResult:
    captured: int = 0
    failed: int = 0
    changes: int = 0
    purged: int = 0
    alert_failures: int = 0


async def run_watchlist(
    *,
    service: EcommerceService,
    store: SnapshotStore,
    notifier: LarkWebhookClient | None,
    watchlists: Watchlists,
    now: datetime | None = None,
) -> WatchlistRunResult:
    if not watchlists.ecommerce.enabled:
        logger.info("ecommerce watchlist disabled")
        return WatchlistRunResult()

    timestamp = now or datetime.now(UTC)
    since = timestamp - ALERT_WINDOW
    captured = failed = changes = alert_failures = 0
    summaries: list[EcommerceSnapshot] = []
    failures: list[tuple[str, str]] = []

    for item in watchlists.ecommerce.items:
        asin = item.asin.strip()
        if ASIN_PATTERN.fullmatch(asin) is None:
            logger.error("invalid asin in watchlist; skipping", extra={"asin": asin})
            failed += 1
            failures.append((asin, "invalid asin"))
            continue
        try:
            response = await service.search(
                marketplace=item.marketplace,
                asin=asin,
                today=timestamp.date(),
            )
        except ApiError as exc:
            logger.warning(
                "watchlist capture failed",
                extra={"asin": asin, "error": exc.message},
            )
            failed += 1
            failures.append((asin, exc.message))
            if await _alert_no_data(
                store, notifier, item.marketplace, asin, exc.message, since=since, now=timestamp
            ):
                alert_failures += 1
            continue
        if not response.results:
            logger.warning("watchlist capture returned no snapshot", extra={"asin": asin})
            failed += 1
            failures.append((asin, "empty snapshot"))
            if await _alert_no_data(
                store,
                notifier,
                item.marketplace,
                asin,
                "empty snapshot",
                since=since,
                now=timestamp,
            ):
                alert_failures += 1
            continue

        snapshot = response.results[0]
        if response.degraded or snapshot.stale:
            # 上游不可用时 serve_cached 会回放过期快照并标 stale/degraded；
            # 这不是当日成功采集，按采集失败告警，且不写入历史污染基线。
            logger.warning("watchlist capture served stale cache", extra={"asin": asin})
            failed += 1
            failures.append((asin, "stale cache served after upstream failure"))
            if await _alert_no_data(
                store,
                notifier,
                item.marketplace,
                asin,
                "stale cache served after upstream failure",
                since=since,
                now=timestamp,
            ):
                alert_failures += 1
            continue

        # 先落库：后续通知状态或告警日志写失败都不影响历史完整性。
        try:
            store.save(snapshot)
        except sqlite3.Error:
            logger.warning("snapshot store failed; skipping asin", exc_info=True)
            failed += 1
            failures.append((asin, "snapshot store failed"))
            continue
        summaries.append(snapshot)
        captured += 1

        # 通知基线取「上次成功告知用户」的快照；旧数据无该记录时用上一快照初始化。
        # 与快照历史解耦：推送失败不阻塞落库，历史推进也不会吞掉未送达的变更。
        try:
            baseline = store.get_notified(item.marketplace, asin)
            if baseline is None:
                previous = store.previous(item.marketplace, asin, before=snapshot.fetched_at)
                if previous is not None:
                    baseline = previous
                    store.set_notified(previous, now=timestamp)
        except sqlite3.Error:
            logger.warning("notified state read failed; alert skipped", exc_info=True)
            alert_failures += 1
            continue

        if baseline is None:
            # 首日只建立基线，不告警。
            try:
                store.set_notified(snapshot, now=timestamp)
            except sqlite3.Error:
                logger.warning("notified state write failed", exc_info=True)
                alert_failures += 1
            continue

        change = detect_change(baseline, snapshot)
        if change is None:
            continue
        if notifier is None:
            logger.info("price change detected but webhook not configured", extra={"asin": asin})
            continue

        try:
            already_alerted = store.has_alert_since(item.marketplace, asin, "change", since=since)
        except sqlite3.Error:
            logger.warning("alert log read failed; alert skipped", exc_info=True)
            alert_failures += 1
            continue
        if already_alerted:
            continue

        try:
            await notifier.send(build_change_card(snapshot, change))
        except ApiError:
            logger.warning("change alert failed to send; will retry next run", exc_info=True)
            alert_failures += 1
            continue

        try:
            store.record_change_delivery(snapshot, now=timestamp)
        except sqlite3.Error:
            logger.warning("alert bookkeeping failed after delivery", exc_info=True)
            alert_failures += 1
        else:
            changes += 1

    if notifier is not None:
        try:
            await notifier.send(
                build_daily_summary_card(summaries, day=timestamp.date(), failures=failures)
            )
        except ApiError:
            logger.warning("daily summary failed to send", exc_info=True)
            alert_failures += 1

    try:
        purged = store.purge_before(timestamp - timedelta(days=RETENTION_DAYS))
    except sqlite3.Error:
        logger.warning("snapshot purge failed", exc_info=True)
        purged = 0
    return WatchlistRunResult(
        captured=captured,
        failed=failed,
        changes=changes,
        purged=purged,
        alert_failures=alert_failures,
    )


async def _alert_no_data(
    store: SnapshotStore,
    notifier: LarkWebhookClient | None,
    marketplace: str,
    asin: str,
    error: str,
    *,
    since: datetime,
    now: datetime,
) -> bool:
    """Send a no-data card; return True when delivery or bookkeeping failed."""
    if notifier is None:
        return False
    try:
        if store.has_alert_since(marketplace, asin, "no_data", since=since):
            return False
    except sqlite3.Error:
        logger.warning("alert log read failed", exc_info=True)
        return True
    try:
        await notifier.send(build_no_data_card(marketplace, asin, error))
    except ApiError:
        logger.warning("no-data alert failed to send", exc_info=True)
        return True
    try:
        store.record_alert(marketplace, asin, "no_data", now=now)
    except sqlite3.Error:
        logger.warning("alert log write failed", exc_info=True)
        return True
    return False


def _exit_code(result: WatchlistRunResult) -> int:
    """0 when every ASIN was captured and every alert was delivered."""
    return 0 if (result.failed == 0 and result.alert_failures == 0) else 1


def main() -> int:
    settings = get_settings()
    setup_logging(settings.log_level)
    try:
        watchlists = load_watchlists(settings.watchlist_path)
    except (FileNotFoundError, ValueError) as exc:
        logger.error("cannot load watchlist: %s", exc)
        return 2
    if not watchlists.ecommerce.enabled:
        logger.info("ecommerce watchlist disabled; nothing to do")
        return 0

    init_db(settings.sqlite_path)
    cache = CacheStore(settings.sqlite_path) if settings.cache_enabled else None
    store = SnapshotStore(settings.sqlite_path)

    async def _run() -> WatchlistRunResult:
        client = build_http_client(settings)
        try:
            service = build_ecommerce_service(
                client,
                settings,
                cache=cache,
                limiter=None,
                breaker=CircuitBreaker(),
                robots_cache=RobotsCache(),
            )
            webhook_url = settings.lark_webhook_url.get_secret_value()
            notifier = LarkWebhookClient(client, webhook_url=webhook_url) if webhook_url else None
            return await run_watchlist(
                service=service,
                store=store,
                notifier=notifier,
                watchlists=watchlists,
            )
        finally:
            await client.aclose()

    result = asyncio.run(_run())
    logger.info(
        "watchlist run finished",
        extra={
            "captured": result.captured,
            "failed": result.failed,
            "changes": result.changes,
            "purged": result.purged,
            "alert_failures": result.alert_failures,
        },
    )
    return _exit_code(result)


if __name__ == "__main__":
    raise SystemExit(main())
