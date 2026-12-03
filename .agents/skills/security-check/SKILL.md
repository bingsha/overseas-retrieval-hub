---
name: security-check
description: 代码级安全审查：硬编码凭证、注入、鉴权、SSRF、依赖、加密、路径遍历，含 git 全历史扫描。用户要求安全审计或改动涉及鉴权/输入/凭证时加载。
license: MIT
metadata:
  origin: adapted for this repo
---

# 安全审查

对当前仓库做代码级扫描，输出带严重度与整改建议的报告。**扫描不等于判定**：每条命中都要回到上下文确认，误报要标出来而不是删掉。

## 审查范围

先明确三件事再动手：审查路径（全仓 / 子目录 / 单个 PR 的 diff）、关注点（默认全维度）、是否含 git 历史。

```bash
git -C <repo> status --short          # 未提交改动
git -C <repo> log --oneline -5        # 当前上下文
```

## 六个维度

### 1. 硬编码凭证

```bash
rg -n --hidden -S "(token|api[_-]?key|secret|password|passwd)\s*[:=]\s*['\"][^'\"]{6,}" -g '!*.md' -g '!.git/**'
rg -n -S "-----BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY" -g '!.git/**'
git -C . ls-files | rg -i "\.env$|\.pem$|\.key$|credentials|\.netrc|id_rsa"
```

判定：`${{ secrets.X }}`、`<TOKEN>`、`[REDACTED]`、从环境变量读取的都是**误报**，标 Info 说明原因。

### 2. 注入

```bash
# SQL 拼接（本仓最高频）
rg -n -S "execute(f?)\s*\(\s*(f\"|f'|.*%\s*\(|.*\+)" -g '*.py'
rg -n -S "text\(f\"|\.format\(.*SELECT" -g '*.py'

# 命令执行
rg -n -S "subprocess\.(run|Popen|call)\(|os\.system\(|shell=True" -g '*.py'

# 模板 / 表达式注入
rg -n -S "\beval\(|\bexec\(|pickle\.loads|yaml\.load\(" -g '*.py'
```

### 3. 鉴权与 SSRF（本仓核心风险）

```bash
rg -n -S "Depends\(.*auth|verify_token|Authorization|HTTPBearer|api_key" -g '*.py'
rg -n -S "httpx\.(get|post|request)|follow_redirects|urlparse|urljoin" -g '*.py'
rg -n -S "127\.0\.0\.1|localhost|169\.254|10\.|192\.168" -g '*.py'
```

必查项：
- 每个对外端点是否都有鉴权依赖（除 `/health` 等显式公开端点）；
- 用户可控 URL 是否校验 scheme/host/解析后 IP，重定向每一跳是否重校验；
- 是否存在"只挡字符串域名、不挡解析后 IP"的绕过形态。

### 4. 敏感信息泄露

```bash
rg -n -S "print\(|logger\.(debug|info)\(.*(token|key|secret|password)" -g '*.py'
rg -n -S "detail=str\(e\)|traceback|\.format_exc" -g '*.py'
rg -n -S "https?://[^/\"']*:[^/@\"']*@" -g '!*.md'
```

判定：对外错误响应含堆栈或内部路径 = High；日志含凭证 = Critical。

### 5. 依赖与加密

```bash
# 已知漏洞（需联网）
pip-audit -r requirements.txt         # 或 uv pip audit
rg -n -S "import (md5|sha1)|hashlib\.(md5|sha1)|random\.random|DES|RC4" -g '*.py'
```

判定：安全问题用 `hashlib.md5` / `random` 生成令牌 = High；仅用于缓存键或校验和 = Info（写清用途）。

### 6. 路径遍历与文件操作

```bash
rg -n -S "open\(|Path\(|shutil\.|os\.remove|os\.makedirs" -g '*.py'
rg -n -S "\.\./|resolve\(\)|is_relative_to" -g '*.py'
```

判定：用户输入拼进路径且未 `resolve()` + `is_relative_to()` 校验 = High；`chmod 777` / `0o777` = Medium。

## 历史扫描

用户明确要求"扫历史提交 / 历史泄露"时，按 [references/history-scan.md](references/history-scan.md) 执行：覆盖已删除文件、历史二进制产物、commit message，并给出误报甄别与 Windows 下的二进制导出陷阱。

## 严重度与报告

| 级别 | 定义 | 示例 |
|---|---|---|
| Critical | 可直接利用、影响生产 | 硬编码生产 token、SQL 注入、任意 SSRF |
| High | 高概率或高影响 | 端点缺鉴权、堆栈外泄、路径遍历 |
| Medium | 有条件利用 | 弱加密用于安全用途、宽松文件权限 |
| Low | 最佳实践 | 调试日志残留、依赖版本过期 |
| Info | 信息性 | 误报、可改进项 |

报告模板：

```markdown
## Security Audit: overseas-retrieval-hub

- 范围：<路径 / PR>
- 时间：<UTC>
- 总发现：N（C:x H:x M:x L:x I:x）

### #1 [Critical] <标题>
- 文件：`app/services/fetch.py:42`
- 问题：<一句话>
- 证据：`<脱敏后的代码片段>`
- 影响：<攻击场景>
- 修复：<具体改法>
- 参考：CWE-xxx

### 误报说明
- `app/core/config.py:12` 命中 token 赋值，实为读取环境变量 → Info
```

## 硬约束

- 报告里的敏感值**必须脱敏**（保留前 4 位 + 掩码），不整段粘贴。
- 发现真实凭证时：先建议**轮换**，再谈提交历史清理——已推送即视为泄露，删 commit 不够。
- 不把报告写进仓库根目录；落 `../.temp/` 或用户指定位置。
- 无证据不下结论；"看起来像注入"要给出可达的数据流路径。
