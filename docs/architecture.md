# 架构设计

## 1. 目标与边界

本项目为模型、Agent 和业务后端提供统一的海外检索层，优先服务三类需求：

- 跨境电商：指定站点、ASIN 或关键词的商品与行业信息；
- 开源项目：仓库、代码、Release、Issue、依赖和漏洞信息；
- 学术研究：论文元数据、摘要、引用关系和合法开放全文。

实时网页搜索与固定来源知识库分开建设。搜索引擎负责发现候选 URL，RAG 负责检索已归档的白名单内容，不尝试在 VPS 上自建全网索引。

## 2. 总体架构

```text
调用方
  │ HTTPS + API Token
  ▼
Caddy（TLS / 反向代理，可选）
  ▼
单进程 FastAPI
  ├─ 垂直检索适配器
  │   ├─ 电商数据源
  │   ├─ GitHub / OSV / deps.dev
  │   └─ OpenAlex / Crossref / Semantic Scholar / arXiv 等
  ├─ 通用网页检索
  │   ├─ 私有 SearXNG
  │   └─ 托管搜索 API（显式选择或 auto 兜底）
  ├─ 网页抓取与正文提取
  │   └─ HTTPX + BeautifulSoup（JSON-LD / OpenGraph 优先）
  └─ SQLite
      ├─ 响应与页面缓存
      ├─ 任务及同步状态
      ├─ FTS5 全文索引
      └─ sqlite-vec（可选）
           ▲
           └─ cron 驱动白名单来源增量同步
```

SearXNG 仅监听内网或本机，不直接暴露公网。Embedding、LLM、重排、复杂 PDF 解析和浏览器渲染由外部服务或其他机器承担。

## 3. 规划中的 API

| 端点 | 职责 | 主要输出 |
|---|---|---|
| `/v1/ecommerce/search` | 商品、价格或关键词检索 | 站点、ASIN、价格、币种、可售性、采集时间 |
| `/v1/ecommerce/listing` | 父 ASIN 的变体矩阵（不取价） | 维度顺序、子 ASIN 与维度取值、采集时间 |
| `/v1/egress` | 网关出口自检（需鉴权） | 出口 IP、国家/地区、采集时间 |
| `/v1/oss/search` | 仓库、代码、Release、漏洞检索 | 仓库、版本、commit SHA、永久链接 |
| `/v1/scholar/search` | 论文及作者检索 | DOI、arXiv ID、摘要、版本、开放全文链接 |
| `/v1/web/search` | 通用网页发现 | 标题、URL、摘要、搜索上游、检索时间 |
| `/v1/fetch` | 抓取并清洗白名单或经鉴权请求的网页 | 正文、元数据、canonical URL、获取时间 |
| `/v1/rag/query` | 查询已归档的白名单内容 | 相关 chunk、来源、位置及版本 |

上表中 `/v1/oss/search` 已实现 GitHub 仓库查询（`provider=github&repository=owner/name`）、Release 列表（`kind=releases`）、按 commit SHA 的代码文件读取（`kind=code`）、OSV 漏洞查询（`provider=osv&ecosystem=...&package=...&version=...`）与 deps.dev 包查询（`provider=deps.dev&ecosystem=...&package=...&version=...`）；`/v1/scholar/search` 已实现 OpenAlex 检索（`provider=openalex&query=...`）；`/v1/ecommerce/search` 已实现 Amazon US 公开页价格快照（`provider=amazon_page&marketplace=amazon_us&asin=...`，当日缓存与熔断、页面 ASIN/币种守卫、`availability` 可售性字段）；`/v1/ecommerce/listing` 已实现 listing 页变体矩阵（不返回价格，矩阵缺失即 `parse_failed`）；`/v1/egress` 已实现需鉴权的出口自检（固定上游、进程内 60 秒缓存）；`/v1/web/search` 已实现 SearXNG 与 DeepSeek Search 两个发现层来源；`/v1/fetch` 已实现受控抓取与正文提取。仅 `/v1/rag/query` 尚未实现。实现时应先写请求/响应 schema 和错误约定，再逐个接入数据源。当前已提供基础骨架：`GET /healthz`（公开探活）、`GET /readyz`（公开就绪探针，检查 SQLite 可读）、`GET /v1/health`（需 Bearer 鉴权）与 `GET /v1/meta`（机器可读契约）；错误统一返回 `{"error": {"code", "message", "request_id", "upstream_status", "upgrade_url"}}`，不直接透传上游错误。

OSS 结果统一保留 `source`、`source_url`、`url`、`fetched_at`、`cached` 与 `metadata`；仓库结果另有 `full_name`、`default_branch` 等字段，Release 结果给出 `tag_name`、`published_at` 与正文，代码结果给出 `repository`、`commit_sha`、`path`、UTF-8 `content` 与永久链接，OSV 结果给出 `vulnerabilities`（含 `id`、`url`、`aliases` 与按查询包过滤的 `fixed_versions`），deps.dev 结果给出 `published_at`、`is_default`、`licenses` 与 `dependencies`。学术结果给出 OpenAlex `id`、`doi`（归一为小写裸 DOI）、`publication_year`、`authors`、`open_access_url` 与 `is_open_access`，并按 DOI 去重；只有标记为开放获取且为 http(s) 的链接才会写入 `open_access_url`。信封同时给出 `sources`、`degraded`、`partial` 与空结果时的 `reason`，便于后续多源降级。

网页搜索结果是发现层：每条保留 `title`、`url`、`snippet`、`summary`、`published_at`、`source_url`、`fetched_at`、`cached` 与 `metadata`（上游引擎、`score`、`authority`、`rerank_score`、`site_name`），不承诺商品价格、版本号等结构化真值。抓取结果额外给出 `final_url`、`text`、`text_chars`、`content_hash`、`canonical_url`、`content_type` 与 `truncated`；正文过短、反爬页与 JS 校验页按 `parse_failed` / `access_blocked` 失败，不返回 200 空壳。

### 统一返回字段

不同数据源可以保留各自的 `metadata`，但公共字段应尽量一致：

```json
{
  "source": "openalex",
  "url": "https://example.org/document",
  "title": "Example",
  "published_at": null,
  "fetched_at": "2026-01-01T00:00:00Z",
  "data": {},
  "metadata": {},
  "error": null
}
```

`fetched_at` 表示上游数据被本次系统获取的时间，不等于上游业务数据的产生时间。电商结果还应单独保留 `captured_at`；开源代码引用应保留 `commit_sha`；学术预印本应保留版本号。

错误响应需要区分参数错误、鉴权失败、上游限流、上游不可用、解析失败和缓存命中失败，不能把空结果统一解释为“没有数据”。

### 契约版本与弃用

`/v1` 是冻结的契约前缀：同一路径下只允许新增端点、新增可选参数与新增响应字段；参数改名、字段语义变化和字段删除属于破坏性变更，必须开 `/v2` 双写并保留至少 30 天迁移窗口。

`GET /v1/meta` 是机器可读契约：返回 `api_version`、`service_version`、各端点的参数名、必填条件与枚举取值。客户端和 Agent skill 收到 400/422 时应先查该端点，不允许凭记忆拼 URL。`api_version` 只在客户端需要感知的变更（S2 弃用/语义变化、S3）时递增，纯增量（S1）不递增；meta 声明参数名、条件必填与封闭枚举，未声明枚举的参数以服务端 400 提示为准。

弃用与退役由两个机制承载：

- 登记在进程内弃用表的路径，响应带 `Deprecation`（RFC 9745，值为 `@unix` 时间戳）与 `Sunset`（RFC 8594，HTTP-date）头；
- 退役路径在进入路由前返回 `426 Upgrade Required`，错误码 `endpoint_retired`，并携带 `upgrade_url` 与 `Link: <upgrade_url>; rel="successor-version"`。退役判断位于鉴权之前：token 已失效的老客户端也能拿到升级指引；426 用于契约退役而非 HTTP 协议升级，因此不发送 `Upgrade` 头。

变更分级：S1（新增端点/字段/可选参数）直接上 `/v1`；S2（参数或字段语义变化）进入弃用表并公告；S3（删除或改结构）走 `/v2`。S2/S3 必须同时更新 `CHANGELOG.md` 与 GitHub Release。

## 4. 数据流

### 实时搜索

1. 校验调用方、参数、地区和语言；
2. 查询 SQLite 缓存；
3. 调用垂直 API 或搜索上游；
4. 必要时抓取候选页面并提取正文；
5. 统一来源、时间和错误字段；
6. 写入有 TTL 的缓存并返回少量高质量结果。

实时结果默认不进入长期 RAG 索引。只有明确加入白名单或 watchlist 的来源才进入定时归档流程。

### 定向 RAG

1. 通过 RSS、Sitemap、官方 API 或 watchlist 发现文档；
2. 使用 ETag、Last-Modified、内容哈希或版本号增量更新；
3. 规范化 canonical URL 并去重；
4. 提取正文、按语义边界切块并保存来源位置；
5. 写入 SQLite 与 FTS5；
6. 按关键词相关度、来源权重和时间衰减排序；
7. 关键词检索不足时，再增加外部 Embedding、sqlite-vec 和 RRF 混合召回。

## 5. 资源受限环境策略

- Uvicorn/Gunicorn 使用 1 个 worker，避免多进程重复占用内存和并发写库。
- 网页抓取并发从 2～4 起步，按内存和上游限制调整。
- 设置连接、读取和总请求超时，限制重定向次数、下载大小、解压后大小和正文长度。
- SQLite 使用 WAL；写入任务串行化或保持极短事务，并定期备份。
- 默认不部署 Redis、PostgreSQL、Qdrant、Celery、Elasticsearch 或本地模型。
- 可配置 1～2 GB swap 作为偶发峰值保护，但不能依赖 swap 常驻浏览器。
- 配置容器内存限制、Docker 日志轮转、磁盘水位告警和健康检查。
- 大量 JS 页面或复杂 PDF 解析应拆到独立节点，不在该 VPS 强行运行 Chromium、GROBID 或 Docling。

## 6. 缓存与更新

缓存 TTL 按数据类型设置，而非全局统一：

- 重点商品：小时级或天级；
- 普通商品：天级或周级；
- 搜索发现结果：6～24 小时；
- 仓库元数据和论文元数据：按上游更新频率及配额设置；
- 带 commit SHA 的代码快照、带版本的论文：可长期保存。

所有缓存策略还需服从上游服务条款。响应必须标明缓存状态和数据时间，调用方需要新数据时可以显式请求刷新，但仍受速率限制。

### 6.1 已实现的缓存与限流

`app/store/` 提供 SQLite TTL 缓存与任务队列表，缓存按数据源分级：GitHub 仓库 10 分钟、Release 5 分钟、按 commit SHA 的代码快照长期保存（内容不可变）、OSV 与 deps.dev 1 小时、OpenAlex 24 小时、网页搜索 6 小时（仅缓存非空且未降级的结果）、抓取正文 24 小时、电商搜索与 listing 矩阵当日有效（到 UTC 零点）。命中时结果标 `cached: true` 并保留原始 `fetched_at`；条目过期后若上游返回 429/5xx/超时，返回旧值并同时标 `cached: true` 与 `stale: true`；404、参数错误与解析失败不回退旧值，避免把已删除资源伪装成可用数据。

调用方限流按 token 指纹分桶，默认 60 次/分钟（`RATE_LIMIT_PER_MINUTE`，0 关闭），超限返回 429 与 `Retry-After`。上游限流按 provider 分桶（`UPSTREAM_RATE_LIMIT_PER_MINUTE`，默认 60），桶空时短暂等待而非直接失败，避免冷缓存批量刷新被误判为故障。两项限流均为进程内状态，与单 worker 部署一致。

### 6.2 任务队列契约（为外部计算面预留）

`app/models/tasks.py` 与 `jobs` 表定义网关与未来国内计算面 worker 之间的契约：任务类型（`extract_text`、`parse_pdf`、`embedding`、`index_document`）、幂等键（缺省由任务类型与 payload 哈希生成）、租约（`lease_owner`、`lease_expires_at`）、重试（`attempts` 对 `max_attempts`，默认 3 次）与结果字段。worker 采用拉取模式，网关只负责入队与状态查询，worker 无需公网入站端口或独立域名。

## 7. 安全要求

`/v1/fetch` 本质上是受控网络出口，已按下列规则实现 SSRF 防护：

- 全 API 鉴权、限流并记录审计日志；
- 只允许 HTTP/HTTPS，限制目标端口（80/443），拒绝带用户名或密码的 URL；
- 禁止 localhost、私网、链路本地、保留地址和云厂商 metadata 地址；
- 每次 DNS 解析及每次重定向后重新检查全部目标 IP；连接直接使用已校验 IP，TLS 保留原主机名做 SNI，Host 头保留原域名，避免 DNS rebinding；
- 限制响应大小（`FETCH_MAX_BYTES`）、正文长度（`FETCH_MAX_TEXT_CHARS`）、下载时长与重定向次数（3 跳）；
- 不在错误信息或日志中泄露 API Key、请求签名和响应头中的敏感信息；
- `/v1/egress` 只访问部署期配置的固定上游，不接受调用方 URL，因此不引入新的 SSRF 面；日志只记出口国家，不记完整 IP；响应中的 `source_url` 去掉 userinfo 与查询串，避免回显部署期凭据；
- SearXNG 与管理接口不直接暴露公网；
- 遵守 robots、站点条款、版权、数据展示和缓存要求，不绕过验证码、反爬或付费墙。

## 8. 可观测性与验收

至少记录请求量、缓存命中率、上游状态码、限流次数、正文提取成功率、P50/P95 延迟和每个上游的成功查询成本。评测方法及分阶段验收条件见 [roadmap.md](roadmap.md)。

第三方 `httpx` 的 INFO 请求日志默认关闭（压到 WARNING）：避免带查询串的上游 URL 进入日志；上游请求失败仍由各适配器记录状态码与原因。
