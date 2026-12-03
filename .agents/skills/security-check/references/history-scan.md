# git 全历史敏感信息扫描

当前工作区的 grep 只能看现在。**已删除的文件、历史二进制产物、commit message 都还在 git 对象里**，用户说"扫历史"时按本文执行。

## 扫描对象（四类，缺一不可）

```bash
# 1) 全历史对象清单（含已删除文件），映射 sha → path
git rev-list --all --objects

# 2) blob 类型过滤后逐个导出内容（放到临时目录，扫描完删除）
git cat-file --batch-check --batch-all-objects | rg " blob "

# 3) 历史二进制产物：对象清单中过滤 *.zip / *.jar / *.tar.gz，解包后按文件扫
# 4) commit message
git log --all --format='COMMIT %h %an <%ae> %ad%n%s%n%b' --date=short
```

外加第 5 类：当前工作区的敏感文件名

```bash
git ls-files | rg -i "\.env$|\.pem$|\.key$|credentials|\.netrc|id_rsa"
```

## 模式集

在常规 token/key/password 之外，至少覆盖：

- PEM 私钥头；GitHub token（`ghp_` / `github_pat_`）；通用 `sk-`；`AKIA`；`xox[baprs]-`；
- JWT（`eyJ` 开头三段）；`Bearer <长串>`；
- URL 内嵌凭证（`https://user:pass@host`）；
- 私网地址（`10.` / `172.16-31.` / `192.168.` / `169.254.`）；
- 长 hex（32/40/64）或 base64（≥40）赋值给 `*_KEY` / `*_SECRET`。

## 误报甄别（必做）

| 形态 | 判定 |
|---|---|
| `${{ secrets.X }}`、`os.environ["X"]` | 运行时引用，非硬编码 |
| `https://oauth2:${token}@` | 模板字面量，非凭证 |
| 空串 SHA-256 `e3b0c442...` 等公知常量 | 误报 |
| 文档里的 `AKIA...` 示例（形如 `AKIAIOSFODNN7EXAMPLE`） | 误报，标注即可 |

命中后的三步定位：blob sha → 路径（对象清单反查）→ 引入它的 commit（`git log --all --find-object=<sha>`），并确认当前分支是否仍存在该文件。

处置口径：

- 仍存在于当前分支 → Critical，先建议轮换再谈清理；
- 仅历史残留、当前已移除 → Low/Info，说明"未重写历史"即可，不必推倒重来。

## Windows 执行陷阱（强制）

1. **二进制导出**：PowerShell 的 `>` 重定向会按文本转码破坏二进制，zip 解包全部失败。必须走字节级：
   `cmd /c "git -C <repo> cat-file blob <sha> > <path> 2>nul"`。
2. **编码一致**：同一导出文件不要混用 `Add-Content`（ANSI）与 `Out-File -Encoding utf8`，读取端按一种编码解析即可；典型症状是"扫描 0 命中，单独测有结果"。
3. **多行命令落脚本**：含 foreach 循环和大正则的单行命令容易触发审批超时，先写成 `.ps1` 放 `$env:TEMP`，跑完删除。
4. **超长行**：minified 产物是几千字符的单行，扫描脚本若"跳过 >2000 字符的行"会整段漏扫；只截断**输出**（取命中点前后 ±80 字符），不跳过输入。

## 交付

- 报告只列脱敏片段（前 4 位 + 掩码），不粘原文；
- 给结论：`需轮换 / 仅历史残留 / 无需处理`；
- 临时导出目录用完即删，且不得位于仓库内。
