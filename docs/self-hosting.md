# 自托管部署指南

把本服务部署到一台自管的 Linux VPS 的完整步骤，含部署形态取舍与未来扩展到双机（检索面 + 计算面）的路径。命令一律以普通用户 `ubuntu` 执行；`api.example.com` 指你解析到本机的子域名，出现处需替换。

机器规格不作为文档前提：服务按"资源受限的小型 VPS（约 1～2 GB 内存）"设计，装得下 Python 3.12 与 SQLite 即可。具体机器的资源账本与运维记录属于部署方内部资料，不随仓库分发。

## 1. 前置条件

| 项 | 要求 | 核对方法 |
|---|---|---|
| 域名解析 | `api.<你的域名>` A 记录指向本机公网 IP | `dig +short api.example.com` 返回本机 IP |
| 安全组 / 防火墙 | 放行 TCP 22（SSH）、443（HTTPS） | 云控制台安全组与 `ufw status` |
| 443 端口 | 空闲，由本服务的 TLS 终止进程独占 | `ss -ltnp \| grep ':443 '` 无其他监听 |
| 系统 | Ubuntu 24.04，Python 3.12 | `python3 --version` ≥ 3.12 |
| 时间同步 | 已启用 NTP | `timedatectl` 显示 synchronized |

## 2. 安装系统包

```bash
sudo apt update
sudo apt install -y git python3.12-venv sqlite3 cron
```

> 必须安装 `git`——部署目录用 git 管理以便按 tag 回滚；后续部署 SearXNG 时启动也依赖它。最小镜像不含 `cron`，漏装时备份与健康探测会静默失效，第 7 节末尾有自检命令。

Caddy 用官方仓库安装（Ubuntu 自带版本较旧）：

```bash
sudo apt install -y debian-keyring debian-archive-keyring apt-transport-https curl
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | sudo gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' | sudo tee /etc/apt/sources.list.d/caddy-stable.list
sudo apt update && sudo apt install -y caddy
```

## 3. 获取代码与依赖

```bash
cd /home/ubuntu
git clone <你的仓库地址> overseas-retrieval-hub
cd overseas-retrieval-hub
git checkout main

python3.12 -m venv .venv
.venv/bin/pip install -e .
```

验证安装：`.venv/bin/python -c "import app.main"` 无报错即通过。

## 4. 配置环境变量

```bash
cp .env.example .env
# 生成强随机 token 并写入
sed -i "s|^RETRIEVAL_API_TOKEN=.*|RETRIEVAL_API_TOKEN=$(openssl rand -hex 32)|" .env
chmod 600 .env
```

按需补充的可选项：

- `GITHUB_TOKEN`：认证后限额 5000 次/小时（未认证按 IP 仅 60 次/小时），强烈建议配置；
- `OPENALEX_MAILTO`：按上游当前政策填写，详见 [data-sources.md](data-sources.md)；
- `LARK_WEBHOOK_URL`：watchlist 任务的飞书推送地址，留空则只采集不推送。

其余键保持默认即可：缓存与两级限流默认开启（60 次/分钟），SQLite 落在 `./data/retrieval.db`。改完 `.env` 必须 `systemctl restart overseas-retrieval-hub` 才生效。

## 5. 安装 systemd 服务

若部署目录不是 `/home/ubuntu/overseas-retrieval-hub`，先把单元文件里的 `WorkingDirectory`、`EnvironmentFile`、`ExecStart` **三处路径一起替换**；漏改 `EnvironmentFile` 会表现为服务 running 但接口 401/503。

```bash
sudo cp deploy/overseas-retrieval-hub.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now overseas-retrieval-hub
```

单元文件已内置资源保护（`MemoryMax=300M`、`CPUQuota=25%`），按小型 VPS 与同机共存服务的场景设定。冷启动需要等首次 import 与页缓存预热，热启动明显更快；用就绪循环等待，不要固定 `sleep 2`：

```bash
for i in $(seq 1 60); do
  curl -fsS http://127.0.0.1:8000/readyz >/dev/null && break
  sleep 1
done
systemctl status overseas-retrieval-hub --no-pager
curl -fsS http://127.0.0.1:8000/readyz && echo OK
```

`/healthz` 只证明进程活着；`/readyz` 额外检查 SQLite 可读，部署与排障都以 `/readyz` 为准。

## 6. TLS 终止与反向代理（Caddy）

```bash
sudo install -d -o caddy -g caddy /var/log/caddy
sudo cp deploy/Caddyfile.example /etc/caddy/Caddyfile
sudo sed -i 's/api\.example\.com/api.<你的域名>/' /etc/caddy/Caddyfile

# validate 以 root 运行，会真的创建 root:root 的日志文件；必须把属主改回 caddy
sudo caddy validate --config /etc/caddy/Caddyfile
sudo chown -R caddy:caddy /var/log/caddy

sudo systemctl enable --now caddy
```

本配置只开 443：全局 `auto_https disable_redirects` 关闭 80 端口跳转，站点内 `issuer acme { disable_http_challenge }` 关闭 HTTP-01 挑战，Let's Encrypt 只走 TLS-ALPN-01，因此安全组和 ufw 都不需要放行 80。Caddy 会自动申请并续期 ACME 证书。验证：

```bash
curl -fsS https://api.<你的域名>/readyz && echo OK
```

若 Caddy 起不来并报 `permission denied /var/log/caddy/retrieval-access.log`，执行 `sudo chown -R caddy:caddy /var/log/caddy` 后重启；若证书签发失败，先查 `journalctl -u caddy -n 50`，常见原因是 DNS 未生效或 443 未放行。

> 443 被其他服务占用时，本方案无法同时提供 TLS 与网关访问。多服务共用 443 时应改用按 SNI/路径分流的统一入口，而不是让两个进程抢占端口。

## 7. 端到端验收

```bash
export TOKEN=$(grep '^RETRIEVAL_API_TOKEN=' .env | cut -d= -f2)

# 未带 token 应返回 401
curl -s -o /dev/null -w '%{http_code}\n' https://api.<你的域名>/v1/oss/search?provider=github

# 带 token 正常检索
curl -s --oauth2-bearer "$TOKEN" \
  'https://api.<你的域名>/v1/oss/search?provider=github&repository=fastapi/fastapi'

# 立即重复同一请求：results[0].cached 应为 true，说明缓存生效
```

验收清单：

- [ ] `/healthz` 与 `/readyz` 外网均可访问，返回 200
- [ ] 无 token 请求返回 401，错误体为统一 envelope
- [ ] 带 token 检索返回结果且含 `source_url`、`fetched_at`
- [ ] 重复请求 `cached=true`，`fetched_at` 与首次一致
- [ ] 限流可按下面步骤复现 429 与 `Retry-After`

限流不要用"串行打 61 次"验证：令牌桶容量 60、每秒回填 1 个，串行请求会被回填追平。临时把预算调小再测：

```bash
# 在 .env 设 RATE_LIMIT_PER_MINUTE=3，重启后连续请求 4 次
sed -i 's/^RATE_LIMIT_PER_MINUTE=.*/RATE_LIMIT_PER_MINUTE=3/' .env
sudo systemctl restart overseas-retrieval-hub
for i in 1 2 3 4; do
  curl -s -o /dev/null -w '%{http_code} ' --oauth2-bearer "$TOKEN" \
    'https://api.<你的域名>/v1/oss/search?provider=github&repository=fastapi/fastapi'
done; echo
# 期望前 3 次 200，第 4 次 429，响应头 Retry-After 约 20 秒；测完改回 60 并重启
```

## 8. 例行运维

**SQLite 备份**（WAL 模式下必须用 `.backup`，禁止直接 cp 数据库文件）：

```bash
sudo tee /usr/local/bin/backup-db >/dev/null <<'EOF'
#!/bin/bash
set -e
DEST=/home/ubuntu/backups
mkdir -p "$DEST"
DB=/home/ubuntu/overseas-retrieval-hub/data/retrieval.db
sqlite3 "$DB" ".backup '$DEST/retrieval-$(date +%F).db'"
find "$DEST" -name 'retrieval-*.db' -mtime +7 -delete
EOF
sudo chmod +x /usr/local/bin/backup-db

# 每天低峰时段备份（按本机业务节奏选择 off-peak 时间）
(crontab -l; echo '10 4 * * * /usr/local/bin/backup-db') | crontab -
```

**健康探测**（失败推飞书交互卡片；状态翻转才通知，持续故障每 30 分钟提醒一次，恢复发一条。探测与告警只使用 `/readyz`；`/healthz` 仍用于容器存活与版本核对，不触发告警）：

```bash
sudo install -m 755 deploy/health-probe.sh /usr/local/bin/orh-health-probe

# 凭据单独放 600 权限文件，避免进入 shell 历史与仓库
install -d -m 700 ~/.config/orh
install -m 600 /dev/null ~/.config/orh/health-probe.env
nano ~/.config/orh/health-probe.env
# 写入两行（值用单引号包住）：
# FEISHU_WEBHOOK_URL='https://open.feishu.cn/open-apis/bot/v2/hook/...'
# FEISHU_SIGNING_SECRET='...'    # 机器人未开启签名校验可省略

# 验证 webhook 与签名：应收到一张蓝色“健康告警接入验证”卡片，不写状态文件
/usr/local/bin/orh-health-probe --test

# 手动验证状态翻转（健康时应无输出）
/usr/local/bin/orh-health-probe
sudo systemctl stop overseas-retrieval-hub
/usr/local/bin/orh-health-probe        # 应收到一条红色告警
sudo systemctl start overseas-retrieval-hub
for i in $(seq 1 60); do curl -fsS http://127.0.0.1:8000/readyz >/dev/null && break; sleep 1; done
/usr/local/bin/orh-health-probe        # 应收到一条绿色恢复

(crontab -l; echo '*/5 * * * * /usr/local/bin/orh-health-probe') | crontab -
```

探测脚本把状态文件放在 `~/.local/state/orh-health-probe.state`（可用 `ORH_PROBE_STATE` 覆盖），不要放 `/run`——该目录归 root，普通用户写入失败会让去重逻辑静默失效。

**cron 自检**：最小镜像漏装 `cron` 时，备份与探测都不会执行，也不会有明显报错：

```bash
systemctl is-enabled cron && crontab -l
```

**日志**：服务日志走 journald，编辑 `/etc/systemd/journald.conf` 设 `SystemMaxUse=200M` 后 `sudo systemctl restart systemd-journald`。uvicorn 访问日志已在单元文件里用 `--no-access-log` 关闭，只保留 `app.access` 的结构化 JSON（含 `request_id`、`duration_ms`）；Caddy 访问日志按 10MiB×5 轮转。

**升级流程**（tag 固定，不用浮动的 `main`）：

```bash
cd /home/ubuntu/overseas-retrieval-hub
git fetch --tags
git checkout vX.Y.Z          # 换成 CHANGELOG 中确认过的发布 tag
.venv/bin/pip install -e .
sudo systemctl restart overseas-retrieval-hub
for i in $(seq 1 60); do curl -fsS https://api.<你的域名>/readyz >/dev/null && break; sleep 1; done
curl -fsS https://api.<你的域名>/readyz && echo OK
curl -fsS https://api.<你的域名>/healthz   # version 应等于 tag 去掉 v 前缀
```

版本号的唯一真源是 annotated tag；`git checkout main` 只用于临时排查，不作为部署状态。回滚：`git checkout v<上一版本>` 后重复安装与重启。数据库 schema 迁移在启动时自动执行且幂等（`PRAGMA user_version` 控制），升级无需手工改库。

## 9. 故障排查

| 现象 | 排查顺序 |
|---|---|
| `/v1/*` 全部 503 | `.env` 未配置 `RETRIEVAL_API_TOKEN`（fail-closed）；查 `systemctl show overseas-retrieval-hub -p EnvironmentFiles` |
| `/readyz` 503 但 `/healthz` 200 | SQLite 不可读：查 `SQLITE_PATH`、`ls -l data/`、磁盘余量；`chown`/权限修复后重启 |
| Caddy 报 `permission denied /var/log/caddy/...` | `caddy validate` 以 root 创建了日志文件：`sudo chown -R caddy:caddy /var/log/caddy && sudo systemctl restart caddy` |
| 证书签发失败 | DNS 是否生效 → 安全组/ufw 是否放行 443 → `journalctl -u caddy -n 50`；确认 443 未被其他服务占用 |
| 443 / 8000 端口被占 | `ss -ltnp \| grep -E ':(443\|8000) '` 定位占用进程后停用或改端口 |
| 大量 429 | 调用方超 60 次/分钟；确认是否需要调高 `RATE_LIMIT_PER_MINUTE` |
| 上游 429/5xx 且响应带 `stale=true` | 属预期行为（缓存回退）；持续出现则检查 `GITHUB_TOKEN` 与出口 IP 状态 |
| `database is locked` | 有进程长期持锁；查是否有手工 sqlite 会话未退出，网关侧 busy_timeout 为 5 秒 |
| 内存告警/重启 | `journalctl -u overseas-retrieval-hub \| grep -i oom`；确认 `MemoryMax=300M` 下是否有异常大响应 |
| 服务频繁重启 | `journalctl -u overseas-retrieval-hub -n 100` 看启动错误；常见为 `.env` 键名拼写错误 |

## 10. 部署形态与演进

### 10.1 单机（默认）

```text
调用方 ──HTTPS(443)──▶ Caddy（api.<域名>，ACME 自动证书）
                        └──▶ uvicorn 127.0.0.1:8000（1 worker）
                              ├─ 垂直 API / SearXNG(127.0.0.1) / 网页抓取 → 直接出网
                              └─ SQLite：响应缓存 + jobs 任务表（+ FTS5）
```

- 优点：单机运维最简、上游延迟最优、零新增组件。
- 缺点：重 CPU 任务天花板低，正文提取与索引需锁并发 1 并错峰。
- 可覆盖路线图阶段 1～3；阶段 4 向量检索需先确认内存余量。

### 10.2 双机（演进路径）

```text
调用方 ──HTTPS──▶ 检索面（网关 + SearXNG + 缓存/任务表）
                    └──任务下发/回传（HTTPS + token）──▶ 计算面
                                                        正文提取 / PDF 解析 / embedding / FTS 批量索引
```

分工原则：**抓取与上游检索留在检索面，纯 CPU 解析下沉到计算面**。计算面所在网络若无法稳定访问目标上游，不能把 SearXNG 或上游调用迁过去。worker 采用拉取模式，无公网入站端口、不需要域名。

契约已在单机阶段预留：`app/models/tasks.py` 的 `JobCreate`/`JobRecord` 与 `jobs` 表（幂等键、租约、重试、结果字段）。接入 worker 时只需实现拉取、执行与回传，网关侧无需改动。

切换触发线（任一满足即接入计算面）：

1. 正文提取 P95 超出 CPU 预算，单请求提取长期超过 2 秒；
2. 异步任务排队出现分钟级积压；
3. CPU 突发额度反复耗尽，同机其他服务受影响。

### 10.3 worker 的项目形态

当前不新建独立项目。worker 与网关唯一共享的是任务契约，两端同为 Python 且同一人维护，此规模的主流做法是单仓多包：

```text
overseas-retrieval-hub/
├─ app/                 # 网关
└─ worker/              # 计算面（后续新增，独立 venv 与 requirements）
```

拆分为独立仓库的触发线：worker 交由他人或独立团队维护、需要独立发布版本、或更换实现语言（此时契约退化为 HTTP API + JSON Schema）。任务量显著上升后，可把自建 SQLite 轮询换成托管队列，契约层保持不变。

## 11. 暂不部署的部分

- **SearXNG**：当前未部署；需要通用网页发现时按 [searxng-deployment.md](searxng-deployment.md) 执行，仍与网关同机、只监听 `127.0.0.1`。
- **计算面 worker**：契约已预留（`jobs` 表），按第 10.2 节触发线再接入，本文档无需改动。

## 12. SearXNG 部署

SearXNG 的完整安装、配置、uWSGI、systemd、验收与运维步骤已拆到独立文档 [searxng-deployment.md](searxng-deployment.md)，便于与网关分开发布或单独维护。部署形态仍是单机海外检索面（第 10.1/10.2 节），不需要国内 + 海外双机。
