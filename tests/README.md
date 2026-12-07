# 测试目录

现有测试：

| 文件 | 覆盖内容 |
|---|---|
| `conftest.py` | 测试用 `Settings`：固定假令牌、`ERROR` 日志级别、不读取 `.env` |
| `test_config.py` | 配置默认值、`RETRIEVAL_API_TOKEN` 别名、令牌脱敏、数值边界与日志级别校验 |
| `test_health.py` | `/healthz` 公开探活、`/readyz` 的 SQLite 可读与缓存开关检查、`/v1/health` 鉴权通过/拒绝、未配置令牌失败关闭、request_id 回传、HTTP 客户端生命周期 |
| `test_logging.py` | JSON 日志字段、请求 ID 关联、访问字段、handler 幂等 |
| `test_github_adapter.py` | GitHub 适配器仓库字段映射、令牌按需发送、404、429 重试、403 限流、5xx、超时、非 JSON、301 同源跟随与跨域拒绝；Release 列表映射与空列表；文件内容与永久链接、目录/二进制/缺字段 |
| `test_osv_adapter.py` | OSV 适配器请求构造、漏洞与修复版本映射、空结果不伪造、缺 ID、429 不重试、5xx、超时、非 JSON |
| `test_deps_dev_adapter.py` | deps.dev 适配器版本与依赖映射、生态归一、作用域包编码、不支持生态、缺字段、404、429、5xx、超时、非 JSON |
| `test_oss_api.py` | `/v1/oss/search` 鉴权、provider/kind/参数校验、GitHub 仓库/Release/代码、OSV、deps.dev 成功响应、空结果 `reason` 与上游错误映射 |
| `test_openalex_adapter.py` | OpenAlex 适配器查询参数、字段映射、DOI 归一与去重、OA 链接校验、缺字段、429、5xx、超时、非 JSON |
| `test_scholar_api.py` | `/v1/scholar/search` 鉴权、provider/query/limit 校验、成功响应、空结果 `reason` 与限流映射 |
| `test_cache_store.py` | SQLite 缓存读写、TTL 过期判定、upsert 覆盖与永久条目 |
| `test_cache_api.py` | 缓存命中/过期回源/上游失败 stale 回退、缓存禁用、OSS 与学术结果反序列化 |
| `test_jobs.py` | 任务队列幂等入队、租约领取与过期重租、完成与失败重试 |
| `test_rate_limit.py` | 令牌桶容量与补充、调用方分桶、429 与 `Retry-After`、上游节流 |
| `test_review_regressions.py` | 路径穿越、429/401/404 映射、OSV 分页与 range、deps.dev 降级、缓存键与租约回归 |
| `test_api_contract.py` | `/v1/meta` 契约声明、参数与 OpenAPI/路由双向一致、`Deprecation`/`Sunset` 头、426 退役与 Link、UTC 校验与归一 |
| `test_check_version.py` | 版本门禁脚本的 frontmatter 解析（嵌套/重复键）、版本与 api_version 不一致时的退出码 |
| `test_skills_format.py` | `.agents/skills/` 是否符合 Agent Skills 规范：frontmatter 字段与长度、`name` 与目录同名、正文行数、引用可达且不超过一层、无嵌套 skill |
| `test_coverage_gate.py` | `.agents/scripts/coverage_gate.py` 的 Cobertura 解析、路径归一、改动行计算 |

```bash
python -m pytest        # 全部
```

后续实现开始后，测试应覆盖统一响应 schema、缓存与限流、数据源错误映射、DOI 和 URL 去重、commit SHA 永久链接，以及 `/fetch` 的 SSRF 和重定向防护。测试不得依赖 `.env` 中的真实密钥；上游 HTTP 响应默认使用脱敏录制数据或模拟对象（`respx` / `httpx.MockTransport`）。
