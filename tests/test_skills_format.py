"""校验 .agents/skills 下的 skill 是否符合 agentskills.io 规范。

规则来源：https://agentskills.io/specification
- 目录结构：<root>/<name>/SKILL.md，不发现嵌套
- frontmatter：name（≤64、小写连字符、与目录同名）、description（≤1024）、license
- 正文：非空、<500 行
- 引用：相对路径必须存在，且不超过一层
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SKILLS = ROOT / ".agents" / "skills"

NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
LINK_RE = re.compile(r"\]\((?!#)([^)\s]+)\)")
MAX_NAME = 64
MAX_DESCRIPTION = 1024
MAX_LINES = 500


def skill_dirs() -> list[Path]:
    return sorted(p for p in SKILLS.iterdir() if p.is_dir())


def parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    # 行尾统一为 LF 后再解析：仓库可能以 autocrlf 检出，规范约束的是内容不是行尾。
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if not text.startswith("---\n"):
        raise AssertionError("SKILL.md 必须以 '---' 开头的 YAML frontmatter 起始")
    end = text.find("\n---\n", 4)
    if end == -1:
        raise AssertionError("frontmatter 未闭合（缺少结束的 '---'）")
    block = text[4:end]
    body = text[end + 5 :]
    data: dict[str, str] = {}
    for line in block.splitlines():
        if not line.strip() or line.startswith(("  ", "\t", "#")):
            continue
        key, sep, value = line.partition(":")
        if not sep:
            raise AssertionError(f"frontmatter 行格式非法：{line!r}")
        data[key.strip()] = value.strip().strip('"').strip("'")
    return data, body


@pytest.mark.parametrize("skill", skill_dirs(), ids=lambda p: p.name)
def test_frontmatter_is_spec_compliant(skill: Path) -> None:
    skill_file = skill / "SKILL.md"
    assert skill_file.is_file(), f"{skill.name} 缺少 SKILL.md"

    raw = skill_file.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf"), "SKILL.md 不得带 UTF-8 BOM"

    text = raw.decode("utf-8")
    front, body = parse_frontmatter(text)

    name = front.get("name", "")
    assert name == skill.name, f"name 必须与目录同名，实际 {name!r} != {skill.name!r}"
    assert NAME_RE.match(name), f"name 不合规（小写字母数字与连字符）：{name!r}"
    assert len(name) <= MAX_NAME, f"name 超过 {MAX_NAME} 字符"

    description = front.get("description", "")
    assert description, "description 必填"
    assert len(description) <= MAX_DESCRIPTION, f"description 超过 {MAX_DESCRIPTION} 字符"
    assert "license" in front, "缺少 license 字段"

    assert body.strip(), "正文为空"
    total = len(text.splitlines())
    assert total <= MAX_LINES, f"SKILL.md 超过 {MAX_LINES} 行（{total}），应拆分到 references/"


@pytest.mark.parametrize("skill", skill_dirs(), ids=lambda p: p.name)
def test_relative_links_resolve(skill: Path) -> None:
    skill_file = skill / "SKILL.md"
    text = skill_file.read_text(encoding="utf-8")
    _, body = parse_frontmatter(text)

    for target in LINK_RE.findall(body):
        if target.startswith(("http://", "https://", "mailto:")):
            continue
        path = (skill / target).resolve()
        assert path.exists(), f"{skill.name}: 悬空引用 {target}"

        depth = len(path.relative_to(skill.resolve()).parts)
        assert depth <= 2, f"{skill.name}: 引用层级过深（{target}），应从 SKILL.md 往下不超过一层"


def test_no_nested_skill_directories() -> None:
    nested = [p for p in SKILLS.rglob("SKILL.md") if p.parent.parent != SKILLS]
    assert not nested, f"不应存在嵌套 skill（发现 {nested}）; references/ 内不要放 SKILL.md"


@pytest.mark.parametrize("skill", skill_dirs(), ids=lambda p: p.name)
def test_bundle_resource_paths_exist(skill: Path) -> None:
    """正文里用反引号写出的 references/ scripts/ assets/ 路径必须真实存在。"""
    text = (skill / "SKILL.md").read_text(encoding="utf-8")
    _, body = parse_frontmatter(text)

    for token in re.findall(r"`((?:references|scripts|assets)/[^`\s]+)`", body):
        assert (skill / token).exists(), f"{skill.name}: 资源路径不存在 {token}"


def test_cross_skill_references_are_known() -> None:
    """正文点名的其他 skill 必须在本仓存在，避免指向未收录的 skill。"""
    known = {p.name for p in skill_dirs()}
    pattern = re.compile(r"(?:skill\s+)?`([a-z0-9]+(?:-[a-z0-9]+)+)`")

    for skill in skill_dirs():
        text = (skill / "SKILL.md").read_text(encoding="utf-8")
        _, body = parse_frontmatter(text)
        for token in pattern.findall(body):
            if token.startswith(("references", "scripts", "assets")):
                continue
            if token in known:
                continue
            # 形如 dev-quality / python-standards 但仓内不存在 → 视为失效引用
            if "-" in token and token.split("-")[0] in {
                "dev",
                "python",
                "code",
                "security",
                "test",
                "writing",
                "executing",
                "finishing",
                "receiving",
                "requesting",
                "dispatching",
                "subagent",
                "systematic",
                "verification",
                "brainstorming",
            }:
                raise AssertionError(f"{skill.name}: 引用了不存在的 skill `{token}`")


def test_skill_names_are_unique() -> None:
    names = [p.name for p in skill_dirs()]
    assert len(names) == len(set(names)), f"重名 skill：{names}"
