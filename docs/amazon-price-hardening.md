# 亚马逊取价加固设计（M4）

本文件是电商模块第四阶段（M4）的设计，输入是外部同类应用在真实使用中沉淀的《亚马逊取价方案说明》（2026-12-10）以及本轮评估确认结论。它只描述将要实现的目标，不代表当前已可用；实现状态以 [README.md](../README.md) 与 [roadmap.md](roadmap.md) 为准。

评估结论：**7 项建议中 5 项接纳（其中 3 项改写后接纳）、1 项挂起待样本、1 项拒绝**；另有 6 项建议未提及但会直接影响正确性的问题一并纳入设计（见第 2.2 节）。

## 1. 背景与范围

现状（代码事实）：

- 解析入口是纯函数 `parse_product_page`（[amazon_parse.py](../app/adapters/amazon_parse.py)），价格信号只有两路：JSON-LD `offers` 与第一个非划线 `.a-price > .a-offscreen`；
- 适配器只请求 `/dp/{asin}`（[amazon_page.py](../app/adapters/amazon_page.py)），仅对 429/超时/传输错误重试，503 与验证码关键词立即上抛；
- 服务层按 `(marketplace, asin)` 当日熔断（[ecommerce.py](../app/services/ecommerce.py)），缓存 namespace `ecommerce:amazon_page` 为当日 TTL（[cache.py](../app/store/cache.py)）；
- `field_status` 值域固定为 `ok | partial | missing`（[ecommerce.py 模型](../app/models/ecommerce.py)），并以 JSON 落库、回读时重新校验（[ecommerce_snapshots.py](../app/store/ecommerce_snapshots.py)）。

本轮要解决的问题：价格覆盖率不足、错价风险（父体页/非 USD 页面）、不可售与抓取失败无法区分、降级页被当作有效快照缓存一整天、出口地区无法自检。

## 2. 评估结论

### 2.1 逐条结论

| # | 建议 | 结论 | 依据与改写 |
|---|---|---|---|
| 1 | `page_price` 补 apex 两个来源 | **挂起（M4-b）** | 现有链路已声明"JSON-LD → 内嵌结构化 → DOM 兜底"，补内嵌源属补齐链路；但字段名与结构依赖真实页面契约，无样本等于对未验证契约写码 |
| 2 | 页面 ASIN 一致性校验 | **接纳** | `parse_product_page` 收 `asin` 却从不校验页面自身 ASIN，父体页/重定向页价格会记到子体头上 |
| 3 | `field_status` 增加 `availability` | **改写后接纳** | 原建议塞进 `field_status` 会破 `FieldHealth` 值域、影响历史行回读与 6 个测试文件，且属 S2 语义变更；改为顶层字段（见 4.3） |
| 4 | listing 级变体矩阵接口 | **接纳（只出矩阵不取价）** | hub 目前无 listing 能力；矩阵可秒出，但 484 个变体的价格受 60 次/分钟上游限流，仍需增量补 |
| 5 | Deal 改结构化徽章 | **挂起（M4-b）** | 现为整页文案正则，误标成立；但判据依赖真实徽章结构，且属 `promo_type` 语义变更（S2）+ 会引发 watchlist 一次性告警波动 |
| 6 | 拦截时先换会话重试一次 | **拒绝** | 与 [ecommerce-monitoring.md](ecommerce-monitoring.md) 第 2.1 节"不重试、不换 UA、不换入口"及第 7 节红线冲突；改为只补页面有效性判定（见 4.1） |
| 7 | `/v1/egress` 出口自检 | **接纳** | 仓库无任何出口/地区自检；生产目标机为 OCI 海外区域，是否满足"美国出口才能取价"未验证 |

### 2.2 建议未提及但必须一起处理的问题

1. **适配器无字节上限**：直接读全量 `response.text`，小型 VPS + `MemoryMax` 下是内存峰值风险；listing 页会放大该风险。
2. **降级页会被缓存一整天**：200 的降级页当前会被解析成全 `missing` 快照并按当日 TTL 落库，之后整天返回 `cached: true` 的空壳。
3. **最坏耗时约 60s**：3 次尝试 × `HTTP_TIMEOUT_SECONDS`（默认 20s）+ 退避，远超调用方 15–23s 的断开预算。
4. **DB 无迁移机制**：`init_db` 只有 `CREATE TABLE IF NOT EXISTS` + 写 `user_version`，docstring 承诺的迁移步骤并不存在；加列前必须先补迁移框架。
5. **币种兜底有洞**：`_MONEY_RE` 允许无符号数字，`_currency_from_symbol` 只认 `$ £ €`，`CNY 66.59` 这类页面可能以"价格有数、币种缺失"入表。
6. **文档与代码冲突**：[ecommerce-monitoring.md](ecommerce-monitoring.md) 第 2.1 节写"单 ASIN 每日最多 1 次上游直采"，但 `refresh=true` 可绕过当日缓存。已确认口径并修订文档（见第 10 节结论 2）。

## 3. 实现前置条件

- **前置依赖已就绪**：`feat-web-retrieval` 已通过 PR #9 合入 `main`（squash 为 fadba53），`ErrorCode.ACCESS_BLOCKED` 与 `FETCH_MAX_BYTES` 在 `main` 上可用。本分支需 rebase 到最新 `main` 后再实现。
- 本设计的所有链接均指向 `main` 上已存在的文件；`feat-web-retrieval` 独有的实现（网页抓取与正文提取、URL 守卫、基线报告）只在正文中提及，不作链接，避免悬空引用。
- 实施遵循 [AGENTS.md](../AGENTS.md) 第 4.1 节流程：先写失败用例，再分三层实现，最后同步文档与提交。

## 4. M4-a 设计（不依赖真实页面结构）

### 4.1 页面有效性判定

**规则**：只有同时满足"HTTP 200 + 未命中拦截特征 + 存在 `id="productTitle"`"的响应才算有效商品页。

- 判定位置放在适配器（与现有拦截特征检查同处），`amazon_parse` 保持纯函数；
- 新增拦截特征：`To continue, please click the Continue shopping` 中间页、`/errors_page/validateCaptcha`；
- **禁止**把 `id="dp-container"` 等其他容器当作放行标志——外部同类应用实测曾因此把降级页解析成"1 个无颜色无尺码变体"的假矩阵；
- **禁止**用整页正则扫 `out of stock` 类字样判定不可售（推荐位与脚本文案中大量存在）。

### 4.2 错误映射与熔断

| 情形 | HTTP | `code` | 当日熔断 | 写缓存 | 重试 |
|---|---|---|---|---|---|
| 200 但无 `productTitle` / 命中拦截特征 | 503 | `access_blocked` | 是 | 否 | 不重试 |
| 页面 ASIN 与请求 ASIN 不符或信号缺失 | 502 | `parse_failed` | 否 | 否 | 不重试 |
| 页面币种非 USD（含 CNY/RMB/￥/人民币） | 502 | `parse_failed` | 否 | 否 | 不重试 |
| 响应超过字节上限 | 502 | `parse_failed` | 否 | 否 | 不重试 |
| 404 | 404 | `not_found` | 否 | 否 | 不重试 |
| 429 | 503 | `upstream_rate_limited` | 否 | 否 | ≤2 次带退避 |
| 503 | 503 | `upstream_unavailable` | 是 | 否 | 不重试 |
| 超时 / 传输错误 | 504 / 502 | `upstream_unavailable` | 否 | 否 | 预算内 ≤2 次 |
| robots.txt disallow | 503 | `robots_blocked` | 否 | 否 | 不重试 |

- 熔断条件从"503 + `upstream_unavailable`"扩展为"503 且 `code ∈ {upstream_unavailable, access_blocked}`"（服务层改动）；
- 熔断期间沿用现有 `_serve_tripped`：有缓存则回放（过期标 `stale` + `degraded`），无缓存返回 503；
- 触发拦截的那一次请求直接返回 503，不回退旧值（`access_blocked` 不在共享的瞬时错误集合内，避免改动其他 provider 的回退语义）。

### 4.3 `availability` 顶层字段

```text
availability   # in_stock | ship_blocked | unknown，默认 unknown
```

- 落在 `EcommerceSnapshot` 顶层，**不进 `field_status`**：`field_status` 继续只表达健康度（`ok | partial | missing`），值域不变，历史行与旧缓存照常反序列化；
- 默认值 `unknown` 是向后兼容的关键：模型是 `extra="forbid"`，新增字段必须带默认值，否则旧缓存 payload 与 `ecommerce_notified_state.payload` 校验失败；
- 本轮判定：
  - `in_stock`：页面有效、价格解析成功且通过 ASIN 与币种校验；
  - `unknown`：页面有效但无价格（可能可重试）；
  - `ship_blocked`：**本轮不产出**，判据依赖真实页面结构，挂到 M4-b；
- 调用方语义：`ship_blocked` 表示该配送地不售、重试无意义；`unknown` 表示可能可重试。二者都不算"解析失败"。

### 4.4 页面 ASIN 一致性校验

- `amazon_parse` 新增纯函数 `page_asin_signals(html) -> list[str]`，信号源为隐藏 input `#ASIN` 与 canonical 链接中的 `/dp/<ASIN>`（形态待样本确认，本轮按"存在即用"实现）；
- 适配器比对：信号全部与请求 ASIN 一致（归一化为大写、去空白）即通过；**任一不符或全部缺失即 `parse_failed`**；
- 缺失即失败是刻意选择：宁可报错也不给错价。代价是模板若缺 `#ASIN` 会使覆盖率归零，因此必须按 ASIN 记健康度，让问题可见而不是静默降级；
- 不做前缀猜测、不做"页面 ASIN 看起来像父体就取价"的兜底。

### 4.5 币种守卫

- `amazon_parse` 的币种信号补齐 CNY 识别（`CNY` / `RMB` / `￥` / `¥` / `人民币`），判定优先级：显式货币代码 → 符号 → 无；
- 适配器守卫：`page_price` 有值而 `currency != "USD"`（含 `None`）即 `parse_failed`；
- **禁止换算**：`CNY 66.59` 按 USD 入表就是错价，直接报错；
- 依据是 [data-sources.md](data-sources.md) 第 1 节"`marketplace`、`currency` 和 `captured_at` 不可省略"：无币种的价格不是可用数据。

### 4.6 字节上限与耗时预算

- **字节上限**：适配器改为流式读取并累计字节，超过上限即 `parse_failed`，**不截断**。截断可能丢掉价格区块，返回残缺价格比报错危险；这与网页抓取端点"截断并标记"的语义不同，属刻意差异；
- **耗时预算**：适配器内维护总预算 = `HTTP_TIMEOUT_SECONDS`，单次请求超时同值，重试仅在剩余预算内进行（最多 2 次、带退避），预算耗尽返回 504 `upstream_unavailable`；
- 不新增 provider 专用超时配置项，遵守 [app/AGENTS.md](../app/AGENTS.md)"超时从 `HTTP_TIMEOUT_SECONDS` 读"的单一来源约束；调用方预算低于 20s 时应在部署侧调低 `HTTP_TIMEOUT_SECONDS`；
- 最坏耗时由约 60s 收敛到约 `HTTP_TIMEOUT_SECONDS` + 退避。

### 4.7 缓存与快照口径

- **脏数据不落缓存不需要新机制**：现有缓存只在成功路径写入，只要无效页面改为抛错，降级页自然不会进缓存；
- **快照历史不变**：watchlist 仍按现有规则落库，失败发"无数据"告警，不因本次改动阻塞历史；
- `availability = unknown` 的快照**写当日缓存**（已确认，见第 10 节结论 1）。

### 4.8 listing 变体矩阵端点

`GET /v1/ecommerce/listing?marketplace=amazon_us&asin=<父 ASIN>`

- 鉴权、调用方限流、ASIN 格式校验复用现有电商路由；**只接受 ASIN，不接受任意 URL**（无 SSRF 面，robots 判定明确）；
- 上游：`{amazon_base_url}/dp/{asin}` 一次请求，robots 校验复用现有 `RobotsCache`；
- 响应（沿用统一信封，**不含任何价格字段**）：

```text
query      # EcommerceListingQuery: provider, marketplace, asin, refresh
results    # [VariantMatrix]
             dimensions     # ["Color", "Size"]，顺序即页面维度顺序
             variants       # [{asin, values: {"Color": "1-black", "Size": "S"}}]
             variant_count
sources    # [{name, status, error}]
degraded / partial / reason
```

- 缓存：新增 namespace `ecommerce:amazon_listing`，沿用当日 TTL（与"每日 1 次"口径一致）；`refresh` 语义与 search 相同；
- 错误映射：页面无效 → `access_blocked`；矩阵数据缺失或结构不符 → `parse_failed`，**绝不返回"1 个无颜色无尺码变体"的假矩阵**；
- 内存：走 4.6 的字节上限，超限即 `parse_failed`；
- 解析契约**挂到 M4-b**：维度名与 ASIN→维度取值映射来自页面内嵌 `dataToReturn`（`dimensions` / `dimensionValuesDisplayData`），可用维度组合来自 `desktop-twister-sort-filter-data` 的 `sortedDimValuesForAllDims`。本轮只定契约与失败语义；**禁止用笛卡尔积生成不存在的维度组合**；
- 文件划分（遵守单文件 400 行上限）：`app/models/ecommerce.py` 加模型、`app/adapters/amazon_listing_parse.py` 纯解析、`app/services/ecommerce_listing.py` 编排、`app/api/routes/ecommerce.py` 加路由、`/v1/meta` 加 `EndpointSpec`。

### 4.9 `/v1/egress` 出口自检

`GET /v1/egress`（需 Bearer + 调用方限流）

- **不放 `/healthz`、`/readyz`**：公开探针泄露出口 IP 不可接受；
- 固定上游（默认 `https://ipinfo.io/json`，可用部署期配置覆盖），**不接受调用方 URL 参数**，因此无 SSRF 面，也不需要 URL 守卫；
- 进程内短缓存（默认 60s）：出口是当前状态，不写 SQLite，且避免放大外部请求；
- 响应（诊断端点，沿用 `/v1/health` 的裸模型风格，不套检索信封）：`ip`、`country`、`region`、`source_url`、`fetched_at`、`cached`；
- 失败映射：上游不可达 → `upstream_unavailable`；响应不可解析 → `parse_failed`；
- 日志只记 `country`，不记完整 IP；
- 用途：部署后确认出口地区，验证"美国出口才能取价"这一硬约束是否成立（生产目标机为 OCI 海外区域，本轮基线出口为上海，均未验证）。

### 4.10 SQLite 迁移（schema v4）

- `SCHEMA_VERSION` 3 → 4，`ecommerce_snapshots` 增加可空列 `availability TEXT`；
- **先补迁移框架**：`init_db` 按 `user_version` 顺序执行版本化迁移步骤，迁移前用 `PRAGMA table_info` 判列是否已存在，保证重复启动幂等；
- 读旧行 `NULL` → `availability = "unknown"`；
- `save` / `previous` / `latest_per_asin` / `_to_snapshot` 的列清单同步；
- `ecommerce_notified_state.payload` 为完整快照 JSON，新字段有默认值，旧 payload 仍可校验。

### 4.11 契约分级

| 变更 | 分级 | 处理 |
|---|---|---|
| 新增 `availability` 响应字段 | S1 | 直接上 `/v1`，`api_version` 不递增 |
| 新增 `/v1/ecommerce/listing` | S1 | 同上，`/v1/meta` 增 `EndpointSpec` |
| 新增 `/v1/egress` | S1 | 同上 |
| `promo_type` 判据由文案改结构化徽章 | **S2** | M4-b，需弃用公告 + 30 天窗口 |
| 字段删除或结构改写 | S3 | 本轮无 |

## 5. M4-b 挂起项（待真实页面样本）

需要美国出口抓取的真实 HTML（listing 页 1 份 + 变体页 2–3 份，含 deal、不可售、CNY 各一）才能定稿：

1. **apex 价格源**：`twister-plus-buying-options-price-data` 内嵌 JSON 的 `priceAmount` / `displayPrice`、`apex-pricetopay-accessibility-label` 的 `aria-label`；
2. **价格信号优先级与冲突口径**：新增信号会改变"多信号不一致即 `partial`"的判定，必须先定优先级，否则提覆盖率会降可信度；
3. **Deal 结构化徽章**：容器 `dealBadge_feature_div`、`amzn1.deal.<数字>`、`data-csa-c-owner='DealsX'`、主徽章 `dealBadge` 内的可见 `dealBadgeSupportingText`（排除 `NO_OF_` 倒计时占位）、`aok-hidden` / `display:none` 视为无活动；
4. **不可售判据**：`id="outOfStock"` 区块 + 命中 `cannot be shipped to your selected delivery location` / `Similar items shipping to` → `ship_blocked`；"可用性区块声明不可售且整页无 `add to cart` / `buy now` / `buybox`" → `ship_blocked`；
5. **变体矩阵解析**：`dataToReturn` 与 `sortedDimValuesForAllDims` 的真实结构。

风险登记（实现前必须确认）：

- `promo_type` 语义变更属 S2；`detect_change` 比较 `promo_type` / `promo_text`，判据一换，watchlist **首日会集中触发一批"促销变化"告警**，属运维副作用，需提前认领或重置通知基线；
- `estimated_final_price` 依赖 `% off` 文案兜底，改判据会改估算值；
- **禁止把 `aria-label` 里的 `with N percent savings` 再折一次**：那已经是折后价。

## 6. 明确不做

| 项 | 理由 |
|---|---|
| 拦截后换会话重试 | 与已写死的"不重试、不换 UA、不换入口"冲突；本轮只补页面有效性判定 |
| 自适应间隔放大（1.8 倍、上限 3s）、全局并发 3 | 属共享限流器改动，会影响所有 provider；节奏控制归调用方 |
| 单批总预算 14s、listing 解析 25s | 批次编排属调用方；hub 只保证单请求预算（4.6） |
| 失败分级 `fetched/failed/unavailable`、单变体最多 4 次、限流降权排序 | 编排职责在调用方；hub 用错误码 + `availability` 表达可重试语义 |
| 变体价格 30 分钟 / listing 10 分钟缓存 | hub 口径是当日缓存；更短 TTL 需调用方自建 |
| 用整页正则判定不可售 | 实测会把大量可售变体误标为不可售 |
| 绕过验证码、登录墙、付费墙、代理轮换 | [README.md](../README.md) 与 [ecommerce-monitoring.md](ecommerce-monitoring.md) 第 7 节红线 |
| 用爬虫 UA 假取价 | 金额来自推荐位，不是主价格 |

## 7. 测试矩阵（全部离线）

解析层（纯函数，合成 HTML）：

- 有效页 + 有价格 → `in_stock`；有效页 + 无价格 → `unknown`；
- 无 `productTitle` → 适配器抛 `access_blocked`；`Continue shopping` 中间页 → 同；
- 页面 ASIN 不符 / 信号缺失 → `parse_failed`；
- CNY 页面、无币种价格 → `parse_failed`；
- 旧字段不变：`field_status` 值域仍为 `ok | partial | missing`，导航 "Today's Deals" 不算促销。

适配器层（`httpx.MockTransport`）：正常 200、429 重试、503 不重试、超时预算耗尽、robots disallow、字节超限。

服务层：`access_blocked` 触发当日熔断；熔断期间回放缓存（新鲜 / 过期 `stale`）；抛错路径不写缓存；`unknown` 快照写入当日缓存。

listing：无矩阵数据 → `parse_failed`（不得返回假矩阵）；有效矩阵 → 维度顺序与取值映射正确；robots；当日缓存命中；响应不含价格字段。

egress：正常、上游失败、进程内缓存命中、缺 token 401、服务端未配置 token 503。

迁移：v3 库升级到 v4 后旧行读为 `unknown`；重复 `init_db` 幂等；旧 `notified_state` payload 仍可校验。

## 8. 文档同步清单（实现时执行）

- [README.md](../README.md)：端点表增 `/v1/ecommerce/listing` 与 `/v1/egress`，电商字段说明增 `availability`；
- [ecommerce-monitoring.md](ecommerce-monitoring.md)：第 3 节字段规范增 `availability`；第 2.1 节补"页面无效即 `access_blocked` 并当日熔断"；`refresh` 口径已修订（本轮完成）；
- [data-sources.md](data-sources.md)：说明 listing 矩阵与"只维护明确 ASIN watchlist"的边界；
- [architecture.md](architecture.md)：第 3 节端点表、第 6 节缓存 namespace、契约分级；
- [CHANGELOG.md](../CHANGELOG.md)：S1 增量；
- `.env.example`：egress 上游地址（可选）；
- `/v1/meta`：新增两个 `EndpointSpec`。

## 9. 分阶段实施与验收

| 阶段 | 内容 | 验收 |
|---|---|---|
| M4-a | 页面有效性、错误映射与熔断扩展、`availability` 契约、ASIN 校验、币种守卫、字节上限与耗时预算、迁移、listing 端点契约与失败语义、`/v1/egress` | 全部离线用例通过；`ruff check .` 与 `ruff format --check .` 通过；改动行覆盖率 ≥ 80%；文档同步清单完成；旧缓存与旧快照可正常反序列化 |
| M4-b | apex 价格源、Deal 结构化徽章、变体矩阵解析、`ship_blocked` 判据 | 真实样本驱动的用例通过；`promo_type` 语义变更按 S2 公告；watchlist 告警波动已认领 |
| 上线后 | 出口与覆盖率核对 | `/v1/egress` 确认出口地区；按 [ecommerce-monitoring.md](ecommerce-monitoring.md) 第 8 节跑 20 ASIN 基准：缺失标注 100%、正确率不低于基线、随机 ASIN 与种子 ASIN 成功率差 ≤ 20 个百分点 |

## 10. 已确认结论（2026-12-10，部署方确认）

1. **`availability = unknown` 写当日缓存**：已确认写。hub 的约束是"每日 1 次"，不写会导致同一 ASIN 当日反复回源、抬高条款风险；外部同类应用"只缓存取到价格的项"是调用方侧约束，两者不冲突。
2. **`refresh` 与"单 ASIN 每日最多 1 次"的口径**：已确认为"默认当日 1 次；`refresh` 为显式绕过，仍受上游限流与当日熔断约束"，并已同步修订 [ecommerce-monitoring.md](ecommerce-monitoring.md) 第 2.1 节。
3. **`detect_change` 不纳入 `availability`**：已确认本轮不改，避免扩大告警面；`ship_blocked` 与 `unknown` 的转换是否需要提醒，留到 M4-b 一并定。

出口地区问题（美国出口是否可用、如何保障）由部署方另行解决；`/v1/egress` 端点设计保持不变，落地后用于验证出口。

## 11. 与既有文档的关系

- 字段规范与合规边界以 [ecommerce-monitoring.md](ecommerce-monitoring.md) 为准，本文件只增补，不改其红线；
- 数据源选择与接入检查清单见 [data-sources.md](data-sources.md) 第 1、6 节；
- 端点契约、信封与变更分级见 [architecture.md](architecture.md) 第 3 节；
- 里程碑与验收见 [roadmap.md](roadmap.md)。
