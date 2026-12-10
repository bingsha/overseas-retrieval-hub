# SearXNG 部署指南（私有网页发现层）

本文件是 SearXNG 的独立部署指南，供海外检索网关的 `/v1/web/search?provider=searxng` 使用。它可以随本仓库维护，也可以复制到部署环境单独维护；与网关的契约集中在第 5 节，安装与运维部分不依赖网关代码。

> 当前状态：项目默认没有部署 SearXNG，网关可用 `provider=deepseek` 单源运行。需要多引擎覆盖、隐私或成本优化时再按本指南部署。

## 0. 部署形态

- SearXNG 属于**海外检索面**，与网关、Caddy、SQLite 同机部署，只监听 `127.0.0.1`。
- **不需要国内 + 海外双机**。双机（检索面 + 计算面）只在正文提取、PDF 解析、embedding 等纯 CPU 任务触及扩容线时启用；SearXNG 是上游检索，不迁到计算面。
- 仓库内依据：`docs/self-hosting.md` 第 10.1/10.2 节、`docs/architecture.md` 第 6.2 节。
- 下文以 Ubuntu 24.04 为例；其他发行版替换包名即可。

## 1. 前置条件

| 项 | 要求 |
|---|---|
| 网络 | 海外出口，能访问 Google、DuckDuckGo 等目标引擎；数据中心 IP 仍可能遇到 CAPTCHA 或限流 |
| 端口 | `127.0.0.1:8080` 空闲，且**不对公网开放** |
| 依赖 | `git`、Python 3.12、编译工具链；网关部署指南第 2 节已装 `git` |
| 资源 | SearXNG 空载约 76 MiB、搜索峰值约 85 MiB；与网关、Caddy 同机时留出 CPU 突发余量 |
| 维护 | 需要有人负责 `settings.yml`、引擎可用性与升级；没有负责人时先不要部署 |

## 2. 安装

```bash
# 依赖
sudo apt install -y python3-dev python3-babel python3-venv \
  uwsgi uwsgi-plugin-python3 build-essential libxslt1-dev zlib1g-dev libffi-dev libssl-dev

# 独立系统用户与目录
sudo useradd --system --shell /bin/bash --home-dir /usr/local/searxng \
  --comment 'SearXNG private metasearch' searxng
sudo mkdir -p /usr/local/searxng
sudo chown -R searxng:searxng /usr/local/searxng

# 代码与虚拟环境
sudo -u searxng git clone https://github.com/searxng/searxng /usr/local/searxng/searxng-src
sudo -u searxng python3 -m venv /usr/local/searxng/searx-pyenv
sudo -u searxng /usr/local/searxng/searx-pyenv/bin/pip install -U pip setuptools wheel \
  pyyaml msgspec typing-extensions pybind11
sudo -u searxng /usr/local/searxng/searx-pyenv/bin/pip install \
  --use-pep517 --no-build-isolation -e /usr/local/searxng/searxng-src
```

## 3. 配置 `settings.yml`

```bash
sudo mkdir -p /etc/searxng
sudo cp /usr/local/searxng/searxng-src/utils/templates/etc/searxng/settings.yml \
  /etc/searxng/settings.yml
sudo sed -i "s/ultrasecretkey/$(openssl rand -hex 32)/g" /etc/searxng/settings.yml
sudo chown searxng:searxng /etc/searxng/settings.yml
sudo chmod 600 /etc/searxng/settings.yml
```

与网关相关的必改项：

```yaml
use_default_settings: true

search:
  formats:
    - html
    - json          # 不启用时 /search?format=json 返回 403

server:
  bind_address: "127.0.0.1"
  port: 8080        # 与 SEARXNG_BASE_URL 的端口一致
  limiter: false    # 私有实例，只有网关从回环访问；开启后可能把网关请求限流成 429
  public_instance: false
  # secret_key 已由上面的 sed 写入；不要用占位符覆盖它
```

可选：收窄引擎集合，降低 fan-out 与 CPU。把 `use_default_settings: true` 换成：

```yaml
use_default_settings:
  engines:
    keep_only:
      - duckduckgo
      - bing
      - brave
      - google
```

需要 key 或长期触发 CAPTCHA 的引擎先不要启用；字段说明见官方 [settings 文档](https://docs.searxng.org/admin/settings/settings.html)。

## 4. uWSGI 与 systemd

`/etc/uwsgi/apps-available/searxng.ini`：

```ini
[uwsgi]
uid = searxng
gid = searxng
chdir = /usr/local/searxng/searxng-src/searx
env = SEARXNG_SETTINGS_PATH=/etc/searxng/settings.yml
env = LANG=C.UTF-8
env = LANGUAGE=C.UTF-8
env = LC_ALL=C.UTF-8
plugins = python3
module = searx.webapp
virtualenv = /usr/local/searxng/searx-pyenv
pythonpath = /usr/local/searxng/searxng-src
master = true
lazy-apps = true
workers = 1
threads = 4
enable-threads = true
http-socket = 127.0.0.1:8080
buffer-size = 8192
disable-logging = true
```

`/etc/systemd/system/searxng.service`：

```ini
[Unit]
Description=SearXNG private metasearch (loopback)
After=network.target

[Service]
Type=simple
User=searxng
Group=searxng
ExecStart=/usr/bin/uwsgi --ini /etc/uwsgi/apps-available/searxng.ini
Restart=always
RestartSec=3
MemoryMax=256M
CPUQuota=50%
NoNewPrivileges=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now searxng
```

`MemoryMax` 与 `CPUQuota` 是上限，不是预占。若 1 worker + 4 线程出现排队，再按实测提高 `workers`/`MemoryMax`，同时确认网关 `MemoryMax=300M` 与整机余量。**不要给 8080 开公网，也不要给 SearXNG 加 Caddy 路由。**

## 5. 网关接入契约

网关配置（路径按实际部署替换）：

```bash
# /home/ubuntu/overseas-retrieval-hub/.env
SEARXNG_BASE_URL=http://127.0.0.1:8080
```

改完必须重启网关：

```bash
sudo systemctl restart overseas-retrieval-hub
```

网关对 SearXNG 的请求形状：

```text
GET http://127.0.0.1:8080/search
  ?q=<query>
  &format=json
  &categories=general
  &safesearch=1
  &pageno=1
  [&language=<lang>]
```

契约要求：

- `format=json` 必须在 `settings.yml` 的 `search.formats` 中启用，否则网关收到 403 并映射为 `server_misconfigured`；
- 响应必须含 `results` 数组；`unresponsive_engines` 是 `[engine, message]` 二元组数组；
- 调用时显式传 `provider=searxng`，不要依赖默认值；
- **A2 加固尚未实现前**，网关会把“引擎全部不可用”误判为 `results: []` 并缓存 6 小时；部署后先用第 6 节直接检查 SearXNG，不要用网关空结果判断引擎健康。

## 6. 验收

```bash
# 1) JSON 契约：200 且返回 results 即格式已开启；403 表示 formats 缺少 json
curl -fsS 'http://127.0.0.1:8080/search?q=searxng&format=json' | head -c 200

# 2) 引擎健康：查看哪些引擎不可用
curl -fsS 'http://127.0.0.1:8080/search?q=searxng&format=json' \
  | python3 -c 'import json,sys; print(json.load(sys.stdin).get("unresponsive_engines"))'

# 3) 经网关调用
curl -fsS --oauth2-bearer "$RETRIEVAL_API_TOKEN" \
  "https://api.<你的域名>/v1/web/search?provider=searxng&query=searxng%20json&limit=3"
```

期望：第 3 步返回 200，`sources[0].name == "searxng"`。若 `degraded=true`，说明部分引擎不可用；若 `unresponsive_engines` 非空且 `results` 为空，按第 7 节处理。

## 7. 引擎健康与故障排查

| 现象 | 排查与处置 |
|---|---|
| `/search?format=json` 返回 403 | `settings.yml` 的 `search.formats` 没有 `json`；补上后重启 `searxng` |
| 网关返回 503 `server_misconfigured` | `.env` 没有 `SEARXNG_BASE_URL`，或改完没重启网关 |
| 网关返回 503 `upstream_unavailable`（A2 实现后） | 查 `unresponsive_engines`：网络/DNS、出口 IP 被限流或 CAPTCHA；先减少引擎，再考虑 Brave API 等带 key 的引擎 |
| 回环请求被 429 | `server.limiter` 仍为 `true`；私有实例设为 `false` |
| uWSGI 报找不到 `python3` 插件 | 确认已装 `uwsgi-plugin-python3`，且 `plugins = python3` |
| 服务被 OOM 杀死 | 降低 `workers`/`threads`，或按实测提高 `MemoryMax`；不要与网关抢同一份余量 |
| 搜索很慢但引擎都有结果 | 减少引擎 fan-out；先确认上游延迟，再调 `outgoing.request_timeout`；网关侧仍有 `HTTP_TIMEOUT_SECONDS` 总预算 |
| 需要看 uWSGI 访问日志 | 把 `disable-logging` 改为 `false`，排查完再关回去 |

引擎长期失败的处置顺序：先看 `unresponsive_engines` 的错误类型（timeout / CAPTCHA / access denied），再决定禁用该引擎、换出口 IP，或为 SearXNG 配置代理；不要用轮换 UA、绕验证码等方式硬扛。

## 8. 升级、回滚与备份

升级前先读官方 [Migrate and stay tuned](https://docs.searxng.org/admin/update-searxng.html)；SearXNG 迭代快，配置项可能变化。

```bash
sudo -u searxng git -C /usr/local/searxng/searxng-src fetch --tags
sudo -u searxng git -C /usr/local/searxng/searxng-src checkout <tag>
sudo -u searxng /usr/local/searxng/searx-pyenv/bin/pip install \
  --use-pep517 --no-build-isolation -e /usr/local/searxng/searxng-src
sudo systemctl restart searxng
```

回滚：`git checkout <上一 tag>` 后重复安装与重启。

`settings.yml` 含 `secret_key`，单独备份并保持 600，不要进仓库：

```bash
sudo install -m 600 /etc/searxng/settings.yml \
  /home/ubuntu/backups/searxng-settings-$(date +%F).yml
```

## 9. 安全边界与维护责任

- 只监听 `127.0.0.1`；不开放安全组，不加 Caddy 路由，不把 8080 暴露到公网。
- `settings.yml` 的 `secret_key` 与网关 `.env` 同等级对待：600 权限，不进仓库、不进日志。
- 不用 SearXNG 绕过验证码、付费墙或访问控制；引擎被限流时按第 7 节降级。
- 部署后需要明确维护人：`settings.yml`、引擎可用性、升级节奏。没有维护人时保持 `provider=deepseek` 单源运行。

## 10. 最小检查清单

- [ ] `systemctl status searxng` 为 active (running)
- [ ] `curl 'http://127.0.0.1:8080/search?q=test&format=json'` 返回 200 与 `results`
- [ ] `unresponsive_engines` 为空或只有可接受的少量引擎
- [ ] 网关 `.env` 有 `SEARXNG_BASE_URL=http://127.0.0.1:8080` 并已重启
- [ ] `GET /v1/web/search?provider=searxng&query=...` 返回 200 且 `sources[0].name == "searxng"`
- [ ] 8080 未对公网开放，Caddy 没有 SearXNG 路由
- [ ] `settings.yml` 已单独备份（600 权限）
