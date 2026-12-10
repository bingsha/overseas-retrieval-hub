# 数据源设计

数据源选择遵循“官方及结构化 API 优先，通用搜索补充”的原则。下列链接用于核对官方接入方式；账号资格、配额、价格和服务条款可能变化，实施及采购时应重新确认。

## 1. 跨境电商

| 需求 | 候选来源 | 适用边界 |
|---|---|---|
| 自己店铺的订单、Listing、库存 | [Amazon SP-API](https://developer-docs.amazon.com/sp-api/) | 需要卖家授权，不是公共竞品数据接口 |
| 联盟商品信息 | [Amazon Product Advertising API](https://webservices.amazon.com/paapi5/documentation/) | 需要账号资格，并遵守展示、价格和缓存条款 |
| 历史价格与排名 | [Keepa](https://keepa.com/#!api) | 商业数据源，按 token、套餐及覆盖站点核算 |
| 当前商品、搜索结果与评论字段 | [Rainforest API](https://www.rainforestapi.com/)、[DataForSEO](https://dataforseo.com/)、[SerpApi](https://serpapi.com/) | 商业服务，需比较字段、成功率、额度和条款 |
| 行业资讯与普通网页发现 | [SearXNG](https://github.com/searxng/searxng) 或托管搜索 API | 负责发现 URL，不保证稳定的商品结构化字段 |

初期只维护明确的 ASIN/关键词 watchlist，不做 Amazon 全站采集，也不把通用搜索摘要当作权威商品数据。

建议保留以下公共字段：

```text
marketplace, asin, title, brand, price, currency, availability,
rating, review_count, rank, seller_count, source, source_url,
captured_at, fetched_at
```

`marketplace`、`currency` 和 `captured_at` 不可省略。价格缺失应返回 `null` 和明确状态，不应猜测为 0。不同站点的同 ASIN 不应直接合并。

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
- 保留托管搜索 API 作为可选故障切换，但不同时无节制调用所有上游；
- 不用它绕过验证码或访问限制。

### 托管搜索 API

可从 Brave Search API、Tavily、Exa、SerpApi 或其他合规服务中按当前套餐选择。不要默认依赖已退役的 Bing Search APIs。统一设置查询语言、地区和时间范围，并记录实际上游，避免不同模型得到不可比较的结果。

当前已接入 DeepSeek Search API（`provider=deepseek`，`POST https://api.deepseek.com/v1/tools/search`）：按成功请求计费（$0.75/1000 次），官方契约返回 `title`、`url`、`snippet`、`summary`、`date`、`authority` 与 `rerank_score`；注意 Run B 经 外部工具 插件实测只见 `url/title/snippet/summary/date`（见 baseline §8.5.1），适配器对 `authority`/`rerank_score` 缺失按 `null` 容忍。基准显示它适合“找到官方页面”，不适合替代结构化 API；电商价格链路不要使用。详见 [baseline-2026-12-10.md](baseline-2026-12-10.md) 第 8 节。

### 抓取与清洗

普通网页使用 HTTPX 获取，正文提取优先利用 JSON-LD、OpenGraph、canonical 与页面内嵌结构化数据。当前实现使用 BeautifulSoup + 标准库解析器（小型 VPS 镜像未安装 Trafilatura）；正文过短、反爬页与 JS 校验页分别以 `parse_failed` / `access_blocked` 失败，不返回 200 空壳。只有少量抓取失败且确有必要的 URL 才交给独立渲染服务。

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
- 数据地区、语言、历史深度和更新频率；
- 超时、重试、降级和缓存策略；
- 一组可重复执行的评测样例。
