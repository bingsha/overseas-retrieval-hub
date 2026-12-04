# 部署形态与演进路线

本文记录目标机器的实测结论、两种部署形态的取舍，以及未来接入国内计算面的路径。机器细节与采样数据见仓库根目录的部署评估报告（该报告含主机地址与服务信息，不随仓库分发）。

## 1. 目标机器与约束

- 形态：海外（日本大阪）OCI `VM.Standard.E2.1.Micro`，1/8 OCPU 突发型 + 1 GB 内存，Ubuntu 24.04 + Python 3.12 + SQLite 3.45（FTS5 可用）。
- 实测：网关常驻约 54 MiB，SearXNG 空载 76 MiB、搜索峰值 85 MiB，内存余量约 520 MiB，磁盘 38 GB 可用；内存不是瓶颈，**突发型 CPU 是**。
- 网络位置是最有价值的资产：到 GitHub 约 0.11 s、arXiv 0.25 s、OpenAlex 0.74 s。
- 443 端口平时空闲（应急代理默认停用），可让 Caddy 正常终止 TLS；应急代理启用期间与网关互斥。

## 2. 方案 A：单海外 VPS（当前采纳）

```text
调用方 ──HTTPS(443)──▶ Caddy（api.<域名>，ACME 自动证书）
                        └──▶ uvicorn 127.0.0.1:8000（1 worker）
                              ├─ 垂直 API / SearXNG(127.0.0.1) / 网页抓取 → 直接出网
                              └─ SQLite：响应缓存 + jobs 任务表（+ 阶段 3 的 FTS5）
```

- 部署样例见 `deploy/Caddyfile.example` 与 `deploy/overseas-retrieval-hub.service`。
- 域名：不为海外机器单独申请域名，使用现有域名的 `api.` 子域指向海外 IP；DNS 建议托管在 Cloudflare 并保持灰云直连以保延迟。
- 应急代理需要 443 时：`systemctl stop caddy && systemctl start xray`，结束后反向；SSH 始终可用于远程切换。
- 可覆盖路线图阶段 1～3（垂直检索、SearXNG 与受限正文提取、FTS5 小规模 watchlist）；阶段 4 向量检索因内存余量不足不做。
- 优点：单机运维最简、上游延迟最优、零新增组件。缺点：重 CPU 任务天花板低（正文提取与索引需锁并发 1 并错峰）。

## 3. 方案 B：双 VPS（既定演进路径）

```text
调用方 ──HTTPS──▶ 大阪检索面（网关 + SearXNG + 缓存/任务表）
                    └──任务下发/回传（HTTPS + token）──▶ 国内 4C4G 计算面
                                                        正文提取 / PDF 解析 / embedding / FTS 批量索引
```

分工原则：**抓取留在海外，解析交给国内**。国内 IP 无法稳定访问 Google/DDG 与部分学术源，因此 SearXNG 与全部上游检索必须留在大阪；国内只做纯 CPU 处理。worker 采用拉取模式，无公网入站端口、不需要域名。

契约已在方案 A 阶段预留：`app/models/tasks.py` 的 `JobCreate`/`JobRecord` 与 `jobs` 表（幂等键、租约、重试、结果字段）。接入 worker 时只需实现拉取、执行与回传，网关侧无需改动。

切换触发线（任一满足即接入国内 worker）：

1. 正文提取 P95 超出 CPU 预算，单请求提取长期超过 2 秒；
2. 异步任务排队出现分钟级积压；
3. 突发额度反复耗尽，同机其他服务受影响。

## 4. worker 的项目形态

当前不新建独立项目。worker 与网关唯一共享的是任务契约，两端同为 Python 且同一人维护，业界此规模的主流做法是单仓多包：

```text
overseas-retrieval-hub/
├─ app/                 # 网关
└─ worker/              # 国内计算面（阶段 5 新增，独立 venv 与 requirements）
```

拆分为独立仓库的触发线：worker 交由他人或独立团队维护、需要独立发布版本、或更换实现语言（此时契约退化为 HTTP API + JSON Schema）。

若未来任务量显著上升，可把自建 SQLite 轮询换成托管队列（如 Cloudflare Queues、Upstash Redis），契约层保持不变。

## 5. 与路线图的对应

| 阶段 | 本机决策 |
|---|---|
| 1 垂直检索 API | 已实现；缓存与限流已上线 |
| 2 SearXNG + `/v1/fetch` | SearXNG 可部署（需先装 git 并开启 JSON 格式）；正文提取并发锁 1 |
| 3 FTS5 RAG | 做，watchlist 控制在数百文档量级 |
| 4 向量检索 | 本机不做，内存余量不足 |
| 5 独立解析节点 | 对应方案 B 的国内计算面 |
