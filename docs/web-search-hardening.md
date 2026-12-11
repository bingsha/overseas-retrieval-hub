# 网页搜索层加固设计（A2 / B1 / B4 / C2 / C3）

本文件是 `/v1/web/search` 在 #9 落地后的加固设计，输入是外部评审意见（本地文件 `.local/overseas-retrieval-hub-web-search-review.md`，不随仓库分发）。它只描述将要实现的目标，不代表当前已可用；实现状态以 [README.md](../README.md) 与 [roadmap.md](roadmap.md) 为准。

> 2026-12-11 更新：第 3 节（A2、B1、B2 部分、B4、C2、C3 与 3.7 的 `provider=auto`）已全部实现并经 PR #12 合入 main，第 7 节验收全部通过。第 5 节仅余 C1、B3、维护责任与发布动作四项开放。

评估结论：评审的 11 条问题与 1 项部署前提中，**6 条接纳或部分接纳（已实现）**（A2、B1、B2、B4、C2、C3），**1 条按目标态实现**（A1，`provider=auto`）；**A3/A4 已凭 Run C 数据决议**；C1、B3 与部署/升级事项见第 5 节。

## 1. 现状（代码事实）

- 路由 `GET /v1/web/search` 的 `provider` 默认 `searxng`（[web.py](../app/api/routes/web.py)），而 `SEARXNG_BASE_URL` 在 [config.py](../app/config.py) 中默认为 `None`；未配置时请求返回 503 `server_misconfigured`。
- 服务层按 `if searxng / elif deepseek` 单选直取，没有 fallback，也没有 `provider=auto`（[web.py](../app/services/web.py)）。
- SearXNG 适配器只取 `results`，不读取 `unresponsive_engines`；因此「引擎全部不可用」与「确实无结果」都表现为 `results: []`（[searxng.py](../app/adapters/searxng.py)）。
- 两个 provider 的搜索结果统一写 6 小时缓存（[cache.py](../app/store/cache.py)）；`serve_cached` 当前无条件写入，空结果也会被缓存（[caching.py](../app/services/caching.py)）。
- DeepSeek 适配器用 `lang:` 算子表达语言，查询接近 128 字符时静默省略；响应仍回显请求的 `language`（[deepseek_search.py](../app/adapters/deepseek_search.py)）。
- DeepSeek 适配器只发送 `query`、`count`、`need_content`；官方契约还提供 `ori_question` 与 `localization`。
- 缓存条目给 DeepSeek 记录的 `source_url` 是 `…/v1/tools/search?query=…`，但该接口只接受 POST，GET 不可访问。

## 2. 评估结论

| 编号 | 结论 | 依据 |
|---|---|---|
| A1 | **部分接纳：只改文档** | “托管搜索 API 作为可选故障切换”与代码不符；[roadmap.md](roadmap.md) 已注明“尚未自动编排，需显式指定 provider”，但 [architecture.md](architecture.md) 与 [data-sources.md](data-sources.md) 仍是旧口径。是否实现 `provider=auto` 属于产品决策，见第 5 节。 |
| A2 | **接纳** | SearXNG 的典型故障是 HTTP 200 + 引擎超时/被封；不识别 `unresponsive_engines` 会把上游故障伪装成“无结果”，并缓存 6 小时，违反“上游失败不得返回静默空列表”。 |
| A3 | **待确认** | 默认 `searxng` 在当前部署不可用；但改默认值属于对调用方可见的语义变更（S2），需要先定产品口径。 |
| A4 | **待确认** | 默认 provider 缺同口径数据；Run C 依赖 SearXNG 部署，属于评测任务，不在本设计内。 |
| B1 | **接纳** | 语言算子被省略却仍回显 `language`，调用方无法判断语言限定是否生效。 |
| B2 | **部分接纳** | 透传 `ori_question`（Agent 场景有收益、成本为零）；不接纳 `localization`（官方参数是 IP 地址，网关没有可信的每请求 IP，且会引入隐私与滥用面）。 |
| B3 | **待确认** | 评审引用的 `docs/baseline-2026-12-10.md` 不在仓库内，实际文件是 `.local/baseline-2026-12-10.md`；修订措辞与是否重跑需确认。 |
| B4 | **接纳** | DeepSeek 空结果同样被缓存 6 小时，偶发空结果会被锁住；与 A2 合并为统一缓存策略。 |
| C1 | **待确认** | 暴露 `engines` / `categories` 是新增能力，需要先明确场景（学术、新闻、中文引擎）与运维成本。 |
| C2 | **接纳** | SearXNG 的 `score` 与 DeepSeek 的 `rerank_score` 语义不同，并列展示时应注明不可跨 provider 比较。 |
| C3 | **接纳** | DeepSeek 的缓存 `source_url` 应改为可 GET 的文档链接，精确查询由 `source_id` 保留。 |

## 3. 已接纳项设计

### 3.1 SearXNG 引擎不可用识别（A2）

SearXNG 的 JSON 响应可能同时给出 `results` 与 `unresponsive_engines`。后者是 `[engine, message]` 二元组的数组（部分版本也会给字符串），空 `results` 加非空 `unresponsive_engines` 表示“引擎失败”，不是“无匹配”。

**行为矩阵**：

| `results` | `unresponsive_engines` | 返回 | `degraded` | 写缓存 |
|---|---|---|---|---|
| 非空 | 空 | 200，正常结果 | `false` | 是 |
| 非空 | 非空 | 200，正常结果 + 降级说明 | `true` | 否 |
| 空 | 非空 | 503 `upstream_unavailable` | — | 否 |
| 空 | 空 | 200，`results: []` + `reason` | `false` | 否 |

**实现要点**：

- 适配器返回结构由 `list[WebSearchResult]` 改为内部 dataclass `SearxngSearchPage(results, unresponsive_engines)`，把上游信号完整交给服务层；适配器不构造响应信封。
- `unresponsive_engines` 按可选字段解析：字段缺失按空处理；存在但不是数组时抛 `parse_failed`（上游契约变化不猜默认值）；数组元素接受 `[engine, message]` 或字符串，其余形状跳过并记 WARNING。每条说明截断到 200 字符、最多保留 10 条，避免日志与响应被上游错误文本撑爆。
- 降级响应复用现有 `WebSourceStatus`：`status="ok"`，`error` 写 `unresponsive engines: engine1: timeout; engine2: ...`。`sources[].error` 在 `degraded=true` 且来源仍返回结果时表示“非致命降级”，此语义写入文档。
- 全部引擎不可用时返回 503 `upstream_unavailable`，错误信息指出是 SearXNG 引擎无响应；不把上游故障写成 `reason: no results found`。

### 3.2 空结果与降级结果不缓存（A2 / B4）

`serve_cached` 增加可选谓词 `cacheable: Callable[[T], bool] | None`，默认 `None` 表示维持现有行为；Web 搜索传入：

```python
cacheable=lambda response: bool(response.results) and not response.degraded and not response.partial
```

- 空结果不缓存：避免“偶发空结果被锁 6 小时”，也避免把“引擎失败”造成的空值固化。
- `degraded` / `partial` 不缓存：避免部分引擎故障的结果覆盖整段 TTL；恢复后下一次请求即可拿到完整结果。
- 非空且未降级的结果仍按 `web:searxng` / `web:deepseek` 的 6 小时 TTL 缓存。
- 过期缓存的 stale 回退逻辑不变：只有已经存在的非空缓存才可能被回放。

不采用“短 TTL”方案：需要引入第二套 TTL 配置，收益不抵复杂度；空结果不缓存后，重复空查询本来就会重新请求上游。

### 3.3 DeepSeek 语言算子生效状态（B1）

- 适配器 `_with_language` 返回 `(final_query, applied)`；`applied` 仅在调用方传了 `language` 且后缀真的加上时为 `true`。
- 适配器返回 `DeepseekSearchPage(results, language_applied)`，服务层写入响应 `query.language_applied`。
- 响应 `query` 增加 `language_applied: bool | null`：未传 `language` 时为 `null`；传了但省略算子时为 `false`；正常附加时为 `true`。
- 语义：`false` 表示“查询本身未受语言限定”，调用方不能把结果当作已按语言过滤。

### 3.4 `ori_question` 透传（B2 部分接纳）

- `GET /v1/web/search` 增加可选参数 `question`（1–128 字符，去空白后为空按 400 处理），语义是“触发本次搜索的原始问题”。
- 仅 `provider=deepseek` 支持：`question` 原样写入请求体 `ori_question`；`provider=searxng` 时传 `question` 返回 400 `invalid_request`，不做静默忽略。
- `question` 写入缓存键，避免同一 `query` 在不同原始问题下复用错误缓存。
- 响应 `query` 增加 `question: string | null` 回显，便于调用方核对缓存口径。
- `localization` 不接入：官方参数是 IP 地址，网关无法获得可信的调用方 IP；把调用方 IP 透传给第三方搜索服务会扩大隐私面，后续如确需地区化，应单独设计。

### 3.5 DeepSeek 缓存来源链接（C3）

- Web 服务给 DeepSeek 缓存条目记录的 `source_url` 改为官方文档地址 `https://api-docs.deepseek.com/api/search`；精确查询仍由 `source_id="query:<query>"` 保留。
- 结果条目的 `source_url` 不变，仍是命中的页面 URL；这是调用方核验的主要字段。
- 文档注明：缓存条目的 `source_url` 是“上游参考链接”，对 DeepSeek 不等于可直接 GET 的查询地址。

### 3.6 文档纠偏（A1 文档面 / C2）

- [architecture.md](architecture.md) 第 2 节与 [data-sources.md](data-sources.md) 第 4 节把“托管搜索 API（可选故障切换）”改为“调用方通过 `provider` 显式选择；自动故障切换尚未实现”，与 [roadmap.md](roadmap.md) 的 2026-12-10 说明一致。
- [client-guide.md](client-guide.md) 第 3.9 节补充：SearXNG 的 `score` 是引擎位置分的合并值，DeepSeek 的 `rerank_score` 是 0–3 的相关度分数，两者不可跨 provider 比较；同时补充 `language_applied`、`question` 与新的缓存口径。
- [architecture.md](architecture.md) 第 6.1 节把“网页搜索 6 小时”补充为“仅缓存非空且未降级的结果”。

### 3.7 `provider=auto`（目标态，2026-12-11 增补）

设计口径按目标态写：**双源配置齐全即满血；单源缺配置时给明确提示或兜底，不静默降级**。Run C 结论（默认 `searxng`）不变——auto 的语义是“searxng 优先，失败兜底 deepseek”，把 Run C 的选型变成可自愈的能力。

**行为矩阵**（`provider=auto`）：

| SearXNG | DeepSeek | 行为 | `degraded` | `sources` |
|---|---|---|---|---|
| 正常且非空 | 任意 | 返回 SearXNG 结果（与 `provider=searxng` 相同） | `false` | `searxng ok` |
| 正常但空 | 任意 | 返回空 + `reason`；**不兜底**（空结果是真实无匹配，兜底会让每个无匹配查询产生付费调用） | `false` | `searxng ok` |
| 失败（引擎全挂/限流/超时/未配置） | 已配置 | DeepSeek 兜底，结果 `source=deepseek` | `true` | `searxng failed(原因)` + `deepseek ok` |
| 失败 | 未配置 | 抛出原错误，message 追加提示 `DEEPSEEK_API_KEY is not configured on the server; auto fallback unavailable` | — | — |
| 未配置 | 已配置 | 直接 DeepSeek，标 `degraded=true` 提示主源缺配置 | `true` | `searxng failed(not configured)` + `deepseek ok` |
| 未配置 | 未配置 | 503 `server_misconfigured`，message 同时列出 `SEARXNG_BASE_URL` 与 `DEEPSEEK_API_KEY` | — | — |

**实现要点**：

- `WebProvider` 增加 `"auto"`；`WebSearchResult.source` 收紧为 `Literal["searxng", "deepseek"]`（结果只来自真实上游，回显真实来源）；`query.provider` 回显 `"auto"`。
- 缓存 namespace `web:auto`，TTL 6 小时，与显式 provider 的缓存键天然隔离；兜底产生的 `degraded=true` 响应沿用 3.2 的不缓存规则。
- 兜底触发条件是主源 `ApiError`（引擎全挂、限流、超时、未配置），不含“正常但空”；限流桶按实际上游分别计数（searxng、deepseek 各自 acquire）。
- 过期缓存的 stale 回退不变：auto 的过期缓存只在主源瞬时失败时回放，并标 `stale=true`。

**提示面（配置不完整时的可见性）**：

- `provider=deepseek` 且 key 缺失：维持现有 503 `server_misconfigured` 提示。
- `provider=auto` 且 key 缺失：错误 message 明确指出兜底不可用及缺失的配置项。
- [`.env.example`](../.env.example) 的 `DEEPSEEK_API_KEY` 注释补充“配置后 `provider=auto` 可在 SearXNG 故障时兜底”。

**契约影响**：`provider` 枚举新增 `auto` 属 S1（新增枚举取值，`/v1/meta` 自动生效）；其余字段复用 3.1–3.6 的语义，无新增响应字段。

## 4. 契约与兼容性影响

- 新增参数 `question` 属于 S1（新增可选参数）；新增响应字段 `query.language_applied`、`query.question` 属于 S1（新增响应字段）。
- 空结果不再命中缓存：调用方会看到同一空查询重复请求上游；响应字段不变，但缓存行为属于可感知变化，需要写入 `CHANGELOG.md`。
- 旧缓存 payload 缺少新字段也能通过校验（新字段有默认值）；但缓存键因新增 `question` 参数而变化，升级后首次查询会回源一次，属于预期的一次性失效。
- `sources[].error` 在 `status="ok"` 且 `degraded=true` 时表示非致命降级；不新增枚举值，避免收紧现有客户端。
- 不新增端点，不改 `/v1` 前缀；3.7 增补后 `provider` 枚举新增 `auto`（S1，`/v1/meta` 自动生效），其余取值不变。

## 5. 决议与待确认项

> 2026-12-11 更新：SearXNG 已部署并完成 Run C 同口径对比（Run B 查询词逐字复用，走线上网关，证据在部署方本地 `.local/runc_2026-12-11.json`）。A3/A4 已决议：**默认 `provider` 保持 `searxng`，无需代码变更**；`provider=auto` 已按目标态实现（PR #12，见第 3.7 节）。DeepSeek 保留为显式选项，其相对优势是跨语言查询与 `summary` 长摘要；线上配置 `DEEPSEEK_API_KEY` 后 auto 即为完整能力。

| 编号 | 内容 | 决议/状态 | 依据 |
|---|---|---|---|
| A3 | 默认 `provider` | **已决议：保持 `searxng`** | Run C：OSS 官方命中 4/5 vs Run B 1/5（多为第 1 名精确），学术/通用持平且精确度更高，P50 延迟约为 DeepSeek 一半，单次 ¥0；SearXNG 已部署且引擎健康 |
| A4 | Run C | **已执行** | 与 Run B 同口径对比完成；DeepSeek 因线上未配置 key 未重跑，沿用 Run B 数据（存在索引漂移） |
| A1 | `provider=auto` | **已决议：按目标态实现**（见第 3.7 节）——双源配置齐全即满血（searxng 优先、deepseek 兜底）；缺配置时明确提示，不静默降级 | Run C 选型（默认 searxng）不变；auto 把选型变成可自愈能力。原“前置条件不满足故不做”的口径按目标态原则修正 |
| C1 | 暴露 `engines` / `categories` | **已决议：暂不暴露**（2026-12-11） | 等明确学术/新闻/中文引擎场景后再加，避免无场景的 API 面；与原建议一致 |
| B3 | DeepSeek 直连基准重跑 | **已决议：措辞修订关闭** | 官方契约确认 `authority`、`rerank_score` 为必返字段，缺失系旧插件裁剪；复核注记已写入 `.local/baseline-2026-12-10.md` §8.5 |
| 部署 | SearXNG 同机部署与维护 | **已部署**（2026-12-10），引擎健康验收通过；维护责任仍待明确 | 步骤见 [searxng-deployment.md](searxng-deployment.md) |
| 升级 | 线上升级到含 #9 的发布 tag | **已升级**（`/v1/meta` 已含 web 端点）；A2 加固合入后需再次发布并重新分发 `retrieval-hub` skill | 作为独立发布动作执行 |

## 6. 实施步骤

1. 先写失败用例（`tests/test_web_search_api.py`）：
   - SearXNG 空结果 + 非空 `unresponsive_engines` → 503 `upstream_unavailable`；
   - SearXNG 有结果 + 非空 `unresponsive_engines` → 200、`degraded=true`、`sources[0].error` 非空；
   - 空结果不缓存：连续两次请求命中两次上游（两个 provider 各一条）；
   - 降级结果不缓存：连续两次请求命中两次上游；
   - `language_applied` 的 `true` / `false` / `null` 三态；
   - `question` 仅对 DeepSeek 透传，SearXNG + `question` → 400；不同 `question` 不共享缓存。
2. 模型（[models/web.py](../app/models/web.py)）：`WebSearchQuery` 增加 `language_applied`、`question`。
3. 缓存（[services/caching.py](../app/services/caching.py)）：`serve_cached` 增加 `cacheable` 谓词，默认保持旧行为。
4. 适配器：
   - [searxng.py](../app/adapters/searxng.py) 解析 `unresponsive_engines`，返回 `SearxngSearchPage`；
   - [deepseek_search.py](../app/adapters/deepseek_search.py) 发送 `ori_question`，返回 `DeepseekSearchPage` 与 `language_applied`。
5. 服务与路由：组装 `degraded` / `sources` / `reason`，接入 `cacheable`；路由增加 `question` 校验；[meta.py](../app/api/routes/meta.py) 增加 `question` 参数声明。
6. 文档同步：README、[client-guide.md](client-guide.md)、[architecture.md](architecture.md)、[data-sources.md](data-sources.md)、`CHANGELOG.md`；A1 文档纠偏一并完成。
7. 提交：`feat(web): harden searxng degradation and cache policy`（实现阶段执行，本设计不提交代码）。

## 7. 验收标准（2026-12-11 实现轮全部通过）

- [x] 上述新增用例全部通过，且原有 `tests/test_web_search_api.py` 的缓存命中用例仍通过。
- [x] 引擎全部不可用返回 503，不返回 `results: []`；部分不可用返回 200 + `degraded=true` + `sources[].error`。
- [x] 空结果与降级结果不写缓存；非空正常结果仍按 6 小时缓存。
- [x] `language_applied` 三态与 `question` 透传/拒绝行为符合第 3 节。
- [x] `python -m pytest`、`ruff check .`、`ruff format --check .` 通过。
- [x] 覆盖率门禁：增量行覆盖率 94.5%（web 相关文件 72/72、auto 编排 48/50，阈值 80%）。
- [x] `python .agents/scripts/check_version.py` 通过。
- [x] `git status` 只含预期文件。

## 8. 不在本设计范围

- `engines` / `categories` 暴露（C1 待确认，见第 5 节）；
- B3 的 DeepSeek 直连实测（措辞修订已完成，见 `.local/baseline-2026-12-10.md` §8.5 复核注记）；
- SearXNG 部署执行与线上升级已完成；**发布 v0.3.0 并重新分发 `retrieval-hub` skill** 为发布动作（skill 正文已补 web 端点，`metadata.version` 随 tag 升级）；
- `/v1/fetch` 与电商链路：评审未提出需在本轮处理的问题。
