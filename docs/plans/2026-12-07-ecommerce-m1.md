# 电商竞品监控 M1 实施计划

> **给实现方：** REQUIRED SUB-SKILL: Use executing-plans to implement this plan task-by-task.

**Goal:** 按 `docs/ecommerce-monitoring.md` 第 10 节 M1 交付 Amazon 公开页适配器 + `GET /v1/ecommerce/search` + 当日缓存 + 当日熔断。

**Architecture:** 沿用现有三层（route → service → adapter）与统一响应信封。适配器只管 Amazon 公开页抓取与多信号解析（JSON-LD → 内嵌结构化 → DOM 兜底）；服务层负责当日缓存（TTL 到 UTC 零点）、按 (marketplace, asin) 的当日熔断、上游限流；路由只做参数校验、鉴权与错误映射。

**Tech Stack:** FastAPI + httpx + pydantic v2（现有）；新增 `beautifulsoup4`（纯 Python html.parser 后端，1C1G 可承受）用于 DOM 兜底解析；robots.txt 用 `urllib.robotparser`（标准库）。

**约束（来自 docs/ecommerce-monitoring.md 与两级 AGENTS.md）：**
- 不登录、不触发验证码、不绕过 robots.txt；disallow 路径跳过并记录原因；
- 503/疑似验证码 → 当日熔断该 ASIN，不重试（本适配器对 5xx 不走 `get_with_retry`）；
- 价格缺失一律 `null` + `field_status: missing`，禁止猜 0；
- 全部 ASIN 走同一解析规则，禁止按 ASIN 写死选择器；
- 每条快照带 `source_url`、`fetched_at`、`source`；缓存命中标 `cached: true`，过期回退标 `stale: true`；
- 上游细节不漏进路由；测试一律不联网（`httpx.MockTransport`）。

---

## Task 1: 数据模型（`app/models/ecommerce.py`）

**Files:** Create `app/models/ecommerce.py`

**字段（设计文档 §3，逐字段一致）：**

```python
FieldStatus = Literal["ok", "partial", "missing"]

class EcommerceSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")
    marketplace: Literal["amazon_us"] = "amazon_us"
    asin: str
    title: str | None = None
    list_price: float | None = None          # 划线价，缺失 None
    page_price: float | None = None          # 页面可见价，缺失 None
    currency: str | None = None              # USD
    package_count: int = 1
    promo_type: Literal["coupon", "deal", "lightning", "prime_only", "none", "unknown"] = "none"
    promo_text: str | None = None
    estimated_final_price: float | None = None
    field_status: dict[str, FieldStatus]     # 逐字段健康度：title/list_price/page_price/promo
    captured_at: datetime                    # 页面采集时刻（上游数据产生时间）
    fetched_at: datetime                     # 本系统获取时间
    source: Literal["amazon_page"] = "amazon_page"
    source_url: str
    cached: bool = False
    stale: bool = False

class EcommerceSearchQuery(BaseModel):
    provider: Literal["amazon_page"] = "amazon_page"
    marketplace: Literal["amazon_us"] = "amazon_us"
    asin: str
    refresh: bool = False

class EcommerceSourceStatus(BaseModel):
    name: str
    status: Literal["ok", "failed"]
    error: str | None = None

class EcommerceSearchResponse(BaseModel):
    query: EcommerceSearchQuery
    results: list[EcommerceSnapshot]         # 0 或 1 条
    sources: list[EcommerceSourceStatus]
    degraded: bool = False
    partial: bool = False
    reason: str | None = None
    def mark_cached(self, *, cached, stale=False) -> ...  # 与 scholar 同构
```

**验收：** 模型可 round-trip（dump→validate）；`field_status` 缺省空 dict。

## Task 2: 错误码与当日 TTL（`app/errors.py`、`app/store/cache.py`）

**Files:** Modify `app/errors.py`、`app/store/cache.py`；Test `tests/test_cache_store.py`（追加）

1. `ErrorCode` 新增 `ROBOTS_BLOCKED = "robots_blocked"`（HTTP 503）。
2. `store/cache.py`：namespace `"ecommerce:amazon_page"` 的 TTL 动态计算到**下一个 UTC 零点**的秒数（当日缓存语义；至少 60s，防跨日边界归零）：

```python
def _seconds_to_next_utc_midnight(now: datetime) -> int:
    next_day = (now.astimezone(UTC) + timedelta(days=1)).date()
    next_midnight = datetime(next_day.year, next_day.month, next_day.day, tzinfo=UTC)
    return max(60, int((next_midnight - now).total_seconds()) + 1)
```

`ttl_seconds_for()` 对该 namespace 返回动态值，其余 namespace 不变。

**验收：** `ttl_seconds_for("ecommerce:amazon_page") > 0` 且非固定值（跨日变化）。

## Task 3: 解析器（`app/adapters/amazon_parse.py`，纯函数）

**Files:** Create `app/adapters/amazon_parse.py`；Test `tests/test_amazon_parse.py`（先写失败用例）

输入整页 HTML，输出 `ParsedPage`（title/list_price/page_price/currency/package_count/promo_type/promo_text + 每字段信号来源），解析链固定：

1. **JSON-LD**：所有 `<script type="application/ld+json">` 中 `@type == Product` 的 `name`、`offers.price/priceCurrency/lowPrice`（容错：offer 为 list）；
2. **内嵌/DOM 兜底**：`#productTitle`（title）、`span.a-price.a-text-price .a-offscreen`（划线价）、`span.a-price .a-offscreen`（可见价，取第一个非划线价）、coupon 文案、deal 徽章文案；用 BeautifulSoup(html.parser) 实现，选择器为**页面通用结构**，不按 ASIN 定制；
3. **多信号合并**：JSON-LD 与 DOM 对同字段给出不同值时取结构化（JSON-LD）并把该字段标 `partial`；只有单信号 → `ok`；无值 → `None` + `missing`；
4. **促销**：正则匹配页面可见文案——`Save (\d+)% with coupon`、`Apply \$([\d.]+) coupon`、`Lightning Deal`、`\d+%? off (deal|coupon)`；匹配到 → `coupon|deal|lightning` + 原文；明确无促销文案 → `none`；只看到无法归类的促销词 → `unknown`；
5. **estimated_final_price**：仅当 page_price 与可解析促销同时存在时计算（百分比按折减、绝对券按减法，结果不小于 0），否则 `None`；
6. **package_count**：`(\d+)[-\s]?[Pp]ack`、`Pack of (\d+)`，命中取值，否则 1（不做单价换算）。

**验收：** 用例覆盖：JSON-LD 正常、仅 DOM、双信号一致、双信号冲突（partial）、价格缺失（None+missing）、coupon 百分比、coupon 绝对额、package_count 3-pack、无任何信号 → 全 missing。解析函数为纯函数、不联网。

## Task 4: Amazon 页面适配器（`app/adapters/amazon_page.py`）

**Files:** Create `app/adapters/amazon_page.py`；Test `tests/test_amazon_adapter.py`（先写失败用例）

```python
class AmazonPageAdapter:
    def __init__(self, client, *, base_url="https://www.amazon.com", robots_fetcher=None): ...
    async def fetch(self, *, marketplace: str, asin: str) -> EcommerceSnapshot
```

- **robots.txt**：进程内缓存 24h（`{host: (RobotFileParser, fetched_at)}`）；`robots.txt` 路径对商品 URL `/dp/{asin}` 判定 `can_fetch`；disallow → `ApiError(503, ROBOTS_BLOCKED, ...)`，日志记录原因；robots.txt 本身抓取失败 → fail-open 并 `logger.warning`（文档只要求 disallow 跳过）；
- **抓取**：`GET {base_url}/dp/{asin}`，**单次请求不重试**（熔断场景不计入重试）；复用共享 client 的超时；请求头用普通浏览器 UA（无登录态、无代理）；
- **503 / 疑似验证码**（状态码 503，或响应体含 `api-services-support@amazon.com`/`captcha` 标记）→ `ApiError(503, UPSTREAM_UNAVAILABLE, "amazon captcha or 503", upstream_status=503)`，由服务层熔断；404 → `ApiError(404, NOT_FOUND, ...)`；其余非 200 → 502；
- **编码**：按响应头/HTML meta 处理，`response.text` 即可；
- **成功**：调 Task 3 解析器 → 组装 `EcommerceSnapshot`（`captured_at` = 页面数据产生时刻，即本次抓取时刻；`fetched_at` = now；`source_url` = 商品页 URL）。

**验收（app/AGENTS.md 适配器三条底线 + 补充）：** 正常响应、字段缺失、上游 503（断言不重试：handler 只收到 1 次请求）、验证码页面、robots disallow、robots 抓取失败 fail-open。

## Task 5: 服务层与熔断（`app/services/ecommerce.py`）

**Files:** Create `app/services/ecommerce.py`；Test `tests/test_ecommerce_service.py`（先写失败用例）

```python
class CircuitBreaker:  # 当日熔断，次日自动恢复
    def trip(self, marketplace, asin, *, today) -> None
    def is_tripped(self, marketplace, asin, *, today) -> bool

class EcommerceService:
    async def search(self, *, marketplace, asin, refresh=False) -> EcommerceSearchResponse
```

- namespace `ecommerce:amazon_page`；缓存 key = `make_cache_key(namespace, marketplace=..., asin=...)`；
- **读缓存**：`refresh=False` 且当日缓存新鲜 → 直接返回 `cached: true`；
- **fetch**：先 `limiter.acquire("amazon_page")`；`refresh=True` 时跳过新鲜缓存直接回源（仍受限流约束）；上游 503/验证码 → `breaker.trip(...)`；
- **熔断后行为**：`is_tripped` 为真时——若缓存存在（含已过期）→ 返回旧快照 `cached: true, stale: true, degraded: true`，sources 标 failed；若无缓存 → `ApiError(503, UPSTREAM_UNAVAILABLE, "...circuit open...")`；
- 正常回源失败且已有过期缓存 → 复用 `serve_cached` 的 stale 语义；
- `build_ecommerce_service(client, settings, *, cache, limiter)` 与 scholar 同构。

**验收用例：** 首查 200（cached=false）；二查命中缓存（cached=true，handler 只收到 1 次上游请求）；refresh=true 强制回源；503 → 无缓存时 503 + 熔断（后续请求不回源直接 503）；503 → 有旧缓存时返回 stale+degraded；次日（注入不同 today）恢复回源。

## Task 6: 路由与装配（`app/api/routes/ecommerce.py`、`app/api/deps.py`、`app/api/router.py`、`app/config.py`）

**Files:** Modify 如上；Test `tests/test_ecommerce_api.py`（先写失败用例）

- 路由：`GET /v1/ecommerce/search`，依赖 `require_token + enforce_rate_limit`；参数 `provider`（默认/仅 `amazon_page`，其余 400）、`marketplace`（默认 `amazon_us`，仅此一个，其余 400）、`asin`（必填，正则 `^[A-Z0-9]{10}$`，非法 422 invalid_request）、`refresh`（bool，默认 false）；路由不 import 适配器；
- `deps.py` 加 `get_ecommerce_service`（同 scholar 形态）；
- `config.py` 加 `amazon_base_url: str = "https://www.amazon.com"`（测试注入用）。

**验收用例（对照 tests/test_scholar_api.py 风格）：** 无令牌 401；令牌未配置 503；缺 asin 422；asin 小写/9 位 422；成功 200 且第 3 节字段齐全、缺失字段为 null + `field_status` 对应 missing；provider/marketplace 非法 400；上游 503 映射 503 degraded；限流 429 不需重复测（全局依赖已覆盖）。

## Task 7: 依赖与文档同步

**Files:** Modify `pyproject.toml`（dependencies 加 `beautifulsoup4>=4.12`）、`README.md`（端点表加一行 `/v1/ecommerce/search` 用法示例）、`docs/architecture.md` 第 3 节表不加改动（端点已在规划表中）——若 README 有“阶段 2 端点尚未实现”的表述需同步。

**验收：** `pip install -e .` 成功；README 无悬空表述。

## Task 8: 交付前验证（AGENTS.md §7，缺一不可）

1. `python -m pytest`（全绿）
2. `ruff check .` 与 `ruff format --check .`
3. `python -m pytest --cov=app --cov-report=xml:coverage.xml` + `python .agents/scripts/coverage_gate.py --coverage coverage.xml`（改动行覆盖 ≥ 80%）
4. `git status` 只含预期文件
5. 单分支 `feat-ecommerce-search`，单 commit：`feat(ecommerce): add amazon page adapter and /v1/ecommerce/search with daily cache and breaker`

---

## 风险与既定取舍

- robots 判定 fail-open（robots.txt 抓取失败时放行并告警）——文档只要求 disallow 跳过；
- “当日”以 **UTC 零点**为界，README 注明；
- 多信号冲突取 JSON-LD 并标 `partial`，不猜值；
- `estimated_final_price` 只在促销可解析时给出，字段名自带估算语义，不做 Prime/登录券推断。
