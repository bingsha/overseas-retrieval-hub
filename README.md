# Overseas Retrieval Hub

面向跨境电商、开源项目查询和学术研究的轻量海外检索网关。目标是在一台资源受限的小型海外 VPS（约 1～2 GB 内存）上，为不同模型和业务后端提供一致、可缓存、可追溯的检索结果。

> 当前状态：阶段 1 进行中。已提供 FastAPI 骨架、统一配置、Bearer 鉴权、结构化日志、健康检查、SQLite 缓存（分级 TTL 与 stale 回退）、调用方与上游限流、任务队列契约，以及 GitHub 仓库/Release/代码检索、OSV 漏洞、deps.dev 包查询、OpenAlex 学术检索、Amazon 公开页价格快照（当日缓存 + 当日熔断 + 页面有效性/ASIN/币种守卫 + `availability`）、listing 变体矩阵、出口自检、watchlist 每日任务（快照留存 90 天、变更检测、飞书提醒与汇总）、通用网页发现（SearXNG / DeepSeek Search）与受控页面抓取（SSRF 防护、robots、正文提取）；其余学术数据源与 `/v1/rag/query` 尚未实现。

## 建设原则

- 官方及结构化 API 优先，通用网页搜索负责发现与补充。
- 实时搜索与固定来源 RAG 分离，不把所有网页都写入向量库。
- SQLite FTS5 优先；确有关键词检索不足时，再增加 sqlite-vec 和外部 Embedding。
- LLM、Embedding、复杂 PDF 解析和 JS 渲染默认放在 VPS 外。
- 所有结果保留来源 URL、获取时间和必要的版本信息，不把缓存数据描述为实时数据。
- 不抓取需要绕过验证码、付费墙或访问控制才能获得的数据。

## 本地运行

```bash
python -m pip install -e .
copy .env.example .env   # macOS/Linux 用 cp .env.example .env
# 在 .env 中设置 RETRIEVAL_API_TOKEN
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

- `GET /healthz`：公开探活，返回服务版本与 UTC 时间。
- `GET /readyz`：公开就绪探针；额外检查 SQLite 可读，失败返回 503，部署与监控以它为准。
- `GET /v1/health`：需携带 `Authorization: Bearer <RETRIEVAL_API_TOKEN>`；服务端未配置令牌时返回 503，不会放行任何请求。
- `GET /v1/meta`：需鉴权，返回机器可读契约（`api_version`、`service_version`、端点参数与枚举）；客户端遇到 400/422 参数错误时应先查它再重试。
- `GET /v1/oss/search?provider=github&repository=owner/name`：需鉴权，返回 GitHub 仓库元数据；配置 `GITHUB_TOKEN` 可提高配额。
- `GET /v1/oss/search?provider=github&kind=releases&repository=owner/name&limit=10`：返回最近 Release（`limit` 取值 1–30）；没有 Release 时返回空列表和 `reason`。
- `GET /v1/oss/search?provider=github&kind=code&repository=owner/name&commit_sha=<40位SHA>&path=README.md`：按完整 commit SHA 读取文件，返回 UTF-8 内容与含该 SHA 的永久链接。
- `GET /v1/oss/search?provider=osv&ecosystem=PyPI&package=requests&version=2.0.0`：查询已知漏洞；`version` 可省略以查询该包的全部漏洞。
- `GET /v1/oss/search?provider=deps.dev&ecosystem=PYPI&package=requests&version=2.31.0`：返回包版本元数据、许可证与直接/间接依赖；生态支持 `PYPI`、`NPM`、`GO`、`MAVEN`、`CARGO`、`NUGET`（大小写不敏感）。
- `GET /v1/scholar/search?provider=openalex&query=retrieval%20augmented%20generation&open_access_only=true&limit=10`：检索 OpenAlex 学术作品，返回 DOI、出版年、作者与开放获取链接；`OPENALEX_MAILTO` 可加入 polite pool。
- `GET /v1/ecommerce/search?marketplace=amazon_us&asin=B0EXAMPLE1`：按 ASIN 直采 Amazon 公开商品页价格快照，返回页面可见价、划线价、促销、估算到手价与 `availability`（`in_stock | ship_blocked | unknown`，字段见 [ecommerce-monitoring.md](docs/ecommerce-monitoring.md) 第 3 节）；缺失字段一律 `null` 并在 `field_status` 标注。只有「HTTP 200 + 存在 `productTitle` + 未命中验证码/中间页特征」才算有效页；页面 ASIN 不符、价格币种非 USD、响应超字节上限均返回 502 `parse_failed`，不给错价。当日缓存到 UTC 零点（`refresh=true` 可绕过，仍受限流约束，失败时回退旧快照并标 `stale`）；上游 503/拦截页当日熔断该 ASIN（跨请求生效，次日恢复），有旧快照则标 `cached: true, stale: true` 返回，无则 503；429 与网络超时在 `HTTP_TIMEOUT_SECONDS` 总预算内最多重试 2 次，429 耗尽返回 503 `upstream_rate_limited`，超时或预算耗尽返回 504 `upstream_unavailable`；robots.txt disallow 的路径返回 503 `robots_blocked`。试运行仅内部使用，不对外提供原始页面内容。
- `GET /v1/ecommerce/listing?marketplace=amazon_us&asin=<父ASIN>`：读取 listing 页的变体矩阵，返回维度顺序（如 `Color`、`Size`）、每个子 ASIN 的维度取值与 `variant_count`，**不含任何价格字段**；无矩阵数据或结构不符返回 502 `parse_failed`，不用笛卡尔积造变体；当日缓存与 `refresh` 语义同 search。
- `GET /v1/egress`：需鉴权，查询网关当前出口 IP 与国家/地区（固定上游，默认 `https://ipinfo.io/json`，部署期可用 `EGRESS_URL` 覆盖；进程内缓存 60 秒，不写 SQLite）。用于确认「美国出口才能取价」这一部署约束；日志只记国家，不记完整 IP。
- `GET /v1/web/search?provider=searxng&query=...`：通用网页发现，返回 `title`、`url`、`snippet`、`summary`、`published_at` 与上游排序信号（`engine`、`score`、`authority` 等）。`provider=searxng` 需配置 `SEARXNG_BASE_URL`；`provider=deepseek` 需配置 `DEEPSEEK_API_KEY`。结果只是发现层，不承诺结构化真值；空结果返回 `results: []` 与 `reason`。空结果与降级结果不写缓存；SearXNG 引擎全部不可用返回 503 `upstream_unavailable`，部分不可用标 `degraded` 并在 `sources[].error` 说明。可选 `question` 仅 `provider=deepseek` 支持（透传 `ori_question`）；`query.language_applied` 标明语言限定是否生效。`provider=auto` 在 SearXNG 故障时自动兜底 DeepSeek（需配置 `DEEPSEEK_API_KEY`）并标 `degraded`，SearXNG 正常但空结果不兜底。
- `GET /v1/fetch?url=https://...`：抓取单个 http(s) 页面并提取正文与元数据。只允许公网 80/443（每次 DNS 解析与每跳重定向复检，连接固定到已校验 IP），遵守 robots.txt，按 `FETCH_MAX_BYTES` 截断并标 `truncated`；404、超时、反爬页、无正文分别返回 `not_found`、`upstream_unavailable`、`access_blocked`、`parse_failed`，不会把 200 空壳当成功。

```bash
curl --oauth2-bearer "$RETRIEVAL_API_TOKEN" \
  "http://127.0.0.1:8000/v1/meta"

curl --oauth2-bearer "$RETRIEVAL_API_TOKEN" \
  "http://127.0.0.1:8000/v1/oss/search?provider=github&repository=fastapi/fastapi"

curl --oauth2-bearer "$RETRIEVAL_API_TOKEN" \
  "http://127.0.0.1:8000/v1/oss/search?provider=github&kind=releases&repository=fastapi/fastapi&limit=5"

curl --oauth2-bearer "$RETRIEVAL_API_TOKEN" \
  "http://127.0.0.1:8000/v1/oss/search?provider=github&kind=code&repository=encode/httpx&commit_sha=<40位SHA>&path=README.md"

curl --oauth2-bearer "$RETRIEVAL_API_TOKEN" \
  "http://127.0.0.1:8000/v1/oss/search?provider=osv&ecosystem=PyPI&package=requests&version=2.0.0"

curl --oauth2-bearer "$RETRIEVAL_API_TOKEN" \
  "http://127.0.0.1:8000/v1/oss/search?provider=deps.dev&ecosystem=PYPI&package=requests&version=2.31.0"

curl --oauth2-bearer "$RETRIEVAL_API_TOKEN" \
  "http://127.0.0.1:8000/v1/scholar/search?provider=openalex&query=retrieval%20augmented%20generation&open_access_only=true"

curl --oauth2-bearer "$RETRIEVAL_API_TOKEN" \
  "http://127.0.0.1:8000/v1/ecommerce/search?marketplace=amazon_us&asin=B0EXAMPLE1"

curl --oauth2-bearer "$RETRIEVAL_API_TOKEN" \
  "http://127.0.0.1:8000/v1/ecommerce/listing?marketplace=amazon_us&asin=B0EXAMPLE1"

curl --oauth2-bearer "$RETRIEVAL_API_TOKEN" \
  "http://127.0.0.1:8000/v1/egress"

curl --oauth2-bearer "$RETRIEVAL_API_TOKEN" \
  "http://127.0.0.1:8000/v1/web/search?provider=searxng&query=retrieval%20augmented%20generation&limit=5"

curl --oauth2-bearer "$RETRIEVAL_API_TOKEN" \
  "http://127.0.0.1:8000/v1/fetch?url=https%3A%2F%2Fexample.com%2F"
```

### 缓存、限流与任务契约

- 所有检索结果经 SQLite 缓存，按数据源分级 TTL：仓库 10 分钟、Release 5 分钟、commit 代码快照长期、OSV/deps.dev 1 小时、OpenAlex 24 小时、网页搜索 6 小时、抓取正文 24 小时、电商搜索与 listing 矩阵当日有效（到 UTC 零点）。
- 命中缓存时结果带 `cached: true`，`fetched_at` 保持原始抓取时间；条目过期且上游 429/5xx/超时时返回旧值，并同时标 `cached: true` 与 `stale: true`。404 与解析错误不会用旧值掩盖。
- 除 `/healthz` 外的端点默认限流 60 次/分钟（`RATE_LIMIT_PER_MINUTE`），超限返回 429 与 `Retry-After`；上游调用另有按 provider 的令牌桶（`UPSTREAM_RATE_LIMIT_PER_MINUTE`）。
- `CACHE_ENABLED=false` 可关闭缓存，`0` 可关闭对应限流。
- 同一个 SQLite 文件还保存 `jobs` 任务表，作为未来独立计算面 worker 的契约：幂等键、租约、重试次数与结果字段均已定义（见 [architecture.md](docs/architecture.md) 6.2 节）；worker 以拉取方式工作，不需要公网入站端口或独立域名。

### 电商 watchlist 每日任务（M2）

`python -m app.jobs.ecommerce_watchlist` 每天运行一次（cron / systemd timer），不做常驻循环，也不进入请求路径：

- 读取 `WATCHLIST_PATH`（默认 `config/watchlists.yaml`，格式见 [watchlists.example.yaml](config/watchlists.example.yaml) 的 `ecommerce.items`）；`enabled: false` 时直接退出。
- 逐 ASIN 采集并写入 `ecommerce_snapshots`（保留 90 天，超期自动清理）；与 API 共享当日缓存，同一 ASIN 当天不会重复直采上游。
- 与上次成功告知的价格比较 `page_price` / `promo_type` / `promo_text`；有变化发飞书变更卡片。首次运行以当时快照为基线（旧数据以上一快照初始化）且不告警；每 ASIN 每 24 小时最多 1 条同类告警（变更与无数据分别去重）。
- 采集失败发「无数据」卡片，不静默（上游不可用时回退的过期快照同样按失败处理，不写入历史）；最后发一张每日汇总卡片（商品、原价、促销、折后价、链接）。
- 飞书地址只放 `.env` 的 `LARK_WEBHOOK_URL`；未配置时任务照常采集与落库，只跳过推送。告警发送失败时快照照常落库，但通知基线停在上次成功告知的价格，下次运行会重试该变更。
- 退出码：`0` 全部采集且告警送达；`1` 有采集或告警失败；`2` watchlist 配置无法加载。便于 cron 监控。

```cron
# 每天 09:10（服务器本地时区）采集 watchlist 并推送汇总
10 9 * * * cd /opt/overseas-retrieval-hub && . .venv/bin/activate && python -m app.jobs.ecommerce_watchlist
```

### 版本与兼容

- 发布版本以 annotated tag `vX.Y.Z` 为唯一真源；`pyproject.toml`、`app/__init__.py` 与 retrieval-hub skill 的 `metadata.version` 必须与 tag 一致，交付前用 `python .agents/scripts/check_version.py` 校验；发布时加 `--tag vX.Y.Z` 校验 annotated tag 及 tag 树内版本。
- 发布顺序：变更先合并到 `main`，再在 `main` 上打 annotated tag 并推送；先打 tag 再 squash 合并会让 tag 指向分支 commit。
- 服务契约版本由 `GET /v1/meta` 的 `api_version` 声明，仅在 S2/S3 变更时递增；`/v1` 路径只做增量变更（新增端点、可选参数、响应字段），破坏性变更走 `/v2` 并保留至少 30 天迁移窗口。
- 废弃路径通过 `Deprecation`（RFC 9745）与 `Sunset`（RFC 8594）响应头声明；已退役路径返回 `426 endpoint_retired` 并携带 `upgrade_url`。
- 变更记录见 [CHANGELOG.md](CHANGELOG.md)；破坏性变更必须同时出现在 CHANGELOG 与 GitHub Release。

## VPS 试运行

当前实现可在小型 VPS（约 1～2 GB 内存）上做小范围试运行，但不建议直接作为公网生产服务暴露。完整步骤见[自托管部署指南](docs/self-hosting.md)。

```bash
python -m venv .venv && . .venv/bin/activate
python -m pip install -e .
cp .env.example .env   # 设置强随机 RETRIEVAL_API_TOKEN，建议同时配置 GITHUB_TOKEN 与 OPENALEX_MAILTO
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

- 只监听 `127.0.0.1`，前面用 Caddy/Nginx 终止 TLS 并反向代理，不要直接暴露 8000 端口。`deploy/` 提供 Caddyfile 与 systemd 样例，替换域名后即可使用。
- 用 systemd 托管并自动重启，配置日志轮转与 1–2 GB swap；样例已含 `MemoryMax=300M` 与 `CPUQuota`。
- 除 `/healthz` 外的端点都需要 Bearer Token，token 必须是强随机值；泄漏后可直接消耗上游配额。
- 已内置 SQLite 缓存与调用方限流：缓存默认开启，调用方默认 60 次/分钟，超限返回 429 与 `Retry-After`。`/v1/fetch` 已实现 SSRF 防护、robots、字节与正文上限；`/v1/rag/query` 尚未实现。

## 目标架构

```text
模型 / Agent / 业务后端
           │ HTTPS + API Token
           ▼
海外 VPS：Retrieval Gateway
├─ /v1/ecommerce/search
├─ /v1/ecommerce/listing
├─ /v1/egress
├─ /v1/oss/search
├─ /v1/scholar/search
├─ /v1/web/search
├─ /v1/fetch
└─ /v1/rag/query
           │
           ├─ 电商：官方 API / 合规商业数据 API
           ├─ 开源：GitHub、OSV、deps.dev
           ├─ 学术：OpenAlex、Crossref、Semantic Scholar、arXiv 等
           ├─ 通用网页：私有 SearXNG / 托管搜索 API
           └─ SQLite：缓存、任务、FTS5、可选 sqlite-vec
```

上图中除 `/v1/rag/query` 外均已实现；端点参数与枚举以 `GET /v1/meta` 为准。

## 文档导航

- [版本变更记录](CHANGELOG.md)
- [架构与资源约束](docs/architecture.md)
- [自托管部署指南](docs/self-hosting.md)
- [客户端接入与使用指南](docs/client-guide.md)
- [跨境电商需求采集指南](docs/ecommerce-intake.md)
- [学术研究需求采集指南](docs/academic-intake.md)
- [数据源选择和使用约束](docs/data-sources.md)
- [成本估算与成本控制](docs/costs.md)
- [实施路线与验收标准](docs/roadmap.md)
- [电商竞品价格监控设计](docs/ecommerce-monitoring.md)
- [亚马逊取价加固设计（M4）](docs/amazon-price-hardening.md)

配置样例位于 `config/`，三类场景的评测样例位于 `evals/`。真实密钥只放在本地 `.env`，不要提交到 Git。

## 预算摘要

以下为规划区间，不是服务商实时报价，不含模型生成费用和开发人力：

| 档位 | 新增月成本 | 适用范围 |
|---|---:|---|
| 验证版 | ¥0～170 | 免费官方 API、私有 SearXNG、SQLite，电商按量验证 |
| 低量实用版 | ¥170～500 | 电商 watchlist 日更，叠加历史价格或更高额度套餐 |
| 稳定商用版 | ¥500～2000+ | 更高调用量、月度数据套餐和搜索故障切换 |

电商数据调用量通常是最大的成本变量，购买前必须核对实时价格、套餐限制、缓存和展示条款。

## 目录

```text
.
├─ AGENTS.md                 # AI 编码 Agent 的项目指令（地图 + 硬规则）
├─ app/                      # FastAPI 服务：config、api、models、adapters、services、store、http_client、main
├─ config/                   # 数据源和 watchlist 样例
├─ deploy/                   # Caddyfile 与 systemd 部署样例
├─ docs/                     # 架构、数据源、成本和路线图
├─ CHANGELOG.md              # 版本变更记录（真源是 annotated tag）
├─ evals/                    # 电商、开源、学术评测样例
├─ tests/                    # 应用测试与 skill 规范、覆盖率门禁单测
├─ .agents/
│  ├─ skills/                # 16 个流程与规则资产 skill，按需加载
│  └─ scripts/               # secret_scan.py、coverage_gate.py、check_version.py
├─ .github/workflows/        # CI：lint、测试、覆盖率门禁与 gitleaks 扫描
├─ pyproject.toml            # ruff / pytest / coverage 配置
├─ requirements-dev.txt      # 开发期依赖
├─ .env.example              # 环境变量样例，不含真实密钥
└─ .gitignore
```

## AI 协作资产

本仓按业界通行做法维护 Agent 资产，而不是把规则堆进一个大文件：

| 资产 | 作用 | 加载方式 |
|---|---|---|
| `AGENTS.md` | 项目地图、12 条成对硬规则、3 张决策表、2 个编号流程 | 每次会话常驻（约 110 行） |
| `app/AGENTS.md` | FastAPI 实现层约束：分层、超时重试、SQLite、日志、测试 | 支持目录级指令的 agent 进入 `app/` 时自动加载，其余需手动指定 |
| `.agents/skills/` | 16 个 skill，遵循 [Agent Skills 规范](https://agentskills.io/specification)：`name` 与目录同名、`description` ≤1024 字符、正文 <500 行 | 按 `description` 触发或显式调用 |
| `.agents/scripts/secret_scan.py` | 发往远端的正文敏感信息闸门 | 手动 + 交付前必跑 |
| `.agents/scripts/coverage_gate.py` | 增量行覆盖率门禁（阈值 80%） | `dev-quality` skill 调用 |
| `.agents/scripts/check_version.py` | 版本一致性门禁（pyproject / app / skill / api_version / tag） | 交付前必跑，CI 同名步骤 |

技能分两类，不要混用：**流程类**（brainstorming / writing-plans / test-driven-development / systematic-debugging / verification-before-completion / dev-quality 等）规定"怎么做事"；**规则资产类**（python-standards / code-review-dimensions / security-check）提供"按什么标准判断"。技能索引与触发时机见 `AGENTS.md` 第 6 节。

本地质量门禁：

```bash
python -m pytest
ruff check . && ruff format --check .
python -m pytest --cov=app --cov-report=xml:coverage.xml
python .agents/scripts/coverage_gate.py --coverage coverage.xml
python .agents/scripts/check_version.py          # 校验 pyproject/app/skill 版本一致
python -m pytest tests/test_skills_format.py     # 校验 skill 是否仍符合规范
```

CI 与本地一致：`.github/workflows/ci.yml` 在 push 到 `main` 与 PR 上执行 `ruff check`、`ruff format --check`、版本一致性、`pytest` 与增量覆盖率门禁（覆盖率报告作为 artifact 保留 7 天）；`secret-scan` job 用 gitleaks 扫描本次 PR 提交与推送区间，手动触发（`workflow_dispatch`）时扫描全历史。`.gitleaks.toml` 仅豁免测试夹具中的固定假值 `test-token` 与 `testtoken123`，不再按路径整文件放行。

`.agents/skills/` 中的部分流程 skill 改编自 [obra/superpowers](https://github.com/obra/superpowers)（MIT），其余为适配本仓场景重写；`.agents/scripts/secret_scan.py` 沿用同类规则集并补入 GitHub 令牌形态。

## 许可证

[MIT](LICENSE)
