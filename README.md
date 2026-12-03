# Overseas Retrieval Hub

面向跨境电商、开源项目查询和学术研究的轻量海外检索网关。目标是在一台已有的 1 核 1 GB 海外 VPS 上，为不同模型和业务后端提供一致、可缓存、可追溯的检索结果。

> 当前状态：设计阶段。仓库目前包含架构、数据源、预算、配置和评测样例，尚未实现可调用的 API 服务。

## 建设原则

- 官方及结构化 API 优先，通用网页搜索负责发现与补充。
- 实时搜索与固定来源 RAG 分离，不把所有网页都写入向量库。
- SQLite FTS5 优先；确有关键词检索不足时，再增加 sqlite-vec 和外部 Embedding。
- LLM、Embedding、复杂 PDF 解析和 JS 渲染默认放在 VPS 外。
- 所有结果保留来源 URL、获取时间和必要的版本信息，不把缓存数据描述为实时数据。
- 不抓取需要绕过验证码、付费墙或访问控制才能获得的数据。

## 目标架构

```text
模型 / Agent / 业务后端
           │ HTTPS + API Token
           ▼
海外 VPS：Retrieval Gateway
├─ /v1/ecommerce/search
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

上述端点是设计目标，不代表当前已经提供这些接口。

## 文档导航

- [架构与资源约束](docs/architecture.md)
- [数据源选择和使用约束](docs/data-sources.md)
- [成本估算与成本控制](docs/costs.md)
- [实施路线与验收标准](docs/roadmap.md)

配置样例位于 `config/`，三类场景的评测样例位于 `evals/`。真实密钥只放在本地 `.env`，不要提交到 Git。

## 预算摘要

以下为规划区间，不是服务商实时报价，不含模型生成费用和开发人力：

| 档位 | 新增月成本 | 适用范围 |
|---|---:|---|
| 验证版 | ¥0～100 | 免费官方 API、私有 SearXNG、SQLite，电商仅做低量验证 |
| 低量实用版 | ¥100～500 | 增加低量电商结构化数据和少量托管搜索 |
| 稳定商用版 | ¥500～2000+ | 更高调用量、月度数据套餐和搜索故障切换 |

电商数据调用量通常是最大的成本变量，购买前必须核对实时价格、套餐限制、缓存和展示条款。

## 目录

```text
.
├─ app/                      # 预留给后续 FastAPI 实现
├─ config/                   # 数据源和 watchlist 样例
├─ docs/                     # 架构、数据源、成本和路线图
├─ evals/                    # 电商、开源、学术评测样例
├─ tests/                    # 预留给后续可运行测试
├─ .env.example              # 环境变量样例，不含真实密钥
└─ .gitignore
```

## 许可证

[MIT](LICENSE)
