---
name: dev-quality
description: 本地质量门禁：ruff 检查与格式、pytest 全量、增量行覆盖率 ≥80%，任一步失败即停。改完代码待交付时加载。
license: MIT
metadata:
  origin: adapted for this repo
---

# 本地质量门禁

交付前按顺序跑完五步，任一步失败立即停止，不得跳步、不得"先提交再补"。

```text
格式检查 → 静态检查 → 全量测试 → 增量覆盖率 → 提交前自检
   fail       fail         fail         fail          fail
  停止        停止         停止         停止          停止
```

## 1. 格式与静态检查

```bash
ruff format --check .
ruff check .
```

判定：退出码 0。有告警必须修，不允许新增 `# noqa` 压制；批量压制等同跳过门禁。

## 2. 全量测试

```bash
python -m pytest -q
```

判定：
- 退出码 0；
- 无 `skip`（确有理由要在交付说明里点名，不许静默跳过）；
- 无 `error` / `warning` 级别的收集错误。

只跑改动相关用例不算通过——回归是底线。

## 3. 增量行覆盖率 ≥ 80%

只测本轮改动行，不用全量覆盖率凑数（旧代码覆盖率低是常态，不是借口）。

```bash
# 1) 产出覆盖率报告（coverage.py 的 XML 格式）
python -m pytest --cov=app --cov-report=xml:coverage.xml -q

# 2) 用 merge-base 圈定改动行并计算
python .agents/scripts/coverage_gate.py --coverage coverage.xml
```

口径：

| 项 | 定义 |
|---|---|
| 分母 | `git merge-base HEAD origin/main` → 当前工作区的改动行中，属于 `app/` 的可执行行 |
| 排除 | 测试代码、`docs/`、配置、迁移脚本、纯注释与空行 |
| 分子 | 报告中命中（`hits > 0`）的行 |
| 未进报告 | 文件未被采集 → 按**未覆盖**计，不算通过 |
| 退出码 | `0` 达标 / `1` 未达标 / `2` 无法测量（缺报告、缺依赖） |

`2` 是"无法证明"，不得当通过；要在交付里写明原因与替代验证（例如：纯配置改动无代码行可测）。

## 4. 门禁之外的补充检查

按改动面选择性执行，命中就必须做：

| 改动面 | 追加检查 |
|---|---|
| 新增或修改 HTTP 调用 | 超时、重试上限、SSRF 校验三件套逐条核对（见 `python-standards` 第 4 节） |
| 新增 SQL | 参数化、有无 `LIMIT`、有无空 WHERE（见 `code-review-dimensions`） |
| 改 `.env.example` / 配置样例 | 与代码读取的键名逐一对齐，缺键即启动失败 |
| 改 `docs/` 或 `README.md` | 链接可达、与实现一致 |

## 5. 提交前自检

- [ ] `git status` 只含预期文件，无 `.env`、无数据库、无缓存
- [ ] 无 `print`、无调试残留、无 `TODO` 临时标记
- [ ] 新增依赖已写进 `pyproject.toml` / `requirements.txt`
- [ ] 中文正文若发往远端，已过 `python .agents/scripts/secret_scan.py <file>`

## 输出模板

```markdown
## Quality Gate

| 步骤 | 结果 | 证据 |
|---|---|---|
| ruff format | ✅/❌ | 退出码 / 文件数 |
| ruff check | ✅/❌ | 告警数 |
| pytest | ✅/❌ | N passed, M failed |
| 增量覆盖率 | ✅/❌/⚠️ | X% = 覆盖行/可测行 |

结论：可提交 / 需修复后重跑
```

数值必须来自真实输出，禁止凭印象填写。
