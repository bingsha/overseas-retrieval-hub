"""watchlist 每日任务测试：基线不告警、变更告警、失败告警、去重与清理。"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import httpx
import pytest

from app.adapters.amazon_page import RobotsCache
from app.adapters.lark_webhook import LarkWebhookClient
from app.config import get_settings
from app.errors import ApiError, ErrorCode
from app.jobs.ecommerce_watchlist import (
    WatchlistRunResult,
    _exit_code,
    main,
    run_watchlist,
)
from app.models.ecommerce import (
    EcommerceSearchQuery,
    EcommerceSearchResponse,
    EcommerceSnapshot,
    EcommerceSourceStatus,
)
from app.services.ecommerce import EcommerceService, build_ecommerce_service
from app.services.watchlist import EcommerceWatchlist, WatchlistItem, Watchlists
from app.store.ecommerce_snapshots import SnapshotStore
from app.store.schema import init_db

if TYPE_CHECKING:
    from pathlib import Path

ASIN = "B0EXAMPLE1"
# 与适配器使用的真实时钟对齐，避免固定日期在系统时钟变化后变成未来时间。
NOW = datetime.now(UTC).replace(microsecond=0)
ROBOTS_OK = "User-agent: *\nDisallow: /gp/cart/\n"
PRODUCT_HTML = (
    '<input type="hidden" id="ASIN" name="ASIN" value="{asin}">'
    '<script type="application/ld+json">'
    '{"@context":"https://schema.org","@type":"Product","name":"Example Widget",'
    '"offers":{"@type":"Offer","price":"29.99","priceCurrency":"USD"}}'
    "</script>"
    '<span id="productTitle">Example Widget</span>'
    '<span class="a-price"><span class="a-offscreen">$29.99</span></span>'
)


class AmazonStub:
    """按 ASIN 返回固定 HTML 或错误状态。"""

    def __init__(self, *, price_map: dict[str, float] | None = None) -> None:
        self._price_map = price_map if price_map is not None else {ASIN: 29.99}
        self.product_calls = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=ROBOTS_OK)
        asin = request.url.path.rsplit("/", 1)[-1]
        self.product_calls += 1
        price = self._price_map.get(asin)
        if price is None:
            return httpx.Response(503, text="busy")
        html = PRODUCT_HTML.replace("{asin}", asin).replace("29.99", f"{price:.2f}")
        return httpx.Response(200, text=html)


class WebhookRecorder:
    def __init__(self) -> None:
        self.cards: list[dict] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        import json

        self.cards.append(json.loads(request.read().decode()))
        return httpx.Response(200, json={"code": 0})

    def titles(self) -> list[str]:
        return [card["card"]["header"]["title"]["content"] for card in self.cards]


def build_stack(
    tmp_path: Path,
    amazon: AmazonStub,
    webhook: WebhookRecorder | None,
    *,
    asins: list[str] | None = None,
) -> tuple[EcommerceService, SnapshotStore, LarkWebhookClient | None, Watchlists]:
    db_path = tmp_path / "retrieval.db"
    init_db(db_path)
    store = SnapshotStore(db_path)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/open-apis/"):
            assert webhook is not None
            return webhook.handler(request)
        return amazon.handler(request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    service = build_ecommerce_service(
        client,
        _SettingsStub(),
        cache=None,
        limiter=None,
        robots_cache=RobotsCache(),
    )
    notifier = (
        LarkWebhookClient(client, webhook_url="https://open.feishu.cn/open-apis/bot/v2/hook/x")
        if webhook is not None
        else None
    )
    watchlists = Watchlists(
        ecommerce=EcommerceWatchlist(
            enabled=True,
            items=[WatchlistItem(asin=asin) for asin in (asins or [ASIN])],
        )
    )
    return service, store, notifier, watchlists


class _SettingsStub:
    amazon_base_url = "https://www.amazon.com"
    fetch_max_bytes = 2_000_000
    http_timeout_seconds = 20.0


def existing_snapshot(*, page_price: float, fetched_at: datetime) -> EcommerceSnapshot:
    return EcommerceSnapshot(
        asin=ASIN,
        title="Example Widget",
        page_price=page_price,
        currency="USD",
        field_status={"page_price": "ok"},
        captured_at=fetched_at,
        fetched_at=fetched_at,
        source_url=f"https://www.amazon.com/dp/{ASIN}",
    )


async def test_first_run_records_baseline_without_change_alert(tmp_path: Path) -> None:
    webhook = WebhookRecorder()
    service, store, notifier, watchlists = build_stack(tmp_path, AmazonStub(), webhook)

    result = await run_watchlist(
        service=service, store=store, notifier=notifier, watchlists=watchlists, now=NOW
    )

    assert result.captured == 1
    assert result.changes == 0
    assert result.failed == 0
    assert "价格变更" not in "".join(webhook.titles())
    # 汇总卡片仍然发出。
    assert any("每日价格汇总" in title for title in webhook.titles())
    # 基线已落库（快照 fetched_at 取真实采集时刻，故按时间窗查询）。
    assert store.latest_per_asin(since=NOW - timedelta(days=1))


async def test_price_change_sends_one_alert_and_dedups_on_rerun(tmp_path: Path) -> None:
    webhook = WebhookRecorder()
    amazon = AmazonStub(price_map={ASIN: 24.99})
    service, store, notifier, watchlists = build_stack(tmp_path, amazon, webhook)
    store.save(existing_snapshot(page_price=29.99, fetched_at=NOW - timedelta(days=1)))

    first = await run_watchlist(
        service=service, store=store, notifier=notifier, watchlists=watchlists, now=NOW
    )
    second = await run_watchlist(
        service=service,
        store=store,
        notifier=notifier,
        watchlists=watchlists,
        now=NOW + timedelta(minutes=5),
    )

    assert first.changes == 1
    assert second.changes == 0
    alert_titles = [title for title in webhook.titles() if "价格变更" in title]
    assert len(alert_titles) == 1


async def test_upstream_failure_sends_no_data_alert_and_other_items_continue(
    tmp_path: Path,
) -> None:
    webhook = WebhookRecorder()
    amazon = AmazonStub(price_map={"B0GOOD0001": 19.99})
    service, store, notifier, watchlists = build_stack(
        tmp_path, amazon, webhook, asins=["B0MISSING1", "B0GOOD0001"]
    )

    result = await run_watchlist(
        service=service, store=store, notifier=notifier, watchlists=watchlists, now=NOW
    )

    assert result.failed == 1
    assert result.captured == 1
    titles = webhook.titles()
    assert any("采集失败" in title for title in titles)
    assert any("每日价格汇总" in title for title in titles)
    summary = next(
        card
        for card in webhook.cards
        if "每日价格汇总" in card["card"]["header"]["title"]["content"]
    )
    # 卡片结构会随排版演进，断言用整卡 JSON，避免绑死某个元素下标。
    summary_text = json.dumps(summary, ensure_ascii=False)
    # 失败项在汇总中占位，避免被误读为已移出 watchlist。
    assert "B0MISSING1" in summary_text
    assert "无数据" in summary_text


async def test_no_data_alert_is_deduped_within_24_hours(tmp_path: Path) -> None:
    webhook = WebhookRecorder()
    amazon = AmazonStub(price_map={})
    service, store, notifier, watchlists = build_stack(tmp_path, amazon, webhook)

    await run_watchlist(
        service=service, store=store, notifier=notifier, watchlists=watchlists, now=NOW
    )
    await run_watchlist(
        service=service,
        store=store,
        notifier=notifier,
        watchlists=watchlists,
        now=NOW + timedelta(hours=1),
    )

    failures = [title for title in webhook.titles() if "采集失败" in title]
    assert len(failures) == 1


async def test_purges_snapshots_older_than_90_days(tmp_path: Path) -> None:
    webhook = WebhookRecorder()
    service, store, notifier, watchlists = build_stack(tmp_path, AmazonStub(), webhook)
    store.save(existing_snapshot(page_price=9.99, fetched_at=NOW - timedelta(days=91)))

    result = await run_watchlist(
        service=service, store=store, notifier=notifier, watchlists=watchlists, now=NOW
    )

    assert result.purged == 1
    assert store.latest_per_asin(since=NOW - timedelta(days=365))[0].page_price == 29.99


async def test_runs_without_webhook_configured(tmp_path: Path) -> None:
    service, store, notifier, watchlists = build_stack(tmp_path, AmazonStub(), webhook=None)

    result = await run_watchlist(
        service=service, store=store, notifier=notifier, watchlists=watchlists, now=NOW
    )

    assert notifier is None
    assert result.captured == 1
    assert result.failed == 0


async def test_invalid_asin_is_skipped_and_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    webhook = WebhookRecorder()
    service, store, notifier, watchlists = build_stack(
        tmp_path, AmazonStub(), webhook, asins=["REPLACE_WITH_ASIN", ASIN]
    )
    caplog.set_level("ERROR")

    result = await run_watchlist(
        service=service, store=store, notifier=notifier, watchlists=watchlists, now=NOW
    )

    assert result.captured == 1
    assert result.failed == 1
    assert "invalid asin" in caplog.text


async def test_disabled_watchlist_does_nothing(tmp_path: Path) -> None:
    webhook = WebhookRecorder()
    service, store, notifier, watchlists = build_stack(tmp_path, AmazonStub(), webhook)
    watchlists.ecommerce.enabled = False

    result = await run_watchlist(
        service=service, store=store, notifier=notifier, watchlists=watchlists, now=NOW
    )

    assert result.captured == 0
    assert webhook.cards == []


def test_main_returns_2_when_watchlist_file_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WATCHLIST_PATH", str(tmp_path / "absent.yaml"))
    monkeypatch.setenv("RETRIEVAL_API_TOKEN", "test-token")
    get_settings.cache_clear()
    try:
        assert main() == 2
    finally:
        get_settings.cache_clear()


def test_main_returns_0_when_disabled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "watchlists.yaml"
    path.write_text("ecommerce:\n  enabled: false\n  items: []\n", encoding="utf-8")
    monkeypatch.setenv("WATCHLIST_PATH", str(path))
    monkeypatch.setenv("RETRIEVAL_API_TOKEN", "test-token")
    get_settings.cache_clear()
    try:
        assert main() == 0
    finally:
        get_settings.cache_clear()


class _StubService:
    """返回固定响应，用于覆盖 EcommerceService 无法自然产生的分支。"""

    def __init__(self, response: EcommerceSearchResponse) -> None:
        self._response = response

    async def search(self, **_kwargs: object) -> EcommerceSearchResponse:
        return self._response


class _TitleFailingNotifier:
    """只在卡片标题命中给定片段时失败，便于隔离告警类型。"""

    def __init__(self, fragment: str) -> None:
        self._fragment = fragment

    async def send(self, card: dict) -> None:
        if self._fragment in card["header"]["title"]["content"]:
            raise ApiError(502, ErrorCode.UPSTREAM_UNAVAILABLE, "webhook down")


def _watchlists(asin: str = ASIN) -> Watchlists:
    return Watchlists(ecommerce=EcommerceWatchlist(enabled=True, items=[WatchlistItem(asin=asin)]))


@pytest.mark.parametrize(("degraded", "stale"), [(True, False), (False, True)])
async def test_stale_or_degraded_response_is_treated_as_capture_failure(
    tmp_path: Path, degraded: bool, stale: bool
) -> None:
    """serve_cached 回放的过期快照（stale 或 degraded）不能当作当日成功采集。"""
    db_path = tmp_path / "retrieval.db"
    init_db(db_path)
    store = SnapshotStore(db_path)

    stale_snapshot = existing_snapshot(
        page_price=29.99, fetched_at=NOW - timedelta(days=1)
    ).model_copy(update={"cached": True, "stale": stale})
    response = EcommerceSearchResponse(
        query=EcommerceSearchQuery(asin=ASIN),
        results=[stale_snapshot],
        sources=[
            EcommerceSourceStatus(name="amazon_page", status="failed", error="upstream unavailable")
        ],
        degraded=degraded,
    )

    class _Handler:
        def __init__(self) -> None:
            self.cards: list[dict] = []

        def handler(self, request: httpx.Request) -> httpx.Response:
            import json

            self.cards.append(json.loads(request.read().decode()))
            return httpx.Response(200, json={"code": 0})

    handler = _Handler()
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler.handler))
    notifier = LarkWebhookClient(
        client, webhook_url="https://open.feishu.cn/open-apis/bot/v2/hook/x"
    )

    result = await run_watchlist(
        service=_StubService(response),
        store=store,
        notifier=notifier,
        watchlists=_watchlists(),
        now=NOW,
    )

    assert result.captured == 0
    assert result.failed == 1
    assert store.latest_per_asin(since=NOW - timedelta(days=365)) == []
    titles = [card["card"]["header"]["title"]["content"] for card in handler.cards]
    assert any("采集失败" in title for title in titles)


async def test_empty_result_is_treated_as_capture_failure(tmp_path: Path) -> None:
    webhook = WebhookRecorder()
    _, store, notifier, watchlists = build_stack(tmp_path, AmazonStub(), webhook)
    empty = EcommerceSearchResponse(
        query=EcommerceSearchQuery(asin=ASIN),
        results=[],
        sources=[EcommerceSourceStatus(name="amazon_page", status="ok")],
    )

    result = await run_watchlist(
        service=_StubService(empty),
        store=store,
        notifier=notifier,
        watchlists=watchlists,
        now=NOW,
    )

    assert result.failed == 1
    assert any("采集失败" in title for title in webhook.titles())


async def test_change_alert_failure_keeps_history_and_retries(tmp_path: Path) -> None:
    """告警失败：历史照常落库，通知基线不推进，下次运行重试同一变更。"""
    webhook = WebhookRecorder()
    amazon = AmazonStub(price_map={ASIN: 24.99})
    service, store, notifier, watchlists = build_stack(tmp_path, amazon, webhook)
    store.save(existing_snapshot(page_price=29.99, fetched_at=NOW - timedelta(days=1)))

    failed_run = await run_watchlist(
        service=service,
        store=store,
        notifier=_TitleFailingNotifier("价格变更"),
        watchlists=watchlists,
        now=NOW,
    )

    assert failed_run.changes == 0
    assert failed_run.alert_failures == 1
    # 历史照常落库（数据完整），通知基线仍停在上次成功告知的价格。
    latest = store.latest_per_asin(since=NOW - timedelta(days=365))
    assert [item.page_price for item in latest] == [24.99]
    notified = store.get_notified("amazon_us", ASIN)
    assert notified is not None
    assert notified.page_price == 29.99

    retry = await run_watchlist(
        service=service,
        store=store,
        notifier=notifier,
        watchlists=watchlists,
        now=NOW + timedelta(minutes=1),
    )

    assert retry.changes == 1


async def test_change_without_webhook_is_logged_and_persisted(tmp_path: Path) -> None:
    amazon = AmazonStub(price_map={ASIN: 24.99})
    service, store, _, watchlists = build_stack(tmp_path, amazon, webhook=None)
    store.save(existing_snapshot(page_price=29.99, fetched_at=NOW - timedelta(days=1)))

    result = await run_watchlist(
        service=service,
        store=store,
        notifier=None,
        watchlists=watchlists,
        now=NOW,
    )

    assert result.captured == 1
    assert result.changes == 0
    assert result.alert_failures == 0
    latest = store.latest_per_asin(since=NOW - timedelta(days=365))
    assert [item.page_price for item in latest] == [24.99]


async def test_no_data_alert_failure_counts_alert_failure(tmp_path: Path) -> None:
    webhook = WebhookRecorder()
    service, store, _, watchlists = build_stack(tmp_path, AmazonStub(price_map={}), webhook)

    result = await run_watchlist(
        service=service,
        store=store,
        notifier=_TitleFailingNotifier("采集失败"),
        watchlists=watchlists,
        now=NOW,
    )

    assert result.failed == 1
    assert result.alert_failures == 1


def test_exit_code_reflects_failures() -> None:
    assert _exit_code(WatchlistRunResult()) == 0
    assert _exit_code(WatchlistRunResult(failed=1)) == 1
    assert _exit_code(WatchlistRunResult(alert_failures=1)) == 1


def test_main_returns_0_when_configured_without_items(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "watchlists.yaml"
    path.write_text("ecommerce:\n  enabled: true\n  items: []\n", encoding="utf-8")
    monkeypatch.setenv("WATCHLIST_PATH", str(path))
    monkeypatch.setenv("RETRIEVAL_API_TOKEN", "test-token")
    monkeypatch.setenv("SQLITE_PATH", str(tmp_path / "retrieval.db"))
    monkeypatch.setenv("LARK_WEBHOOK_URL", "")
    get_settings.cache_clear()
    try:
        assert main() == 0
    finally:
        get_settings.cache_clear()


async def test_successful_alert_dedups_same_day_second_change(tmp_path: Path) -> None:
    """24h 窗口内再次变价：不发第二条变更卡，但快照照常落库。"""
    webhook = WebhookRecorder()
    amazon = AmazonStub(price_map={ASIN: 19.99})
    service, store, notifier, watchlists = build_stack(tmp_path, amazon, webhook)
    store.set_notified(existing_snapshot(page_price=29.99, fetched_at=NOW - timedelta(days=1)))
    store.record_alert("amazon_us", ASIN, "change", now=NOW - timedelta(hours=1))

    result = await run_watchlist(
        service=service,
        store=store,
        notifier=notifier,
        watchlists=watchlists,
        now=NOW,
    )

    assert result.changes == 0
    assert not any("价格变更" in title for title in webhook.titles())
    assert store.latest_per_asin(since=NOW - timedelta(days=365))[0].page_price == 19.99


async def test_summary_send_failure_counts_alert_failure(tmp_path: Path) -> None:
    webhook = WebhookRecorder()
    service, store, _, watchlists = build_stack(tmp_path, AmazonStub(), webhook)

    result = await run_watchlist(
        service=service,
        store=store,
        notifier=_TitleFailingNotifier("每日价格汇总"),
        watchlists=watchlists,
        now=NOW,
    )

    assert result.captured == 1
    assert result.alert_failures == 1


async def test_store_error_isolation_keeps_other_asins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bad_asin = "B0BAD00001"
    webhook = WebhookRecorder()
    service, store, notifier, watchlists = build_stack(
        tmp_path,
        AmazonStub(price_map={bad_asin: 9.99, ASIN: 29.99}),
        webhook,
        asins=[bad_asin, ASIN],
    )
    real_save = store.save

    def flaky_save(snapshot: EcommerceSnapshot) -> None:
        if snapshot.asin == bad_asin:
            raise sqlite3.OperationalError("database is locked")
        real_save(snapshot)

    monkeypatch.setattr(store, "save", flaky_save)

    result = await run_watchlist(
        service=service,
        store=store,
        notifier=notifier,
        watchlists=watchlists,
        now=NOW,
    )

    assert result.failed == 1
    assert result.captured == 1
    remaining = store.latest_per_asin(since=NOW - timedelta(days=365))
    assert [item.asin for item in remaining] == [ASIN]
