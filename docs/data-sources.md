# 数据源设计

数据源选择遵循“官方及结构化 API 优先，通用搜索补充”的原则。下列链接用于核对官方接入方式；账号资格、配额、价格和服务条款可能变化，实施及采购时应重新确认。

## 1. 跨境电商

| 需求 | 候选来源 | 适用边界 |
|---|---|---|
| 自己店铺的订单、Listing、库存、定价 | [Amazon SP-API](https://developer-docs.amazon.com/sp-api/) | 仅限已授权卖家账号自己的数据；需 Professional 卖家账号且为主账号用户；API 无调用费，卖家月费另计 |
| 联盟商品信息 | [Amazon Creators API](https://affiliate-program.amazon.com/creatorsapi/docs/)（PA-API 5.0 后继） | 需 final acceptance 与联盟成交资格；禁止聚合、分析、提取、改用途，禁止供卖家或其工具使用；内容缓存 ≤ 24 小时 |
| 历史价格与排名 | [Keepa](https://keepa.com/#!api) | 商业数据源，€49/月起（20 tokens/min），按 token、套餐及覆盖站点核算 |
| 当前商品、搜索结果与评论字段 | [Rainforest API](https://www.rainforestapi.com/)、[DataForSEO Amazon](https://dataforseo.com/amazon-product-api)、[SerpApi](https://serpapi.com/) | 商业服务；Rainforest $23/月起（500 credits），DataForSEO $0.0015～0.005/页、最低充值 $50 |
| 行业资讯与普通网页发现 | [SearXNG](https://github.com/searxng/searxng) 或托管搜索 API | 负责发现 URL，不保证稳定的商品结构化字段 |

初期只维护明确的 ASIN/关键词 watchlist，不做 Amazon 全站采集，也不把通用搜索摘要当作权威商品数据。

Listing 页只用于输出**变体矩阵**（父 ASIN、维度顺序与每个子 ASIN 的维度取值），不返回价格；矩阵仅对明确父 ASIN 展开，不自动扩充 watchlist，价格仍需逐个 ASIN 按当日缓存采集。无矩阵数据或结构不符时返回 `parse_failed`，不用笛卡尔积生成不存在的变体组合。

建议保留以下公共字段：

```text
marketplace, asin, title, brand, price, currency, availability,
rating, review_count, rank, seller_count, source, source_url,
captured_at, fetched_at
```

`marketplace`、`currency` 和 `captured_at` 不可省略。价格缺失应返回 `null` 和明确状态，不应猜测为 0。不同站点的同 ASIN 不应直接合并。

### 1.1 Amazon 联盟 API 核验结论（2026-12-10）

针对“注册 Amazon Associates 后用 API 零成本拿商品数据”这一路径，逐条核对官方文档后结论如下：

| 说法 | 核验结果 | 依据 |
|---|---|---|
| Associates 注册免费，需公开可访问的站点/社媒/App、原创内容，并申报所有挂链渠道 | 基本属实 | [Associates 帮助：申请审核流程](https://affiliate-program.amazon.com/help/node/topic/G8TW5AE9XL2VX9VM)；隐私政策与电话验证按申请流程执行 |
| 180 天内需 3 笔合格销售才能转正，个人订单不算，按独立订单计（同一单多件算一笔） | 基本属实 | 同上：官方明示 3 笔/180 天且 personal orders 不合格；按订单而非件数计为第三方资料一致口径，官方未逐字说明 |
| 未达标会被撤回申请，需重新申请 | 基本属实 | 官方表述为申请可被撤回，之后需重新申请 |
| 申请当天即可出链接（provisional） | 通常成立，非官方承诺 | 申请与审核流程说明 |
| API 门槛是“已 final acceptance + 过去 30 天 ≥10 笔合格销售” | 属实；网传“3 笔”是 PA-API 5.0 旧规 | [Creators API 前置条件](https://affiliate-program.amazon.com/creatorsapi/docs/en-us/introduction) |
| PA-API 5.0 已废弃，旧端点返回 403，改为 OAuth 2.0 的 Creators API | 属实 | [PA-API 5 弃用公告](https://affiliate-program.amazon.com/creatorsapi/docs/en-us/paapiv5-deprecation) |
| 新凭证 1 TPS / 8,640 TPD，随已发货销售额增长、最高 10 TPS；连续 30 天无合格销售失权，发货后 2 天内恢复 | 属实 | [Creators API API Rates](https://affiliate-program.amazon.com/creatorsapi/docs/en-us/concepts/api-rates) |
| 每个店铺最多 2 个应用、每个应用 2 组凭证；仅主账号可创建 | 属实 | [Register for Creators API](https://affiliate-program.amazon.com/creatorsapi/docs/en-us/onboarding/register-for-creators-api) |
| 凭证 Secret 只显示一次 | 基本属实 | 官方要求创建时立即保存，未承诺可再次查看 |
| 卖家用于评分、关键词、广告等运营分析违反 IP License | 属实 | 现行 [Program Policies](https://affiliate-program.amazon.com/help/operating/policies) 的 Usage Requirements：未经书面批准，不得为聚合、分析、提取、改用途访问 Creators API/PA API，也不得用于供 Amazon 卖家使用的软件或应用 |
| SP-API 免费，但只能拿已授权店铺自己的数据，拿不到竞品 | 基本属实 | [SP-API 私有开发者接入](https://developer.amazonservices.com/start/getting-started-for-private-developers)；需 Professional 卖家账号（$39.99/月），API 本身无调用费 |

条款编号说明：被引作 `2(c)(v)` 的聚合/分析禁令，在现行美国版中为 Usage Requirements 第 (e) 项（2025-11-27 生效、2026-04-14 更新），欧盟版对应 `1(c)(v)`；编号随版本与地区变化，实体内容一致。现行版本还把“直接训练或微调机器学习/基础模型”一并列入禁止用途。

### 1.2 对卖家竞品监控场景的结论

- **联盟 API 不是“有账号就能零成本用”**：分析用途本身命中禁令，且 API 资格要求联盟侧真实成交（30 天 10 笔），对卖家是额外的联盟运营成本与持续义务。
- **即使有权限也不能做历史价格库**：Product Advertising Content 缓存上限 24 小时（图片不可缓存，仅可存链接 24 小时；ASIN 可长期保存），无法支撑 90 天快照；历史价格必须用 Keepa 一类授权历史数据源。
- **SP-API 合规但不解决竞品**：只覆盖已授权店铺的 listing、销售、库存等自有数据。
- **竞品监控只剩两类现实选项**：商业数据源（Keepa / Rainforest / DataForSEO），或低量公开页验证并明确接受 ToS 风险（见 [ecommerce-monitoring.md](ecommerce-monitoring.md) 第 7 节）。
- **Agent 条款单独生效**：2025-11-27 起 Program Policies 新增 Agent Terms，代表用户自主或半自主访问 Program Content 的软件必须明确标识并满足透明度与同意要求。若未来以 Agent 网关接联盟内容，需同时满足该条款；本仓当前不接联盟内容。

## 2. 开源项目

| 来源 | 用途 | 接入注意事项 |
|---|---|---|
| [GitHub REST](https://docs.github.com/rest) / [GraphQL](https://docs.github.com/graphql) | 仓库、Issue、Release、提交、文件与代码搜索 | 使用 Token 提高配额；遵循速率限制；保存 ETag |
| [OSV](https://google.github.io/osv.dev/api/) | 已知开源漏洞 | 保存漏洞 ID、受影响版本和修复版本 |
| [deps.dev](https://docs.deps.dev/api/) | 包元数据、依赖和许可证信息 | 以包生态、名称和版本共同定位 |
| SearXNG / 托管搜索 | 技术文章、迁移经验和社区讨论 | 与官方仓库数据分开标注可信度 |

归档规则：

- 只归档 watchlist 中的仓库，不全量镜像 GitHub；
- 仓库元数据、文档和代码分别建模；
- 文档优先索引 README、`docs/` 和 Release Notes；
- 代码 chunk 必须绑定 `commit_sha` 和文件路径，引用优先使用带 SHA 的永久链接；
- 大型 monorepo 按目录或包筛选，不完整入库；
- 许可证结论保留来源，不把自动提取结果当作法律意见。

## 3. 学术研究

建议按查询目的组合以下来源，而不是为每次请求无差别调用全部服务：

| 来源 | 主要用途 |
|---|---|
| [OpenAlex](https://docs.openalex.org/) | 论文、作者、机构、主题与引用关系 |
| [Crossref](https://www.crossref.org/documentation/retrieve-metadata/rest-api/) | DOI 与出版元数据校准 |
| [Semantic Scholar](https://api.semanticscholar.org/api-docs/) | 摘要、参考文献和引用网络补充 |
| [arXiv API](https://info.arxiv.org/help/api/) | 预印本及版本信息 |
| [Unpaywall](https://unpaywall.org/products/api) | 合法开放获取全文链接，通常需要提供联系邮箱 |
| [Europe PMC](https://europepmc.org/RestfulWebService) / [PubMed](https://www.ncbi.nlm.nih.gov/books/NBK25501/) | 生物医学领域补充 |

去重优先级：

```text
DOI > arXiv ID > OpenAlex ID > 规范化标题 + 年份
```

DOI 应先规范化大小写、URL 前缀和空白；预印本与正式发表版本可以关联，但不能无提示地视为同一版本。引用中保留 DOI 或 arXiv URL、版本和获取时间。

只保存元数据、摘要和合法开放全文，不绕过付费墙。简单 PDF 可低并发使用 `pypdf`；复杂解析放到工作站或独立机器。作者个人信息只处理公开学术元数据，不做无关画像。

## 4. 通用网页搜索与正文提取

### SearXNG

[SearXNG](https://docs.searxng.org/) 是元搜索引擎，没有自己的全网索引，仍依赖上游搜索服务。数据中心 IP 可能遇到限流、空结果或验证码，因此：

- 仅用于个人或小团队低并发场景；
- 私有部署并配置多个可用上游；
- JSON 输出按官方配置显式启用；
- 记录每个上游的成功率与延迟；
- 托管搜索 API 由调用方通过 `provider` 显式选择，或用 `provider=auto` 在 SearXNG
  故障时自动兜底 DeepSeek（需配置 `DEEPSEEK_API_KEY`）；不同时无节制调用所有上游；
- 不用它绕过验证码或访问限制。

### 托管搜索 API

可从 Brave Search API、Tavily、Exa、SerpApi 或其他合规服务中按当前套餐选择。不要默认依赖已退役的 Bing Search APIs。统一设置查询语言、地区和时间范围，并记录实际上游，避免不同模型得到不可比较的结果。

当前已接入 DeepSeek Search API（`provider=deepseek`，`POST https://api.deepseek.com/v1/tools/search`）：按成功请求计费（$0.75/1000 次），官方契约返回 `title`、`url`、`snippet`、`summary`、`date`、`authority` 与 `rerank_score`；实测部分调用方式只返回 `url/title/snippet/summary/date`，适配器对 `authority`/`rerank_score` 缺失按 `null` 容忍。实测显示它适合"找到官方页面"，不适合替代结构化 API；电商价格链路不要使用。

### 抓取与清洗

普通网页使用 HTTPX 获取，正文提取优先利用 JSON-LD、OpenGraph、canonical 与页面内嵌结构化数据。当前实现使用 BeautifulSoup + 标准库解析器（运行镜像未安装 Trafilatura）；正文过短、反爬页与 JS 校验页分别以 `parse_failed` / `access_blocked` 失败，不返回 200 空壳。只有少量抓取失败且确有必要的 URL 才交给独立渲染服务。

## 5. 来源优先级与降级

- 已知对象查询：优先对象所属官方 API，例如已知 GitHub 仓库或 DOI；
- 开放发现：先垂直索引，再通用网页搜索；
- 动态商业字段：选择合规结构化数据源，并返回采集时间；
- 上游限流：优先返回带明确标记的有效缓存，不隐瞒数据年龄；
- 多个来源冲突：保留各来源值及时间，不静默覆盖，也不自动选择价格最高或最低者。

## 6. 接入前检查清单

每增加一个数据源，应记录：

- 官方文档、认证方式、配额和速率限制；
- 商业价格、计费单位和失败请求是否收费；
- 允许保存的字段、缓存时长、署名和展示要求；
- 使用方限制（是否禁止卖家或竞品分析用途、是否需书面预先批准）；
- 是否属于 Agent 访问、是否触发平台 Agent Terms；
- 数据地区、语言、历史深度和更新频率；
- 超时、重试、降级和缓存策略；
- 一组可重复执行的评测样例。
