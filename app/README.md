# 应用目录

FastAPI 服务实现区。当前提供 GitHub 仓库、Release 与按 commit SHA 的代码检索，OSV 漏洞与 deps.dev 包查询，OpenAlex 学术检索，Amazon 公开页价格快照，以及通用网页搜索与受控抓取；其余学术数据源与 `/v1/rag/query` 尚未接入。

```text
app/
├── api/          # 路由与依赖：health、oss、scholar、ecommerce、web、Bearer 鉴权与调用方限流
├── services/     # 编排：按 provider 组装响应信封，caching 负责缓存语义
├── adapters/     # 上游适配器：github、osv、deps_dev、openalex、amazon_page、searxng、deepseek_search、web_fetch
├── store/        # SQLite：schema 迁移、TTL 缓存、jobs 任务队列
├── models/       # pydantic 模型：健康检查、错误信封、检索结果与任务契约
├── config.py     # 环境变量与 .env 配置
├── errors.py     # 稳定错误码与 ApiError
├── rate_limit.py # 调用方与上游令牌桶
├── url_guard.py  # /v1/fetch 的 SSRF 防护与 DNS 固定
├── http_client.py # 进程级 httpx.AsyncClient 与重试策略
├── logging_config.py # JSON 结构化日志
└── main.py       # 应用工厂、request_id 中间件、错误映射
```

启动与端点说明见 [README.md](../README.md)。后续按 [实施路线](../docs/roadmap.md) 增加其余学术数据源适配器与 `/v1/rag/query`。
