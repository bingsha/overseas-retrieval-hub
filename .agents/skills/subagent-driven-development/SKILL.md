---
name: subagent-driven-development
description: 用子代理执行独立实现任务：实现者、规格评审者、质量评审者三类提示词与交接约定。
license: MIT
metadata:
  origin: obra/superpowers
---

# Subagent-Driven Development

Execute plan by dispatching fresh subagent per task, with two-stage review after each: spec compliance review first, then code quality review.

**Core principle:** Fresh subagent per task + two-stage review (spec then quality) = high quality, fast iteration

## When to Use

```dot
digraph when_to_use {
    "Have implementation plan?" [shape=diamond];
    "Tasks mostly independent?" [shape=diamond];
    "Stay in this session?" [shape=diamond];
    "subagent-driven-development" [shape=box];
    "executing-plans" [shape=box];
    "Manual execution or brainstorm first" [shape=box];

    "Have implementation plan?" -> "Tasks mostly independent?" [label="yes"];
    "Have implementation plan?" -> "Manual execution or brainstorm first" [label="no"];
    "Tasks mostly independent?" -> "Stay in this session?" [label="yes"];
    "Tasks mostly independent?" -> "Manual execution or brainstorm first" [label="no - tightly coupled"];
    "Stay in this session?" -> "subagent-driven-development" [label="yes"];
    "Stay in this session?" -> "executing-plans" [label="no - parallel session"];
}
```

**vs. Executing Plans (parallel session):**
- Same session (no context switch)
- Fresh subagent per task (no context pollution)
- Two-stage review after each task: spec compliance first, then code quality
- Faster iteration (no human-in-loop between tasks)

## The Process

```dot
digraph process {
    rankdir=TB;

    subgraph cluster_per_task {
        label="Per Task";
        "派发实现子代理（references/implementer-prompt.md）" [shape=box];
        "实现子代理提出疑问？" [shape=diamond];
        "回答问题、补齐上下文" [shape=box];
        "实现子代理实现、测试、提交、自审" [shape=box];
        "派发规格评审子代理（references/spec-reviewer-prompt.md）" [shape=box];
        "规格评审确认代码与规格一致？" [shape=diamond];
        "实现子代理补齐规格缺口" [shape=box];
        "派发质量评审子代理（references/code-quality-reviewer-prompt.md）" [shape=box];
        "质量评审通过？" [shape=diamond];
        "实现子代理修复质量问题" [shape=box];
        "在任务清单里标记该任务完成" [shape=box];
    }

    "读计划、提取全部任务原文、记录上下文、建任务清单" [shape=box];
    "还有任务？" [shape=diamond];
    "对整个实现派发最终代码评审子代理" [shape=box];
    "收尾：合并或开 PR（finishing-a-development-branch）" [shape=box style=filled fillcolor=lightgreen];

    "读计划、提取全部任务原文、记录上下文、建任务清单" -> "派发实现子代理（references/implementer-prompt.md）";
    "派发实现子代理（references/implementer-prompt.md）" -> "实现子代理提出疑问？";
    "实现子代理提出疑问？" -> "回答问题、补齐上下文" [label="yes"];
    "回答问题、补齐上下文" -> "派发实现子代理（references/implementer-prompt.md）";
    "实现子代理提出疑问？" -> "实现子代理实现、测试、提交、自审" [label="no"];
    "实现子代理实现、测试、提交、自审" -> "派发规格评审子代理（references/spec-reviewer-prompt.md）";
    "派发规格评审子代理（references/spec-reviewer-prompt.md）" -> "规格评审确认代码与规格一致？";
    "规格评审确认代码与规格一致？" -> "实现子代理补齐规格缺口" [label="no"];
    "实现子代理补齐规格缺口" -> "派发规格评审子代理（references/spec-reviewer-prompt.md）" [label="re-review"];
    "规格评审确认代码与规格一致？" -> "派发质量评审子代理（references/code-quality-reviewer-prompt.md）" [label="yes"];
    "派发质量评审子代理（references/code-quality-reviewer-prompt.md）" -> "质量评审通过？";
    "质量评审通过？" -> "实现子代理修复质量问题" [label="no"];
    "实现子代理修复质量问题" -> "派发质量评审子代理（references/code-quality-reviewer-prompt.md）" [label="re-review"];
    "质量评审通过？" -> "在任务清单里标记该任务完成" [label="yes"];
    "在任务清单里标记该任务完成" -> "还有任务？";
    "还有任务？" -> "派发实现子代理（references/implementer-prompt.md）" [label="yes"];
    "还有任务？" -> "对整个实现派发最终代码评审子代理" [label="no"];
    "对整个实现派发最终代码评审子代理" -> "收尾：合并或开 PR（finishing-a-development-branch）";
}
```

## Prompt Templates

- `references/implementer-prompt.md` - Dispatch implementer subagent
- `references/spec-reviewer-prompt.md` - Dispatch spec compliance reviewer subagent
- `references/code-quality-reviewer-prompt.md` - Dispatch code quality reviewer subagent

## Example Workflow

```
You: I'm using Subagent-Driven Development to execute this plan.

[Read plan file once: docs/plans/feature-plan.md]
[Extract all 5 tasks with full text and context]
[建立任务清单，写入全部任务]

Task 1: Hook installation script

[Get Task 1 text and context (already extracted)]
[Dispatch implementation subagent with full task text + context]

Implementer: "Before I begin - should the hook be installed at user or system level?"

You: "User level (`~/.config/<tool>/hooks/`)"

Implementer: "Got it. Implementing now..."
[Later] Implementer:
  - Implemented install-hook command
  - Added tests, 5/5 passing
  - Self-review: Found I missed --force flag, added it
  - Committed

[Dispatch spec compliance reviewer]
Spec reviewer: ✅ Spec compliant - all requirements met, nothing extra

[Get git SHAs, dispatch code quality reviewer]
Code reviewer: Strengths: Good test coverage, clean. Issues: None. Approved.

[Mark Task 1 complete]

Task 2: Recovery modes

[Get Task 2 text and context (already extracted)]
[Dispatch implementation subagent with full task text + context]

Implementer: [No questions, proceeds]
Implementer:
  - Added verify/repair modes
  - 8/8 tests passing
  - Self-review: All good
  - Committed

[Dispatch spec compliance reviewer]
Spec reviewer: ❌ Issues:
  - Missing: Progress reporting (spec says "report every 100 items")
  - Extra: Added --json flag (not requested)

[Implementer fixes issues]
Implementer: Removed --json flag, added progress reporting

[Spec reviewer reviews again]
Spec reviewer: ✅ Spec compliant now

[Dispatch code quality reviewer]
Code reviewer: Strengths: Solid. Issues (Important): Magic number (100)

[Implementer fixes]
Implementer: Extracted PROGRESS_INTERVAL constant

[Code reviewer reviews again]
Code reviewer: ✅ Approved

[Mark Task 2 complete]

...

[After all tasks]
[Dispatch final code-reviewer]
Final reviewer: All requirements met, ready to merge

Done!
```

## Advantages

**vs. Manual execution:**
- Subagents follow TDD naturally
- Fresh context per task (no confusion)
- Parallel-safe (subagents don't interfere)
- Subagent can ask questions (before AND during work)

**vs. Executing Plans:**
- Same session (no handoff)
- Continuous progress (no waiting)
- Review checkpoints automatic

**Efficiency gains:**
- No file reading overhead (controller provides full text)
- Controller curates exactly what context is needed
- Subagent gets complete information upfront
- Questions surfaced before work begins (not after)

**Quality gates:**
- Self-review catches issues before handoff
- Two-stage review: spec compliance, then code quality
- Review loops ensure fixes actually work
- Spec compliance prevents over/under-building
- Code quality ensures implementation is well-built

**Cost:**
- More subagent invocations (implementer + 2 reviewers per task)
- Controller does more prep work (extracting all tasks upfront)
- Review loops add iterations
- But catches issues early (cheaper than debugging later)

## Red Flags

**Never:**
- Start implementation on main/master branch without explicit user consent
- Skip reviews (spec compliance OR code quality)
- Proceed with unfixed issues
- Dispatch multiple implementation subagents in parallel (conflicts)
- Make subagent read plan file (provide full text instead)
- Skip scene-setting context (subagent needs to understand where task fits)
- Ignore subagent questions (answer before letting them proceed)
- Accept "close enough" on spec compliance (spec reviewer found issues = not done)
- Skip review loops (reviewer found issues = implementer fixes = review again)
- Let implementer self-review replace actual review (both are needed)
- **Start code quality review before spec compliance is ✅** (wrong order)
- Move to next task while either review has open issues

**If subagent asks questions:**
- Answer clearly and completely
- Provide additional context if needed
- Don't rush them into implementation

**If reviewer finds issues:**
- Implementer (same subagent) fixes them
- Reviewer reviews again
- Repeat until approved
- Don't skip the re-review

**If subagent fails task:**
- Dispatch fix subagent with specific instructions
- Don't try to fix manually (context pollution)

## Integration

**Required workflow skills:**
- 分支隔离 - REQUIRED：从 main 切 eat-<desc> / ix-<desc> 分支后再动手（本仓不使用 git worktree）
- **writing-plans** - Creates the plan this skill executes
- **requesting-code-review** - Code review template for reviewer subagents
- **finishing-a-development-branch** - Complete development after all tasks

**Subagents should use:**
- **test-driven-development** - Subagents follow TDD for each task

**Alternative workflow:**
- **executing-plans** - Use for parallel session instead of same-session execution
