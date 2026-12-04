# app/AGENTS.md

本目录是 FastAPI 服务的实现区（当前仅有占位说明）。下面是与根 `AGENTS.md` 互补的**实现层约束**：根文件讲边界，这里讲怎么写。

## 分层

```text
app/
├── api/          # 路由：只做参数校验、鉴权、错误映射，不写业务逻辑
├── services/     # 编排：选源、降级、合并、排序、缓存读写
├── adapters/     # 单个上游的请求与解析，一个来源一个文件
├── models/       # pydantic 模型：请求、响应、内部结构
└── store/        # SQLite：schema、FTS5、迁移脚本
```

规则：路由不得 import 具体适配器；适配器不得 import 服务层；跨层调用只经模型。

## 网络

- 全进程复用一个 `httpx.AsyncClient`，在 lifespan 里创建与关闭；禁止每请求新建。
- 超时从 `HTTP_TIMEOUT_SECONDS` 读，连接超时 ≤ 总超时；重试最多 2 次、带退避、只对幂等的 429/5xx/超时重试。
- 抓取字节数上限当前尚未实现（阶段 2 随 `/v1/fetch` 落地）；实现时读 `FETCH_MAX_BYTES`，超过即截断并标记，不整包读入内存。
- 并发受 `FETCH_CONCURRENCY` 约束（小型 VPS 上默认 2，不要擅自调高）。

## 数据

- SQLite：连接按请求创建并关闭，开 WAL；写操作显式事务，不依赖自动提交。
- Schema 变更必须带迁移脚本，禁止运行时 `ALTER` 猜字段。
- 每条落库记录必须有 `source_url`、`fetched_at`（UTC, ISO 8601）、`source_id`；缺一个即视为脏数据。
- 缓存命中要能区分新鲜与过期：过期走回源，回源失败可返回旧值但必须标 `cached: true` 与 `stale: true`。

## 响应与错误

- 统一响应信封，字段名固定，不为单个来源加特例字段。
- 上游错误不得直接透传：映射成本仓错误码，同时保留 `upstream_status` 供排查。
- 部分成功必须显式：`degraded` / `partial` 二者之一为真时必须附 `sources` 明细（哪些成功、哪些失败及原因）。
- 空结果不是错误：返回 `results: []` 并给出 `reason`（无匹配 / 全部上游失败）。

## 代码与日志

- 用 `logging`，级别读 `LOG_LEVEL`；禁止 `print`。
- 日志不得出现 token、API key、完整带凭证 URL；打印 URL 前先脱敏 query。
- 单文件超过 400 行先拆模块，不靠注释分节硬撑。

## 测试

- `pytest` + `httpx.MockTransport` 或 `respx` 模拟上游，测试一律不联网。
- 每个适配器至少三条用例：正常响应、缺字段、上游 429/5xx。
- 每个降级分支至少一条用例；没有用例的降级路径视为未实现。
