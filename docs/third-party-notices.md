# 第三方资产归属

本仓以 MIT 许可发布（见 `LICENSE`）。以下文件来自第三方项目或经其改写，其原始版权与许可声明随附于此，以遵守 MIT 许可「在副本或实质性部分中保留版权与许可声明」的要求。

## obra/superpowers

- 项目：https://github.com/obra/superpowers
- 作者：Jesse Vincent（@obra）
- 许可：MIT License
- 版权声明：Copyright (c) 2025 Jesse Vincent（随附许可全文见下）

本仓收录的对应文件（`.agents/skills/` 下，部分仅改写 frontmatter、`description` 与工具名表述，正文与上游一致）：

| 本仓文件 | 相对上游的处理 |
|---|---|
| `brainstorming/SKILL.md` | 仅 frontmatter 与描述 |
| `test-driven-development/SKILL.md` 及其 `references/testing-anti-patterns.md` | 描述、示例语言改为 Python/pytest、路径改为 `references/` |
| `verification-before-completion/SKILL.md` | 仅 frontmatter 与描述 |
| `writing-plans/SKILL.md` | 仅 frontmatter、描述与工具名表述 |
| `executing-plans/SKILL.md` | 工具名表述、分支流程替代 worktree 前置 |
| `systematic-debugging/SKILL.md` 及 `references/` 下 5 个文件 | 路径占位符归一、工具名表述 |
| `requesting-code-review/SKILL.md` 及 `references/code-reviewer.md` | 路径与工具名表述 |
| `receiving-code-review/SKILL.md` | 仅 frontmatter、描述与 `CLAUDE.md`→`AGENTS.md` |
| `dispatching-parallel-agents/SKILL.md` | 工具名表述 |
| `subagent-driven-development/SKILL.md` 及 `references/` 下 3 个提示词 | 工具名表述、流程图语言统一 |
| `finishing-a-development-branch/SKILL.md` | 移除 worktree 流程，改写为本仓的分支收尾流程 |

MIT 许可全文（适用于上述上游内容）：

```text
Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## 本仓原创资产

以下文件为本仓原创或按本仓场景重写，不来自第三方：

- `AGENTS.md`、`app/AGENTS.md`
- `.agents/skills/` 下 `python-standards`、`dev-quality`、`security-check`、`code-review-dimensions`
- `.agents/scripts/` 下 `coverage_gate.py`、`secret_scan.py`
- `tests/`、`pyproject.toml`、`requirements-dev.txt`

## 维护约定

- 新增来自第三方的文件时，必须在本文件补充来源、版权人、许可，并保留其声明原文。
- 上游内容有实质改写时，在表格「处理」一列写清改了什么，便于日后升级对比。
- 不收录来源不明或许可不清的内容。
