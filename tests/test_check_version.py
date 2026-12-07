"""check_version 的单元测试：frontmatter 解析与版本比对。"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / ".agents" / "scripts" / "check_version.py"

_spec = importlib.util.spec_from_file_location("check_version", SCRIPT)
assert _spec and _spec.loader
check_version = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_version)


def write_skill(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, frontmatter: str) -> None:
    skill = tmp_path / "SKILL.md"
    skill.write_text(f"---\n{frontmatter}\n---\n\n# body\n", encoding="utf-8")
    monkeypatch.setattr(check_version, "SKILL", skill)


def test_metadata_parser_reads_direct_children(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_skill(
        tmp_path,
        monkeypatch,
        "name: demo\nmetadata:\n  version: 1.2.3\n  api_version: 4",
    )

    assert check_version._skill_metadata() == {"version": "1.2.3", "api_version": "4"}


def test_metadata_parser_ignores_nested_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_skill(
        tmp_path,
        monkeypatch,
        "metadata:\n  version: 1.2.3\n  nested:\n    version: 9.9.9",
    )

    assert check_version._skill_metadata()["version"] == "1.2.3"


def test_metadata_parser_rejects_duplicate_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_skill(tmp_path, monkeypatch, "metadata:\n  version: 1.0.0\n  version: 2.0.0")

    with pytest.raises(SystemExit, match="duplicate"):
        check_version._skill_metadata()


def test_metadata_parser_rejects_duplicate_blocks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_skill(
        tmp_path,
        monkeypatch,
        "metadata:\n  version: 1.0.0\nmetadata:\n  api_version: 1",
    )

    with pytest.raises(SystemExit, match="duplicate metadata block"):
        check_version._skill_metadata()


def test_main_returns_failure_on_version_mismatch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(check_version, "_pyproject_version", lambda: "0.2.0")
    monkeypatch.setattr(check_version, "_app_version", lambda: "0.2.0")
    monkeypatch.setattr(check_version, "_skill_version", lambda: "0.1.0")
    monkeypatch.setattr(check_version, "_code_api_version", lambda: "1")
    monkeypatch.setattr(check_version, "_skill_api_version", lambda: "1")
    monkeypatch.setattr(sys, "argv", ["check_version.py"])

    assert check_version.main() == 1


def test_main_returns_failure_on_api_version_mismatch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(check_version, "_pyproject_version", lambda: "0.2.0")
    monkeypatch.setattr(check_version, "_app_version", lambda: "0.2.0")
    monkeypatch.setattr(check_version, "_skill_version", lambda: "0.2.0")
    monkeypatch.setattr(check_version, "_code_api_version", lambda: "1")
    monkeypatch.setattr(check_version, "_skill_api_version", lambda: "2")
    monkeypatch.setattr(sys, "argv", ["check_version.py"])

    assert check_version.main() == 1


def test_main_passes_when_versions_agree(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(check_version, "_pyproject_version", lambda: "0.2.0")
    monkeypatch.setattr(check_version, "_app_version", lambda: "0.2.0")
    monkeypatch.setattr(check_version, "_skill_version", lambda: "0.2.0")
    monkeypatch.setattr(check_version, "_code_api_version", lambda: "1")
    monkeypatch.setattr(check_version, "_skill_api_version", lambda: "1")
    monkeypatch.setattr(sys, "argv", ["check_version.py"])

    assert check_version.main() == 0


def _fake_git(tree_versions: dict[str, str]):
    def fake_git(*args: str) -> str:
        if args[0] == "cat-file":
            return "tag"
        for suffix, content in tree_versions.items():
            if args[1].endswith(suffix):
                return content
        raise AssertionError(args)

    return fake_git


def test_check_tag_rejects_missing_v_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(check_version, "_git_ok", lambda *args: True)
    monkeypatch.setattr(
        check_version,
        "_git",
        _fake_git(
            {
                "pyproject.toml": '[project]\nversion = "0.2.0"\n',
                "app/__init__.py": '__version__ = "0.2.0"\n',
            }
        ),
    )

    failures = check_version._check_tag("0.2.0", "0.2.0")

    assert any("vX.Y.Z" in failure for failure in failures)


def test_check_tag_rejects_tree_version_drift(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(check_version, "_git_ok", lambda *args: True)
    monkeypatch.setattr(
        check_version,
        "_git",
        _fake_git(
            {
                "pyproject.toml": '[project]\nversion = "0.2.0"\n',
                "app/__init__.py": '__version__ = "0.1.0"\n',
            }
        ),
    )

    failures = check_version._check_tag("v0.2.0", "0.2.0")

    assert any("app version 0.1.0" in failure for failure in failures)


def test_check_tag_reports_missing_tag(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(check_version, "_git_ok", lambda *args: False)

    failures = check_version._check_tag("v0.2.0", "0.2.0")

    assert failures == ["v0.2.0 does not exist"]
