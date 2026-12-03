# 应用目录

FastAPI 服务实现区。当前提供 GitHub 仓库、Release 与按 commit SHA 的代码检索，OSV 漏洞与 deps.dev 包查询，以及 OpenAlex 学术检索；电商与其余学术数据源尚未接入。

```text
app/
├── api/          # 路由与依赖：health、oss、scholar、Bearer 鉴权
├── services/     # 编排：oss、scholar 服务按 provider 组装响应信封
├── adapters/     # 上游适配器：github、osv、deps_dev、openalex
├── models/       # pydantic 模型：健康检查、错误信封、OSS 与学术结果
├── config.py     # 环境变量与 .env 配置
├── errors.py     # 稳定错误码与 ApiError
├── http_client.py # 进程级 httpx.AsyncClient 与重试策略
├── logging_config.py # JSON 结构化日志
└── main.py       # 应用工厂、request_id 中间件、错误映射
```

启动与端点说明见 [README.md](../README.md)。后续按 [实施路线](../docs/roadmap.md) 增加电商与其余学术数据源适配器。
