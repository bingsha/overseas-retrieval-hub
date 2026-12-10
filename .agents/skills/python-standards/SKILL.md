---
name: python-standards
description: 本仓 Python 编码基线：类型注解、异步与阻塞、httpx 超时重试、SQLite 参数化、SSRF 校验、pytest 约定。写或改 Python 代码前加载。
license: MIT
metadata:
  origin: adapted for this repo
---

# Python 编码基线

适用于本仓全部 Python 代码（目标 Python 3.12+，FastAPI + httpx + sqlite3 + pydantic v2 + pytest + ruff）。

规则按"问题 → 做法"成对给出，能被执行检查的以工具为准，不靠自觉。

## 1. 类型与结构

- 所有公开函数必须有参数与返回注解；文件头加 `from __future__ import annotations`。
- 禁止用 `Any` 逃逸类型检查；确实无法表达时用 `TypedDict` / `Protocol` 并写注释说明原因。
- 单文件 ≤ 400 行、单函数 ≤ 50 行；超了就拆，不靠注释分节硬撑。
- 禁止循环导入的"延迟 import"补丁；把共享类型下沉到 `models/`。

## 2. 异步与阻塞

本仓跑在资源受限的小型 VPS 上，**一个阻塞调用就能拖垮整个进程**：

- 禁止在 `async def` 里做同步阻塞 IO（`requests`、`sqlite3`、`time.sleep`、大文件读写）。
- `sqlite3` 是同步库：要么用 `anyio.to_thread.run_sync` / `run_in_threadpool` 包起来，要么换 `aiosqlite`，二选一并写进 `app/AGENTS.md` 的「数据」小节。
- 禁止在请求路径里做 CPU 密集解析（大 HTML、PDF、正则回溯）；放后台任务或外置服务。
- 并发一律受 `FETCH_CONCURRENCY` 约束，不裸 `asyncio.gather` 无限扇出。

## 3. HTTP 客户端

- 全进程复用一个 `httpx.AsyncClient`（lifespan 创建/关闭），禁止每请求新建。
- **超时必须显式**：`httpx.Timeout(connect=3, read=HTTP_TIMEOUT_SECONDS, write=..., pool=...)`，禁止依赖默认值。
- 只对幂等请求重试（GET/HEAD），最多 2 次、带指数退避与抖动；POST 不自动重试。
- 先 `raise_for_status()` 再解析；解析前校验 `content-type`。
- 抓取未知大小的响应体时按上限截断，用 `client.stream()` 分块读，不要 `response.text` 整体载入（实现见 `app/adapters/web_fetch.py`）。

## 4. SSRF 与 URL 校验（本仓高风险面）

`/v1/fetch` 这类接口会把用户 URL 直接送出去，必须逐条守住：

- 只允许 `http` / `https`；`file://`、`gopher://`、`data:` 直接拒绝。
- 解析出 host 后校验：禁止环回、私有网段、链路本地、云元数据地址（`169.254.169.254` 等）、`localhost` 及其变体。
- 校验必须基于**解析后的 IP**，不能只比对字符串域名；重定向每一跳都要重新校验（`follow_redirects=False` 自己跟）。
- 禁止把校验做成"黑名单去掉 127.0.0.1"这种可绕过的形式。

## 5. SQLite

- 一律参数化：`conn.execute("... WHERE url = ?", (url,))`；禁止 f-string / `%` / 字符串拼接进 SQL。
- 动态排序、列名、`LIMIT` 这类无法参数化的部分，用白名单枚举映射，不用用户输入。
- 开 WAL：`PRAGMA journal_mode=WAL`；写操作显式 `with conn:` 事务。
- 批量写用 `executemany`，不要循环单条 commit。
- 查询必须有上限（`LIMIT`），禁止无界 `fetchall()`。

## 6. 错误与日志

- 定义异常层次（`UpstreamError` / `UpstreamTimeout` / `ParseError` / `ConfigError`），映射到统一响应信封。
- 禁止裸 `except:` 和 `except Exception: pass`；捕获后要么处理，要么补上下文重抛（`raise X from e`）。
- 错误信息给调用方可操作的指引，不贴堆栈；堆栈只进日志。
- 用 `logging.getLogger(__name__)`，级别读 `LOG_LEVEL`；禁止 `print`。
- 日志不得出现 token、密钥、完整带凭证 URL；打 URL 前脱敏 query。

## 7. 数据模型

- 用 pydantic v2 模型，`model_config = ConfigDict(extra="forbid")` 收口未知字段。
- 响应模型显式声明字段，禁止把上游 `dict` 直接透传。
- 时间统一 UTC、ISO 8601 字符串入库；不在模型里做时区转换魔法。

## 8. 测试

- `pytest` + `pytest-asyncio`；上游一律用 `respx` / `httpx.MockTransport` 模拟，**测试不得联网**。
- 每个适配器至少三条：正常、缺字段、429/5xx。
- 断言具体值而不是 `assert result`；异常用例用 `pytest.raises(..., match=...)`。
- 测试名写清场景：`test_fetch_rejects_private_ip`，不写 `test_fetch_2`。

## 9. 危险写法（禁止）

| 禁止 | 替代 |
|---|---|
| `eval` / `exec` / `pickle.loads` 处理外部数据 | `json.loads` + pydantic 校验 |
| `subprocess` 拼接用户输入 | 参数列表形式 + 白名单命令 |
| `hashlib.md5` 做安全用途 | `hashlib.sha256` / `secrets` |
| 硬编码密钥或默认口令 | `.env` + 启动校验缺失即失败 |
| `assert` 做生产环境校验 | 显式 `if ...: raise` |

## 10. 工具链

```bash
ruff check .            # 静态检查（含安全规则 S 系列）
ruff format --check .   # 格式
python -m pytest        # 测试
python .agents/scripts/coverage_gate.py   # 增量覆盖率门禁
```

ruff 规则集以 `pyproject.toml` 为准；新增规则必须同时修完存量告警，不允许加 `# noqa` 批量压制。
