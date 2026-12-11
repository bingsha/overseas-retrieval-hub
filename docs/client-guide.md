# 客户端接入与使用指南

本文面向要调用本服务的开发者与 AI Agent，说明三种接入方式（直接 HTTP、Agent Skill、MCP）的取舍、配置步骤和调用示例。

> 当前可用范围：`/v1/oss/search`（GitHub、OSV、deps.dev）、`/v1/scholar/search`（OpenAlex）、`/v1/ecommerce/search`（Amazon US 公开页价格快照）、`/v1/web/search`（SearXNG / DeepSeek Search）与 `/v1/fetch`（受控抓取与正文提取）。契约以 `GET /v1/meta` 为准；跨境电商需求采集见 [ecommerce-intake.md](ecommerce-intake.md)。

## 1. 先看结论

| 接入方式 | 适合谁 | 现状 | 建议 |
|---|---|---|---|
| 直接 HTTP | 脚本、后端服务、数据管道 | 已可用 | 首选，依赖最少 |
| Agent Skill | Trae、Claude Code、Cursor 等能执行命令的 Agent | 需按本文模板落一个 skill 文件 | **AI 客户端首选**：零新增进程，token 只在环境变量里 |
| MCP | 只能挂 MCP 工具、不能执行命令的客户端 | 仓库尚未内置 MCP server | 有明确客户端需求时再补薄适配层，不要为了“看起来标准”先上 MCP |

一句话：**能跑命令的 Agent 用 Skill，后端用 HTTP，只有客户端强依赖 MCP 时再做 MCP 适配层。**

## 2. 接入前准备

需要两样东西：

| 项 | 示例 | 说明 |
|---|---|---|
| Base URL | `https://api.<你的域名>` | 部署时绑定的域名，必须 HTTPS |
| API Token | `RETRIEVAL_API_TOKEN` 的值 | 60 位以上随机串；只放环境变量或密钥管理，不进代码、URL、日志 |

先做两项连通性检查：

```bash
export RETRIEVAL_BASE_URL='https://api.<你的域名>'
export RETRIEVAL_API_TOKEN='<部署时写入 .env 的 token>'

# 公开就绪探针：不校验 token，检查进程与 SQLite
curl -fsS "$RETRIEVAL_BASE_URL/readyz"

# 鉴权检查：应返回 status=ok
curl -fsS --oauth2-bearer "$RETRIEVAL_API_TOKEN" "$RETRIEVAL_BASE_URL/v1/health"
```

若 `/readyz` 返回 503，先按 [self-hosting.md](self-hosting.md) 第 9 节排查，不要继续接客户端。

## 3. 端点速查

所有 `/v1/*` 端点都需要 Bearer 鉴权，并按 token 指纹共享 60 次/分钟预算（`RATE_LIMIT_PER_MINUTE`）。

### 3.1 GitHub 仓库

```bash
curl -fsS --oauth2-bearer "$RETRIEVAL_API_TOKEN" \
  "$RETRIEVAL_BASE_URL/v1/oss/search?provider=github&repository=fastapi/fastapi"
```

关键返回字段：`full_name`、`default_branch`、`stars`、`license_spdx`、`topics`、`source_url`、`fetched_at`、`cached`、`stale`。

### 3.2 GitHub Release

```bash
curl -fsS --oauth2-bearer "$RETRIEVAL_API_TOKEN" \
  "$RETRIEVAL_BASE_URL/v1/oss/search?provider=github&kind=releases&repository=fastapi/fastapi&limit=5"
```

`limit` 取值 1–30；没有 Release 时返回 `results: []` 和 `reason`，不是错误。

### 3.3 按 commit SHA 读取代码

```bash
curl -fsS --oauth2-bearer "$RETRIEVAL_API_TOKEN" \
  "$RETRIEVAL_BASE_URL/v1/oss/search?provider=github&kind=code&repository=encode/httpx&commit_sha=<40位SHA>&path=README.md"
```

必须是完整 40 位 commit SHA；返回 UTF-8 内容与含该 SHA 的永久链接。目录、二进制文件和非法路径会返回 400/502，不会静默截断。

### 3.4 OSV 漏洞

```bash
curl -fsS --oauth2-bearer "$RETRIEVAL_API_TOKEN" \
  "$RETRIEVAL_BASE_URL/v1/oss/search?provider=osv&ecosystem=PyPI&package=requests&version=2.0.0"
```

`version` 可省略，表示查询该包的全部漏洞；`fixed_versions` 只保留与查询包相关的修复版本。

### 3.5 deps.dev 包元数据

```bash
curl -fsS --oauth2-bearer "$RETRIEVAL_API_TOKEN" \
  "$RETRIEVAL_BASE_URL/v1/oss/search?provider=deps.dev&ecosystem=PYPI&package=requests&version=2.31.0"
```

生态支持 `PYPI`、`NPM`、`GO`、`MAVEN`、`CARGO`、`NUGET`（大小写不敏感）；`version` 必填。

### 3.6 OpenAlex 学术检索

```bash
curl -fsS --oauth2-bearer "$RETRIEVAL_API_TOKEN" \
  "$RETRIEVAL_BASE_URL/v1/scholar/search?provider=openalex&query=retrieval%20augmented%20generation&open_access_only=true&limit=10"
```

`limit` 取值 1–50；DOI 归一为小写裸 DOI 并按 DOI 去重；只有开放获取且为 http(s) 的链接才写入 `open_access_url`。

### 3.7 契约元信息

```bash
curl -fsS --oauth2-bearer "$RETRIEVAL_API_TOKEN" \
  "$RETRIEVAL_BASE_URL/v1/meta"
```

返回 `api_version`、`service_version` 与各端点的参数清单（`required` / `required_when` / `enum`）。这是权威契约：遇到 400/422 参数错误时先查它，再按枚举重建请求，不要凭记忆拼参数。

`/v1` 路径只做增量变更（新增端点、可选参数、响应字段）。破坏性变更走 `/v2`，旧路径至少提前 30 天通过 `Deprecation` 与 `Sunset` 响应头公告；已退役路径返回 `426` 与 `upgrade_url`（错误码 `endpoint_retired`）。

### 3.8 电商价格快照

```bash
curl -fsS --oauth2-bearer "$RETRIEVAL_API_TOKEN" \
  "$RETRIEVAL_BASE_URL/v1/ecommerce/search?provider=amazon_page&marketplace=amazon_us&asin=B0EXAMPLE1"
```

仅支持 `provider=amazon_page` 与 `marketplace=amazon_us`；`asin` 为 10 位字母数字。返回页面可见价、划线价、促销与估算到手价，缺失字段为 `null` 并在 `field_status` 标注；`refresh=true` 可绕过当日缓存，失败时回退旧快照并标 `stale`。robots.txt 禁止抓取的路径返回 503 `robots_blocked`；上游 503 或疑似验证码返回 503 `upstream_unavailable` 并当日熔断，两者都不要重试；429 与网络超时按 5xx 规则处理。字段与缓存语义见 [ecommerce-monitoring.md](ecommerce-monitoring.md) 第 3 节。

### 3.9 通用网页发现

```bash
curl -fsS --oauth2-bearer "$RETRIEVAL_API_TOKEN" \
  "$RETRIEVAL_BASE_URL/v1/web/search?provider=searxng&query=retrieval%20augmented%20generation&language=en&limit=10"
```

`provider` 支持 `searxng`（需配置 `SEARXNG_BASE_URL`）与 `deepseek`（需配置 `DEEPSEEK_API_KEY`）；`query` 最长 128 字符，`limit` 取值 1–50。`language` 接受主语言码加可选地区码两段（如 `en`、`zh-CN`，大小写不敏感，服务端归一为小写），三段以上的 BCP-47 标签会被 400 拒绝。可选 `question`（1–128 字符）表示触发本次搜索的原始问题，仅 `provider=deepseek` 支持（透传上游 `ori_question`）；`provider=searxng` 时传 `question` 返回 400。结果是发现层：保留 `title`、`url`、`snippet`、`summary`、`published_at`、`source_url`、`fetched_at` 与上游排序信号，不承诺价格、版本号等结构化真值。空结果返回 `results: []` 与 `reason`，不要当上游故障重试；空结果与降级结果不写缓存。

响应 `query.language_applied` 标明语言限定是否生效：未传 `language` 为 `null`，`deepseek` 因 128 字符上限省略 `lang:` 算子时为 `false`，正常附加为 `true`。降级语义：SearXNG 的 `unresponsive_engines` 非空且无结果时返回 503 `upstream_unavailable`（引擎故障，不是无匹配）；仍有结果时返回 200 并标 `degraded=true`，`sources[].error` 列出不可用引擎。`metadata.score`（searxng）是各引擎位置分的合并值，与 `deepseek` 的 `rerank_score`（0–3）语义不同，不可跨 provider 比较。

`provider=auto` 按目标态编排：SearXNG 优先，引擎故障、限流或超时时自动兜底 DeepSeek（需服务器配置 `DEEPSEEK_API_KEY`），兜底响应标 `degraded=true`，`sources` 逐一给出两个上游的状态与失败原因。SearXNG 正常但空结果不兜底——空结果是真实无匹配，不产生付费调用。配置缺失时错误信息明确列出缺失项（如 `DEEPSEEK_API_KEY is not configured`），不会静默降级；双源配置齐全即为完整能力。结果的 `source` 字段始终回显实际上游。

上游差异：`searxng` 只取第一页结果（通常约 20 条），`limit` 大于首页条数时静默少返回；`deepseek` 用 `count` 精确控制条数。`language` 在 `deepseek` 下以 `lang:` 算子附加到查询，query 接近 128 字符上限时会省略该算子（不截断查询本身，此时 `language_applied=false`）。

### 3.10 受控页面抓取

```bash
curl -fsS --oauth2-bearer "$RETRIEVAL_API_TOKEN" \
  "$RETRIEVAL_BASE_URL/v1/fetch?url=https%3A%2F%2Fexample.com%2F"
```

只接受 http/https 公网地址与 80/443 端口；拒绝 localhost、私网、链路本地、metadata 地址与带用户名/密码的 URL。抓取遵守 robots.txt（robots 不可达时 fail-open 并记日志），最多 3 跳重定向——允许 https 与 http 之间互跳，每一跳都重新做 SSRF 校验；响应按 `FETCH_MAX_BYTES` 截断并标 `truncated`，正文按 `FETCH_MAX_TEXT_CHARS` 截断。返回 `text`、`text_chars`、`content_hash`、`canonical_url`、`content_type`、`final_url` 与 `fetched_at`。404 返回 `not_found`，超时返回 `upstream_unavailable`，反爬/JS 校验页返回 `access_blocked`，无正文或导航壳返回 `parse_failed`；不要把这些当成"成功但空"。

## 4. 响应约定与错误处理

### 4.1 缓存语义

| 字段 | 含义 | 客户端应该怎么做 |
|---|---|---|
| `cached: true` | 命中缓存，`fetched_at` 是首次抓取时间 | 展示时注明“缓存数据”；不要描述为实时 |
| `stale: true` | 缓存已过期，但上游 429/5xx/超时，回退旧值 | 提示数据可能过期；不要当实时数据决策 |
| `fetched_at` | 系统获取上游数据的时间（UTC） | 始终保留，用于溯源 |
| `source_url` | 原始来源链接 | 结果展示必须保留，便于核验 |

404、参数错误和解析失败不会用旧值掩盖；空结果返回 `results: []` 并带 `reason`，不代表上游失败。

### 4.2 错误信封

```json
{
  "error": {
    "code": "rate_limited",
    "message": "caller rate limit exceeded",
    "request_id": "…",
    "upstream_status": null
  }
}
```

| HTTP | code | 客户端处理 |
|---|---|---|
| 401 | `unauthorized` | 检查 token；不要重试 |
| 422 | `invalid_request` | 修参数；不要重试 |
| 426 | `endpoint_retired` | 按错误里的 `upgrade_url` 切换新路径；不要重试（`upgrade_url` 仅 426 有值，其余错误为 null） |
| 429 | `rate_limited` | 按 `Retry-After` 等待；不要立刻重试 |
| 502 | `upstream_unavailable` / `parse_failed` | 可退避重试最多 2 次；持续失败报上游异常 |
| 503 | `upstream_rate_limited` / `server_misconfigured` | 限流可退避；`server_misconfigured` 需运维处理 |
| 504 | `upstream_unavailable` | 可退避重试最多 2 次 |

重试只对 429/5xx/超时且幂等的 GET 有效；4xx（除 429）不要重试。客户端应保留响应头 `X-Request-ID`，排障时提供给服务端。

## 5. 方式 A：直接 HTTP（脚本与后端）

### 5.1 curl

见第 3 节。建议把 base URL 与 token 放环境变量，命令里只引用变量，避免 token 进入 shell 历史和日志。

### 5.2 Python（httpx）

```python
import os
import httpx

BASE_URL = os.environ["RETRIEVAL_BASE_URL"]
TOKEN = os.environ["RETRIEVAL_API_TOKEN"]

with httpx.Client(
    base_url=BASE_URL,
    headers={"Authorization": f"Bearer {TOKEN}"},
    timeout=httpx.Timeout(20.0, connect=3.0),
) as client:
    response = client.get(
        "/v1/oss/search",
        params={"provider": "github", "repository": "fastapi/fastapi"},
    )
    response.raise_for_status()
    result = response.json()["results"][0]
    print(result["full_name"], result["source_url"], result["fetched_at"])
```

生产环境建议加：429/5xx 最多 2 次指数退避、`X-Request-ID` 日志、token 从密钥管理注入。

## 6. 方式 B：Agent Skill（AI 客户端首选）

Skill 是一份 Markdown 指令，不新增进程、不新增依赖；Agent 通过 shell 调 HTTP。适合 Trae、Claude Code、Cursor 等能执行命令的客户端。

### 6.1 安装位置

| 客户端 | 建议路径 |
|---|---|
| Trae（项目级） | `<项目>/.trae/skills/retrieval-hub/SKILL.md` |
| Trae（全局） | `~/.trae-cn/skills/retrieval-hub/SKILL.md` |
| Claude Code | `<项目>/.claude/skills/retrieval-hub/SKILL.md` |
| 其他 Agent | 按其 skill/instruction 目录约定放置 |

同时把 `RETRIEVAL_BASE_URL` 与 `RETRIEVAL_API_TOKEN` 配到该 Agent 运行环境的变量里，**不要写进 SKILL.md**。

### 6.2 获取指定版本的 SKILL.md

从 release tag 下载，不要手工复制多份副本（各副本会版本漂移）：

```bash
curl -fsSL -o SKILL.md \
  "https://raw.githubusercontent.com/bingsha/overseas-retrieval-hub/vX.Y.Z/.agents/skills/retrieval-hub/SKILL.md"
```

把 URL 中的 `vX.Y.Z` 换成 `CHANGELOG.md` 中确认过的发布 tag，再重新下载；下载后用 frontmatter 里的 `metadata.version` 与 `metadata.api_version` 核对。下方镜像仅作离线参考，差异以仓库 tag 内容为准：

```markdown
---
name: retrieval-hub
description: Query the overseas retrieval gateway for GitHub repos, releases, commit files, OSV vulnerabilities, deps.dev package metadata and OpenAlex scholarly works. Use when the user asks about open-source project metadata, dependency vulnerabilities, package licenses/dependencies, or academic papers that need source URLs and fetch timestamps.
license: MIT
metadata:
  version: 0.2.0
  api_version: 1
---

# Overseas Retrieval Hub

Use the deployed HTTP API as the source of truth. Never invent results when the API fails.

## Configuration

- Base URL: `RETRIEVAL_BASE_URL` environment variable (for example `https://api.example.com`).
- Token: `RETRIEVAL_API_TOKEN` environment variable.
- Never print the token, put it in a URL, or write it into a file.
- If either variable is missing, stop and ask the user to configure it.

## Contract check

`GET /v1/meta` is the authoritative contract: it lists current endpoints, parameters and enums. Fetch it whenever you need to confirm what exists:

```bash
curl -fsS --oauth2-bearer "$RETRIEVAL_API_TOKEN" "$RETRIEVAL_BASE_URL/v1/meta"
```

If the returned `api_version` is greater than this skill's `metadata.api_version`, tell the user to reinstall the skill from a newer `vX.Y.Z` tag before continuing.

## Rules

1. Every `/v1/*` request sends the token with curl's `--oauth2-bearer` flag (the API expects a bearer credential).
2. Always keep `source_url` and `fetched_at` in the answer.
3. If `cached` is true, say the data is cached; if `stale` is true, warn that it may be outdated.
4. On 429, wait for `Retry-After` seconds instead of retrying immediately.
5. On 5xx or timeout, retry at most twice with backoff, except 503 `robots_blocked` which must not be retried; then report the error code and `request_id`.
6. Do not retry 401/422; fix the token or parameters instead.
7. If `results` is empty, report the `reason`; do not fabricate data.
8. Treat `GET /v1/meta` as the authoritative contract. If an endpoint is absent there, say it is not available instead of guessing.
9. On 400/422 caused by an unknown parameter, fetch `/v1/meta` and rebuild the request from its parameter names and declared enums; when a parameter has no declared enum, follow the server's 400 message. Never retry the same hard-coded URL.

## Endpoints

### GitHub repository

```bash
curl -fsS --oauth2-bearer "$RETRIEVAL_API_TOKEN" \
  "$RETRIEVAL_BASE_URL/v1/oss/search?provider=github&repository=OWNER/REPO"
```

### GitHub releases

```bash
curl -fsS --oauth2-bearer "$RETRIEVAL_API_TOKEN" \
  "$RETRIEVAL_BASE_URL/v1/oss/search?provider=github&kind=releases&repository=OWNER/REPO&limit=10"
```

### GitHub file at a full commit SHA

```bash
curl -fsS --oauth2-bearer "$RETRIEVAL_API_TOKEN" \
  "$RETRIEVAL_BASE_URL/v1/oss/search?provider=github&kind=code&repository=OWNER/REPO&commit_sha=FULL_40_CHAR_SHA&path=PATH"
```

### OSV vulnerabilities

```bash
curl -fsS --oauth2-bearer "$RETRIEVAL_API_TOKEN" \
  "$RETRIEVAL_BASE_URL/v1/oss/search?provider=osv&ecosystem=PyPI&package=requests&version=2.0.0"
```

### deps.dev package metadata

```bash
curl -fsS --oauth2-bearer "$RETRIEVAL_API_TOKEN" \
  "$RETRIEVAL_BASE_URL/v1/oss/search?provider=deps.dev&ecosystem=PYPI&package=requests&version=2.31.0"
```

### OpenAlex scholarly works

```bash
curl -fsS --oauth2-bearer "$RETRIEVAL_API_TOKEN" \
  "$RETRIEVAL_BASE_URL/v1/scholar/search?provider=openalex&query=QUERY&open_access_only=true&limit=10"
```

### Amazon product price snapshot

```bash
curl -fsS --oauth2-bearer "$RETRIEVAL_API_TOKEN" \
  "$RETRIEVAL_BASE_URL/v1/ecommerce/search?provider=amazon_page&marketplace=amazon_us&asin=ASIN10CHARS"
```

Only `provider=amazon_page` and `marketplace=amazon_us` are supported. A 503 `robots_blocked` means the source forbids fetching; report it and do not retry through other paths.

## Answer format

For each result, report at least: title/name, one-line summary, `source_url`, `fetched_at`, and cache state. Group results by source. If the API returns an error, report the HTTP status, error code and `request_id`.
```

### 6.3 验证 Skill 是否生效

在 Agent 里问一个明确问题，例如：

```text
查一下 fastapi/fastapi 的 GitHub 元数据，给出 star 数、默认分支和来源链接。
```

期望 Agent 调用 `/v1/oss/search?provider=github&repository=fastapi/fastapi`，并在回答里带 `source_url` 与 `fetched_at`；如果它开始编造 star 数，说明 skill 没被加载或 token 没配好。

## 7. 方式 C：MCP（按需，当前未内置）

### 7.1 现状

本仓库**没有 MCP server**。服务本身是普通 HTTPS REST API；MCP 需要额外一个进程，把 HTTP 端点包装成 MCP tools。当前不建议为了“统一协议”先做 MCP：多一个进程、多一份 schema 维护，收益只在“客户端不能执行命令”时才成立。

### 7.2 什么时候值得做

满足任一条件再开：

1. 目标客户端只能挂 MCP 工具，无法执行 shell/HTTP；
2. 需要把检索能力同时暴露给多个不支持 skill 的客户端；
3. 需要平台侧统一做工具权限、审计和配额。

### 7.3 推荐的工具契约

薄适配层只做参数转发与结果透传，不重新实现业务逻辑：

| Tool | 输入 | 对应端点 |
|---|---|---|
| `retrieval_github_repo` | `repository` | `/v1/oss/search?provider=github` |
| `retrieval_github_releases` | `repository`, `limit` | `/v1/oss/search?provider=github&kind=releases` |
| `retrieval_github_file` | `repository`, `commit_sha`, `path` | `/v1/oss/search?provider=github&kind=code` |
| `retrieval_osv` | `ecosystem`, `package`, `version?` | `/v1/oss/search?provider=osv` |
| `retrieval_deps_dev` | `ecosystem`, `package`, `version` | `/v1/oss/search?provider=deps.dev` |
| `retrieval_openalex` | `query`, `open_access_only?`, `limit?` | `/v1/scholar/search` |
| `retrieval_web_search` | `query`, `provider?`, `language?`, `limit?` | `/v1/web/search` |
| `retrieval_fetch` | `url` | `/v1/fetch` |

实现要求：stdio transport；token 从服务端环境变量注入；工具返回原始 JSON 或精简摘要，但必须保留 `source_url`、`fetched_at`、`cached`/`stale`；错误映射到 MCP tool error，不要把 401/429 吞成空结果。

在 MCP server 落地前，任何 `mcp.json` 里的占位配置都不可用，不要照抄网上的通用 HTTP MCP 配置——它们通常不会带认证头，也无法处理本服务的错误信封。

## 8. 安全与运维清单

- [ ] Token 只放环境变量/密钥管理；不进 Git、不进 URL、不进前端 JS。
- [ ] 客户端日志不打印认证头；排障用 `X-Request-ID`。
- [ ] 多客户端共用一个 token 会共享 60 次/分钟预算；需要隔离时按客户端分部署或后续增加多 token。
- [ ] 展示结果时保留 `source_url` 与 `fetched_at`；缓存/过期数据明确标注。
- [ ] 遵守上游数据条款；不绕过验证码、付费墙或访问控制。
- [ ] 客户端对 429 使用 `Retry-After`，对 5xx 最多重试 2 次。
- [ ] 定期轮换 token：改 `.env` 后 `systemctl restart overseas-retrieval-hub`，再更新所有客户端。

## 9. 常见问题

| 现象 | 原因 | 处理 |
|---|---|---|
| 401 `unauthorized` | token 缺失/错误/多了空格 | 检查 token 是否正确、是否多了空格 |
| 503 `server_misconfigured` | 服务端 `.env` 没配 `RETRIEVAL_API_TOKEN` | 运维补配置并重启 |
| 429 `rate_limited` | 超过 60 次/分钟 | 按 `Retry-After` 等待；或降低调用频率 |
| 502 `upstream_unavailable` | 上游 5xx/网络失败 | 退避重试；持续失败看服务端日志 |
| 查询改名仓库返回正常结果 | 服务端已跟随 GitHub 同源 301 | 结果里的 `source_url` 是仓库新地址 |
| `/readyz` 503、`/healthz` 200 | SQLite 不可读 | 按部署手册第 9 节排查 |
| 电商查询返回 503 `robots_blocked` / `upstream_rate_limited` | 上游 robots 禁止抓取或限流 | `robots_blocked` 不要重试；限流按退避处理，见 [ecommerce-monitoring.md](ecommerce-monitoring.md) |

## 10. 客户端验收清单

- [ ] `/readyz` 返回 200
- [ ] `/v1/health` 带 token 返回 200
- [ ] `/v1/meta` 返回的 `api_version` 与 skill 的 `metadata.api_version` 一致
- [ ] 六个查询场景至少各成功一次（仓库、Release、代码、OSV、deps.dev、OpenAlex）
- [ ] 重复请求能看到 `cached=true`，且 `fetched_at` 不变
- [ ] 429 能按 `Retry-After` 等待，不立即重试
- [ ] 回答/展示保留 `source_url` 与 `fetched_at`
- [ ] token 没有出现在代码、日志或对话输出中
- [ ] skill 副本来自 `vX.Y.Z` tag，且 `metadata.version` 与下载用的 tag 一致
