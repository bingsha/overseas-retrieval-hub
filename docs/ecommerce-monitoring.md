# 电商竞品价格监控设计（MVP）

本文件是电商模块第一阶段的实施设计，输入来自实际竞品监控场景的需求梳理与确认结论。它只描述将要实现的目标，不代表当前已经可用；当前实现状态以 [README.md](../README.md) 与 [roadmap.md](roadmap.md) 为准。

## 1. 背景与定位

项目初衷是做一个**通用的海外检索工具**：任意 marketplace + ASIN 都能按需查询，且查询规则对所有 ASIN 一致。首批竞品 ASIN 是第一份**种子 watchlist（示例用例）**，不是系统能力边界。

产品分为两层：

| 层 | 内容 | 说明 |
|---|---|---|
| 通用能力（核心） | 任意 marketplace + ASIN 按需查询，统一字段、统一解析规则、统一溯源 | 第一阶段就交付 |
| 个人定制（薄层） | 种子 watchlist + 每日调度 + 飞书提醒 + 每日汇总 | 通用能力之上的配置，不是独立代码路径 |

换 ASIN 不应导致查询质量大幅下降：**查询规则按 ASIN 无关设计，缺失如实标注，覆盖率按 ASIN 度量并暴露**。可以接受免费渠道的覆盖率局限，但服务正常时准确率不能比 Agent 直接联网检索或临时脚本现查更差（验收口径见第 8 节）。

## 2. 数据源策略

### 2.1 试运行主源：公开页面直采

- 试运行期（2～4 周）以 Amazon 公开商品页直采为唯一数据源，预算为 0；
- 该定位是**低量技术验证**，不是合规证明：Amazon 使用条款禁止自动化访问，降频不改变定性，只降低被发现的概率与对上游的负载（见第 7 节风险与缓解）；
- 直采实现约束：
  - 只访问公开商品页，不登录、不领券、不触发验证码、不采集买家个人信息；
  - 遵守 robots.txt，被 disallow 的路径直接跳过并记录原因；
  - 单 ASIN 每日最多 1 次上游直采；当日内重复查询一律复用当日缓存（部署方已确认接受缓存）；`refresh` 参数是调用方**显式绕过当日缓存**的入口，不构成对默认口径的放宽，仍受上游限流与当日熔断约束；
  - 上游返回 503/疑似验证码时当日熔断该 ASIN，不重试、不换 UA、不换入口；200 响应只有同时满足「存在 `productTitle` + 未命中拦截特征」才算有效商品页，否则按 `access_blocked` 处理并当日熔断；
  - 页面 ASIN 与请求 ASIN 不符、页面价格币种非 USD、响应超过字节上限一律按 `parse_failed` 拒绝，不给错价；无价格但页面有效时 `availability = unknown`，照常写当日缓存；
  - 请求走共享 HTTP 客户端，沿用现有超时（≤ `HTTP_TIMEOUT_SECONDS`）与重试上限（GET 最多重试 2 次，即首次 + 2 次重试，带退避；熔断场景不计入重试）；总耗时预算等于 `HTTP_TIMEOUT_SECONDS`（含慢速滴流响应的读取），预算耗尽即返回 504，不在预算外继续重试。

### 2.2 Provider 插槽（为换源预留）

免费直采与未来付费源实现同一个 provider 接口，换源只改配置，不改路由与服务层。候选付费源见 [data-sources.md](data-sources.md) 第 1 节，接入检查见第 6 节，切换触发线见本文第 9 节。

获取"页面可见价 + 可解析促销"后，其余字段语义（缺失标注、估算、溯源）对付费源同样适用。

### 2.3 价格口径

| 口径 | 定义 | 是否提供 |
|---|---|---|
| 页面可见价（page_price） | 未登录状态下商品页展示的销售价 | 是 |
| 促销信息（promo_type/promo_text） | 页面可见的 coupon / deal / lightning 等文案 | 是：能解析的标注类型与原文 |
| 估算到手价（estimated_final_price） | page_price 叠加可解析促销后的计算值 | 是，字段名自带"估算"语义 |
| 精确到手价 | Prime 会员价、需登录领取的券、购物车结算价 | **否**，需登录态，违反红线 |

多件装（3-pack/5-pack）按整包价记录，并在 `package_count` 注明件数，不做单价比推断。

### 2.4 为什么不用联盟 API 做零成本源

2026-12-10 核验结论（逐条依据见 [data-sources.md](data-sources.md) 第 1.1、1.2 节）：

- **资格不低**：Creators API（PA-API 5.0 后继）要求 Associates 已 final acceptance，且过去 30 天有 ≥10 笔合格联盟销售；新凭证 1 TPS / 8,640 TPD；
- **用途被禁**：IP License 未经书面批准禁止为聚合、分析、提取、改用途访问，也禁止用于供 Amazon 卖家使用的软件或应用；卖家做竞品分析同时命中两条，不属于“注册下来就能用”；
- **不能做历史**：Product Advertising Content 缓存上限 24 小时，无法支撑 90 天快照留存；
- **另有 Agent 条款**：2025-11-27 起对代表用户自动访问 Program Content 的软件提出标识与透明度要求。

因此本模块不接联盟 API；付费切换评估按第 9 节转向商业数据源。SP-API 只覆盖自有店铺，不作为竞品来源。

## 3. 字段规范

单条快照统一字段（对全部 ASIN 一致，禁止按 ASIN 定制规则）：

```text
marketplace        # amazon_us；跨站点不得合并
asin
title
list_price         # 划线价/原价，缺失为 null
page_price         # 页面可见销售价，缺失为 null
currency           # USD
package_count      # 多件装件数，单件为 1
promo_type         # coupon | deal | lightning | prime_only | none | unknown
promo_text         # 促销原文，无则 null
estimated_final_price  # 估算到手价，规则：page_price + 可解析促销计算
availability       # in_stock | ship_blocked | unknown（可售性，默认 unknown）
field_status       # ok | partial | missing（逐字段健康度）
captured_at        # 上游数据产生时间（页面采集时刻）
fetched_at         # 本系统获取时间
source             # provider 名称
source_url         # 商品页 URL（含 ASIN，可作为回查入口）
```

硬性规则：

- 价格缺失返回 `null` 与 `field_status: missing`，**禁止**猜测为 0 或默认值；
- `availability` 与 `field_status` 分离：`in_stock` 表示页面有效且解析出 USD 价格；`unknown` 表示页面有效但无价格（可能可重试）；`ship_blocked` 表示该配送地不售、重试无意义（本轮暂不产出）；
- 所有快照保留 `source_url` 与 `fetched_at`，缓存快照必须标 `cached: true`，过期回退标 `stale: true`，沿用现有信封语义（`sources` / `degraded` / `partial`）；
- 不同 marketplace 的同 ASIN 不合并、不混币种。

## 4. 端点设计

### 4.1 `GET /v1/ecommerce/search`（按需查询）

- 鉴权复用现有 Bearer（`RETRIEVAL_API_TOKEN`），不新增用户体系：当前规模下单令牌 + 60 次/分钟限流足够；
- 关键参数：`marketplace`（默认 `amazon_us`）、`asin`、`refresh`（可选，强制绕过当日缓存仍受频率限制约束）；
- 响应：标准信封 + 第 3 节字段；当日已采集过时直接返回缓存快照并标 `cached: true`；
- 电商 provider 未配置或被熔断时返回 503，不放行未鉴权请求。

### 4.2 调度与提醒（薄层，走任务/脚本，不走请求路径）

- 每日一次遍历 watchlist（`config/watchlists.yaml`，格式沿用 [watchlists.example.yaml](../config/watchlists.example.yaml) 的 `ecommerce.items`）逐 ASIN 采集并落快照；
- 变更检测：与上次成功告知的快照比较 `page_price` / `promo_type` / `promo_text`（首次运行以当时快照为基线，旧数据以上一快照初始化）；变化即发飞书卡片；
- 提醒约束：每 ASIN 每 24 小时最多 1 条变更告警；首日（建立基线）不告警；当日采集失败发"无数据"告警，不静默；
- 每日汇总：飞书卡片按商品左右分栏（左：标题/ASIN/促销，右：折后价（有折扣时含划线原价）/链接），采集失败项独立红色分区；窄屏自动上下堆叠；推送时点固定在低干扰时段；
- 快照留存 90 天，超期清理；
- 飞书推送用 webhook 形式，webhook 地址只进 `.env`。

## 5. 数据流

```text
watchlist / API 查询
   │
   ├─ 查 SQLite 当日缓存 ──命中──► 返回（cached: true）
   │
   └─ 未命中 ─► 公开页适配器（JSON-LD → 内嵌结构化 → DOM 兜底）
                │
                ├─ 解析成功 ─► 落快照 ─► 变更检测 ─► 飞书提醒
                ├─ 503/验证码 ─► 当日熔断，标 partial，告警"无数据"
                └─ 字段缺失 ─► null + field_status，不伪造
```

## 6. 解析规则约束（保证换 ASIN 不掉正确率）

- 抽取链统一为：JSON-LD → 页面内嵌结构化数据 → DOM 兜底信号，多信号取一致者，**禁止为特定 ASIN 或特定页面结构写死选择器**；
- 所有 ASIN 走同一规则；出现新页面模板导致的抽取失败按 ASIN 记入健康度，视为需要修规则的信号，而不是给该 ASIN 单独打补丁；
- 每 ASIN 的抽取成功率、字段完整率入库（复用快照表），异常 ASIN 可查询、可暴露，不等用户发现。

## 7. 合规边界与风险

**明确不做**（红线）：

- 绕过验证码、登录墙、付费墙、反爬（含代理轮换、打码服务）；
- 采集买家个人信息；
- 在小型 VPS 上跑浏览器/JS 渲染（JS 渲染属于 [roadmap.md](roadmap.md) 阶段 5 独立节点）；
- 把店铺授权接口（SP-API）当公共竞品数据接口。

**风险与缓解**：

| 风险 | 缓解 |
|---|---|
| Amazon ToS 禁止自动化访问（定性风险，降频不能消除） | 内部自用、不转售、不对外展示原始页面内容；保留审计日志；可一键停用直采；上线前由部署方书面确认"理解并接受公开页面抓取的条款风险，仅内部使用" |
| 触发反爬（503/验证码） | 当日熔断不重试；回退当日缓存或上一快照并标 stale；次日自动恢复 |
| 官方条款更新（如 2025-11-27 新增 Agent Terms、PA-API 5 被 Creators API 取代） | 每季度复核一次条款；新增数据源先过 [data-sources.md](data-sources.md) 第 6 节检查清单；联盟 API 不因“免费”而绕过 License 评估 |
| 页面结构变动 | 多信号抽取链 + field_status 暴露 + 健康度监控 |
| 覆盖率波动 | 按 ASIN 度量并明示，不静默丢弃 |

## 8. 准确率验收基准（试运行期）

样本与基线：

- 样本：种子 ASIN + 同类目随机 ASIN，合计不少于 20 个；
- 真值：人工在浏览器同一时段记录 价格/促销/币种；
- 基线 A：Agent 直接联网检索取价；基线 B：临时脚本（HTTPX + 正则）现查。

验收线：

| 指标 | 线 |
|---|---|
| 正确率 | ≥ 基线 A 与基线 B |
| 覆盖率 | ≥ 基线 B |
| 缺失标注 | 100%（拿不到必须显式 missing，不许填值） |
| 规则通用性 | 随机 ASIN 与种子 ASIN 成功率差 ≤ 20 个百分点 |
| 服务正常定义 | `/readyz` 通过 + 上游可达；熔断时返回 degraded 并告警，不返回错误数据 |

## 9. 付费切换触发线

试运行 2～4 周后，满足任一条即启动付费源（Keepa / Rainforest / DataForSEO 等，见 [data-sources.md](data-sources.md)）评估：

- 天级采集成功率连续 2 周 < 80%；
- 必填字段完整率连续 2 周 < 90%；
- 按 ASIN 成功率头部与尾部差 > 30 个百分点；
- 每周需人工纠错 > 5 次。

成本量级参考（[costs.md](costs.md) 第 4 节）：以若干 ASIN 日更计，约 240 次/月。DataForSEO 约 $0.36～1.2/月（$50 起充）；Rainforest Hobbyist $23/月；Keepa €49/月起并含历史价格。ASIN 扩大或频率提高后按 watchlist × 频率 × 单价公式重算。

## 10. 分阶段实施

| 阶段 | 内容 | 验收 |
|---|---|---|
| M1 | 适配器 + `/v1/ecommerce/search` + 当日缓存 + 熔断 | 端点返回第 3 节全部字段；缺失即 null；熔断行为正确；pytest/ruff/覆盖率门禁通过 |
| M2 | watchlist 调度 + 快照留存 + 变更检测 + 飞书提醒 + 每日汇总 | 首日不告警；每 ASIN 每日 ≤ 1 条；失败有"无数据"告警；90 天清理生效 |
| M3 | 试运行 2～4 周，跑第 8 节基准，记录健康度 | 出具基准报告；按第 9 节判定是否启动付费评估 |

## 11. 与既有文档的关系

- 端点沿用 [architecture.md](architecture.md) 第 3 节规划的 `/v1/ecommerce/search`，返回信封与错误模型不变；
- 数据源候选、联盟 API 核验结论与接入检查清单见 [data-sources.md](data-sources.md) 第 1、6 节；预算口径见 [costs.md](costs.md) 第 2、4 节；
- 需求采集模板见 [ecommerce-intake.md](ecommerce-intake.md)；具体需求单与种子清单由部署方自行保存，不入库，本设计不依赖其存在；
- 本模块纳入 roadmap 阶段 1 第 5 项"一个电商数据源及一个小型 watchlist"。
