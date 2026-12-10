# AGENTS.md

本仓是**海外检索网关**（overseas-retrieval-hub）：为跨境电商、开源项目查询、学术研究提供统一、可缓存、可溯源的检索 API。`app/` 已落地 FastAPI 实现（开源、学术、电商、通用网页检索端点均已上线，`/v1/rag/query` 未实现）；`docs/` 是方案准绳。

本文件写给所有 AI 编码 Agent，厂商中立（DeepSeek Harness / Codex / Claude Code / Cursor 均可读）。它只是**地图 + 硬规则**，不写架构综述：细节按第 1 节分流，别在这里堆。

## 1. 先看哪里

| 要做的事 | 读哪里 |
|---|---|
| 改 `app/` 里的代码 | `app/AGENTS.md`，再加载 skill `dev-quality` |
| 新增或调整数据源、接口契约 | `docs/data-sources.md`、`docs/architecture.md` |
| 查开源项目元数据、Release、依赖漏洞、学术文献（需溯源） | skill `retrieval-hub`（`.agents/skills/retrieval-hub/`；接入与端点详见 `docs/client-guide.md`；`RETRIEVAL_BASE_URL`/`RETRIEVAL_API_TOKEN` 只走环境变量） |
| 引入付费源、评估月成本 | `docs/costs.md`（先算钱，再写码） |
| 里程碑、验收标准 | `docs/roadmap.md` |
| 调评测集 | `evals/ecommerce.example.jsonl`、`evals/oss.example.jsonl`、`evals/scholar.example.jsonl` |
| 配置样例 | `config/*.example.yaml`；真实密钥只进 `.env` |

路径不确定就用 `grep` / 读文件确认，不要猜。文档与代码冲突时以代码为准，并在交付里指出冲突点。

## 2. 硬规则（成对，共 12 条）

1. **分支**：不在 `main` 上直接改；从 `main` 切 `feat-<desc>` / `fix-<desc>` / `docs-<desc>`，用连字符不用斜杠（Windows 下 `fix/x` 与 `fix` 会冲突）。
2. **验证**：跑完验证再报完成；只跑了一半或"看起来对"就说通过是禁止的。
3. **提交**：一轮 AI 交付一个 commit；已推送的提交用新 commit 修正，不 `--amend`。
4. **范围**：只改用户指定的文件与目录；顺手重构无关文件、重排版、升级无关依赖是禁止的。
5. **密钥**：真实值只进 `.env`（已 gitignore）或环境变量；写进代码、配置样例、日志、提交信息是禁止的。
6. **数据来源**：官方与结构化 API 优先；绕过验证码、付费墙、访问控制是禁止的（`README.md` 已列为红线）。
7. **缓存与实时**：缓存结果必须标 `cached` 与 `fetched_at`；把缓存数据当实时数据返回是禁止的。
8. **溯源**：每条结果保留 `source_url` 与 `fetched_at`；只留标题正文、丢溯源字段是禁止的。
9. **资源**：目标环境是资源受限的小型 VPS（约 1～2 GB 内存）；在请求路径里跑 LLM、复杂 PDF 解析、JS 渲染是禁止的，一律外置或异步。
10. **中文写远端**：中文正文先写无 BOM UTF-8 文件再如实传入；用命令行 `-m` / `--body` 直传中文是禁止的（乱码）。
11. **文档**：改了行为、配置或接口就同步 `README.md` 与相关 `docs/`；留下悬空链接是禁止的。
12. **计划**：多步任务先给编号流程与验收标准再动手；边想边改、改完再补计划是禁止的。

## 3. 决策表

### 3.1 数据源怎么选

| 需求 | 首选 | 次选 | 不要 |
|---|---|---|---|
| 电商商品与价格 | 官方商家 API（有配额） | 商业数据 API（先算月成本） | 直接抓平台页面绕反爬 |
| 开源项目、依赖、漏洞 | GitHub API、OSV、deps.dev | 官方 GraphQL | 第三方镜像转售数据 |
| 学术文献 | OpenAlex / Crossref / arXiv / Semantic Scholar | Unpaywall 补全文链接 | 绕过付费墙取全文 |
| 通用网页发现 | 私有 SearXNG | 托管搜索 API（按配额） | 无来源的批量爬虫 |

### 3.2 检索结果落哪里

| 场景 | 落地方式 | 理由 |
|---|---|---|
| 需按关键词回查的历史结果 | SQLite FTS5 | 小型 VPS 撑得住，无外部依赖 |
| 语义近邻且总量小（< 10 万条） | FTS5 + 可选 sqlite-vec | 先用评测证明关键词不够，再上向量 |
| 一次性实时查询 | 只缓存原文 + TTL，不入库 | 避免脏数据堆积 |
| PDF / 大 HTML | 存对象存储或本地 `data/`，库里存指针 | 保持库小、备份快 |

### 3.3 上游失败怎么办

| 情况 | 处置 |
|---|---|
| 429 / 5xx 且已配备用源 | 降级到备源，响应标 `degraded: true` |
| 429 / 5xx 且无备用源 | 返回部分结果并标 `partial: true`，不返回静默空列表 |
| 超时 | 单源超时 ≤ `HTTP_TIMEOUT_SECONDS`，重试不超过 2 次且带退避 |
| 上游契约变化（字段消失） | 停下报错并指出字段，不猜默认值 |

## 4. 多步任务：用编号流程

### 4.1 新增一个检索端点

1. 读 `docs/architecture.md` 的端点设计，在 `docs/data-sources.md` 选定来源。
2. 在 `.env.example` 补所需键，在 `config/sources.example.yaml` 补来源配置。
3. 先写 `tests/` 的失败用例：正常路径、上游失败、字段缺失三条。
4. 实现分三层：路由 → 服务层 → 适配器；上游细节不得漏进路由。
5. 跑 `python -m pytest`、`ruff check .`、`ruff format --check .`。
6. 同步 `README.md` 端点表、`GET /v1/meta` 的端点清单与 `CHANGELOG.md`，以及对应 `docs/` 章节。
7. 提交：`feat(<scope>): <summary>`。

### 4.2 修一个检索结果错误

1. 复现并留证：查询、来源、期望值、实际值、上游原始响应片段。
2. 定位层：适配器解析 / 清洗 / 排序 / 缓存，四选一并说明依据。
3. 先写回归用例锁住该错误（先红）。
4. 修最小面，不顺带改相邻逻辑（先绿）。
5. 提交：`fix(<scope>): <summary>`，body 写根因而非过程。

## 5. 提交与分支

- Commit 格式：`<type>(<scope>): <summary>`，现在时祈使式、≤72 字符、不以句号结尾；`type` ∈ `feat` / `fix` / `docs` / `refactor` / `test` / `chore` / `perf` / `build` / `ci`。
- body 写"改了什么、为什么"，不写流水账；与正文之间空一行。
- 不用 `git add -A` 盲加；提交前用 `git status` 确认清单，逐项对照用户要求。
- 不提交：`.env*`（除 `.env.example`）、`data/`、`logs/`、`.temp/`、`.local/`、任何本地缓存与数据库文件。
- 多行中文正文：用 here-string 写无 BOM UTF-8 文件，再 `git commit -F <file>`。

## 6. 技能索引

必用（触发即加载，不要凭记忆复述）：

| 时机 | skill |
|---|---|
| 收到新功能或模糊需求 | `brainstorming` |
| 多步任务动工前 | `writing-plans` |
| 写实现代码之前 | `test-driven-development` |
| 声称完成之前 | `verification-before-completion` |
| 改完待交付 | `dev-quality` |

按需：`systematic-debugging`、`requesting-code-review`、`receiving-code-review`、`executing-plans`、`dispatching-parallel-agents`、`subagent-driven-development`、`finishing-a-development-branch`、`python-standards`、`security-check`、`code-review-dimensions`。

约束：skill 是流程，不是百科；单个 `SKILL.md` 超过 500 行必须拆到 `references/`。对外分发的 skill 副本（当前为 retrieval-hub）必须来自 `vX.Y.Z` annotated tag 并保留 frontmatter `metadata.version`；无版本号的副本视为脏副本，按 copy-paste distribution 处理。

## 7. 交付前验证（缺一不可）

- [ ] `python -m pytest` 通过，或明确说明为何跳过
- [ ] `ruff check .` 与 `ruff format --check .` 通过
- [ ] 本轮改动行覆盖率 ≥ 80%：先 `python -m pytest --cov=app --cov-report=xml:coverage.xml`，再 `python .agents/scripts/coverage_gate.py --coverage coverage.xml`
- [ ] `python .agents/scripts/check_version.py` 通过（发布时加 `--tag vX.Y.Z` 追加校验 tag）
- [ ] `git status` 只含预期文件
- [ ] 需要发到远端的正文已过 `python .agents/scripts/secret_scan.py <file>`
