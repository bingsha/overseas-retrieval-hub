# Changelog

本文件记录对调用方可见的服务契约与 skill 制品变更。版本号的唯一真源是 git annotated tag
`vX.Y.Z`；CHANGELOG 标题只跟随 tag，不决定版本。

## [0.3.1] - 2026-12-11

### Added

- `retrieval-hub` skill 新增 “When to use this skill” 章节：给出触发场景、问题类型到
  端点的路由表（结构化端点优先于发现层），以及不应调用的边界（本地文件、无需溯源、
  需登录/付费或绕过反爬的内容、同一 URL 重复抓取）。修复客户端 Agent 拿不到仓库
  `docs/` 中“结构化 API 优先、发现层只做发现”原则的问题。

## [0.3.0] - 2026-12-11

### Added

- `GET /v1/ecommerce/listing`：父 ASIN 的变体矩阵（维度顺序、子 ASIN 与维度取值），
  不返回价格；无矩阵数据或结构不符返回 `parse_failed`，当日缓存与 `refresh` 语义同 search。
- `retrieval-hub` skill：契约检查改为三向版本对比——`api_version` 高于 skill 时要求重装
  （破坏性变更），`service_version` 高于 skill 时建议重装（S1 能力发布，如网页发现与
  受控抓取），低于 skill 时提示服务器落后；修复“S1 发布永不触发 skill 更新提示”的缺口。
- `GET /v1/egress`：需鉴权的出口自检，返回出口 IP、国家/地区与采集时间；
  固定上游（可用 `EGRESS_URL` 覆盖）、进程内 60 秒缓存，不写 SQLite，日志只记国家。
- 电商快照新增顶层 `availability`（`in_stock | ship_blocked | unknown`，默认 `unknown`），
  `field_status` 值域不变；SQLite schema 升级到 v4，旧行与旧通知 payload 仍可读取。
- `GET /v1/web/search` 新增 `provider=auto`（目标态编排）：SearXNG 优先，引擎故障、
  限流或超时时自动兜底 DeepSeek（需配置 `DEEPSEEK_API_KEY`），兜底响应标
  `degraded=true` 并在 `sources` 说明各上游状态；SearXNG 正常但空结果不兜底；
  配置缺失时错误信息明确提示缺失项，不静默降级。
- `GET /v1/web/search` 新增可选参数 `question`（仅 `provider=deepseek`，透传上游
  `ori_question`）；响应 `query` 新增 `language_applied` 与 `question` 回显，
  `language_applied=false` 表示因 128 字符上限省略了 `lang:` 算子。
- `GET /v1/web/search`：通用网页发现，支持 `provider=searxng`（`SEARXNG_BASE_URL`）
  与 `provider=deepseek`（`DEEPSEEK_API_KEY`）；结果保留标题、URL、摘要、发布时间
  与上游排序信号，6 小时缓存，空结果带 `reason`。
- `GET /v1/fetch`：受控抓取单页并提取正文。实现 SSRF 防护（公网校验、端口白名单、
  逐跳重定向复检、DNS 固定）、robots、字节/正文/重定向上限与正文质量判定；
  404、超时、反爬页、无正文分别返回 `not_found`、`upstream_unavailable`、
  `access_blocked`、`parse_failed`，24 小时缓存。

### Changed

- 亚马逊取价加固：200 响应只有「存在 `productTitle` + 未命中验证码/中间页特征」才算有效页，
  否则返回 503 `access_blocked` 并当日熔断；页面 ASIN 不符、价格币种非 USD、响应超字节上限
  返回 502 `parse_failed`，不给错价；适配器改为流式读取并按 `HTTP_TIMEOUT_SECONDS` 控制总预算。
- 网页搜索缓存与降级语义：空结果与降级结果不再写入缓存；SearXNG
  `unresponsive_engines` 非空且无结果时返回 503 `upstream_unavailable`
  （引擎故障，不是无匹配），仍有结果时标 `degraded=true` 并在
  `sources[].error` 列出不可用引擎。
- 飞书电商提醒卡片改为分栏布局：每日汇总按商品左右分栏、异常独立分区，
  变更卡按涨跌配色；长标题不再挤压价格列。
- 健康探针告警改为飞书交互卡片，新增 `orh-health-probe --test` 接入验证；
  探测与告警以 `/readyz` 为准，`/healthz` 仅用于存活与版本核对。

### Docs

- 文档整理（2026-12-10）：部署形态与操作手册合并为 `docs/self-hosting.md`；
  实测基线与实施计划移出仓库；机器规格统一表述为「资源受限的小型 VPS」；
  修正端点实现状态、成本档位与测试清单；补充评测方法章节。
- 电商数据源核验（2026-12-10）：PA-API 5.0 已由 Creators API 取代，补充联盟
  API 的 180 天/30 天成交门槛、IP License 与 Agent Terms 限制、24 小时缓存
  上限，以及卖家运营分析用途不可用的结论；同步更新电商监控设计与成本预算
  （Keepa €49/月、Rainforest $23/月、DataForSEO 按量）。
- 新增亚马逊取价加固设计（M4）：逐条评估外部同类应用的取价方案，定义页面有效性判定、
  `availability` 快照字段、币种与页面 ASIN 守卫、listing 变体矩阵端点与
  `/v1/egress` 出口自检；apex 价格源与结构化 Deal 徽章待真实样本后实施。

## [0.2.0] - 2026-12-07

### Added

- `GET /v1/meta`：机器可读契约，返回 `api_version`、`service_version`、端点参数、
  条件必填说明与枚举取值。
- `/v1/ecommerce/search`（Amazon US 公开页价格快照，当日缓存与熔断）与每日
  watchlist 任务（快照留存 90 天、变更检测、飞书提醒与汇总），合并自 #5。
- 弃用与退役机制：登记的路径自动附带 `Deprecation`（RFC 9745）与 `Sunset`（RFC 8594）
  响应头；退役路径返回 `426`、错误码 `endpoint_retired` 与 `upgrade_url`。
  当前登记表为空，机制已就绪。
- `.agents/scripts/check_version.py`：校验 pyproject、`app.__version__` 与 skill
  `metadata.version` 一致；发布时可用 `--tag vX.Y.Z` 追加校验 git tag。
- skill frontmatter 新增 `metadata.version` 与 `metadata.api_version`，离线也能回答
  当前副本版本与所需契约版本。

### Changed

- retrieval-hub skill 规则 8 改为以 `/v1/meta` 为权威契约，不再硬编码端点实现状态；
  新增规则 9：400/422 参数错误时先查 meta 再重试。

### Docs

- README、client-guide、architecture、deploy-guide 同步契约端点、版本策略与
  tag 固定升级流程。

## [0.1.0] - 2026-12-07

### Added

- 首个受管基线：`/v1/oss/search`（GitHub、OSV、deps.dev）、`/v1/scholar/search`
  （OpenAlex）与 `/v1/health`，含 SQLite TTL 缓存、调用方与上游限流、任务队列契约。
