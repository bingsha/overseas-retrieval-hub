# 电商竞品监控 M2 实施计划

> **给实现方：** REQUIRED SUB-SKILL: Use executing-plans to implement this plan task-by-task.

**Goal:** 按 `docs/ecommerce-monitoring.md` 第 10 节 M2 交付 watchlist 每日采集、快照留存 90 天、变更检测、飞书提醒与每日汇总。

**Architecture:** 采集复用 M1 的 `EcommerceService`（与 API 共享当日缓存，从而复用「单 ASIN 每日最多 1 次上游直采」约束）。新增 SQLite 快照表与告警日志表（schema v2）；变更检测为纯函数；飞书 webhook 走适配器；调度用可执行模块 `python -m app.jobs.ecommerce_watchlist` 交给 cron/systemd timer，不进入请求路径，也不在服务进程内常驻循环。

**Tech Stack:** 现有 FastAPI/httpx/pydantic；新增 PyYAML（读取 watchlist）。

**约束：**
- webhook 地址只进 `.env`（`LARK_WEBHOOK_URL`），不得写入配置样例或日志；
- 首日（该 ASIN 无上一快照）只建基线、不告警；
- 每 ASIN 每 24 小时最多 1 条同类告警（`change` / `no_data` 分别去重）；
- 采集失败必须发「无数据」告警，不静默；
- 快照保留 90 天，超期清理；
- 每条快照落库都带 `source_url`、`fetched_at`、`source`。

---

## Task 1: Schema v2 与快照/告警存储（`app/store/schema.py`、`app/store/ecommerce_snapshots.py`）

**Files:** Modify `app/store/schema.py`；Create `app/store/ecommerce_snapshots.py`；Test `tests/test_ecommerce_snapshots.py`

- `SCHEMA_VERSION = 2`，新增两张表（均 `IF NOT EXISTS`，v1 库原地升级）：
  - `ecommerce_snapshots`：全部第 3 节字段 + `field_status` 存 JSON 文本；索引 `(marketplace, asin, fetched_at DESC)` 与 `fetched_at`；
  - `ecommerce_alert_log`：`(marketplace, asin, alert_kind, sent_at)`，索引 `(marketplace, asin, alert_kind, sent_at DESC)`。
- `SnapshotStore`：`save`、`previous(marketplace, asin, *, before)`、`latest_per_asin(since)`、`purge_before(cutoff)`、`record_alert`、`has_alert_since(...)`。
- 写操作显式事务；所有 SQL 参数化。

**验收：** v1 库升级后旧行保留、新表可用；`previous` 只返回严格更早的快照；`purge_before` 只删超期行；告警去重按 kind 隔离。

## Task 2: watchlist 配置（`app/services/watchlist.py`）

**Files:** Create `app/services/watchlist.py`；Test `tests/test_watchlist_config.py`

- pydantic 模型：`WatchlistItem(marketplace, asin, priority)`、`EcommerceWatchlist(enabled, update_interval_seconds, items)`、`Watchlists(ecommerce)`。
- `load_watchlists(path)`：文件不存在 → 抛 `FileNotFoundError`；YAML 非法或结构不符 → `ValueError` 带字段路径。
- 不校验 ASIN 正则（样例文件含占位符），非法 ASIN 由任务运行时告警并跳过。
- `Settings` 增加 `watchlist_path`（默认 `config/watchlists.yaml`）。

**验收：** 样例文件可加载；缺 `ecommerce` 键或类型错误时报错信息可定位；`enabled: false` 可解析。

## Task 3: 变更检测（`app/services/ecommerce_changes.py`）

**Files:** Create `app/services/ecommerce_changes.py`；Test `tests/test_ecommerce_changes.py`

- `detect_change(previous, current) -> PriceChange | None`，比较 `page_price`（四舍五入到分）、`promo_type`、`promo_text`。
- 无上一快照 → 调用方视为基线；本函数只负责比较。
- 返回变化字段名元组，便于卡片展示。

**验收：** 价格相同不同表示（29.99 vs 29.990）不算变化；促销文案变化算变化；三项全同返回 None。

## Task 4: 飞书 webhook 适配器（`app/adapters/lark_webhook.py`）

**Files:** Create `app/adapters/lark_webhook.py`；Test `tests/test_lark_webhook.py`

- `LarkWebhookClient(client, webhook_url)`；`send(card)` 发 `{"msg_type": "interactive", "card": ...}`。
- HTTP 非 200、或响应 JSON 的 `code`/`errcode` 非 0 → `ApiError(502, UPSTREAM_UNAVAILABLE, ...)`；日志脱敏（不打印 webhook URL 全量）。
- `Settings` 增加 `lark_webhook_url: SecretStr`（空值 = 不推送，任务只记日志）。

**验收：** 成功路径发一次 POST 且 body 含卡片；errcode 非 0 报错；HTTP 500 报错；URL 不出现在日志断言中。

## Task 5: 卡片构造（`app/services/ecommerce_notify.py`）

**Files:** Create `app/services/ecommerce_notify.py`；Test `tests/test_ecommerce_notify.py`

- `build_change_card(snapshot, change)`：标题为 ASIN，正文列出价格/促销的旧值 → 新值，附 `source_url`。
- `build_no_data_card(marketplace, asin, error)`：明示「无数据」与错误原因。
- `build_daily_summary_card(snapshots, *, day)`：每商品一行 `lark_md`，列商品、原价、促销、折后价、链接；空列表给「今日无数据」。
- 全部为纯函数，不联网。

**验收：** 三种卡片 header/元素结构可被断言；金额 `None` 显示 `-`；链接使用 `source_url`。

## Task 6: 任务入口（`app/jobs/ecommerce_watchlist.py`）

**Files:** Create `app/jobs/__init__.py`、`app/jobs/ecommerce_watchlist.py`；Test `tests/test_ecommerce_watchlist_job.py`

流程（一次运行 = 一天）：

1. 读 settings 与 watchlist；`enabled: false` → 日志后退出 0。
2. 对每个 item：调用 `EcommerceService.search`（与 API 共享当日缓存）；成功则 `SnapshotStore.save`，与 `previous` 比较；有变化且 24h 内无 `change` 告警 → 发变更卡片并 `record_alert`；无变化不告警。
3. 采集失败（`ApiError`）：24h 内无 `no_data` 告警 → 发无数据卡片并 `record_alert`；计入失败数。
4. 汇总：成功快照发一张每日汇总卡片。
5. 清理：`purge_before(now - 90d)`。
6. 有失败项时退出码 1（告警已发，退出码供 cron 监控）。

**验收：** 首日只建基线不发变更卡；次日价格变化发 1 条；同日重跑不重发（去重）；上游 503 发无数据卡且不影响其他 ASIN；90 天前快照被清理；webhook 未配置时任务仍完成。

## Task 7: 文档与配置样例

**Files:** Modify `.env.example`（`LARK_WEBHOOK_URL`、`WATCHLIST_PATH`）、`pyproject.toml`（`pyyaml>=6.0`）、`README.md`（M2 运行方式与 cron 示例）

**验收：** 样例键名与代码读取一致；README 给出 `python -m app.jobs.ecommerce_watchlist` 与 cron 示例。

## Task 8: 交付前验证

1. `python -m pytest` 全绿
2. `ruff check .` / `ruff format --check .`
3. `python -m pytest --cov=app --cov-report=xml:coverage.xml` + `python .agents/scripts/coverage_gate.py --coverage coverage.xml`
4. `git status` 只含预期文件
5. 单 commit：`feat(ecommerce): add daily watchlist job with snapshot history and lark alerts`
