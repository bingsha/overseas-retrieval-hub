"""校验发布版本在 tag、包元数据与 skill 三处保持一致。

用法：
    python .agents/scripts/check_version.py              # 校验仓库内三处版本
    python .agents/scripts/check_version.py --tag v0.2.0 # 发布时追加校验 tag
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
APP_INIT = ROOT / "app" / "__init__.py"
PYPROJECT = ROOT / "pyproject.toml"
SKILL = ROOT / ".agents" / "skills" / "retrieval-hub" / "SKILL.md"


def _pyproject_version() -> str:
    data = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    return str(data["project"]["version"])


def _app_version() -> str:
    text = APP_INIT.read_text(encoding="utf-8")
    match = re.search(r'^__version__ = "([^"]+)"', text, re.MULTILINE)
    if match is None:
        raise SystemExit(f"cannot find __version__ in {APP_INIT}")
    return match.group(1)


def _skill_version() -> str:
    text = SKILL.read_text(encoding="utf-8").replace("\r\n", "\n")
    if not text.startswith("---\n"):
        raise SystemExit(f"{SKILL} has no YAML frontmatter")
    end = text.find("\n---\n", 4)
    if end == -1:
        raise SystemExit(f"{SKILL} frontmatter is not closed")
    front = yaml.safe_load(text[4:end]) or {}
    version = (front.get("metadata") or {}).get("version")
    if not version:
        raise SystemExit(f"{SKILL} is missing metadata.version")
    return str(version)


def _git(*args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if result.returncode != 0:
        raise SystemExit(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout.strip()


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
    for source, value in versions.items():
        print(f"{source:10} {value}")

    if args.tag:
        print(f"{'tag':10} {args.tag}")
        if args.tag.removeprefix("v") != reference:
            failures.append(f"tag {args.tag} does not match version {reference}")
        _git("rev-parse", "--verify", f"{args.tag}^{{commit}}")

    if failures:
        for failure in failures:
            print(f"FAIL: {failure}", file=sys.stderr)
        return 1
    print("OK: versions are consistent")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
