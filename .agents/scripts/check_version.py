"""校验发布版本在 tag、包元数据与 skill 三处保持一致。

只用标准库，保证在干净 venv 和部署机上都能直接运行。

用法：
    python .agents/scripts/check_version.py              # 校验仓库内版本与契约版本
    python .agents/scripts/check_version.py --tag v0.2.0 # 发布时追加校验 annotated tag
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
APP_INIT = ROOT / "app" / "__init__.py"
PYPROJECT = ROOT / "pyproject.toml"
META_ROUTE = ROOT / "app" / "api" / "routes" / "meta.py"
SKILL = ROOT / ".agents" / "skills" / "retrieval-hub" / "SKILL.md"


def _pyproject_version() -> str:
    data = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    return str(data["project"]["version"])


def _app_version_from_text(text: str) -> str | None:
    match = re.search(r'^__version__ = "([^"]+)"', text, re.MULTILINE)
    return match.group(1) if match else None


def _app_version() -> str:
    version = _app_version_from_text(APP_INIT.read_text(encoding="utf-8"))
    if version is None:
        raise SystemExit(f"cannot find __version__ in {APP_INIT}")
    return version


def _skill_metadata() -> dict[str, str]:
    """解析 SKILL.md frontmatter 的 metadata 块，避免引入 YAML 依赖。"""
    text = SKILL.read_text(encoding="utf-8").replace("\r\n", "\n")
    if not text.startswith("---\n"):
        raise SystemExit(f"{SKILL} has no YAML frontmatter")
    end = text.find("\n---\n", 4)
    if end == -1:
        raise SystemExit(f"{SKILL} frontmatter is not closed")
    metadata: dict[str, str] = {}
    in_metadata = False
    seen_metadata = False
    for line in text[4:end].splitlines():
        if line.startswith("metadata:"):
            if seen_metadata:
                raise SystemExit(f"{SKILL} has duplicate metadata block")
            seen_metadata = True
            in_metadata = True
            continue
        if not in_metadata or not line.strip():
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent == 0:
            in_metadata = False
            continue
        # 只接受 metadata 的直接子键（2 空格缩进），更深层级一律忽略。
        if indent != 2:
            continue
        key, separator, value = line.strip().partition(":")
        if not separator:
            continue
        key = key.strip()
        if key in metadata:
            raise SystemExit(f"{SKILL} has duplicate metadata key: {key}")
        metadata[key] = value.strip().strip('"').strip("'")
    return metadata


def _skill_version() -> str:
    version = _skill_metadata().get("version")
    if not version:
        raise SystemExit(f"{SKILL} is missing metadata.version")
    return version


def _skill_api_version() -> str:
    version = _skill_metadata().get("api_version")
    if not version:
        raise SystemExit(f"{SKILL} is missing metadata.api_version")
    return version


def _code_api_version() -> str:
    text = META_ROUTE.read_text(encoding="utf-8")
    match = re.search(r"^API_VERSION = (\d+)$", text, re.MULTILINE)
    if match is None:
        raise SystemExit(f"cannot find API_VERSION in {META_ROUTE}")
    return match.group(1)


def _run_git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


def _git(*args: str) -> str:
    result = _run_git(*args)
    if result.returncode != 0:
        raise SystemExit(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout.strip()


def _git_ok(*args: str) -> bool:
    return _run_git(*args).returncode == 0


def _check_tag(tag: str, expected: str) -> list[str]:
    """发布 tag 必须是 annotated，且 tag 树内的版本与工作区一致。"""
    failures: list[str] = []
    if not tag.startswith("v"):
        failures.append(f"{tag} must use the vX.Y.Z form")
    if not _git_ok("rev-parse", "--verify", f"{tag}^{{commit}}"):
        failures.append(f"{tag} does not exist")
        return failures
    if _git("cat-file", "-t", tag) != "tag":
        failures.append(f"{tag} is not an annotated tag; use git tag -a")
    if tag.removeprefix("v") != expected:
        failures.append(f"tag {tag} does not match version {expected}")
    tagged = tomllib.loads(_git("show", f"{tag}:pyproject.toml"))
    tagged_version = str(tagged["project"]["version"])
    if tagged_version != expected:
        failures.append(f"{tag} points to a tree with pyproject version {tagged_version}")
    tagged_app = _app_version_from_text(_git("show", f"{tag}:app/__init__.py"))
    if tagged_app != expected:
        failures.append(f"{tag} points to a tree with app version {tagged_app}")
    return failures


def main() -> int:
    parser = argparse.ArgumentParser(description="Check release version consistency")
    parser.add_argument("--tag", help="release tag to verify as well, e.g. v0.2.0")
    args = parser.parse_args()

    versions = {
        "pyproject": _pyproject_version(),
        "app": _app_version(),
        "skill": _skill_version(),
    }
    reference = versions["pyproject"]
    failures = [
        f"{source}={value} differs from pyproject={reference}"
        for source, value in versions.items()
        if value != reference
    ]

    api_versions = {
        "api(code)": _code_api_version(),
        "api(skill)": _skill_api_version(),
    }
    if api_versions["api(code)"] != api_versions["api(skill)"]:
        failures.append(
            f"skill api_version={api_versions['api(skill)']} differs from "
            f"API_VERSION={api_versions['api(code)']}"
        )

    for source, value in {**versions, **api_versions}.items():
        print(f"{source:12} {value}")
    if args.tag:
        print(f"{'tag':12} {args.tag}")
        failures.extend(_check_tag(args.tag, reference))

    if failures:
        sys.stdout.flush()
        for failure in failures:
            print(f"FAIL: {failure}", file=sys.stderr)
        return 1
    print("OK: versions are consistent")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
