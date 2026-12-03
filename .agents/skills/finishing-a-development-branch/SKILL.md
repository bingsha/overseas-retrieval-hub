---
name: finishing-a-development-branch
description: 实现完成且测试通过后的收尾决策：合并、开 PR、保留分支还是丢弃，按结构化选项执行并清理。
license: MIT
metadata:
  origin: obra/superpowers（改写为分支流程）
---

# 收尾一个开发分支

前提：实现完成、测试通过、评审意见已处理。此时唯一要回答的问题是——**这段工作怎么进主干**。

## 第 1 步：确认真的可以收尾

逐项核对，缺一项就不要往下走：

```bash
git status --short          # 必须是干净的（只剩预期的未跟踪文件不算干净）
git log --oneline main..HEAD  # 确认提交内容与数量符合预期
python -m pytest            # 全绿
python -m ruff check .      # 无告警
```

- [ ] 测试全绿，且失败用例没有被 skip 掉
- [ ] 质量门禁通过（见 `dev-quality`）
- [ ] 评审意见已处理或已说明不采纳的理由
- [ ] `git diff main..HEAD` 里没有无关改动、没有调试残留
- [ ] `AGENTS.md` 要求的文档已同步

## 第 2 步：决定提交粒度

| 情况 | 做法 |
|---|---|
| 分支内提交是「一轮交付一个 commit」的清晰序列 | 保留，`--no-ff` 合并 |
| 中间有「修 typo / 补测试 / 再修一次」的噪声提交 | 先问用户是否 squash 成一个，再合并 |
| 用户明确要求保留每轮痕迹 | 保留，不合并不重排 |

**不要自行 squash**——是否保留过程痕迹属于用户偏好。

## 第 3 步：选一种收尾方式

| 选项 | 适用 | 命令 | 结果 |
|---|---|---|---|
| **A. 合并到 main** | 单人仓、无评审流程 | `git switch main && git merge --no-ff <branch>` | 主干得到全部提交 |
| **B. 开 PR** | 需要他人 review 或留公开记录 | `git push -u origin <branch>` 后开 PR | 合并动作在远端完成 |
| **C. 保留分支** | 还要继续做，或等外部依赖 | 只 `git push -u origin <branch>` | 分支存活，main 不动 |
| **D. 丢弃** | 方案作废 | `git switch main && git branch -D <branch>` | 工作作废 |

选 A 或 D 前先确认：**没有别人基于这条分支工作**。已推送且可能被他人拉取的分支，不要改写历史。

## 第 4 步：合并后的清理

```bash
git switch main
git pull --ff-only
git branch -d <branch>                 # 本地已合并分支
git push origin --delete <branch>      # 远端已合并分支（可选，视团队约定）
```

合并后必须做的两件事：

1. `git log --oneline -5` 确认主干包含预期提交；
2. 若开过 PR，回填 PR 描述里的最终验证结果（避免描述停留在中间态）。

## 常见错误

| 错误 | 后果 | 正确做法 |
|---|---|---|
| 在 `main` 上直接开发 | 与硬规则冲突，无法回滚 | 先从 `main` 切分支（`AGENTS.md` 规则 1） |
| 收尾前不跑全量测试 | 把红状态合进主干 | 第 1 步全绿再收尾 |
| 未经确认就 squash | 丢失用户的交付痕迹 | 问一句再动 |
| 合并后不删分支 | 分支列表腐烂 | 已合并的本地分支删掉 |
| 合并后不回填 PR 描述 | 后来人看到的是中间结论 | 合并后更新验证结果 |
| 用 `--force` 推已合并分支 | 破坏他人本地历史 | 只推新提交 |

## 本仓约定

- 分支名 `feat-<desc>` / `fix-<desc>` / `docs-<desc>`，用连字符，不用斜杠。
- 不使用 git worktree：隔离靠分支，不靠多工作区（小型 VPS 与单人维护场景没必要）。
- 合入 `main` 后不留长命分支；需要长期维护的改动另开 `release-*`。
